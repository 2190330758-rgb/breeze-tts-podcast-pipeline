#!/usr/bin/env python
"""成品质检报告 —— 一次查四类问题，不用靠耳朵听 14 小时。

查出什么
    1 截断 / 时长异常   某段被削掉、或明显比文字量应有的短（"话说一半就跳走"）
    2 静音段            整篇里超过阈值的连续无声（模型退化，-56dBFS 那种也抓得到）
    3 底噪偏强          SNR = 语音电平 - 噪底；偏低说明降噪不够
    4 漏字 / 跳句       （可选，需 faster-whisper）转写后与原文比字符覆盖率

为什么截断要用"相对判断"
    不同主播语速差很多，绝对秒数不可靠。做法是：先按 字数×每字秒数 算预期，
    得到每篇的 ratio，取全集**中位数**当基准，再找偏离基准超过 25% 的篇。
    当年那个 "每单元恒 16.96 秒" 的 bug，ratio 会在 0.3 左右，一眼就看出来。

用法
    python scripts/12_qc_report.py --audio ../audio_final --manuscript ../manuscript
    python scripts/12_qc_report.py --audio ../wav_clean --max-silence 2.0 --snr-min 34
    python scripts/12_qc_report.py --audio ../audio_final --asr --asr-model small
    python scripts/12_qc_report.py --audio ../audio_final --out qc_report.md
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import difflib
import re
import sys
import wave
from pathlib import Path

import numpy as np


# ---------------- 基础读取 ----------------

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with contextlib.closing(wave.open(str(path))) as w:
        n, sw, ch, sr = w.getnframes(), w.getsampwidth(), w.getnchannels(), w.getframerate()
        raw = w.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        a = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        a = (np.frombuffer(raw, dtype="<u1").astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"不支持的采样位宽 {sw * 8}bit：{path}")
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def frame_rms(x: np.ndarray, sr: int, win: float = 0.025, hop: float = 0.010) -> np.ndarray:
    n, h = max(1, int(sr * win)), max(1, int(sr * hop))
    if len(x) < n:
        return np.array([float(np.sqrt(np.mean(x ** 2) + 1e-12))])
    frames = np.lib.stride_tricks.sliding_window_view(x, n)[::h]
    return np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1) + 1e-12)


def db(x):
    return 20.0 * np.log10(np.maximum(x, 1e-10))


# ---------------- 四项检测 ----------------

def longest_silence(x: np.ndarray, sr: int, thresh_dbfs: float = -45.0) -> tuple[float, float]:
    """返回 (最长静音秒数, 起始秒)。静音 = 帧 RMS 低于 thresh_dbfs。"""
    r = frame_rms(x, sr)
    quiet = db(r) < thresh_dbfs
    best = cur = 0
    best_start = cur_start = 0
    for i, q in enumerate(quiet):
        if q:
            if cur == 0:
                cur_start = i
            cur += 1
            if cur > best:
                best, best_start = cur, cur_start
        else:
            cur = 0
    hop = 0.010
    return best * hop, best_start * hop


def snr_db(x: np.ndarray, sr: int) -> float:
    """语音电平（90 百分位）与噪底（10 百分位）之差。值越大越干净。"""
    r = frame_rms(x, sr)
    if len(r) < 10:
        return 0.0
    speech = float(np.percentile(r, 90))
    noise = float(np.percentile(r, 10))
    return float(db(speech) - db(noise))


def char_count(s: str) -> int:
    """只数"会读出来的字"：汉字、字母、数字。标点空格和段首 【语气：...】 标记不算。"""
    s = re.sub(r"(?m)^\s*[【\[](?:语气|情绪)[：:][^】\]]+[】\]]\s*", "", s)
    return len(re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]", s))


def find_text_for(rel: Path, manuscript: Path) -> str | None:
    """按 <章目录>/<集号>_<标题>.wav 去文稿目录找同名 .txt。

    精确路径对不上时再退两步找，否则 chars=0 → ratio=0 → 整篇被跳过，
    截断检查会静默失效（章目录名被 clean_dir_name 改过时就会这样）。
    """
    p = manuscript / rel.with_suffix(".txt")
    if p.exists():
        return p.read_text(encoding="utf-8", errors="replace")
    hits = list(manuscript.rglob(rel.stem + ".txt"))
    if hits:
        return hits[0].read_text(encoding="utf-8", errors="replace")
    num = rel.stem.split("_")[0]
    hits = [q for q in manuscript.rglob("*.txt") if q.stem.split("_")[0] == num]
    if len(hits) == 1:
        return hits[0].read_text(encoding="utf-8", errors="replace")
    return None


# ---------------- 主流程 ----------------

def main() -> int:
    ap = argparse.ArgumentParser(description="成品质检：截断 / 静音 / 底噪 / 漏字")
    ap.add_argument("--audio", type=Path, required=True, help="要检查的音频根目录（如 ../audio_final）")
    ap.add_argument("--manuscript", type=Path, default=None, help="文稿根目录，用来算预期时长与漏字率")
    ap.add_argument("--sec-per-char", type=float, default=0.243,
                    help="每个字约占多少秒（中文 4.2 字/秒 ≈ 0.243）；不确定就留默认")
    ap.add_argument("--max-silence", type=float, default=2.5, help="最长允许静音秒数")
    ap.add_argument("--silence-dbfs", type=float, default=-45.0, help="静音判定阈值（dBFS）")
    ap.add_argument("--snr-min", type=float, default=32.0, help="SNR 下限，低于此值报底噪偏强")
    ap.add_argument("--ratio-tol", type=float, default=0.25, help="时长偏离基准的容差（0.25=25%%）")
    ap.add_argument("--ratio-low", type=float, default=0.72,
                    help="绝对下限：实际时长/预期时长 低于此值即判截断（防系统性统一削短）")
    ap.add_argument("--ratio-high", type=float, default=1.45,
                    help="绝对上限：高于此值判异常偏长")
    ap.add_argument("--asr", action="store_true", help="开启 ASR 回环校验（需 faster-whisper）")
    ap.add_argument("--asr-model", default="small", help="ASR 模型规格：tiny/base/small/medium")
    ap.add_argument("--asr-lang", default="zh", help="ASR 语言")
    ap.add_argument("--cover-min", type=float, default=0.93, help="字符覆盖率下限")
    ap.add_argument("--out", type=Path, default=None, help="输出 markdown 报告的路径")
    ap.add_argument("--csv", type=Path, default=None, help="同时导出逐篇 CSV")
    args = ap.parse_args()

    root = args.audio.resolve()
    if not root.exists():
        raise SystemExit(f"! 目录不存在：{root}")
    files = [p for p in sorted(root.rglob("*.wav"))
             if "_cache" not in p.parts and not p.name.endswith(".tmp.wav")]
    if not files:
        raise SystemExit(f"! {root} 下没有找到成品 wav（已排除 _cache 和 .tmp.wav）")

    rows = []
    for f in files:
        rel = f.relative_to(root)
        x, sr = read_wav(f)
        dur = len(x) / sr
        sil, sil_at = longest_silence(x, sr, args.silence_dbfs)
        snr = snr_db(x, sr)

        text = find_text_for(rel, args.manuscript) if args.manuscript else None
        chars = char_count(text) if text else 0
        expect = chars * args.sec_per_char if chars else 0.0
        ratio = (dur / expect) if expect > 0 else 0.0

        rows.append({
            "rel": rel.as_posix(), "dur": dur, "chars": chars,
            "expect": expect, "ratio": ratio,
            "sil": sil, "sil_at": sil_at, "snr": snr,
            "cover": None, "asr_chars": 0,
        })
        print(f"  {rel.as_posix():<46} {dur/60:5.1f}分  静音{sil:4.1f}s  SNR{snr:5.1f}dB"
              + (f"  ratio{ratio:4.2f}" if ratio else ""), flush=True)

    # ---------- 截断判断：绝对区间 + 相对中位数，两条都要有 ----------
    # 只用相对判断的话，"所有篇被同一个 bug 统一削短"这种情况会全部漏掉：
    # 20 篇 ratio 一起变成 0.3，中位数也是 0.3，偏离度 0 → 判定无异常。
    ratios = [r["ratio"] for r in rows if r["ratio"] > 0]
    base = float(np.median(ratios)) if ratios else 1.0

    bad_trunc, bad_sil, bad_snr = [], [], []
    for r in rows:
        why = ""
        if r["ratio"] > 0:
            if r["ratio"] < args.ratio_low:
                why = "偏短（%.2f < %.2f，疑似整段被削）" % (r["ratio"], args.ratio_low)
            elif r["ratio"] > args.ratio_high:
                why = "偏长（%.2f > %.2f）" % (r["ratio"], args.ratio_high)
            elif abs(r["ratio"] / base - 1.0) > args.ratio_tol:
                why = "偏离同批中位数 %.2f 超 %d%%" % (base, round(args.ratio_tol * 100))
        if why:
            r["why"] = why
            bad_trunc.append(r)
        if r["sil"] > args.max_silence:
            bad_sil.append(r)
        if r["snr"] < args.snr_min:
            bad_snr.append(r)

    # ---------- 可选 ASR 回环 ----------
    bad_cover, asr_note = [], ""
    if args.asr:
        try:
            from faster_whisper import WhisperModel
        except Exception as e:  # noqa: BLE001
            asr_note = (f"跳过 ASR：没装 faster-whisper（{type(e).__name__}）。"
                        f"需要时 pip install faster-whisper，并在 GPU 机器上跑。")
            print("\n! " + asr_note)
        else:
            if not args.manuscript:
                asr_note = "跳过 ASR：需要 --manuscript 才能比对原文"
            else:
                print(f"\n[ASR] 加载 {args.asr_model}（第一次会下载模型）…", flush=True)
                m = WhisperModel(args.asr_model, device="cuda" if _has_cuda() else "cpu",
                                 compute_type="int8")
                for r in rows:
                    p = root / r["rel"]
                    segs, _ = m.transcribe(str(p), language=args.asr_lang, vad_filter=False)
                    hyp = "".join(s.text for s in segs)
                    text = find_text_for(Path(r["rel"]), args.manuscript) or ""
                    text = re.sub(r"(?m)^\s*[【\[](?:语气|情绪)[：:][^】\]]+[】\]]\s*", "", text)
                    ref = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
                    hyp2 = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", hyp)
                    cov = difflib.SequenceMatcher(None, ref, hyp2).ratio() if ref else 0.0
                    r["cover"], r["asr_chars"] = cov, len(hyp2)
                    if cov < args.cover_min:
                        bad_cover.append(r)
                    print(f"  {r['rel']:<46} 覆盖率 {cov*100:5.1f}%", flush=True)

    # ---------- 汇总 ----------
    total_min = sum(r["dur"] for r in rows) / 60
    L = []
    L.append("# 成品质检报告")
    L.append("")
    L.append(f"- 检查目录：`{root}`")
    L.append(f"- 篇数：**{len(rows)}**，总时长 **{total_min/60:.2f} 小时**")
    L.append(f"- 判据：静音 ≤{args.max_silence}s / SNR ≥{args.snr_min}dB / "
             f"时长比在 {args.ratio_low}~{args.ratio_high} 之间，"
             f"且偏离基准 ≤±{int(args.ratio_tol*100)}%（基准 ratio={base:.2f}）")
    L.append("")
    for name, items, msg in [
        ("① 截断 / 时长异常", bad_trunc, "这些篇的时长与文字量明显不匹配，优先怀疑生成被削断或文字缺失"),
        ("② 超长静音", bad_sil, "这些篇有超过阈值的连续无声，需要重做该篇"),
        ("③ 底噪偏强", bad_snr, "SNR 偏低，建议把这些篇用强降噪档重做"),
        ("④ 漏字 / 跳句（ASR）", bad_cover, "转写覆盖率偏低，可能漏字、跳句或语速异常"),
    ]:
        L.append(f"## {name}")
        if not items:
            L.append("未发现。")
        else:
            L.append(msg + "：")
            L.append("")
            L.append("| 篇 | 时长 | 静音 | 位置 | SNR | ratio | 覆盖率 | 判定 |")
            L.append("|---|---|---|---|---|---|---|---|")
            for r in items:
                L.append("| `{}` | {:.1f}分 | {:.1f}s | {}:{:02d} | {:.1f}dB | {:.2f} | {} | {} |".format(
                    r["rel"], r["dur"] / 60, r["sil"],
                    int(r["sil_at"] // 60), int(r["sil_at"] % 60), r["snr"], r["ratio"],
                    f"{r['cover']*100:.1f}%" if r["cover"] is not None else "—",
                    r.get("why") or "—"))
        L.append("")

    L.append("## 全部篇目")
    L.append("")
    L.append("| 篇 | 时长 | 字数 | 静音 | SNR | ratio |")
    L.append("|---|---|---|---|---|---|")
    for r in rows:
        L.append("| `{}` | {:.1f}分 | {} | {:.1f}s | {:.1f}dB | {:.2f} |".format(
            r["rel"], r["dur"] / 60, r["chars"], r["sil"], r["snr"], r["ratio"]))
    if asr_note:
        L.append("")
        L.append("> " + asr_note)

    report = "\n".join(L)
    print("\n" + "=" * 70)
    print(f"  篇数 {len(rows)}  总时长 {total_min/60:.2f} 小时  基准 ratio {base:.2f}")
    print(f"  ① 截断异常 {len(bad_trunc)} 篇")
    print(f"  ② 超长静音 {len(bad_sil)} 篇")
    print(f"  ③ 底噪偏强 {len(bad_snr)} 篇")
    print(f"  ④ 漏字偏低 {len(bad_cover)} 篇" + ("（未开 ASR）" if not args.asr else ""))
    print("=" * 70)

    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"  报告已写入 {args.out}")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=["rel", "dur", "chars", "expect", "ratio", "sil", "sil_at", "snr", "cover"])
            w.writeheader()
            for r in rows:
                # 只写 fieldnames 里有的键：r 里还有 why 这类辅助字段，
                # 直接塞进去 DictWriter 会抛 ValueError
                w.writerow({k: (round(v, 3) if isinstance(v, float) else v)
                            for k, v in r.items() if k in w.fieldnames})
        print(f"  明细已写入 {args.csv}")

    hard = len(bad_trunc) + len(bad_sil) + len(bad_cover)
    if hard:
        print("\n  有硬伤，先别出包。修法：")
        print("   · 截断 → 查 references/03_坑位手册.md 的 P1/P2/P3")
        print("   · 静音 → P4（换种子重做），单篇重跑：FORCE=1 SEED=2027 ONLY=03.01 bash scripts/02_run_book.sh")
        print("   · 漏字 → P4/P17，先降 UNIT_CHARS 再试")
        print("   · 底噪 → 把 config/quality.env 的 DENOISE_MODE 改成 strong，再跑 python scripts/03_export_delivery.py --re-denoise")
        return 1
    if bad_snr:
        # 底噪不阻断出包（stage 2.5 已经用强档重做过一轮），但不能说"全部通过"
        print(f"\n  截断/静音/漏字 三类通过；底噪仍有 {len(bad_snr)} 篇偏强（SNR < "
              f"{args.snr_min:.0f}dB）。可以先出包，也可以把 config/quality.env 的 "
              f"DENOISE_MODE 改成 strong 再重降一遍。")
        print("  偏强的篇：" + "、".join(r["rel"].split("/")[-1] for r in bad_snr[:5])
              + ("…" if len(bad_snr) > 5 else ""))
        return 0
    print("\n  四类检查全部通过，可以出包。")
    return 0


def _has_cuda() -> bool:
    try:
        import torch
        return torch.cuda.is_available()
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    sys.exit(main())
