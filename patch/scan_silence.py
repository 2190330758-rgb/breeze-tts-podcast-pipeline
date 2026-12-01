#!/usr/bin/env python3
"""扫描已合成的篇，找出「句子中间插了一大段静音」的坏片。

为什么需要它
------------
模型偶尔会在一个生成单元中间退化成一长段静音，**时长和字数完全对得上**，
make_book 里按 4.6 字/秒做的时长自检根本看不出来（第 03 篇就藏了一处 32.5 秒）。
只能按能量查：|幅度| < 0.003（约 -50dBFS）且连续超过 2.5 秒，才算异常。

用法（在 breeze-tts 目录下执行）
--------------------------------
    python scan_silence.py ../audio_final              只读，报告哪些篇有问题
    python scan_silence.py ../audio_final --max 3.0    改阈值（默认 2.5 秒）
    python scan_silence.py ../audio_final --fix        删掉有问题的篇，重跑会补做

退出码：0 = 全部干净；1 = 有坏片（方便脚本判断）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from manuscripts import discover, select_episodes

import numpy as np
import soundfile as sf


def longest_silence(x: np.ndarray, sr: int, thr: float = 3e-3) -> tuple[float, float]:
    """返回 (最长静音秒数, 该静音开始的时间点秒)。thr≈-50dBFS。"""
    a = np.abs(np.asarray(x, dtype=np.float32))
    if a.ndim > 1:
        a = a.mean(axis=1)
    q = (a < thr).astype(np.int8)
    d = np.diff(np.concatenate((np.zeros(1, np.int8), q, np.zeros(1, np.int8))))
    st = np.flatnonzero(d == 1)
    en = np.flatnonzero(d == -1)
    if st.size == 0:
        return 0.0, 0.0
    k = int(np.argmax(en - st))
    return float((en[k] - st[k]) / sr), float(st[k] / sr)


def mmss(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:05.2f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", nargs="?", default="../audio_final",
                    help="成品 wav 根目录（默认 ../audio_final）")
    ap.add_argument("--max", dest="max_sil", type=float, default=2.5,
                    help="超过多少秒算异常静音（默认 2.5）")
    ap.add_argument("--min-report", type=float, default=1.0,
                    help="报告里只列超过这个秒数的（默认 1.0）")
    ap.add_argument("--fix", action="store_true",
                    help="删除有问题的篇，重跑流水线即可补做（其余篇命中缓存）")
    ap.add_argument("--manuscript", type=Path, help="只验收文稿对应的成品，并检查缺失")
    ap.add_argument("--only", help="只扫描指定集号，需同时提供 --manuscript")
    args = ap.parse_args()
    if args.only and not args.manuscript:
        ap.error("--only 需要 --manuscript")

    root = Path(args.dir)
    if not root.exists():
        print(f"目录不存在：{root}")
        return 2

    if args.manuscript:
        try:
            items = discover(args.manuscript)
            if args.only:
                items = select_episodes(items, args.only)
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        files = [root / item["out"] for item in items]
    else:
        files = sorted(p for p in root.rglob("*.wav")
                       if "_cache" not in p.relative_to(root).parts
                       and not p.name.endswith(".tmp.wav") and p.is_file())
    if not files:
        print(f"{root} 里没有成品 wav")
        return 2

    print(f"扫描目录：{root.resolve()}")
    print(f"成品篇数：{len(files)}    阈值：连续静音 > {args.max_sil:.1f}s 判为异常\n")
    print(f"{'篇目':<52}{'总长':>9}{'最长静音':>11}{'位置':>10}  判定")
    print("-" * 96)

    bad: list[Path] = []
    for p in files:
        try:
            data, sr = sf.read(p, dtype="float32")
            if not data.size or not np.isfinite(data).all():
                raise ValueError("没有有效音频数据")
        except Exception as exc:
            print(f"{p.name:<52}{'读取失败':>9}  {exc}")
            bad.append(p)
            continue
        sil, at = longest_silence(data, sr)
        dur = len(data) / float(sr)
        if sil > args.max_sil:
            bad.append(p)
            flag = "! 需重做"
        elif sil > args.min_report:
            flag = " 偏高（看着像正常换气）"
        else:
            continue
        name = p.relative_to(root).as_posix()
        print(f"{name:<52}{dur / 60:>7.1f}分{sil:>10.1f}s{mmss(at):>10}  {flag}")

    print("-" * 96)
    print(f"总篇数 {len(files)}，需要重做 {len(bad)} 篇")

    if not bad:
        print("全部干净。")
        return 0

    print("\n问题篇：")
    for p in bad:
        print("  ", p.relative_to(root).as_posix())

    if args.fix:
        removed = 0
        for p in bad:
            if p.is_file():
                p.unlink()
                removed += 1
        print(f"\n已移除 {removed} 个坏片。重跑原命令即可补做。")
    else:
        print("\n确认无误后加 --fix 删掉它们，再重跑流水线补做。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
