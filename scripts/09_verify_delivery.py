#!/usr/bin/env python3
"""检查交付 ZIP 的成员、CRC、MP3 时长和 ID3 标签。"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "patch"))
from manuscripts import discover


def probe(file: Path) -> tuple[float, float, dict]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,bit_rate:format=duration:format_tags",
         "-of", "json", str(file)],
        capture_output=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "无法读取 MP3")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    if not streams or streams[0].get("codec_name") != "mp3":
        raise ValueError("没有 MP3 音轨")
    audio = data["format"]
    tags = {key.lower(): value for key, value in audio.get("tags", {}).items()}
    return float(audio["duration"]) / 60, float(streams[0].get("bit_rate", "0")) / 1000, tags


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", nargs="?", type=Path, help="省略时读取最近写入的 audio_mp3*.zip")
    parser.add_argument("--root", type=Path, default=os.environ.get("ROOT", "/root/autodl-tmp"))
    parser.add_argument("--expect", type=int, help="预期篇数，默认按文稿核对文件名")
    parser.add_argument("--bitrate", type=int, help="预期码率 kbps，传入时核对音轨")
    parser.add_argument("--min-min", type=float, help="可选单篇时长下限（分钟）")
    parser.add_argument("--max-min", type=float, help="可选单篇时长上限（分钟）")
    args = parser.parse_args()
    if args.expect is not None and args.expect < 1:
        parser.error("--expect 至少为 1")
    if args.bitrate is not None and args.bitrate <= 0:
        parser.error("--bitrate 必须大于 0")
    if args.min_min is not None and args.max_min is not None and args.min_min > args.max_min:
        parser.error("时长下限不能大于上限")
    path = args.zip
    if path is None:
        candidates = list(args.root.glob("audio_mp3*.zip"))
        if not candidates:
            print(f"!! {args.root} 里没有音频 ZIP")
            return 2
        path = max(candidates, key=lambda p: p.stat().st_mtime_ns)

    errors, warnings, lengths = [], [], []
    try:
        expected = None
        if args.expect is None and (args.root / "manuscript").is_dir():
            items = discover(args.root / "manuscript")
            if items:
                expected = {
                    (PurePosixPath("mp3") / item["out"].as_posix()).with_suffix(".mp3").as_posix()
                    for item in items
                }
        with zipfile.ZipFile(path) as archive:
            infos = [
                i for i in archive.infolist() if not i.is_dir() and i.filename.lower().endswith(".mp3")
            ]
            names = {i.filename for i in infos}
            if not infos:
                errors.append("没有 MP3")
            if len(names) != len(infos):
                errors.append("有重复的 MP3 文件名")
            if args.expect is not None and len(infos) != args.expect:
                errors.append(f"篇数 {len(infos)} / 预期 {args.expect}")
            if expected is not None and expected != names:
                errors.append(f"缺少 {sorted(expected - names)[:5]}，多出 {sorted(names - expected)[:5]}")
            if args.expect is None and expected is None:
                warnings.append("未提供预期篇数，已检查包内文件")
            corrupt = archive.testzip()
            if corrupt is not None:
                errors.append(f"CRC 不通过：{corrupt}")
            for item in infos:
                if not item.file_size:
                    errors.append(f"{item.filename} 是空文件")
                if not item.filename.isascii() and not (item.flag_bits & 0x800):
                    errors.append(f"{item.filename} 缺少 UTF-8 文件名标记")
                if not re.search(r"/第\d+章[^/]*/\d[\d.]*_[^/]+\.mp3$", item.filename):
                    warnings.append(f"{item.filename} 未使用章目录/集号_标题命名")

            if not shutil.which("ffprobe"):
                errors.append("缺少 ffprobe，无法验收 MP3 音轨与标签")
            elif corrupt is None:
                with tempfile.TemporaryDirectory() as tmp:
                    file = Path(tmp) / "episode.mp3"
                    for item in infos:
                        try:
                            with archive.open(item) as source, file.open("wb") as target:
                                shutil.copyfileobj(source, target)
                            minutes, bitrate, tags = probe(file)
                            lengths.append(minutes)
                            if minutes <= 0 or (args.min_min is not None and minutes < args.min_min) or (
                                args.max_min is not None and minutes > args.max_min
                            ):
                                errors.append(f"{item.filename} 时长 {minutes:.3f} 分钟超出范围")
                            if args.bitrate is not None and abs(bitrate - args.bitrate) > 2:
                                errors.append(f"{item.filename} 码率 {bitrate:g} kbps，预期 {args.bitrate}")
                            missing = [k for k in ("title", "album", "artist", "track", "disc")
                                       if not tags.get(k)]
                            if missing:
                                errors.append(f"{item.filename} 缺少 ID3 标签 {', '.join(missing)}")
                        except (KeyError, ValueError) as exc:
                            errors.append(f"{item.filename} 无法读取音轨：{exc}")
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error) as exc:
        print(f"FAIL 验收失败：{exc}")
        return 2

    for warning in warnings:
        print(f"WARN {warning}")
    for error in errors:
        print(f"FAIL {error}")
    if errors:
        return 1
    print(f"PASS {path.name}，{len(infos)} 篇，合计 {sum(lengths):.2f} 分钟，CRC 与 ID3 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
