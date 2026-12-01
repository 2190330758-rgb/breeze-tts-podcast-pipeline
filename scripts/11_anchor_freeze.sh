#!/usr/bin/env bash
# 锚点固化 —— 把试听选中的那段 demo 变成正式音色锚点，并验证"自举后没漂"。
#
#   bash scripts/11_anchor_freeze.sh ../voice/candidates/20261116_2015/c02.wav
#
# 为什么需要"复检"
#   我们的锚点不是录音，而是模型自己生成的一段音频，再拿它当参考去生成。
#   这叫自举。绝大多数情况没问题，但如果原 demo 太短、或情绪太重，
#   模型二次参照时会放大某些特征（变尖、变闷、变快）。
#   所以固化后必须再用新锚点生成一段，让用户对比两句是不是同一个声音。
#
# 检查项：时长 4~20 秒 / 24kHz 附近 / 单声道 / 必须有同名 .txt（文本必须与音频严格对应）
set -euo pipefail

CHOSEN="${1:-}"
if [ -z "$CHOSEN" ] || [ ! -f "$CHOSEN" ]; then
  echo "用法：bash scripts/11_anchor_freeze.sh <选中的候选.wav>"
  echo " 例：bash scripts/11_anchor_freeze.sh ../voice/candidates/20261116_2015/c02.wav"
  exit 2
fi

source "$(cd "$(dirname "$0")" && pwd)/common.sh"
PROJ="$HERE"
lock_root
# 实际锚点目录默认在仓库的上一级（与 patch/run.sh 里的 ../voice 保持一致）
VDIR="${VOICE_DIR:-$ROOT/voice}"
mkdir -p "$VDIR"

echo "=============================================="
echo "  锚点固化"
echo "  来源 : $CHOSEN"
echo "  目标 : $VDIR/ref.wav"
echo "=============================================="

# ---------- 1. 硬校验 ----------
if [ ! -s "${CHOSEN%.wav}.txt" ]; then
  echo "! 缺少同名文本文件：${CHOSEN%.wav}.txt"
  echo "  锚点的音频和文本必须严格一一对应（音频里念什么字，txt 就写什么字），"
  echo "  否则模型会学到错误的音素对齐，音色会漂。"
  exit 3
fi

python - "$CHOSEN" <<'PY'
import sys, wave, contextlib
p = sys.argv[1]
with contextlib.closing(wave.open(p)) as w:
    dur = w.getnframes() / w.getframerate()
    sr, ch = w.getframerate(), w.getnchannels()
print("  时长 %.1f 秒 / %d Hz / %d 声道（推荐 8~15 秒，下限 6 秒）" % (dur, sr, ch))
bad = []
if dur < 6:  bad.append("太短（<6 秒），音色学不稳；推荐 8~15 秒")
if dur > 20: bad.append("太长（>20 秒），每个单元都要多算一遍，白费时间")
if sr < 16000: bad.append("采样率偏低（<16k）")
if ch != 1:  bad.append("不是单声道")
if bad:
    print("  ! " + "；".join(bad))
    print("    建议用 8~15 秒的干净单声道人声当锚点。")
    sys.exit(4)
print("  校验通过")
PY

# ---------- 2. 备份旧锚点 ----------
if [ -f "$VDIR/ref.wav" ]; then
  STAMP=$(date +%Y%m%d_%H%M%S)
  cp "$VDIR/ref.wav" "$VDIR/prev/ref_${STAMP}.wav" 2>/dev/null || {
    mkdir -p "$VDIR/prev"; cp "$VDIR/ref.wav" "$VDIR/prev/ref_${STAMP}.wav"; }
  [ -f "$VDIR/ref.txt" ] && cp "$VDIR/ref.txt" "$VDIR/prev/ref_${STAMP}.txt"
  echo "  旧锚点已备份到 $VDIR/prev/ref_${STAMP}.wav"
fi

# ---------- 3. 写入 ----------
cp "$CHOSEN" "$VDIR/ref.wav"
cp "${CHOSEN%.wav}.txt" "$VDIR/ref.txt"
MD5=$(md5sum "$VDIR/ref.wav" | cut -c1-8)
echo "  已写入 ref.wav（md5 前 8 位 $MD5）"

# ---------- 4. 回写 session.env ----------
SESS="$PROJ/config/session.env"
if [ ! -f "$SESS" ]; then
  cp "$PROJ/config/session.env.example" "$SESS"
  echo "  已从 example 生成 config/session.env"
fi
python - "$PROJ" "$SESS" "$MD5" "$CHOSEN" <<'PY'
import json
import sys
from pathlib import Path

project, session, chosen = map(Path, (sys.argv[1], sys.argv[2], sys.argv[4]))
sys.path.insert(0, str(project / "scripts"))
from session_config import update_session

values = {"REF_MD5": sys.argv[3]}
meta_file = chosen.parent / "meta.json"
if meta_file.is_file():
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    hit = next((c for c in meta.get("candidates", []) if c["id"] == chosen.stem), None)
    if hit:
        values.update(VOICE_DESC=hit["desc"], TONE=hit["tone"],
                      TEMP=str(meta["temperature"]), VOICE_SOURCE=meta["mode"])
update_session(session, values)
print(f"已更新 {session}（REF_MD5={values['REF_MD5']}）")
PY

# ---------- 5. 自举复检 ----------
echo
echo "----------------------------------------------"
echo "  自举复检：用新锚点再生成一段，确认没漂"
echo "----------------------------------------------"
MODEL="${MODEL:-$ROOT/breeze-tts-2}"
UP="${UPSTREAM:-$ROOT/breeze-tts}"
if [ -d "$MODEL" ] && [ -d "$UP" ]; then
  # 复检必须用与全量相同的 instruction，否则"变了"分不清是锚点漂还是指令不同
  if [ -f "$SESS" ]; then . "$SESS"; fi
  # --temperature 必须显式传：不传时 10 会用它自己的默认 0.6，并把这个值
  # 回写进 session.env。用户在 demo 阶段把 TEMP 调到 0.55 的话，固化这一步
  # 会被悄悄改回 0.6，全量温度就与 demo 不一致了（正是红线 R2 要防的）。
  python "$PROJ/scripts/10_voice_design.py" \
    --model "$MODEL" --upstream "$UP" \
    --mode refine --ref "$VDIR/ref.wav" \
    --desc "${VOICE_DESC:-}" --tone "${TONE:-}" \
    --temperature "${TEMP:-0.6}" \
    --out "$VDIR/verify" --count 1 --seconds 8 --no-write-session
  echo
  echo "把 verify/ 里这段和刚才选中的那段连着听："
  echo "  · 同一个声音 → 锚点可用，进入阶段 4（小样验证）"
  echo "  · 明显更尖/更闷/更快 → 换一个候选重做（音色有偏差的段不适合当锚点）"
else
  echo "  跳过（没找到模型或上游代码）。装好环境后再跑："
  echo "  python scripts/10_voice_design.py --model ../breeze-tts-2 --mode refine --count 1"
fi

echo
echo "=============================================================="
echo "参考音色变化后，批量合成会按新参考重新生成。"
echo
echo "下一步：bash scripts/01_smoke_test.sh   （用正式切分跑一小段，听连贯性）"
