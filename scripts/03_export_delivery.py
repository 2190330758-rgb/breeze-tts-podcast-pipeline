#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
03 · 出交付包：降噪 → 转 mp3（带 ID3）→ 打包（UTF-8）→ 清单 → 校验值

用法：
    python scripts/03_export_delivery.py                 # 全量
    python scripts/03_export_delivery.py --mp3-only      # 只转 mp3（跳过降噪，用于快速重出）
    python scripts/03_export_delivery.py --no-zip        # 不打包，只出目录

设计要点（都是踩过坑才这么写的）：
  · 先清孤儿：wav_clean/ mp3/ 里多出来的旧文件必须先删，否则坏版本会混进包（坑位 P5）
  · mp3 用 deflate、wav 用 stored：wav 再压没收益
  · zip 必须置 UTF-8 标志 0x800，否则 Windows 解压乱码（坑位 P13）
  · 清单用 utf-8-sig，否则 Excel 打开中文乱码
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import pathlib
import re
import subprocess
import sys
import wave
import zipfile
from datetime import date

DEFAULTS = {
    # 兜底值刻意保持中性（不写具体节目名），否则忘了配 book.env 时
    # 20 篇无关内容会全部打上"产品和运营那些事"这个别人的节目名
    "ALBUM": "未命名专辑",
    "ARTIST": "主播",
    "GENRE": "Podcast",
    "MP3_BITRATE": "64",
    "DENOISE": "highpass=f=75,afftdn=nr=6:nf=-50,alimiter=limit=0.95:level=0",
}

_VAR_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")


def _split_value(raw: str) -> str:
    """把 `"主播"    # 换成你自己的名字` 拆成 `主播`。

    原来只 strip 引号，于是 ARTIST 会带着行尾注释整段进 ID3 标签：
    artist 变成 '主播"          # 换成你自己的名字或主播名'。
    """
    v = raw.strip()
    if not v:
        return ""
    q = v[0]
    if q in ('"', "'"):
        end = v.find(q, 1)
        if end > 0:
            return v[1:end]
    for sep in (" #", "\t#"):
        if sep in v:
            v = v.split(sep, 1)[0]
    return v.strip().strip('"').strip("'")


def load_env(path: pathlib.Path) -> dict:
    """读 KEY=VALUE 形式的 env 文件：去行尾注释，并展开 $VAR 引用"""
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = _split_value(v)
    # 二次展开：book.env 里 ALBUM_ARTIST="$ARTIST" 是引用而不是字面量，
    # 不展开的话专辑艺人标签会直接写成字符串 "$ARTIST"
    for _ in range(3):
        before = dict(out)
        for k, v in out.items():
            if "$" in v:
                out[k] = _VAR_RE.sub(
                    lambda m: before.get(m.group(1) or m.group(2), ""), v)
        if out == before:
            break
    return out


def wav_duration(p: pathlib.Path) -> float:
    with contextlib.closing(wave.open(str(p))) as w:
        return w.getnframes() / w.getframerate()


def disc_of(chapter_dir: str) -> str:
    m = re.search(r"第\s*(\d+)\s*章", chapter_dir)
    return m.group(1).zfill(2) if m else "01"


def split_name(stem: str) -> tuple[str, str]:
    """"03.01_用户怎样找到商品" -> ("03.01", "用户怎样找到商品")"""
    if "_" in stem:
        track, title = stem.split("_", 1)
        return track, title.replace("_", "、")
    return stem, stem


def collect(audio_root: pathlib.Path) -> list[pathlib.Path]:
    out = []
    for p in sorted(audio_root.rglob("*.wav")):
        if "_cache" in p.parts or p.name.endswith(".tmp.wav"):
            continue
        if p.stat().st_size < 1024:
            print(f"  ! 跳过空文件 {p.relative_to(audio_root)}")
            continue
        out.append(p)
    return out


def clean_orphans(audio_root: pathlib.Path, dirs: list[pathlib.Path]) -> None:
    """删掉 wav_clean/ mp3/ 里 audio_final 已不存在的条目（坑位 P5）"""
    keep = {p.relative_to(audio_root).with_suffix("") for p in collect(audio_root)}
    for d in dirs:
        if not d.exists():
            continue
        n = 0
        for p in d.rglob("*"):
            if p.is_file() and p.suffix.lower() in (".wav", ".mp3"):
                if p.relative_to(d).with_suffix("") not in keep:
                    p.unlink()
                    n += 1
        if n:
            print(f"  {d.name}: 删掉 {n} 个孤儿（audio_final 里已没有对应篇）")


def run(cmd: list[str], what: str) -> bool:
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if r.returncode != 0:
        print(f"  ! {what} 失败：{r.stderr.decode('utf-8', 'replace')[:300]}")
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="降噪 + 转 mp3 + 打包 + 清单")
    ap.add_argument("--root", default="/root/autodl-tmp", help="数据根目录")
    ap.add_argument("--mp3-only", action="store_true", help="跳过降噪，直接从未降噪 wav 转 mp3")
    ap.add_argument("--re-denoise", action="store_true",
                    help="强制对全部 wav 重新跑降噪（默认若 wav_clean 已存在且比 audio_final 新则直接复用，"
                         "以保留 run_all.sh 阶段 2.5 对低 SNR 篇自动升档的强降噪结果）")
    ap.add_argument("--no-zip", action="store_true", help="不打包")
    ap.add_argument("--date", default=date.today().strftime("%Y%m%d"))
    args = ap.parse_args()

    root = pathlib.Path(args.root)
    cfg = dict(DEFAULTS)
    cfg.update(load_env(root / "config" / "book.env"))
    cfg.update(load_env(root / "config" / "voice.env"))
    # 降噪档位的唯一真源是 quality.env（run_all 也读它）。以前这里只读 book.env
    # 的 DENOISE，用户在 quality.env 把 DENOISE_MODE 改成 strong 后，本脚本仍按
    # 轻档重降一遍，把 run_all 强降噪的成果覆盖回去。
    q = load_env(root / "config" / "quality.env")
    _den = q.get("DENOISE_STRONG") if q.get("DENOISE_MODE") == "strong" else q.get("DENOISE_STD")
    if _den:
        cfg["DENOISE"] = _den

    audio = root / "audio_final"
    wav_clean = root / "wav_clean"
    mp3_dir = root / "mp3"
    for d in (wav_clean, mp3_dir):
        d.mkdir(parents=True, exist_ok=True)

    files = collect(audio)
    if not files:
        print(f"!! {audio} 里没有成品 wav，先跑 02_run_book.sh")
        return 2
    print(f"待处理 {len(files)} 篇")

    clean_orphans(audio, [wav_clean, mp3_dir])

    rows, fail = [], []
    for i, f in enumerate(files, 1):
        rel = f.relative_to(audio)
        chap, base = rel.parts[0], f.stem
        track, title = split_name(base)
        disc = disc_of(chap)

        # 1) 降噪（默认复用 run_all.sh 已产出的 wav_clean，避免把阶段 2.5 强降噪成果覆盖回轻档）
        src = f
        if not args.mp3_only:
            out_w = wav_clean / rel
            out_w.parent.mkdir(parents=True, exist_ok=True)
            if (not args.re_denoise and out_w.exists()
                    and out_w.stat().st_size > 1024
                    and out_w.stat().st_mtime >= f.stat().st_mtime):
                src = out_w
            else:
                ok = run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(f),
                          "-af", cfg["DENOISE"], "-ar", "24000", "-ac", "1",
                          "-c:a", "pcm_s16le", str(out_w)], f"降噪 {rel}")
                if not ok:
                    fail.append(str(rel))
                    continue
                src = out_w

        # 2) 转 mp3 + 七个标签
        out_m = (mp3_dir / rel).with_suffix(".mp3")
        out_m.parent.mkdir(parents=True, exist_ok=True)
        ok = run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
                  "-codec:a", "libmp3lame", "-b:a", f"{cfg['MP3_BITRATE']}k", "-ac", "1",
                  "-metadata", f"title={title}",
                  "-metadata", f"album={cfg['ALBUM']}",
                  "-metadata", f"artist={cfg['ARTIST']}",
                  "-metadata", f"album_artist={cfg.get('ALBUM_ARTIST') or cfg['ARTIST']}",
                  "-metadata", f"track={track}",
                  "-metadata", f"disc={disc}",
                  "-metadata", f"genre={cfg['GENRE']}",
                  str(out_m)], f"转码 {rel}")
        if not ok:
            fail.append(str(rel))
            continue

        dur = wav_duration(src)
        rows.append([chap, track, title, f"{dur/60:.1f}", f"{out_m.stat().st_size/1048576:.1f}"])
        if i % 10 == 0:
            print(f"  已处理 {i}/{len(files)}")

    # 3) 清单
    csv_path = root / "音频清单.csv"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.writer(fh)
        wr.writerow(["章", "集号", "标题", "时长_min", "mp3_MB"])
        wr.writerows(rows)

    total_h = sum(float(r[3]) for r in rows) / 60
    print()
    print(f"  成功 {len(rows)} 篇，失败 {len(fail)} 篇")
    print(f"  总时长 {total_h:.2f} 小时")
    print(f"  清单   {csv_path}（{len(rows)} 行）")

    # 3.5) 交付说明：把"配置了但成品里看不出来"的参数落成一页纸。
    # TARGET_PLATFORM 这类答案原来只写进 session.env 就没人读了，用户会以为配了生效。
    sess = load_env(root / "config" / "session.env")
    plat = (sess.get("TARGET_PLATFORM") or "").strip() or "未填写"
    has_intro = "有" if (sess.get("INTRO_LINE") or "").strip() else "无"
    has_outro = "有" if ((sess.get("OUTRO_NEXT") or "").strip()
                         or (sess.get("OUTRO_END") or "").strip()) else "无"
    note = root / "交付说明.md"
    note.write_text(
        "# 交付说明\n\n"
        f"- 专辑：{cfg['ALBUM']}\n"
        f"- 主播：{cfg['ARTIST']}\n"
        f"- 目标平台：{plat}\n"
        f"- 码率：{cfg['MP3_BITRATE']} kbps 单声道\n"
        f"- 片头：{has_intro}　片尾：{has_outro}\n"
        f"- 篇数：{len(rows)}，总时长 {total_h:.2f} 小时\n"
        f"- 生成日期：{args.date}\n\n"
        "## 上传前自查\n\n"
        "- [ ] 播放器里专辑、标题、集号显示正常\n"
        "- [ ] 随机抽 3 篇听开头 30 秒，确认是同一个人声\n"
        "- [ ] 确认平台对码率/响度的要求与上面一致\n",
        encoding="utf-8")
    print(f"  说明   {note}")

    # 4) 打包
    if not args.no_zip:
        zip_path = root / f"audio_mp3_{args.date}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(mp3_dir.rglob("*.mp3")):
                zi = zipfile.ZipInfo.from_file(p, str(p.relative_to(root)))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.flag_bits |= 0x800          # ← 不置这个，Windows 解压乱码
                z.writestr(zi, p.read_bytes())
        h = hashlib.md5(zip_path.read_bytes()).hexdigest()
        print(f"  交付包 {zip_path}  {zip_path.stat().st_size/1048576:.0f} MB")
        print(f"  md5    {h}")

    if fail:
        print()
        print("  失败清单：")
        for x in fail:
            print("   ", x)
        return 3

    print()
    print("下一步：python scripts/09_verify_delivery.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
