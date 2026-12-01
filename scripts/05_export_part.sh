#!/usr/bin/env bash
# 合成进行中，独立导出前 N 章已完成且通过静音检查的音频。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
count="7"
if [ "$#" -gt 0 ] && [ "$1" != "--reuse" ]; then count="$1"; shift; fi
args=(--through-chapter "$count" --wav-zip)
if [ "${1:-}" = "--reuse" ]; then
  shift
else
  args+=(--re-denoise)
fi
[ "$#" -eq 0 ] || { echo "用法：bash scripts/05_export_part.sh [章数] [--reuse]"; exit 2; }
exec python "$HERE/scripts/03_export_delivery.py" "${args[@]}"
