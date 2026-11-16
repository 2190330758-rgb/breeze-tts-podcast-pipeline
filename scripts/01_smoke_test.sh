#!/usr/bin/env bash
# ============================================================
#  01 · 试跑 200 字，30 秒听到音色（正式跑全书之前必须先过这一步）
#
#  用法：
#      bash scripts/01_smoke_test.sh              # 用你自己的 voice/ref.wav
#      bash scripts/01_smoke_test.sh --use-sample # 用仓库自带样本（只验流程）
#
#  产物：/root/autodl-tmp/audio_smoke/第00章_试跑/00_试跑.wav
#  试跑稿写在 manuscript_smoke/，与正式 manuscript/ 分开，不会混进成品包
# ============================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${ROOT:-/root/autodl-tmp}"
USE_SAMPLE=0
[ "${1:-}" = "--use-sample" ] && USE_SAMPLE=1

say() { echo; echo "--------------------------------------------------------------"; echo "  $*"; echo "--------------------------------------------------------------"; }

# ---------- 1. 锚点 ----------
say "1/4  检查音色锚点"
if [ ! -f "$ROOT/voice/ref.wav" ] || [ ! -f "$ROOT/voice/ref.txt" ]; then
  if [ "$USE_SAMPLE" -eq 1 ]; then
    mkdir -p "$ROOT/voice"
    cp -f "$HERE/voice/ref.SAMPLE.wav" "$ROOT/voice/ref.wav"
    cp -f "$HERE/voice/ref.SAMPLE.txt" "$ROOT/voice/ref.txt"
    echo "  ! 已复制仓库样本。注意：样本的音频与文本未逐字校验，"
    echo "    这次跑只用来验证【流程能通】，音色和自然度不代表真实水平。"
    echo "    正式使用请换成你自己的录音（见 voice/README-怎么换成你自己的音色.md）。"
  else
    cat <<EOF
  !! 缺 $ROOT/voice/ref.wav 或 ref.txt

  两个选择：
    A) 用你自己的声音（推荐，3 分钟）
       录音 ≥10 秒、24kHz、单声道、一句连贯的话
       cd $ROOT/breeze-tts && python make_voice_ref.py ../<你的音频目录> --pick N
       然后把与音频逐字对应的文本写进 voice/ref.txt

    B) 先用样本把流程跑通（音色不是最终效果）
       bash $HERE/scripts/01_smoke_test.sh --use-sample
EOF
    exit 1
  fi
fi
echo "  锚点 md5 : $(md5sum "$ROOT/voice/ref.wav" | cut -c1-8)"
printf '  锚点长度 : '
python - "$ROOT/voice/ref.wav" <<'PY'
import contextlib, sys, wave
with contextlib.closing(wave.open(sys.argv[1])) as w:
    print("%.2f 秒 / %d Hz / %d 声道" % (w.getnframes()/w.getframerate(),
                                       w.getframerate(), w.getnchannels()))
PY
echo "  提示：10~15 秒、24kHz、单声道最稳；低于 6 秒音色会不稳"

# ---------- 2. 造一篇试跑稿 ----------
say "2/4  准备 200 字试跑稿"
CH="$ROOT/manuscript_smoke/第00章_试跑"
mkdir -p "$CH"
cp -f "$HERE/config/smoke.txt" "$CH/00_试跑.txt"
echo "  $CH/00_试跑.txt（$(python -c "import sys;print(len(open(sys.argv[1],encoding='utf-8').read().strip()))" "$CH/00_试跑.txt") 字）"

# ---------- 3. 合成 ----------
say "3/4  合成（约 20~40 秒）"
cd "$ROOT/breeze-tts"
SRC="../manuscript_smoke" OUTDIR="../audio_smoke" bash run.sh 0

# ---------- 4. 结果 ----------
say "4/4  结果"
OUT="$ROOT/audio_smoke/第00章_试跑/00_试跑.wav"
if [ -f "$OUT" ]; then
  python - "$OUT" <<'PY'
import contextlib, sys, wave
p = sys.argv[1]
with contextlib.closing(wave.open(p)) as w:
    d = w.getnframes()/w.getframerate()
print("  ✓ %s" % p)
print("    时长 %.1f 秒（200 字应在 45~70 秒之间）" % d)
print("    判定：%s" % ("正常" if 40 <= d <= 80 else "偏短/偏长，检查 UNIT_CHARS 与静音日志"))
PY
  echo
  echo "  接下来："
  echo "    1) 播放这个文件，确认三件事："
  echo "       · 音色是不是你要的（不是就换 ref.wav）"
  echo "       · 语气像不像平常说话（不像就调 config/session.env 的 TONE）"
  echo "       · 开头有没有精神（没有就调 INTRO_TONE）"
  echo "    2) 满意后跑全书：nohup bash $HERE/scripts/02_run_book.sh > $ROOT/run_all.log 2>&1 &"
  echo "    3) 试跑稿在 $CH（不在 manuscript/ 里，不会混进成品）；要清掉：rm -rf $CH"
else
  echo "  ✗ 没有产出音频，回到上一步看报错；或看 references/06_故障排查速查.md"
  exit 1
fi
