#!/usr/bin/env bash
# ============================================================
#  00 · 从空白 GPU 机器到"能跑合成"
#
#  用法（在云端任意位置）：
#      bash breeze-tts-podcast-pipeline/scripts/00_setup_autodl.sh
#
#  做四件事：拉上游代码 → 覆盖 patch → 装依赖 → 下权重 → 校验
#  可重复执行：已完成的步骤会跳过
# ============================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"     # 仓库根
ROOT="${ROOT:-/root/autodl-tmp}"
UP="$ROOT/breeze-tts"
say() { echo; echo "=============================================================="; echo "  $*"; echo "=============================================================="; }

# ---------- 0. 读版本锁定 ----------
[ -f "$HERE/config/upstream.lock" ] && . "$HERE/config/upstream.lock"
UPSTREAM_REPO="${UPSTREAM_REPO:-https://github.com/breezeblue-ai/breeze-tts}"
WEIGHTS_DIR="${WEIGHTS_DIR:-breeze-tts-2}"

say "0/6  环境检查"
command -v git >/dev/null || { echo "缺 git"; exit 1; }
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "  缺 ffmpeg，正在装…"
  apt-get update -qq && apt-get install -y -qq ffmpeg >/dev/null
fi
if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L 2>/dev/null | grep -q GPU; then
  echo "  !! 没有检测到 GPU。无卡模式跑不了合成，请切回有卡模式后再执行"; exit 1
fi
AVAIL=$(df -Pk "$ROOT" 2>/dev/null | awk 'NR==2{print int($4/1024/1024)}' || echo 0)
echo "  显卡     : $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
echo "  显存     : $(nvidia-smi --query-gpu=memory.total --format=csv,noheader | head -1)"
echo "  磁盘余量 : ${AVAIL} GB（权重+产物需要约 20 GB）"
[ "${AVAIL:-0}" -lt 20 ] && { echo "  !! 磁盘不足 20 GB，先清理再继续"; exit 1; }

# OMP 清洗：镜像可能把它设成 0/空串，会让 import torch 直接 abort
case "${OMP_NUM_THREADS:-}" in ''|*[!0-9]*|0) export OMP_NUM_THREADS=8 ;; esac
case "${MKL_NUM_THREADS:-}" in ''|*[!0-9]*|0) export MKL_NUM_THREADS="$OMP_NUM_THREADS" ;; esac

# ---------- 1. 上游代码 ----------
say "1/6  拉上游代码 $UPSTREAM_REPO"
if [ -d "$UP/.git" ]; then
  echo "  已存在，跳过 clone"
else
  git clone --depth 1 "$UPSTREAM_REPO" "$UP"
fi
if [ -n "${UPSTREAM_COMMIT:-}" ]; then
  ( cd "$UP" && git fetch --depth 1 origin "$UPSTREAM_COMMIT" && git checkout -q "$UPSTREAM_COMMIT" )
  echo "  已锁定 commit $UPSTREAM_COMMIT"
else
  ( cd "$UP" && echo "  当前 commit $(git rev-parse --short HEAD)（建议跑通后回填 config/upstream.lock）" )
fi

# ---------- 2. 覆盖 patch ----------
say "2/6  覆盖我们的 6 个改动文件"
for f in "$HERE"/patch/*.py "$HERE"/patch/*.sh; do
  [ -e "$f" ] || continue
  cp -f "$f" "$UP/"
  echo "  ← $(basename "$f")"
done
chmod +x "$UP"/*.sh

# ---------- 3. 配置与目录 ----------
say "3/6  就位配置与目录"
mkdir -p "$ROOT"/{voice,manuscript,config,audio_final,wav_clean,mp3}

# 配置只保留一个"真源"：仓库里的 config/。
# $ROOT/config 里放软链指过去，这样无论脚本从哪个路径读，改的都是同一份。
# 以前是 cp 一次，用户在仓库里改 TONE/UNIT_CHARS 后重跑毫无变化（读的是另一份）。
if [ -f "$ROOT/config/session.env" ] && [ ! -L "$ROOT/config/session.env" ]; then
  if [ ! -f "$HERE/config/session.env" ]; then
    cp "$ROOT/config/session.env" "$HERE/config/session.env"
    echo "  已把 $ROOT/config/session.env 的内容接管到仓库（以后只改仓库那份）"
  fi
fi
for f in "$HERE"/config/*.env "$HERE"/config/upstream.lock; do
  [ -e "$f" ] || continue
  tgt="$ROOT/config/$(basename "$f")"
  # 目标若是非空的实体文件，先备份再覆盖，避免用户已填的内容消失
  if [ -f "$tgt" ] && [ ! -L "$tgt" ] && [ -s "$tgt" ]; then
    cp "$tgt" "$tgt.bak.$(date +%Y%m%d_%H%M%S)"
    echo "  已备份旧 $(basename "$f") → $(basename "$tgt").bak.*"
  fi
  ln -sfn "$f" "$tgt"
done
echo "  config/ → 软链到 $HERE/config/（唯一真源，改这里就生效）"
if [ ! -f "$HERE/config/session.env" ]; then
  echo "  !! 还没有 session.env。阶段 1（需求访谈）后必须生成："
  echo "     cp $HERE/config/session.env.example $HERE/config/session.env"
  echo "     或直接套预设：cp $HERE/config/presets/podcast_long.env $HERE/config/session.env"
fi
[ -d "$ROOT/manuscript" ] && echo "  manuscript/ 已存在（$(find "$ROOT/manuscript" -name '*.txt' | wc -l) 篇）"

if [ ! -f "$ROOT/voice/ref.wav" ]; then
  echo "  !! 还没有 voice/ref.wav（音色锚点）"
  echo "     先用样本跑通：cp $HERE/voice/ref.SAMPLE.wav $ROOT/voice/ref.wav"
  echo "                    cp $HERE/voice/ref.SAMPLE.txt $ROOT/voice/ref.txt"
  echo "     正式使用请换成你自己的录音，见 voice/README-怎么换成你自己的音色.md"
fi

# ---------- 4. 依赖 ----------
say "4/6  装依赖（不含 torch，用镜像自带的）"
python -c "import torch;print('  torch', torch.__version__, 'cuda', torch.cuda.is_available())"
python -c "import torch,sys;sys.exit(0 if torch.cuda.is_available() else 1)" || {
  echo "  !! torch 检测不到 CUDA：确认镜像是有卡模式开的、驱动正常"; exit 1; }
python -m pip install -q -r "$HERE/requirements_linux.txt" \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
echo "  依赖安装完成"

# ---------- 5. 权重 ----------
say "5/6  下载权重（约 10 GB，走 ModelScope，断了重跑即可）"
if [ -f "$ROOT/$WEIGHTS_DIR/config.json" ]; then
  echo "  权重已存在，跳过"
else
  ( cd "$UP" && python download_weights.py "../$WEIGHTS_DIR" )
fi

# ---------- 6. 校验 ----------
say "6/6  校验"
[ -f "$ROOT/$WEIGHTS_DIR/config.json" ] && echo "  ✓ 权重目录 $ROOT/$WEIGHTS_DIR" || { echo "  ✗ 权重缺失"; exit 1; }
[ -f "$ROOT/voice/ref.wav" ] && echo "  ✓ 音色锚点 md5 $(md5sum "$ROOT/voice/ref.wav" | cut -c1-8)" || echo "  ! 音色锚点缺失（可以先用样本）"
[ -f "$UP/make_book.py" ] && echo "  ✓ 代码就位（$(cd "$UP" && git rev-parse --short HEAD 2>/dev/null)）"
echo "  ✓ ffmpeg $(ffmpeg -version 2>/dev/null | head -1 | awk '{print $3}')"

cat <<EOF

下一步：
  1) 放音色锚点  $ROOT/voice/ref.wav + ref.txt
  2) 放文稿      $ROOT/manuscript/<第NN章_标题>/<集号>_<标题>.txt
  3) 试跑        bash $HERE/scripts/01_smoke_test.sh
  4) 全量        nohup bash $HERE/scripts/02_run_book.sh > $ROOT/run_all.log 2>&1 &
  5) 出包        python $HERE/scripts/03_export_delivery.py
  6) 验收        python $HERE/scripts/09_verify_delivery.py

EOF
