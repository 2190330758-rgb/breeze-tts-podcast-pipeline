#!/usr/bin/env bash
# 兼容上游工作副本中的历史入口。
set -euo pipefail
UP="$(cd "$(dirname "$0")" && pwd)"
export ROOT="$(dirname "$UP")"
ENTRY="$UP/.podcast-pipeline/scripts/05_export_part.sh"
if [ ! -f "$ENTRY" ]; then
  echo "请从流水线仓库运行 scripts/05_export_part.sh，或重跑安装脚本。"
  exit 1
fi
exec bash "$ENTRY" "$@"
