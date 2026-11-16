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

[ -f "$ROOT/config/voice.env" ] || { echo "缺 $ROOT/config/voice.env，先跑 00_setup_autodl.sh"; exit 1; }
. "$ROOT/config/voice.env"
[ -f "$ROOT/config/book.env" ] && . "$ROOT/config/book.env"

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
echo "  温度     : $TEMP（必须是 0.6，0.7 会漏字）"
echo "  单元     : ${UNIT_CHARS} 字/个，段间 ${PARA_GAP}s，篇末 ${TAIL}s"
echo "  静音阈值 : ${SIL_MAX}s，失败最多重做 ${SIL_ROUNDS} 轮"
[ "${AVAIL:-0}" -lt 8 ] && { echo "!! 磁盘不足 8GB，先清理"; exit 1; }
echo

# ---------- 1. 交给 run_all.sh（五阶段） ----------
cd "$ROOT/breeze-tts"
exec bash run_all.sh
