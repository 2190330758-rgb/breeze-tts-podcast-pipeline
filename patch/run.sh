#!/usr/bin/env bash
# 一键跑整本书（省得手打长命令）
#
#   bash run.sh 1                                  只跑第 1 章（4 篇，先验证语气和速度）
#   bash run.sh                                    跑全书 66 篇
#   bash run.sh 1 --comma-gap 0.25 --gap 0.55      只跑第 1 章，并调整停顿
#   BATCH=4 bash run.sh 1                          想稳一点、少占显存
#   BATCH=1 bash run.sh 1                          退回逐句（怀疑质量问题时对比用）
#   TONE="说话时收一点，像在认真讲一件事，但别念稿。" bash run.sh 1   正文语气微调
#   INTRO_TONE="开口带点精神，像见到熟人打个招呼。" TONE="……" bash run.sh 1   片头单独提气
#   CFG_INS=1.6 bash run.sh 1                      吐字更清楚（双分支引导，慢约 2 倍）
#   TEMP=0.6 bash run.sh 1                         采样温度，必须和 demo 里试的一致
#
# 中断后重跑同一条命令，会自动跳过已完成的篇目和已合成的句子。
set -e
cd "$(dirname "$0")"

# 参数加载顺序（后者覆盖前者）：
#   quality.env 物理阈值 / voice.env 兜底预设 / session.env 用户答案
# 必须在拼 ARGS 之前 source，否则 TEMP 会取到下面的 0.7 兜底值
[ -f ../config/quality.env ] && . ../config/quality.env
[ -f ../config/voice.env ]   && . ../config/voice.env
[ -f ../config/session.env ] && . ../config/session.env

# OMP_NUM_THREADS 被设成空串/非法值时，libgomp 会在 import torch 时直接 abort
# （libgomp: Invalid value for environment variable OMP_NUM_THREADS），秒退无其它提示
case "${OMP_NUM_THREADS:-}" in
  ''|*[!0-9]*|0) export OMP_NUM_THREADS=8 ;;
esac
case "${MKL_NUM_THREADS:-}" in
  ''|*[!0-9]*|0) export MKL_NUM_THREADS="$OMP_NUM_THREADS" ;;
esac

# 第一个参数当章号；即使它是空字符串（run.sh "" --no-cross-para）也要吃掉，
# 否则空串会被当成位置参数传给 make_book，argparse 直接报 unrecognized arguments
if [ $# -gt 0 ]; then
  CHAPTER="$1"
  shift
fi
CHAPTER="${CHAPTER:-}"

BATCH="${BATCH:-8}"   # 每批送几个生成单元；显存不够会自己往下降，也可 BATCH=4 bash run.sh 1
TONE="${TONE:-}"      # 正文语气微调：只改"怎么说"，不改音色（音色由 voice/ref.wav 锚定）
INTRO_TONE="${INTRO_TONE:-}"   # 片头片尾单独的语气（不叠加 TONE），开场提气用
UNIT="${UNIT:-para}"           # para=一段连着说（默认）；sent=逐句念（对比用）
UNIT_CHARS="${UNIT_CHARS:-240}"  # 每个生成单元攒到多少字才断（跨段合并，约50秒一个）
PARA_GAP="${PARA_GAP:-0.55}"     # 生成单元之间的停顿秒数
TAIL="${TAIL:-1.2}"              # 每篇末尾补的静音秒数（收尾气口）
SIL="${SIL_MAX:-2.5}"            # 单元内允许的最长静音秒数，超过判定生成失败并换种子重做
OUTDIR="${OUTDIR:-../audio}"     # 输出根目录，试听对比时可以指到 ../audio_v2 不覆盖成品
ONLY="${ONLY:-}"                 # 只跑某几篇，逗号分隔：ONLY="01,10.04,13.05"
TEMP="${TEMP:-0.7}"            # 采样温度。demo 里试的是多少，这里就写多少，别让它偷偷回到 0.7
CFG_REF="${CFG_REF:-}"         # 双分支 CFG：参考音频分支强度（留空=关闭）
CFG_INS="${CFG_INS:-}"         # 双分支 CFG：指令分支强度，提清晰度用这个
REP="${REP:-}"                 # 重复惩罚，含糊时可试 1.02~1.05
# 用数组而不是拼字符串：TONE 里有空格和中文标点，拼字符串会被 shell 拆成多个参数
GAP="${GAP:-0.48}"
COMMA_GAP="${COMMA_GAP:-0.20}"
ARGS=(--src "${SRC:-../manuscript}" --out "$OUTDIR" --device cuda --cfg-scale 1 --batch "$BATCH"
      --unit "$UNIT" --para-gap "$PARA_GAP" --gap "$GAP" --comma-gap "$COMMA_GAP"
      --tail-silence "$TAIL" --max-silence "$SIL" --temperature "$TEMP")
# 短句模式：UNIT_CHARS<=0 表示"不跨段合并"，逐句独立生成（每句自成单元）
if [ "${UNIT_CHARS:-240}" -gt 0 ] 2>/dev/null; then
  ARGS+=(--unit-chars "$UNIT_CHARS")
else
  ARGS+=(--no-cross-para)
fi
if [ -n "$ONLY" ]; then
  ARGS+=(--only "$ONLY")
  # 单篇/指定篇模式默认加 --force（除非显式设 REUSE=1）：
  # 阶段 4 小样验证或阶段 6 坏篇重跑时，audio_final/ 里往往已有 >30s 的旧 wav，
  # 不加 --force 会直接打印"✔ 跳过"，导致用户以为重跑了其实没动。
  if [ "${REUSE:-0}" != "1" ] && [ "${FORCE:-0}" != "1" ]; then
    FORCE=1
    echo "  [单篇模式] ONLY=$ONLY 已自动开启 FORCE=1（想跳过已存在文件可设 REUSE=1）"
  fi
fi
if [ -n "$TONE" ]; then
  ARGS+=(--tone "$TONE")
fi
# 音色描述（阶段 3 的结论）。以前没传这一项，全量会退回脚本里的中性兜底，
# 与 demo 用的描述不一致 → "demo 好听、成品不是那个味"。现在必须传。
VOICE_DESC="${VOICE_DESC:-}"
if [ -n "$VOICE_DESC" ]; then
  ARGS+=(--instruction "$VOICE_DESC")
else
  echo "  音色描述 : 未设置 → 用中性兜底（音色由锚点决定，instruction 只管语气）"
fi
# 片头/片尾文案：session.env 里定义了才传（定义成空串 = 不念这段）
# 注意用 if 而不是 && ：run.sh 是 set -e，条件为假时 && 整体返回 1 会直接退出
if [ -n "${INTRO_LINE+x}" ]; then export INTRO_LINE; fi
if [ -n "${OUTRO_NEXT+x}" ]; then export OUTRO_NEXT; fi
if [ -n "${OUTRO_END+x}" ]; then export OUTRO_END; fi
# 换种子重做：某篇出现固定位置的静音时，同 seed 必复现，必须换一个
if [ -n "${SEED:-}" ]; then
  ARGS+=(--seed "$SEED")
fi
# 改了文稿要重做：加 FORCE=1，忽略已有成品
if [ "${FORCE:-0}" = "1" ]; then
  ARGS+=(--force)
fi
if [ -n "$INTRO_TONE" ]; then
  ARGS+=(--intro-tone "$INTRO_TONE")
fi
if [ -n "$CFG_INS" ]; then
  # 双分支必须成对，没给 ref 就用 1.0（≈ 保持现状的音色强度）
  ARGS+=(--cfg-ref "${CFG_REF:-1.0}" --cfg-ins "$CFG_INS")
fi
if [ -n "$REP" ]; then
  ARGS+=(--rep-penalty "$REP")
fi

echo "=============================================="
echo "  Breeze TTS 2 · 整本书批量合成"
echo "  文稿 : ${SRC:-../manuscript}"
echo "  输出 : $OUTDIR"
if [ -n "$CHAPTER" ]; then
  echo "  范围 : 第 $CHAPTER 章"
else
  echo "  范围 : 全书"
fi
if [ -n "$ONLY" ]; then
  echo "  只要 : $ONLY"
fi
ROOT="$(cd .. && pwd)"
if [ -f "$ROOT/voice/ref.wav" ]; then
  echo "  音色锚点 : $(md5sum "$ROOT/voice/ref.wav" | cut -c1-8)  ($ROOT/voice/ref.wav${REF_MD5:+，config 记录 $REF_MD5})"
else
  echo "  音色锚点 : 缺失！$ROOT/voice/ref.wav"
  echo "             先跑 python make_voice_ref.py ../breeze-tts-2 --pick N，否则音色会逐句漂"
fi
if [ -n "$TONE" ]; then
  echo "  语气微调 : $TONE"
fi
if [ -n "$INTRO_TONE" ]; then
  echo "  片头语气 : $INTRO_TONE"
fi
echo "  停顿     : 逗号 0.20s / 句号 0.48s / 单元间 ${PARA_GAP}s"
echo "  收尾     : 每篇末尾补 ${TAIL}s 静音（片段首尾静音已裁齐）"
echo "  批量合成 : 每批 $BATCH 个生成单元（显存不足会自动下调）"
if [ "${UNIT_CHARS:-240}" -gt 0 ] 2>/dev/null; then
  echo "  生成单元 : $UNIT，跨段攒到 ${UNIT_CHARS} 字才断（约 $((UNIT_CHARS / 5)) 秒/单元，句间语气连贯）"
else
  echo "  生成单元 : 逐句独立（不跨段合并，每句一个气口，适合短句口播）"
fi
echo "  采样温度 : $TEMP（和 demo 里试的必须一致）"
echo "  静音体检 : 单元内静音 >${SIL}s 判定生成失败，换种子重做（最多 3 轮）"
if [ -n "$CFG_INS" ]; then
  echo "  清晰度   : 双分支 CFG ref=${CFG_REF:-1.0} ins=$CFG_INS（前向×3，慢约 2 倍）"
fi
if [ -n "$REP" ]; then
  echo "  重复惩罚 : $REP"
fi
echo "=============================================="

if [ -n "$CHAPTER" ]; then
  python make_book.py ../breeze-tts-2 "${ARGS[@]}" --chapter "$CHAPTER" "$@"
else
  python make_book.py ../breeze-tts-2 "${ARGS[@]}" "$@"
fi
