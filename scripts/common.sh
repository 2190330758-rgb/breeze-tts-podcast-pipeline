#!/usr/bin/env bash
# 共享数据根目录和配置接线，供安装、试跑和全量入口使用。
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${ROOT:-/root/autodl-tmp}"
if [ -d "$ROOT" ]; then ROOT="$(cd "$ROOT" && pwd)"; fi
export ROOT

link_config() {
  mkdir -p "$ROOT/config"
  local name src dest
  for name in quality voice session book; do
    src="$HERE/config/$name.env"
    dest="$ROOT/config/$name.env"
    if [ "$src" -ef "$dest" ] || [ ! -f "$src" ]; then continue; fi
    if [ -f "$dest" ] && [ ! -L "$dest" ]; then
      echo "沿用已有 $dest。更新项目配置时请先把原文件移到安装仓库的 config 目录。"
      continue
    fi
    ln -sfn "$src" "$dest"
  done
}

need_runtime() {
  [ -f "$ROOT/breeze-tts/make_book.py" ] && [ -f "$ROOT/breeze-tts-2/config.json" ] || {
    echo "缺上游补丁或模型配置。请先运行 scripts/00_setup_autodl.sh。"
    exit 1
  }
}

lock_root() {
  command -v flock >/dev/null || { echo "需要 Linux util-linux 提供的 flock。"; exit 1; }
  exec 9>"$ROOT/.breeze-pipeline.lock"
  flock -n 9 || { echo "同一数据目录已有任务在运行：$ROOT"; exit 1; }
}
