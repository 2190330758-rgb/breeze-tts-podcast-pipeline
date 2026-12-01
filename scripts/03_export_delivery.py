#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""处理合成 WAV，生成带 ID3 的 MP3、清单及 ZIP。"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import wave
import zipfile
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "patch"))
from manuscripts import discover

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
        if not w.getnframes():
            raise ValueError(f"空 WAV：{p}")
        return w.getnframes() / w.getframerate()


def disc_of(chapter_dir: str) -> str:
    m = re.search(r"第\s*(\d+)\s*章", chapter_dir)
    return m.group(1).zfill(2) if m else "01"


def split_name(stem: str) -> tuple[str, str]:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)_(.+)", stem)
    if match:
        track, title = match.groups()
        return track, title.replace("_", "、")
    return stem, stem


def source_files(root: pathlib.Path, audio: pathlib.Path, through: int | None) -> list[pathlib.Path]:
    manuscript = root / "manuscript"
    if manuscript.is_dir():
        items = discover(manuscript)
        if items:
            paths = [audio / item["out"] for item in items
                     if through is None or int(disc_of(item["chapter"])) <= through]
            missing = [str(p.relative_to(audio)) for p in paths if not p.is_file()]
            if missing and through is None:
                raise ValueError(f"缺少成品 WAV（{len(missing)} 篇）：{', '.join(missing[:5])}")
            return [p for p in paths if p.is_file()]
    return [
        p for p in sorted(audio.rglob("*.wav"))
        if p.is_file() and "_cache" not in p.relative_to(audio).parts
        and not p.name.endswith(".tmp.wav")
        and (through is None or int(disc_of(p.relative_to(audio).parts[0])) <= through)
    ]


def convert(source: pathlib.Path, target: pathlib.Path, options: list[str]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.stem}.encoding{target.suffix}")
    try:
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source),
             *options, str(temp)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        if result.returncode != 0 or not temp.is_file() or not temp.stat().st_size:
            error = result.stderr.decode("utf-8", "replace").strip()[:300]
            raise ValueError(f"{source.name} → {target.name} 转换失败：{error}")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def pack(path: pathlib.Path, files: list[pathlib.Path], root: pathlib.Path, method: int) -> None:
    temp = path.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(temp, "w", method) as archive:
            for file in files:
                archive.write(file, file.relative_to(root).as_posix())
        with zipfile.ZipFile(temp) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f"ZIP CRC 校验失败：{bad}")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=pathlib.Path, default=os.environ.get("ROOT", "/root/autodl-tmp"))
    ap.add_argument("--mp3-only", action="store_true", help="直接从原始 WAV 转码")
    ap.add_argument("--re-denoise", action="store_true", help="重新降噪，默认复用更新的降噪 WAV")
    ap.add_argument("--no-zip", action="store_true", help="只生成音频目录和交付清单")
    ap.add_argument("--wav-zip", action="store_true", help="同时打包降噪 WAV")
    ap.add_argument("--qc", action="store_true", help="运行音质检查，存在硬伤时停止打包")
    ap.add_argument("--auto-strong", action="store_true", help="标准降噪后对低 SNR 的篇目升档")
    ap.add_argument("--date", default=date.today().strftime("%Y%m%d"))
    ap.add_argument("--through-chapter", type=int, help="分章先导，只处理前 N 章已生成的篇目")
    ap.add_argument("--mp3-name", help="MP3 包文件名，默认 audio_mp3_日期.zip")
    args = ap.parse_args()
    if args.through_chapter is not None and args.through_chapter < 1:
        ap.error("--through-chapter 必须为正整数")
    if args.through_chapter is not None and args.qc:
        ap.error("分章先导已扫描静音，--qc 用于全量交付")
    if args.qc and args.mp3_only:
        ap.error("--qc 需要处理 WAV")
    if args.wav_zip and (args.no_zip or args.mp3_only):
        ap.error("--wav-zip 需要处理 WAV 并启用打包")
    if not re.fullmatch(r"\d{8}", args.date):
        ap.error("--date 使用 YYYYMMDD")
    name = args.mp3_name or f"audio_mp3_{args.date}.zip"
    if not re.fullmatch(r"audio_mp3(?:_[\w-]+)?\.zip", name):
        ap.error("--mp3-name 使用 audio_mp3*.zip 文件名")
    if not shutil.which("ffmpeg"):
        ap.error("缺少 ffmpeg，请安装后确认它在 PATH 中")

    root = args.root
    part = f"part_1-{args.through_chapter}" if args.through_chapter is not None else None
    output = root / "partial" / part if part else root
    config = root / "config"
    cfg = {**DEFAULTS, **load_env(config / "book.env")}
    quality = load_env(config / "quality.env")
    session = load_env(config / "session.env")
    mode = quality.get("DENOISE_MODE", "std")
    if mode not in {"std", "strong"}:
        ap.error("DENOISE_MODE 支持 std 或 strong")
    denoise = quality.get(f"DENOISE_{mode.upper()}") or cfg["DENOISE"]
    loudnorm = ""
    if session.get("LOUDNORM") == "1":
        try:
            lufs = float(session.get("LUFS_TARGET", "-16"))
        except ValueError:
            ap.error("LUFS_TARGET 需要是有效数字")
        if not math.isfinite(lufs) or not -70 <= lufs <= -5:
            ap.error("LUFS_TARGET 需要在 -70 至 -5 之间")
        loudnorm = f",loudnorm=I={lufs}:TP=-1.5:LRA=11,alimiter=limit=0.95:level=0"
    if not cfg["MP3_BITRATE"].isdigit() or not 8 <= int(cfg["MP3_BITRATE"]) <= 320:
        ap.error("MP3_BITRATE 需要是 8 至 320 的整数")

    audio = root / "audio_final"
    try:
        files = source_files(root, audio, args.through_chapter)
        if part:
            import soundfile as sf
            from scan_silence import longest_silence

            threshold = float(session.get("SIL_MAX", quality.get("SIL_MAX", "2.5")))
            passed = []
            for file in files:
                try:
                    data, sr = sf.read(file, dtype="float32")
                    if not data.size or longest_silence(data, sr)[0] > threshold:
                        raise ValueError("空音频或连续静音")
                except (OSError, RuntimeError, ValueError) as exc:
                    print(f"  跳过 {file.name}：{exc}")
                else:
                    passed.append(file)
            files = passed
        if not files:
            raise ValueError(f"{audio} 里没有成品 WAV")
        durations = [wav_duration(p) for p in files]
    except (OSError, ValueError, wave.Error, EOFError) as exc:
        print(f"!! 交付失败：{exc}")
        return 2

    auto_filter = quality.get("DENOISE_STRONG")
    auto_strong = args.auto_strong and mode == "std" and bool(auto_filter) and not args.mp3_only
    snr_min = quality.get("SNR_MIN_DB", "32")
    if auto_strong:
        from audio_qc import read_wav, snr_db

    receipt = output / "wav_clean" / "_export_settings.json"
    denoise_key = [denoise, loudnorm, auto_filter if auto_strong else "", snr_min if auto_strong else ""]
    try:
        previous = json.loads(receipt.read_text(encoding="utf-8"))
        if not isinstance(previous, dict):
            previous = {}
    except (FileNotFoundError, ValueError):
        previous = {}

    print(f"待处理 {len(files)} 篇")
    rows, clean_files, mp3_files = [], [], []
    try:
        for file, seconds in zip(files, durations):
            rel = file.relative_to(audio)
            chapter = rel.parent.name if len(rel.parts) > 1 else "第01章"
            track, title = split_name(file.stem)
            src = file
            if not args.mp3_only:
                src = output / "wav_clean" / rel
                old = previous.get(rel.as_posix())
                reuse = (not args.re_denoise and src.is_file()
                         and src.stat().st_mtime_ns >= file.stat().st_mtime_ns
                         and (old == denoise_key or (
                             old is None and not loudnorm and mode == "std"
                         )))
                if reuse:
                    try:
                        wav_duration(src)
                    except (OSError, ValueError, wave.Error, EOFError):
                        reuse = False
                if not reuse:
                    pcm = ["-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le"]
                    convert(file, src, ["-af", denoise + loudnorm, *pcm])
                    if auto_strong and snr_db(*read_wav(src)) < float(snr_min):
                        convert(file, src, ["-af", auto_filter + loudnorm, *pcm])
                        print(f"  强降噪：{rel}")
                previous[rel.as_posix()] = denoise_key
                clean_files.append(src)

            mp3 = (output / "mp3" / rel).with_suffix(".mp3")
            tags = {
                "title": title, "album": cfg["ALBUM"], "artist": cfg["ARTIST"],
                "album_artist": cfg.get("ALBUM_ARTIST") or cfg["ARTIST"],
                "track": track, "disc": disc_of(chapter), "genre": cfg["GENRE"],
            }
            options = ["-codec:a", "libmp3lame", "-b:a", f"{cfg['MP3_BITRATE']}k", "-ac", "1"]
            for key, value in tags.items():
                options.extend(("-metadata", f"{key}={value}"))
            convert(src, mp3, options)
            mp3_files.append(mp3)
            rows.append([chapter, track, title, f"{seconds/60:.3f}",
                         f"{mp3.stat().st_size/1048576:.3f}"])

        if not args.mp3_only:
            temp_receipt = receipt.with_suffix(".json.tmp")
            temp_receipt.write_text(json.dumps(previous, ensure_ascii=False), encoding="utf-8")
            temp_receipt.replace(receipt)

        if args.qc:
            qc = [
                sys.executable, str(pathlib.Path(__file__).with_name("12_qc_report.py")),
                "--audio", str(root / "wav_clean"),
                "--max-silence", session.get("SIL_MAX", quality.get("SIL_MAX", "2.5")),
                "--snr-min", snr_min,
                "--ratio-low", quality.get("DUR_RATIO_LOW", "0.72"),
                "--ratio-high", quality.get("DUR_RATIO_HIGH", "1.45"),
                "--out", str(root / "qc_report.md"), "--csv", str(root / "qc_report.csv"),
            ]
            if (root / "manuscript").is_dir():
                qc.extend(("--manuscript", str(root / "manuscript")))
            if session.get("QC_ASR") == "1":
                qc.extend(("--asr", "--asr-model", session.get("QC_ASR_MODEL", "small")))
            if subprocess.run(qc).returncode:
                raise ValueError("质检未通过，检查 qc_report.md 后重跑")

        if not args.no_zip:
            target = root / (f"{part}_mp3.zip" if part else name)
            if args.wav_zip:
                wav_zip = root / (f"{part}_wav.zip" if part else "audio_wav.zip")
                pack(wav_zip, clean_files, output, zipfile.ZIP_STORED)
            pack(target, mp3_files, output, zipfile.ZIP_DEFLATED)
            with target.open("rb") as file:
                checksum = hashlib.sha256()
                for chunk in iter(lambda: file.read(1024 * 1024), b""):
                    checksum.update(chunk)
                digest = checksum.hexdigest()
            print(f"  交付包 {target}\n  sha256 {digest}")
    except (OSError, ValueError, wave.Error, EOFError, zipfile.BadZipFile) as exc:
        print(f"!! 交付失败：{exc}")
        return 3

    with (output / "音频清单.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["章", "集号", "标题", "时长_min", "mp3_MB"])
        writer.writerows(rows)
    (output / "交付说明.md").write_text(
        "# 交付说明\n\n"
        f"- 专辑 {cfg['ALBUM']}\n"
        f"- 主播 {cfg['ARTIST']}\n"
        f"- 目标平台 {session.get('TARGET_PLATFORM') or '未填写'}\n"
        f"- 码率 {cfg['MP3_BITRATE']} kbps 单声道\n"
        f"- 共 {len(rows)} 篇，总时长 {sum(durations)/60:.2f} 分钟\n"
        f"- 生成日期 {args.date}\n",
        encoding="utf-8",
    )
    print(f"成功 {len(rows)} 篇。清单、交付说明已输出到 {output}。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
