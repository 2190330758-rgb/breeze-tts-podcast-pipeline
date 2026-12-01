#!/usr/bin/env bash
# Linux / AutoDL。ROOT 指向数据盘目录，默认 /root/autodl-tmp。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$HERE/config/upstream.lock"
for cmd in git ffmpeg ffprobe flock python; do
  command -v "$cmd" >/dev/null || { echo "缺少 $cmd，请安装后重试。"; exit 1; }
done
case "${OMP_NUM_THREADS:-}" in ''|*[!0-9]*|0) export OMP_NUM_THREADS=8 ;; esac
case "${MKL_NUM_THREADS:-}" in ''|*[!0-9]*|0) export MKL_NUM_THREADS="$OMP_NUM_THREADS" ;; esac
python - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit("需要 Python 3.10 或更高版本")
try:
    import torch
    import torchaudio
except (ImportError, OSError) as exc:
    sys.exit(f"需要镜像预装匹配的 CUDA PyTorch 和 torchaudio：{exc}")
if not torch.cuda.is_available():
    sys.exit("PyTorch 未检测到 CUDA。请切换到有卡模式并检查驱动与 CUDA 版 PyTorch")
print(f"PyTorch {torch.__version__} / CUDA {torch.version.cuda}")
PY

mkdir -p "$ROOT"
ROOT="$(cd "$ROOT" && pwd)"
export ROOT
lock_root
link_config
mkdir -p "$ROOT"/{voice,manuscript,audio_final}
UP="$ROOT/breeze-tts"
MODEL="$ROOT/breeze-tts-2"

echo "1/3 · 准备固定版本的上游代码"
if [ ! -d "$UP/.git" ]; then
  git clone --no-checkout --depth 1 "$UPSTREAM_REPO" "$UP"
fi
if [ "$(git -C "$UP" rev-parse HEAD)" != "$UPSTREAM_COMMIT" ] || [ ! -f "$UP/breeze_infer/runtime.py" ]; then
  git -C "$UP" fetch --depth 1 "$UPSTREAM_REPO" "$UPSTREAM_COMMIT"
  git -C "$UP" checkout --detach "$UPSTREAM_COMMIT"
fi
for file in "$HERE"/patch/*.py "$HERE"/patch/*.sh; do
  cp "$file" "$UP/"
done
ln -sfn "$HERE" "$UP/.podcast-pipeline"

echo "2/3 · 安装推理依赖（沿用镜像的 PyTorch 和 torchaudio）"
python -m pip install -r "$HERE/requirements_linux.txt"

echo "3/3 · 下载并核对模型快照"
python - "$MODEL" "$MODEL_REPO" "$MODEL_REVISION" <<'PY'
import json
import shutil
import sys
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

target = Path(sys.argv[1])
repo, revision = sys.argv[2:]
receipt = target / ".pipeline-revision"
revision_line = f"{repo}@{revision}"
tracked = target / ".pipeline-files.json"
if receipt.is_file() and tracked.is_file() and receipt.read_text().strip() == revision_line:
    files = json.loads(tracked.read_text())
else:
    files = {}
if not files or any(not (target / name).is_file() or (target / name).stat().st_size != size
                    for name, size in files.items()):
    siblings = HfApi().model_info(repo, revision=revision, files_metadata=True).siblings
    files = {
        entry.rfilename: entry.size for entry in siblings
        if entry.rfilename.endswith((".json", ".safetensors")) or entry.rfilename == "LICENSE"
    }
    required = {"config.json", "model.safetensors.index.json", "audio_tokenizer/model.safetensors"}
    if not required <= files.keys():
        sys.exit(f"模型清单缺少文件：{required - files.keys()}")
    missing = sum(size for name, size in files.items()
                  if not (target / name).is_file() or (target / name).stat().st_size != size)
    if shutil.disk_usage(target.parent).free < missing:
        sys.exit("数据盘空间不足，无法下载剩余的模型文件")
    snapshot_download(repo, revision=revision, local_dir=target, allow_patterns=list(files))
    for name, size in files.items():
        path = target / name
        if not path.is_file() or path.stat().st_size != size:
            sys.exit(f"模型文件缺失或长度不符：{path}")
    tracked.write_text(json.dumps(files, indent=2))
    receipt.write_text(revision_line + "\n")
print(f"模型已就绪：{target}（{revision_line}）")
PY
echo "安装完成。下一步：bash scripts/01_smoke_test.sh --use-sample"
