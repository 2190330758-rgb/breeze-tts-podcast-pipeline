#!/usr/bin/env bash
# ============================================================
#  export_part.sh —— 全书还没合成完时，先把前几章单独导出、先上线
#
#  场景：run_all.sh 正在跑第 8 章以后，你想先把第 01~N 章发到播客平台。
#        本脚本只读 audio_final，把已完成的篇降噪 + 转 mp3，另打两个小包，
#        不碰、也不覆盖最终的 audio_wav.zip / audio_mp3.zip。
#
#  用法（在 /root/autodl-tmp 下）：
#      bash breeze-tts/export_part.sh         # 默认第 01~07 章
#      bash breeze-tts/export_part.sh 5       # 只导第 01~05 章
#      bash breeze-tts/export_part.sh 7 --reuse    # 已有降噪件就直接复用（默认是重做）
#
#  为什么能与 run_all.sh 同时跑、不会读到半截文件：
#    · make_book.py 是原子写：正文先写成 01_xxx.tmp.wav，整篇写完才改名为
#      01_xxx.wav。所以 audio_final 里出现的 .wav 一定是完整整篇。
#    · 本脚本只读 audio_final；写的是 wav_clean/ 和 mp3/，这两处要等
#      run_all.sh 的阶段 2/3 才碰，那时合成早就结束了。
#    · 全程 nice -n 19，ffmpeg 排在合成后面抢 CPU，基本不影响出片速度。
#
#  产出（都在 /root/autodl-tmp/ 下）：
#      part_1-7_wav.zip    前 7 章降噪 wav（约 300 MB）
#      part_1-7_mp3.zip    前 7 章 mp3 64k，带章节标签（约 40 MB）
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

UPTO="${1:-7}"
UP2=$(printf '%02d' "$UPTO")
# 默认：降噪和转码都重做一遍（前 7 章合计约 100 分钟音频，重做也就四五分钟）。
# 绝不复用已有文件——之前 mp3/ 里留着上一轮的截断版（每篇 6~7 分钟），
# 一旦被“文件已存在”跳过，你上线听到的就是那个残版。
REUSE=0
for a in "$@"; do [ "$a" = "--reuse" ] && REUSE=1; done

AUDIO="../audio_final"
WAVCLEAN="../wav_clean"
MP3DIR="../mp3"
SIL_MAX="${SIL_MAX:-2.5}"

# 专辑名/主播名/码率/降噪链统一从 config 读，与 run_all.sh 保持一致。
# 不要在这里写死：换个用户就是别人的节目名，改码率还得改两处。
_HERE="$(cd "$(dirname "$0")" && pwd)"
for _c in "$_HERE/../config/quality.env" "$_HERE/../config/book.env"; do
  if [ -f "$_c" ]; then . "$_c"; fi
done
# 与 run_all.sh 完全一致的降噪链：level=0 必须保留，否则 alimiter 会自动拉高
# 音量，破坏全书音量一致性
if [ "${DENOISE_MODE:-std}" = "strong" ]; then
  DENOISE="${DENOISE_STRONG:-highpass=f=70,anlmdn=s=7:p=0.002:r=0.002:m=15,afftdn=nr=12:nf=-45:tn=1,alimiter=limit=0.95:level=0}"
else
  DENOISE="${DENOISE_STD:-highpass=f=75,afftdn=nr=6:nf=-50,alimiter=limit=0.95:level=0}"
fi
ALBUM="${ALBUM:-未命名专辑}"
ARTIST="${ARTIST:-主播}"
MP3_BITRATE="${MP3_BITRATE:-64}"
LIST="../.export_ok.txt"

say() { echo; echo "=============================================================="; echo "  $*"; echo "=============================================================="; }

if ! [[ "$UPTO" =~ ^[0-9]+$ ]] || [ "$UPTO" -lt 1 ]; then
  echo "参数要是章号数字，比如 7 表示第 01~07 章"; exit 1
fi
if [ ! -d "$AUDIO" ]; then
  echo "找不到 $AUDIO，请在 /root/autodl-tmp 下运行"; exit 1
fi

# ---------- 步骤 1：挑篇 + 完整性校验 + 静音快检（纯只读） ----------
say "步骤 1/4  挑出第 01~${UP2} 章已完成的篇（只读，不改任何文件）"

# 这一步会故意以非 0 退出（没篇可导），先关掉 set -e 自己接住
set +e
python - "$AUDIO" "$UPTO" "$SIL_MAX" "$LIST" <<'PY'
import sys, wave, pathlib
sys.path.insert(0, '.')
import numpy as np
import soundfile as sf
from scan_silence import longest_silence

audio, upto, sil_max, list_out = (
    pathlib.Path(sys.argv[1]), int(sys.argv[2]),
    float(sys.argv[3]), pathlib.Path(sys.argv[4]))

def chap_no(name: str):
    """第01章_标题 -> 1"""
    if not name.startswith('第'):
        return None
    head = name[1:].split('章')[0]
    return int(head) if head.isdigit() else None

picked = []
for p in sorted(audio.rglob('*.wav')):
    rel = p.relative_to(audio)
    if '_cache' in rel.parts or p.name.endswith('.tmp.wav'):
        continue
    n = chap_no(rel.parts[0]) if len(rel.parts) > 1 else None
    if n is None or n > upto:
        continue
    picked.append((rel, p))

if not picked:
    print(f'  audio_final 里还没有第 01~{upto:02d} 章的成品。')
    print('  等这几章跑完再执行本脚本。')
    list_out.write_text('', encoding='utf-8')
    sys.exit(3)

ok, bad = [], []
for rel, p in picked:
    # 1) 头能不能读、帧数对不对得上
    try:
        with wave.open(str(p)) as w:
            nf, sr, nch, sw = (w.getnframes(), w.getframerate(),
                               w.getnchannels(), w.getsampwidth())
    except Exception as exc:
        bad.append((rel, f'读不出 wav 头（{type(exc).__name__}）', 0.0))
        continue
    if nf <= 0:
        bad.append((rel, '帧数为 0', 0.0))
        continue
    if p.stat().st_size < 44 + nf * nch * sw:
        bad.append((rel, '文件比 wav 头里写的短，疑似截断', 0.0))
        continue
    # 2) 静音快检：模型偶尔会在句中退化成一长段静音，时长完全正常查不出来
    try:
        d, sr2 = sf.read(str(p), dtype='float32')
    except Exception as exc:
        bad.append((rel, f'读取音频失败（{type(exc).__name__}）', 0.0))
        continue
    sil, at = longest_silence(d, sr2)
    dur = len(d) / float(sr2)
    if sil > sil_max:
        where = f'{int(at // 60)}:{at % 60:04.1f}'
        bad.append((rel, f'含 {sil:.1f}s 静音 @ {where}', dur))
        continue
    ok.append((rel, dur, sil))

ok.sort(key=lambda x: x[0].as_posix())
print(f'{"篇目":<50}{"时长":>9}{"最长静音":>10}')
print('-' * 72)
for rel, dur, sil in ok:
    print(f'{rel.as_posix():<50}{dur / 60:>8.1f}分{sil:>9.1f}s')
tot = sum(x[1] for x in ok)
print('-' * 72)
print(f'可用 {len(ok)} 篇，合计 {tot / 60:.1f} 分钟')

if bad:
    print()
    print(f'!! {len(bad)} 篇这次不导出（有问题，需要流水线补做）：')
    for rel, why, _ in bad:
        print(f'   {rel.as_posix()}   —— {why}')
    print('   这几篇不在前面的章里重做，靠 run_all.sh 最后的静音体检补，别手动删。')

# 显式 newline='\n'：write_text 在 Windows 上会把换行写成 \r\n，
# 每行尾部多一个 \r，bash 读进路径就变成 "...wav\r"，ffmpeg 打不开。
with open(list_out, 'w', encoding='utf-8', newline='\n') as fh:
    fh.write(''.join(r.as_posix() + '\n' for r, _, _ in ok))
sys.exit(0 if ok else 4)
PY
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  echo
  echo "没有可导出的篇，停下。"
  exit "$RC"
fi

TOTAL=$(wc -l < "$LIST")
if [ "$TOTAL" -lt 1 ]; then
  echo "清单为空，停下"; exit 4
fi

# ---------- 步骤 2：降噪导 wav ----------
say "步骤 2/4  降噪 $TOTAL 篇（nice 低优先级，让合成先跑）"
mkdir -p "$WAVCLEAN"
i=0; skip=0; fail=0
while IFS= read -r rel; do
  rel="${rel%$'\r'}"        # 兜底：清单万一带了 Windows 换行
  i=$((i + 1))
  src="$AUDIO/$rel"
  out="$WAVCLEAN/$rel"
  if [ "$REUSE" -eq 1 ] && [ -s "$out" ]; then
    skip=$((skip + 1))
  else
    mkdir -p "$(dirname "$out")"
    if nice -n 19 ffmpeg -nostdin -loglevel error -y -i "$src" \
         -af "$DENOISE" -ar 24000 -ac 1 -c:a pcm_s16le "$out"; then
      :
    else
      fail=$((fail + 1)); echo "  ! 降噪失败：$rel"
    fi
  fi
  if [ $((i % 5)) -eq 0 ]; then echo "    $i/$TOTAL（跳过 $skip，失败 $fail）"; fi
done < "$LIST"
echo "    完成 $TOTAL 篇（跳过已有 $skip，失败 $fail）"

# ---------- 步骤 3：转 mp3 ----------
say "步骤 3/4  转 mp3 并写章节标签"
mkdir -p "$MP3DIR"
i=0; skip=0; fail=0
while IFS= read -r rel; do
  rel="${rel%$'\r'}"
  i=$((i + 1))
  f="$WAVCLEAN/$rel"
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
  if [ "$REUSE" -eq 1 ] && [ -s "$out" ]; then
    skip=$((skip + 1))
  else
    mkdir -p "$MP3DIR/$chap"
    if nice -n 19 ffmpeg -nostdin -loglevel error -y -i "$f" \
         -codec:a libmp3lame -b:a "${MP3_BITRATE}k" -ac 1 \
         -metadata title="$title" -metadata album="$ALBUM" \
         -metadata artist="$ARTIST" -metadata album_artist="$ARTIST" \
         -metadata track="$track" -metadata disc="$disc" \
         -metadata genre="Podcast" "$out"; then
      :
    else
      fail=$((fail + 1)); echo "  ! 转码失败：$rel"
    fi
  fi
  if [ $((i % 5)) -eq 0 ]; then echo "    $i/$TOTAL（跳过 $skip，失败 $fail）"; fi
done < "$LIST"
echo "    完成 $TOTAL 篇（跳过已有 $skip，失败 $fail）"

# ---------- 步骤 4：打包（只打这几章）+ 自检 ----------
say "步骤 4/4  打 part 包（不覆盖最终的全书包）"
set +e
python - "$LIST" "$WAVCLEAN" "$MP3DIR" "$UPTO" <<'PY'
import sys, os, zipfile, pathlib, wave, contextlib

lst = pathlib.Path(sys.argv[1])
wav_dir, mp3_dir, upto = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), int(sys.argv[4])
root = wav_dir.parent
tag = f'part_1-{upto:02d}'

rels = [x.strip() for x in lst.read_text(encoding='utf-8').splitlines() if x.strip()]

def put(z, path, arcname, method):
    zi = zipfile.ZipInfo.from_file(path, arcname)
    zi.compress_type = method
    zi.flag_bits |= 0x800          # UTF-8 文件名，Windows 解压不乱码
    z.writestr(zi, path.read_bytes())

# wav 包：STORED 不压缩（PCM 压不动，压了更慢）
wav_out = root / f'{tag}_wav.zip'
n = 0
with zipfile.ZipFile(wav_out, 'w', zipfile.ZIP_STORED, allowZip64=True) as z:
    for rel in rels:
        p = wav_dir / rel
        if p.exists():
            put(z, p, f'wav_clean/{rel}', zipfile.ZIP_STORED); n += 1
print('  %-22s %3d 个  %6.0f MB' % (wav_out.name, n, wav_out.stat().st_size / 1048576))

# mp3 包
mp3_out = root / f'{tag}_mp3.zip'
n = 0
with zipfile.ZipFile(mp3_out, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as z:
    for rel in rels:
        p = (mp3_dir / rel).with_suffix('.mp3')
        if p.exists():
            arc = 'mp3/' + str(pathlib.Path(rel).with_suffix('.mp3'))
            put(z, p, arc, zipfile.ZIP_DEFLATED); n += 1
print('  %-22s %3d 个  %6.0f MB' % (mp3_out.name, n, mp3_out.stat().st_size / 1048576))

# 自检：wav 逐篇读头核对总时长，mp3 按 64kbps 反推
tot = 0.0
wav_n = 0
for rel in rels:
    p = wav_dir / rel
    if p.exists():
        wav_n += 1
        with contextlib.closing(wave.open(str(p))) as w:
            tot += w.getnframes() / w.getframerate()
mp3_n = sum(1 for rel in rels if (mp3_dir / rel).with_suffix('.mp3').exists())
mp3_tot = sum((mp3_dir / rel).with_suffix('.mp3').stat().st_size * 8 / 1000 / 64
              for rel in rels if (mp3_dir / rel).with_suffix('.mp3').exists())
print()
print('  清单     : %d 篇' % len(rels))
print('  降噪 wav : %d 篇  %.1f 分钟' % (wav_n, tot / 60))
print('  mp3      : %d 篇  %.1f 分钟（按 64kbps 反推）' % (mp3_n, mp3_tot / 60))
print('  两者差   : %.1f 秒（应接近 0）' % (mp3_tot - tot))
if wav_n != len(rels) or mp3_n != len(rels):
    print()
    print('  !! 有篇没生成成功，上面两个数应该都等于 %d 篇。' % len(rels))
    print('     先别上线，重跑一次本脚本（加 --reuse，只会补缺的那些）。')
    sys.exit(5)
PY
RC=$?
set -e
rm -f "$LIST"
if [ "$RC" -ne 0 ]; then
  echo
  echo "包不完整，先别上线。补缺再跑一次："
  echo "  bash breeze-tts/export_part.sh ${UPTO} --reuse"
  exit "$RC"
fi

echo
echo "完成。下载这两个就能先上线前 ${UP2} 章："
echo "  /root/autodl-tmp/part_1-${UP2}_mp3.zip"
echo "  /root/autodl-tmp/part_1-${UP2}_wav.zip"
echo
echo "后台的 run_all.sh 没有被打断，第 $((UPTO + 1)) 章以后会继续跑，最后仍会出完整的 66 篇包。"
