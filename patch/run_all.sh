#!/usr/bin/env bash
# ============================================================
#  一条命令跑完：全书合成 -> 降噪 -> wav + mp3 双版本 -> 分别打包
#
#  用法（在云端终端，breeze-tts 目录下）：
#      nohup bash run_all.sh > ../run_all.log 2>&1 &
#      tail -f ../run_all.log
#
#  中断了直接重跑同一条命令：
#    · 已合成的篇目/单元命中缓存，不会重做
#    · 已降噪的 wav、已转好的 mp3 会跳过
#    · 只有没做完的部分继续
#
#  产出（都在 /root/autodl-tmp/ 下）：
#      audio_final/   合成原始 wav（未降噪，留底）
#      wav_clean/     降噪后 wav（24kHz 16bit 单声道）
#      mp3/           降噪后 mp3（64k 单声道，带章节标签）
#      audio_wav.zip  约 2.4 GB
#      audio_mp3.zip  约 400 MB
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

# 有些镜像/终端会把 OMP_NUM_THREADS 设成空串或非法值，libgomp 会在 import torch
# 的瞬间直接 abort（报 libgomp: Invalid value for environment variable
# OMP_NUM_THREADS），进程秒退、日志里只留一行。这里统一洗成合法值。
case "${OMP_NUM_THREADS:-}" in
  ''|*[!0-9]*|0) export OMP_NUM_THREADS=8 ;;
esac
case "${MKL_NUM_THREADS:-}" in
  ''|*[!0-9]*|0) export MKL_NUM_THREADS="$OMP_NUM_THREADS" ;;
esac

# ---------- 参数加载：阈值 → 预设 → 用户答案 → 专辑信息（后者覆盖前者） ----------
# set -e 下不能用 `[ -f x ] && . x`（文件不存在会判失败直接退出），一律用 if
if [ -f ../config/quality.env ]; then . ../config/quality.env; fi
if [ -f ../config/voice.env ];   then . ../config/voice.env;   fi
if [ -f ../config/session.env ]; then . ../config/session.env; fi
if [ -f ../config/book.env ];    then . ../config/book.env;    fi

# 语气不再写死兜底：TONE / INTRO_TONE 来自 session.env（音色设计阶段的结论）。
# 留空 = 不传 --tone，用模型默认语气。默认语气通常像念稿，所以必须先做音色设计。
export TONE="${TONE:-}"
export INTRO_TONE="${INTRO_TONE:-}"
export TEMP="${TEMP:-0.6}"
export BATCH="${BATCH:-8}"
export UNIT="${UNIT:-para}"
export UNIT_CHARS="${UNIT_CHARS:-240}"
export PARA_GAP="${PARA_GAP:-0.55}"
export TAIL="${TAIL:-1.2}"
# 静音体检：单元内连续静音超过 SIL_MAX 秒判定生成失败（正常换气 ≤1.9s）
SIL_MAX="${SIL_MAX:-2.5}"
SIL_ROUNDS="${SIL_ROUNDS:-3}"

AUDIO="../audio_final"
WAVCLEAN="../wav_clean"
MP3DIR="../mp3"
export OUTDIR="$AUDIO"

# 降噪链：高通滤掉低频轰鸣 + 轻度谱减降噪 + 限幅但不动整体增益
# level=0 必须保留，否则 alimiter 会自动拉高音量，破坏全书的音量一致性
# 降噪档位由 config/quality.env 决定：std（轻）| strong（加强，压稳态底噪）
# 反馈"底噪还是有点强"时把 DENOISE_MODE 改 strong 重跑本脚本即可，不用改命令
: "${DENOISE_MODE:=std}"
if [ "$DENOISE_MODE" = "strong" ]; then
  DENOISE="${DENOISE_STRONG:-highpass=f=70,anlmdn=s=7:p=0.002:r=0.002:m=15,afftdn=nr=12:nf=-45:tn=1,alimiter=limit=0.95:level=0}"
else
  DENOISE="${DENOISE_STD:-highpass=f=75,afftdn=nr=6:nf=-50,alimiter=limit=0.95:level=0}"
fi
ALBUM="${ALBUM:-未命名专辑}"
ARTIST="${ARTIST:-主播}"

# 码率不再写死 64k：book.env 里配的 MP3_BITRATE 要真的生效，
# 否则平台要求 96k/128k 时改了配置也没用（阶段 3 转码和阶段 5 自检都用这个值）
MP3_BITRATE="${MP3_BITRATE:-64}"
export MP3_BITRATE

# 响度标准化（可选）。播客通行的交付标准是 -16 LUFS / -1.5 dBTP；
# 平台若要求流媒体标准（-14 LUFS）就把 LUFS_TARGET 改成 -14。
# 单遍 loudnorm 精度足够，且不像两遍那样要多读一遍音频。
# 开启方式：config/session.env 里写 LOUDNORM=1（默认关，因为会改变整体音量）
if [ "${LOUDNORM:-0}" = "1" ]; then
  DENOISE="$DENOISE,loudnorm=I=${LUFS_TARGET:--16}:TP=-1.5:LRA=11,alimiter=limit=0.95:level=0"
  echo "  响度标准化：开（${LUFS_TARGET:--16} LUFS / -1.5 dBTP）"
fi

say() { echo; echo "=============================================================="; echo "  $*"; echo "=============================================================="; }

# ---------- 阶段 0：开工前体检 ----------
say "阶段 0/5  环境检查"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "缺 ffmpeg，先装： apt-get update && apt-get install -y ffmpeg"; exit 1
fi
if [ ! -f ../voice/ref.wav ]; then
  echo "缺音色锚点 ../voice/ref.wav，音色会逐篇漂移，停止"; exit 1
fi
if [ ! -d ../breeze-tts-2 ]; then
  echo "缺权重目录 ../breeze-tts-2，先跑 bash get_weights.sh"; exit 1
fi
if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L 2>/dev/null | grep -q GPU; then
  echo "没检测到 GPU。无卡模式跑不了合成，请切回有卡再跑"; exit 1
fi

AVAIL=$(df -Pk .. | awk 'NR==2{print int($4/1024/1024)}')
echo "  音色锚点 : $(md5sum ../voice/ref.wav | cut -c1-8)${REF_MD5:+  （config 记录为 $REF_MD5）}"
echo "  显卡     : $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
echo "  磁盘余量 : ${AVAIL} GB（需要约 8 GB）"
if [ "$AVAIL" -lt 8 ]; then
  echo "  磁盘不够，先清掉旧的 audio_v2 / mp3_v2 / probe_*.wav"; exit 1
fi

# 试跑就绪的那两篇直接并入，避免重做
if [ -d ../audio_v2 ] && [ ! -d "$AUDIO" ]; then
  mv ../audio_v2 "$AUDIO"
  echo "  已把试跑的 audio_v2 并入 $AUDIO（那两篇会命中缓存）"
fi

# ---------- 阶段 0.6：已有成品预检（先修旧的，别等到最后） ----------
# 上一轮是用没有静音检测的旧代码跑的，里面可能已经藏着长静音。
# 扫描是纯 CPU、几十秒的事，先扫一遍把坏篇删掉，本轮 阶段 1 顺手就补做了，
# 不用等 66 篇全跑完才回头修。
if [ -d "$AUDIO" ]; then
  HAVE=$(find "$AUDIO" -maxdepth 2 -name '*.wav' -not -path '*_cache*' | wc -l)
else
  HAVE=0
fi
if [ "$HAVE" -gt 0 ]; then
  say "阶段 0.6/5  预检已有的 $HAVE 篇（旧代码产出，先修掉再开跑）"
  python scan_silence.py "$AUDIO" --fix --max "$SIL_MAX" || true
  echo "  被删掉的篇，本轮阶段 1 会自动补做（只重生成坏单元，其余命中缓存）。"
fi

# ---------- 阶段 1：全书合成 ----------
say "阶段 1/5  全书合成"
EP=$(find ../manuscript -name '*.txt' 2>/dev/null | wc -l)
echo "  文稿 $EP 篇"
echo "  输出 $AUDIO"
if [ "${UNIT_CHARS:-240}" -gt 0 ] 2>/dev/null; then
  echo "  单元 ${UNIT_CHARS} 字/个，段间 ${PARA_GAP}s，篇末补 ${TAIL}s"
else
  echo "  逐句独立生成（短句模式），句末 ${GAP:-0.48}s，篇末补 ${TAIL}s"
fi
bash run.sh

# ---------- 阶段 1.5：静音体检 + 自动补做 ----------
# 模型偶尔会在一个单元中间退化成一长段静音：时长对得上、字数对得上，
# 只查时长（字数÷4.6）完全看不出来，必须按能量查（|幅度|<-50dBFS 连续 >2.5s）。
# 实测第 03 篇在一句话中间藏了 32.5 秒。
#
# 这里做成闭环，不需要人守着：查到坏片 -> 删掉 -> 重跑合成（只有被删的篇真生成，
# 其余命中缓存，几秒一篇）-> 再查，最多 SIL_ROUNDS 轮。
# 补做时会换随机种子，同一段静音不会重复出现；单元级还有 3 轮内部重做。
SIL_ROUNDS="${SIL_ROUNDS:-3}"
SIL_MAX="${SIL_MAX:-2.5}"
say "阶段 1.5/5  静音体检（含自动补做，最多 $SIL_ROUNDS 轮）"
sil_round=1
while : ; do
  echo
  echo "---- 第 $sil_round/$SIL_ROUNDS 轮：扫描是否还有 >${SIL_MAX}s 的静音 ----"
  if [ "$sil_round" -lt "$SIL_ROUNDS" ]; then
    # 还有下一轮兜着：查到就删，删完立即补做
    if python scan_silence.py "$AUDIO" --fix --max "$SIL_MAX"; then
      echo "  静音体检通过。"
      break
    fi
    echo
    echo "  开始补做（只重生成被删的篇，其余命中缓存，篇内坏单元会换种子重做）……"
    bash run.sh
    sil_round=$((sil_round + 1))
  else
    # 最后一轮：不删文件，留证据给人听，清单写到文件里
    if python scan_silence.py "$AUDIO" --max "$SIL_MAX" | tee ../静音问题清单.txt; then
      echo "  静音体检通过。"
      break
    fi
    echo
    echo "  !! 补做 $SIL_ROUNDS 轮后仍有篇含 >${SIL_MAX}s 静音，清单已写入："
    echo "     /root/autodl-tmp/静音问题清单.txt"
    echo "  这些篇极可能是文本本身触发了模型退化（比如长串英文缩写、数字），"
    echo "  需要人工听一遍再决定：改稿，或单独重跑该篇（--force）。"
    echo "  本次不打包，先停在这里。"
    exit 2
  fi
done

# ---------- 阶段 1.6：清理孤儿降噪件 ----------
# 若设置了 ONLY（单篇试跑或单篇返工重跑）且未要求 FULL_PACK=1：
# 只针对指定篇完成合成+静音体检+单篇降噪/转码更新，然后直接结束，
# 避免把全书重新打包一遍，更避免阶段 5 拿单篇数量去比全书总篇数（1 != 66）而报错 exit 1。
if [ -n "${ONLY:-}" ] && [ "${FULL_PACK:-0}" != "1" ]; then
  say "单篇模式（ONLY=$ONLY）：更新对应降噪 wav 与 mp3"
  mkdir -p "$WAVCLEAN" "$MP3DIR"
  python - "$AUDIO" "$WAVCLEAN" "$MP3DIR" "$ONLY" <<'PY'
import sys, pathlib
audio, wavclean, mp3dir, only_raw = (
    pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]),
    pathlib.Path(sys.argv[3]), sys.argv[4],
)
keys = [k.strip() for k in only_raw.split(",") if k.strip()]
for p in sorted(audio.rglob("*.wav")):
    if "_cache" in p.parts or p.name.endswith(".tmp.wav"):
        continue
    num = p.stem.split("_")[0]
    if any(num.startswith(k) or num == k for k in keys):
        rel = p.relative_to(audio)
        for tgt in (wavclean / rel, (mp3dir / rel).with_suffix(".mp3")):
            if tgt.exists():
                tgt.unlink()
        print(f"  ✓ 已生成：{p}")
PY
  echo
  echo "单篇模式完成（ONLY=$ONLY）。"
  echo "  · 若是阶段 4 小样验证：直接试听上面打印的 wav 路径"
  echo "  · 若是阶段 6 单篇返工：接着跑 python scripts/03_export_delivery.py 即可只补齐该篇并重新出包"
  exit 0
fi

# scan_silence.py --fix 只删 audio_final 里的坏片，wav_clean/ 和 mp3/ 里对应的
# 旧文件还留着。阶段 2/3 见到目标文件已存在（-s 判断）就跳过，于是新合成的
# 干净版进不了交付包，而阶段 5 自检只看篇数和时长，会显示“一切正常”。
# 这里按 audio_final 的现有清单反查，把对不上源的降噪/转码文件删掉，逼阶段 2/3 重做。
if [ -d "$WAVCLEAN" ] || [ -d "$MP3DIR" ]; then
  say "阶段 1.6/5  清理孤儿降噪/转码文件（源已重做的旧件）"
  python - "$AUDIO" "$WAVCLEAN" "$MP3DIR" <<'PY'
import sys, pathlib
a = pathlib.Path(sys.argv[1])
keep = {p.relative_to(a).with_suffix('')
        for p in a.rglob('*.wav') if '_cache' not in p.parts}
for d, ext in ((sys.argv[2], '.wav'), (sys.argv[3], '.mp3')):
    root = pathlib.Path(d)
    if not root.exists():
        print('  %-10s 还没有，跳过' % (d,))
        continue
    n = 0
    for p in root.rglob('*' + ext):
        if p.relative_to(root).with_suffix('') not in keep:
            p.unlink(); n += 1
    print('  %-10s 删掉 %d 个孤儿文件' % (d, n))
PY
fi

# ---------- 阶段 2：降噪导 wav ----------
say "阶段 2/5  降噪（约 20 分钟）"
mkdir -p "$WAVCLEAN"
TOTAL=$(find "$AUDIO" -name '*.wav' -not -path '*/_cache/*' | wc -l)
echo "  待处理 $TOTAL 个 wav"
i=0; skip=0; bad=0
while IFS= read -r f; do
  i=$((i + 1))
  rel="${f#"$AUDIO"/}"
  out="$WAVCLEAN/$rel"
  if [ -s "$out" ]; then
    skip=$((skip + 1))
  else
    mkdir -p "$(dirname "$out")"
    if ffmpeg -nostdin -loglevel error -y -i "$f" \
         -af "$DENOISE" -ar 24000 -ac 1 -c:a pcm_s16le "$out"; then
      :
    else
      bad=$((bad + 1)); echo "  ! 降噪失败：$rel"
    fi
  fi
  if [ $((i % 10)) -eq 0 ] || [ "$i" -eq "$TOTAL" ]; then
    echo "    进度 $i/$TOTAL（跳过已存在 $skip，失败 $bad）"
  fi
done < <(find "$AUDIO" -name '*.wav' -not -path '*/_cache/*' | sort)

# ---------- 阶段 2.5：降噪后体检，SNR 偏低的篇自动换强降噪重做 ----------
# 为什么不在阶段 2 一律用强档：anlmdn 会慢 3~5 倍，14 小时音频多花一两个小时。
# 所以先全量走轻档，再只对"底噪确实偏强"的那几篇升档，代价只有几分钟。
say "阶段 2.5/5  降噪后体检（底噪偏强的篇自动升档重做）"
SNR_MIN="${SNR_MIN_DB:-32}"
export SNR_MIN
QC=""
for c in ../breeze-tts-podcast-pipeline/scripts/12_qc_report.py ../scripts/12_qc_report.py ./12_qc_report.py; do
  if [ -f "$c" ]; then QC="$c"; break; fi
done
if [ -n "$QC" ]; then
  # QC_ASR=1 时带 --asr 做漏字回环（需 faster-whisper；没装会自己跳过并说明）
  QC_ARGS=(--audio "$WAVCLEAN" --manuscript ../manuscript
           --max-silence "$SIL_MAX" --snr-min "$SNR_MIN"
           --ratio-low "${DUR_RATIO_LOW:-0.72}" --ratio-high "${DUR_RATIO_HIGH:-1.45}"
           --out ../qc_report.md --csv ../qc_report.csv)
  if [ "${QC_ASR:-0}" = "1" ]; then
    QC_ARGS+=(--asr --asr-model "${QC_ASR_MODEL:-small}")
    echo "  漏字校验：开（faster-whisper ${QC_ASR_MODEL:-small}）"
  fi
  python "$QC" "${QC_ARGS[@]}" || true
  python - <<'PY' > ../.redo_strong.txt 2>/dev/null || true
import csv, os
thr = float(os.environ.get("SNR_MIN", "32"))
try:
    with open("../qc_report.csv", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                if float(row["snr"]) < thr:
                    print(row["rel"])
            except (KeyError, ValueError, TypeError):
                pass
except FileNotFoundError:
    pass
PY
  N_STRONG=0
  while IFS= read -r rel; do
    [ -z "$rel" ] && continue
    src="$AUDIO/$rel"; out="$WAVCLEAN/$rel"
    mkdir -p "$(dirname "$out")"
    if ffmpeg -nostdin -loglevel error -y -i "$src" -af "$DENOISE_STRONG" \
         -ar 24000 -ac 1 -c:a pcm_s16le "$out"; then
      N_STRONG=$((N_STRONG + 1))
      echo "  强降噪重做：$rel"
      rm -f "${MP3DIR}/${rel%.wav}.mp3"   # 旧 mp3 是轻档产物，删掉让阶段 3 重转
    fi
  done < ../.redo_strong.txt
  rm -f ../.redo_strong.txt
  if [ "$N_STRONG" -eq 0 ]; then
    echo "  全部篇底噪达标（SNR ≥ ${SNR_MIN}dB），不需要升档"
  else
    echo "  $N_STRONG 篇已换强降噪；报告见 ../qc_report.md"
  fi
else
  echo "  跳过（没找到 scripts/12_qc_report.py）"
fi

# ---------- 阶段 3：转 mp3 ----------
say "阶段 3/5  转 mp3 并写章节标签（约 10 分钟）"
mkdir -p "$MP3DIR"
i=0; skip=0; bad=0
while IFS= read -r f; do
  i=$((i + 1))
  rel="${f#"$WAVCLEAN"/}"
  chap="$(dirname "$rel")"
  base="$(basename "$rel" .wav)"

  # 纯 bash 截取，不用 sed：之前 sed 的反斜杠在终端粘贴时被吞，标签静默写错
  track="${base%%_*}"
  title="${base#*_}"
  title="${title//_/，}"
  [ -z "$title" ] && title="$base"
  disc="${chap#第}"; disc="${disc%%章*}"
  case "$disc" in ''|*[!0-9]*) disc=1 ;; esac

  out="$MP3DIR/$chap/$base.mp3"
  if [ -s "$out" ]; then
    skip=$((skip + 1))
  else
    mkdir -p "$MP3DIR/$chap"
    if ffmpeg -nostdin -loglevel error -y -i "$f" \
         -codec:a libmp3lame -b:a "${MP3_BITRATE}k" -ac 1 \
         -metadata title="$title" -metadata album="$ALBUM" \
         -metadata artist="$ARTIST" -metadata album_artist="$ARTIST" \
         -metadata track="$track" -metadata disc="$disc" \
         -metadata genre="Podcast" "$out"; then
      :
    else
      bad=$((bad + 1)); echo "  ! 转码失败：$rel"
    fi
  fi
  if [ $((i % 10)) -eq 0 ] || [ "$i" -eq "$((TOTAL))" ]; then
    echo "    进度 $i/$TOTAL（跳过已存在 $skip，失败 $bad）"
  fi
done < <(find "$WAVCLEAN" -name '*.wav' | sort)

# ---------- 阶段 4：打包 ----------
say "阶段 4/5  打包（wav 走 STORED + ZIP64，mp3 走 deflate）"
python - "$MP3DIR" "$WAVCLEAN" <<'PY'
import sys, os, zipfile, pathlib, time

mp3_dir, wav_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
root = mp3_dir.parent

def pack(src, out_name, exts, method):
    out = root / out_name
    n = 0
    t0 = time.time()
    with zipfile.ZipFile(out, 'w', method, allowZip64=True) as z:
        for r, dirs, files in os.walk(src):
            dirs[:] = [d for d in dirs if d != '_cache']
            for f in sorted(files):
                if not f.lower().endswith(exts):
                    continue
                p = pathlib.Path(r) / f
                zi = zipfile.ZipInfo.from_file(p, str(p.relative_to(src.parent)))
                zi.compress_type = method
                zi.flag_bits |= 0x800          # UTF-8 文件名，Windows 解压不乱码
                z.writestr(zi, p.read_bytes())
                n += 1
    mb = out.stat().st_size / 1024 / 1024
    tag = '%.0f MB' % mb if mb < 1024 else '%.2f GB' % (mb / 1024)
    print('  %-16s %3d 个  %-9s %4.0f 秒' % (out_name, n, tag, time.time() - t0))

pack(mp3_dir, 'audio_mp3.zip', ('.mp3',), zipfile.ZIP_DEFLATED)
pack(wav_dir, 'audio_wav.zip', ('.wav',), zipfile.ZIP_STORED)
PY

# ---------- 阶段 5：自检 ----------
say "阶段 5/5  自检"

python - "$AUDIO" "$WAVCLEAN" "$MP3DIR" "${EP:-0}" "$MP3_BITRATE" <<'PY'
import sys, wave, contextlib, pathlib

kbps = float(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] else 64.0

def total_seconds(d, ext, skip_cache=True):
    tot, n = 0.0, 0
    for p in pathlib.Path(d).rglob('*' + ext):
        if skip_cache and '_cache' in str(p):
            continue
        n += 1
        if ext == '.wav':
            with contextlib.closing(wave.open(str(p))) as w:
                tot += w.getnframes() / w.getframerate()
        else:
            mb = p.stat().st_size / 1024 / 1024
            tot += mb * 8 * 1024 / kbps     # 按实际码率反推秒数
    return n, tot

raw_n, raw_s = total_seconds(sys.argv[1], '.wav')
clean_n, clean_s = total_seconds(sys.argv[2], '.wav')
mp3_n, mp3_s = total_seconds(sys.argv[3], '.mp3')

print('  原始 wav : %3d 个  %5.2f 小时' % (raw_n, raw_s / 3600))
print('  降噪 wav : %3d 个  %5.2f 小时' % (clean_n, clean_s / 3600))
print('  mp3      : %3d 个  %5.2f 小时（按 %gkbps 反推）' % (mp3_n, mp3_s / 3600, kbps))
expect = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else 0
same = raw_n == clean_n == mp3_n
count_ok = (expect <= 0) or (raw_n == expect)
ok = same and count_ok
print()
print('  篇数 %s（实际 %d，期望 %s）' % ('一致' if ok else '不一致',
      raw_n, expect if expect > 0 else '未指定（看文稿数）'))
print('  时长差 %.1f 秒（降噪不改变长度，应为 0 附近）' % (clean_s - raw_s))
if not ok:
    print()
    print('  !! 自检没过，先别当成品交付：')
    if not same:
        print('     raw/clean/mp3 三个数字不相等 → 有篇在降噪或转码阶段失败，看上面日志里的 "!" 行')
    if not count_ok:
        print('     篇数与文稿数不符 → 有篇没合成出来，用 ONLY=<集号> 单篇重跑')
    sys.exit(1)
PY

echo
echo "  磁盘占用："
du -sh "$AUDIO" "$WAVCLEAN" "$MP3DIR" ../audio_wav.zip ../audio_mp3.zip 2>/dev/null
echo
echo "全部完成。下载这两个："
echo "  /root/autodl-tmp/audio_mp3.zip"
echo "  /root/autodl-tmp/audio_wav.zip"
