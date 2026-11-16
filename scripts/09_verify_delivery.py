#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
09 · 交付级验收：出包之后跑这一条，全绿才允许下载

用法：
    python scripts/09_verify_delivery.py                          # 自动找最新的 audio_mp3_*.zip
    python scripts/09_verify_delivery.py audio_mp3_20261116.zip
    python scripts/09_verify_delivery.py --expect 66              # 指定预期篇数

检查 6 项：篇数 / 单篇大小 / 单篇时长分布 / CRC / 文件名编码 / ID3 标签
输出 PASS / FAIL，退出码 0 = 通过。
"""
from __future__ import annotations

import argparse
import pathlib
import re
import subprocess
import sys
import zipfile

OK, BAD, WARN = "PASS", "FAIL", "WARN"


def has_ffprobe() -> bool:
    return subprocess.run(["which", "ffprobe"], capture_output=True).returncode == 0


def tags_of(path: str) -> dict:
    """用 ffprobe 读 mp3 标签（需要先解压到临时文件）"""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "default=nw=1", path],
        capture_output=True, text=True)
    out = {}
    for line in r.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.lower()] = v
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("zip", nargs="?", help="交付包路径（省略则取目录下最新的 audio_mp3_*.zip）")
    ap.add_argument("--root", default="/root/autodl-tmp")
    ap.add_argument("--expect", type=int, default=None, help="预期篇数")
    ap.add_argument("--bitrate", type=int, default=64, help="mp3 码率 kbps")
    ap.add_argument("--min-min", type=float, default=None,
                    help="单篇时长下限（分钟）。不给则按篇均中位数 ±40%% 相对判断，"
                         "短篇任务（如 2000 字/篇）不会被误判")
    ap.add_argument("--max-min", type=float, default=None,
                    help="单篇时长上限（分钟）")
    args = ap.parse_args()

    root = pathlib.Path(args.root)
    if args.zip:
        zp = pathlib.Path(args.zip)
    else:
        cands = sorted(root.glob("audio_mp3_*.zip"))
        if not cands:
            print(f"!! {root} 下没有 audio_mp3_*.zip，先跑 03_export_delivery.py")
            return 2
        zp = cands[-1]
    if not zp.exists():
        print(f"!! 找不到 {zp}")
        return 2

    expect = args.expect
    if expect is None:
        expect = len(list((root / "manuscript").rglob("*.txt"))) or None

    print("=" * 62)
    print(f"  验收 {zp.name}  {zp.stat().st_size/1048576:.0f} MB")
    if expect:
        print(f"  预期 {expect} 篇")
    print("=" * 62)

    results: list[tuple[str, str, str]] = []

    z = zipfile.ZipFile(zp)
    names = z.namelist()
    mp3s = [n for n in names if n.lower().endswith(".mp3")]
    infos = [i for i in z.infolist() if i.filename.lower().endswith(".mp3")]

    # 1 篇数
    if expect:
        results.append(("篇数", OK if len(mp3s) == expect else BAD, f"{len(mp3s)} / 预期 {expect}"))
    else:
        results.append(("篇数", WARN, f"{len(mp3s)}（未指定预期值）"))

    # 2 单篇大小
    tiny = [i.filename for i in infos if i.file_size < 300 * 1024]
    results.append(("单篇大小", OK if not tiny else BAD,
                    "全部 >300KB" if not tiny else f"{len(tiny)} 篇过小：{tiny[:3]}"))

    # 3 单篇时长分布
    # 不能写死"每篇 11~18 分钟"：2000 字的短篇只有 7~8 分钟，20×2000 的字数任务
    # 会被判成不合格，还会被误诊为截断。默认按"篇均中位数 ±40%"做相对判断，
    # 也可以用 --min-min / --max-min 显式指定区间。
    # 不排序：要保持与 infos 同序，后面 zip 才不会张冠李戴
    per_min = [i.file_size * 8 / 1000 / args.bitrate / 60 for i in infos]
    srt = sorted(per_min)
    med = srt[len(srt) // 2] if srt else 0.0
    if args.min_min or args.max_min:
        # 只传一个时另一个按中位数推，不再静默忽略
        lo = args.min_min if args.min_min else med * 0.6
        hi = args.max_min if args.max_min else med * 1.6
        basis = "显式指定区间"
    else:
        lo, hi = med * 0.6, med * 1.6
        basis = "按篇均 %0.1f 分 ±40%% 相对判断" % med
    total_s = sum(per_min) * 60
    outliers = [i.filename for i, m in zip(infos, per_min) if m < lo or m > hi]
    results.append(("单篇时长", OK if not outliers else BAD,
                    f"{len(per_min)} 篇，篇均 {med:.1f} 分（{basis}）"
                    + ("" if not outliers else f"；{len(outliers)} 篇偏离：{[pathlib.Path(x).name for x in outliers[:3]]}")))

    # 4 CRC
    bad_crc = z.testzip()
    results.append(("CRC 校验", OK if bad_crc is None else BAD,
                    "全部通过" if bad_crc is None else f"损坏：{bad_crc}"))

    # 5 文件名编码
    no_utf8 = [i.filename for i in infos if not (i.flag_bits & 0x800)]
    results.append(("文件名 UTF-8", OK if not no_utf8 else BAD,
                    "已置 0x800" if not no_utf8 else f"{len(no_utf8)} 个未置 UTF-8 标志"))

    # 6 命名结构
    bad_name = [n for n in mp3s if not re.search(r"/第\d+章[^/]*/\d[\d.]*_[^/]+\.mp3$", n)]
    results.append(("目录结构", OK if not bad_name else WARN,
                    "章目录/集号_标题.mp3" if not bad_name else f"{len(bad_name)} 个不符：{bad_name[:2]}"))

    # 7 ID3 抽查
    if has_ffprobe() and mp3s:
        import tempfile
        sample = mp3s[:2] + mp3s[len(mp3s)//2:len(mp3s)//2+1] + mp3s[-2:]
        bad_tags = []
        with tempfile.TemporaryDirectory() as td:
            for n in sample:
                p = pathlib.Path(td) / "x.mp3"
                p.write_bytes(z.read(n))
                t = tags_of(str(p))
                need = ["title", "album", "artist", "track", "disc"]
                miss = [k for k in need if not t.get(k)]
                if miss:
                    bad_tags.append(f"{n}: 缺 {','.join(miss)}")
        results.append(("ID3 标签", OK if not bad_tags else BAD,
                        f"抽查 {len(sample)} 个齐全" if not bad_tags else "; ".join(bad_tags[:2])))
    else:
        results.append(("ID3 标签", WARN, "没有 ffprobe，跳过（apt-get install ffmpeg）"))

    print()
    for name, st, detail in results:
        mark = {"PASS": "✓", "FAIL": "✗", "WARN": "!"}[st]
        print(f"  {mark} {name:<12} {st:<5} {detail}")

    bad = [r for r in results if r[1] == BAD]
    print()
    print("=" * 62)
    if bad:
        print(f"  FAIL —— {len(bad)} 项不通过，先别下载。")
        print("  处置：references/06_故障排查速查.md")
        return 1
    print("  PASS —— 可以下载交付。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
