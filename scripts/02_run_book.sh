#!/usr/bin/env bash
# 合成 → 静音检查与补做 → 降噪和交付 → ZIP 验收。
# ONLY=03.01 可重跑指定集号，FORCE=1 可重新拼接，FULL_PACK=1 可在返工后同时交付。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

if [ "${1:-}" = "--force" ]; then export FORCE=1; shift; fi
[ "$#" -eq 0 ] || { echo "用法：bash scripts/02_run_book.sh [--force]"; exit 2; }
need_runtime
lock_root
link_config
if [ ! -f "$ROOT/config/book.env" ]; then
  cp "$HERE/config/book.env.example" "$ROOT/config/book.env"
fi
if [ ! -f "$ROOT/config/session.env" ]; then
  echo "缺 config/session.env，请先复制 config/presets/podcast_long.env 到 config/session.env"
  exit 1
fi
for name in quality voice session book; do
  if [ -f "$ROOT/config/$name.env" ]; then source "$ROOT/config/$name.env"; fi
done
[ -s "$ROOT/voice/ref.wav" ] && [ -s "$ROOT/voice/ref.txt" ] || {
  echo "需要 $ROOT/voice/ref.wav 和对应的 ref.txt"; exit 1;
}
[ -d "$ROOT/manuscript" ] || { echo "缺文稿目录 $ROOT/manuscript"; exit 1; }
SIL_ROUNDS="${SIL_ROUNDS:-3}"
[[ "$SIL_ROUNDS" =~ ^[1-9][0-9]*$ ]] || { echo "SIL_ROUNDS 必须为正整数"; exit 1; }
command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null || {
  echo "需要 FFmpeg 和 ffprobe 才能完成验收"; exit 1;
}

export SRC="$ROOT/manuscript"
export OUTDIR="$ROOT/audio_final"
mkdir -p "$OUTDIR"
UP="$ROOT/breeze-tts"
scan_args=("$OUTDIR" --manuscript "$SRC" --max "${SIL_MAX:-2.5}")
if [ -n "${ONLY:-}" ]; then scan_args+=(--only "$ONLY"); fi

echo "阶段 1/4 · 文稿合成"
bash "$UP/run.sh"
echo "阶段 2/4 · 检查目标篇的静音与完整性"
for (( round=1; round<=SIL_ROUNDS; round++ )); do
  if python "$HERE/scripts/04_scan_silence.py" "${scan_args[@]}"; then
    break
  else
    status=$?
  fi
  if [ "$status" -ne 1 ] || [ "$round" -eq "$SIL_ROUNDS" ]; then
    echo "静音检查未通过。请先修复上述篇目。"
    exit 2
  fi
  if python "$HERE/scripts/04_scan_silence.py" "${scan_args[@]}" --fix; then
    break
  else
    status=$?
  fi
  [ "$status" -eq 1 ] || exit "$status"
  FORCE=0 REUSE=1 RECOVERY_SEED_OFFSET="$((round * 7919))" bash "$UP/run.sh"
done

if [ -n "${ONLY:-}" ]; then
  if [ "${FULL_PACK:-0}" != "1" ]; then
    echo "指定篇已合成并通过静音检查，原始 WAV 在 $OUTDIR。"
    exit 0
  fi
  python "$HERE/scripts/04_scan_silence.py" "$OUTDIR" --manuscript "$SRC" --max "${SIL_MAX:-2.5}"
fi

echo "阶段 3/4 · 降噪、转码与交付"
export_args=(--qc --auto-strong --wav-zip --mp3-name audio_mp3.zip)
if [ "${RE_DENOISE:-0}" = "1" ]; then export_args+=(--re-denoise); fi
python "$HERE/scripts/03_export_delivery.py" "${export_args[@]}"

echo "阶段 4/4 · 核对篇目、媒体流与标签"
python "$HERE/scripts/09_verify_delivery.py" "$ROOT/audio_mp3.zip" --bitrate "${MP3_BITRATE:-64}"
echo "流程完成。音频包和交付清单位于 $ROOT。"
