#!/usr/bin/env bash
# 保留安装目录里的旧入口，统一由仓库的批量入口执行。
set -euo pipefail
UP="$(cd "$(dirname "$0")" && pwd)"
export ROOT="$(dirname "$UP")"
ENTRY="$UP/.podcast-pipeline/scripts/02_run_book.sh"
if [ ! -f "$ENTRY" ]; then
  echo "未找到流水线仓库。请从流水线仓库运行 scripts/02_run_book.sh，或重跑安装脚本。"
  exit 1
fi
exec bash "$ENTRY" "$@"
