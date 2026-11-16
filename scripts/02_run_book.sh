#!/usr/bin/env bash
# ============================================================
#  02 · 全量跑（合成 → 静音体检 → 降噪 → 转码 → 打包 → 自检）
#
#  用法（推荐后台跑，断开 SSH 也不中断）：
#      nohup bash scripts/02_run_book.sh > /root/autodl-tmp/run_all.log 2>&1 &
#      tail -f /root/autodl-tmp/run_all.log
#
#  只跑某几篇：
#      ONLY="03.01,10.04" bash scripts/02_run_book.sh
#
#  中断了直接重跑同一条命令：已完成的篇/单元命中缓存，只补没做完的
# ============================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${ROOT:-/root/autodl-tmp}"

# ---------- 0. 开跑前一次拦全 ----------
echo "=============================================================="
echo "  开跑前检查"
echo "=============================================================="

# setup 只给"当时已存在"的 config 建软链。若 session.env 是后来才建的，
# $ROOT/config 里还没有它，这里补一条链，否则 run.sh 的 ../config 读不到。
# 必须放在下面的 source 之前：否则首次补链那一轮 source 什么也读不到，
# TONE 是空的（会误报"TONE 为空"），打印的切分/温度也不是 session 里的值。
if [ ! -e "$ROOT/config/session.env" ] && [ -f "$HERE/config/session.env" ]; then
  ln -sfn "$HERE/config/session.env" "$ROOT/config/session.env"
  echo "  已补软链 $ROOT/config/session.env → 仓库 config/（唯一真源）"
fi

# book.env 是个人配置（专辑名/主播名），和 session.env 一样不进 git。
# 首次跑时从 example 复制一份，否则 ID3 里会是兜底值「未命名专辑」。
if [ ! -f "$ROOT/config/book.env" ] && [ -f "$HERE/config/book.env.example" ]; then
  cp "$HERE/config/book.env.example" "$ROOT/config/book.env"
  echo "  已生成 $ROOT/config/book.env —— 默认专辑名是「你的节目名」，记得改成你自己的"
fi

# 参数加载顺序（后者覆盖前者）：阈值 → 预设 → 用户答案 → 专辑信息
# set -e 下不能用 `[ -f x ] && . x`（文件不存在会判失败直接退出）
for _c in quality voice session book; do
  _f="$ROOT/config/$_c.env"
  if [ -f "$_f" ]; then . "$_f"; fi
done

if [ ! -f "$ROOT/config/session.env" ]; then
  echo "! 缺 config/session.env：音色与切分还没定。"
  echo "  先走阶段 1（问需求）和阶段 3（音色 demo），或用预设："
  echo "  cp config/presets/podcast_long.env config/session.env"
  exit 1
fi
if [ -z "${TONE:-}" ]; then
  echo "! TONE 为空：会用模型默认语气，通常像念稿。"
  echo "  建议先做阶段 3 的音色设计（scripts/10_voice_design.py）。"
fi

[ -f "$ROOT/voice/ref.wav" ] || { echo "缺音色锚点 $ROOT/voice/ref.wav"; exit 1; }
[ -f "$ROOT/voice/ref.txt" ] || { echo "缺 $ROOT/voice/ref.txt（必须与 ref.wav 逐字对应）"; exit 1; }
[ -d "$ROOT/breeze-tts" ]    || { echo "缺 $ROOT/breeze-tts，先跑 00_setup_autodl.sh"; exit 1; }
[ -d "$ROOT/breeze-tts-2" ]  || { echo "缺权重 $ROOT/breeze-tts-2，先跑 00_setup_autodl.sh"; exit 1; }

N_TXT=$(find "$ROOT/manuscript" -name '*.txt' 2>/dev/null | wc -l)
[ "$N_TXT" -gt 0 ] || { echo "manuscript/ 里没有 txt，先放文稿"; exit 1; }

# 只允许一个实例（第二个必 OOM，日志还会互相覆盖）
RUNNING=$(pgrep -fc 'make_book\.py' || true)
if [ "${RUNNING:-0}" -gt 0 ]; then
  echo "!! 已经有 make_book.py 在跑（$RUNNING 个进程）。"
  echo "   同时跑两个会抢显存直接 OOM。先确认："
  echo "   nvidia-smi --query-gpu=memory.used --format=csv,noheader"
  echo "   find $ROOT/audio_final -name '*.wav' -newermt '-10 minutes' | head"
  echo "   若确实在正常产出，别杀；否则 pkill -f make_book.py 后重来。"
  exit 1
fi

AVAIL=$(df -Pk "$ROOT" | awk 'NR==2{print int($4/1024/1024)}')
echo "  文稿     : $N_TXT 篇"
echo "  音色锚点 : $(md5sum "$ROOT/voice/ref.wav" | cut -c1-8)${REF_MD5:+（config 记录 $REF_MD5）}"
echo "  显卡     : $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
echo "  磁盘余量 : ${AVAIL} GB"
echo "  温度     : ${TEMP:-0.6}"
if [ "${UNIT_CHARS:-240}" -gt 0 ] 2>/dev/null; then
  echo "  切分     : ${UNIT}，单元 ${UNIT_CHARS} 字，段间 ${PARA_GAP}s，篇末 ${TAIL}s"
else
  echo "  切分     : 逐句独立（短句模式），句末 ${GAP:-0.48}s，篇末 ${TAIL}s"
fi
echo "  场景     : ${SCENE:-未设置}"
echo "  静音阈值 : ${SIL_MAX:-2.5}s，失败最多重做 ${SIL_ROUNDS:-3} 轮"
[ "${AVAIL:-0}" -lt 8 ] && { echo "!! 磁盘不足 8GB，先清理"; exit 1; }
echo

# ---------- 1. 交给 run_all.sh（五阶段） ----------
cd "$ROOT/breeze-tts"
exec bash run_all.sh ${FORCE:+--force}
