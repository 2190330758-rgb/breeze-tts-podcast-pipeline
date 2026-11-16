#!/usr/bin/env python
"""音色设计器 —— 先生成 5~10 秒试听小样，让用户听到"最终会是什么样"。

为什么要有这一步
    以前是把一套语气写死在配置里，用户只能接受或自己改代码。
    现在反过来：先问清用途和偏好 → 生成几段短 demo → 用户听 → 说"再沉一点/慢一点"
    → 重出 → 直到满意 → 把满意的那段固化成锚点。
    关键：**demo 的生成参数与后面全量完全一致**（同 instruction、同温度、同模板），
    所以 demo 听起来什么样，成品就是什么样。

三种路径
    describe  纯文字描述音色（不提供参考音频），适合"我想要个什么样的声音"
    mimic     模仿用户给的一段样例音频，适合"我想像这个人的感觉"
    refine    已有锚点，只想微调语气，适合"音色对了，说话再放松点"

用法
    # 文字描述，出 3 个候选，每个约 8 秒
    python scripts/10_voice_design.py --model ../breeze-tts-2 \
        --mode describe --desc "年轻女声，中低音，语速偏快，温和不甜腻" --count 3

    # 模仿样例
    python scripts/10_voice_design.py --model ../breeze-tts-2 \
        --mode mimic --sample ../voice/sample.wav \
        --sample-text "样例音频里念的那段原文" --count 3

    # 已有锚点微调
    python scripts/10_voice_design.py --model ../breeze-tts-2 \
        --mode refine --tone "别太用力，像在跟同事聊天"

    # 用你自己文稿的一小段当 demo 文本（推荐：能判断这声音讲你的内容合不合适）
    python scripts/10_voice_design.py ... --from-md ../manuscript/第01章_xxx/01_yyy.txt
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

# 通用 demo 文本：有逗号也有句号，能听出停顿习惯；内容是平常说话的口气
DEFAULT_TEXT = (
    "这个功能上线之后，用的数据比我们想的好一点，但也有个问题一直没解决。"
    "我先说说当时是怎么判断的，再说说后来为什么改了方向。"
)


def pick_text_by_seconds(text: str, seconds: float) -> str:
    """把文本截到大约 seconds 秒能读完的长度（中文约 4.2 字/秒），并尽量停在句号上。"""
    target = max(12, int(seconds * 4.2))
    if len(text) <= target:
        return text
    cut = text[: int(target * 1.35)]
    # 优先停在句号/问号/感叹号
    for p in ("。", "？", "！"):
        idx = cut.rfind(p)
        if idx >= target * 0.6:
            return cut[: idx + 1]
    for p in ("，", "、", "；"):
        idx = cut.rfind(p)
        if idx >= target * 0.6:
            return cut[: idx + 1]
    return cut[:target]


def md5_8(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()[:8]


def main() -> int:
    ap = argparse.ArgumentParser(description="生成音色试听小样（5~10 秒）")
    ap.add_argument("--model", type=Path, required=True, help="模型目录，如 ../breeze-tts-2")
    ap.add_argument("--upstream", type=Path, default=Path("../breeze-tts"),
                    help="上游代码目录（用于 import breeze_infer）")
    ap.add_argument("--out", type=Path, default=Path("../voice/candidates"),
                    help="候选输出根目录，会自动建时间戳子目录")
    ap.add_argument("--mode", choices=["describe", "mimic", "refine"], default="describe")
    ap.add_argument("--desc", default="", help="音色描述（describe 模式必填）")
    ap.add_argument("--desc-set", default="",
                    help='多个方向的描述，用 | 分隔，每个候选一个。'
                         '例："女声中低音,语速偏快|女声清亮,语速正常|女声低沉,语速稍慢"。'
                         '给了它就不看 --desc，这样才能真正比较"薄/厚/沉"')
    ap.add_argument("--tone", default="", help="语气/情绪，叠加在音色描述之后")
    ap.add_argument("--sample", type=Path, default=None, help="mimic 模式的样例音频")
    ap.add_argument("--sample-text", default="", help="mimic 模式样例音频里念的原文")
    ap.add_argument("--ref", type=Path, default=Path("../voice/ref.wav"),
                    help="refine 模式的现有锚点")
    ap.add_argument("--ref-text", default="", help="refine 模式的锚点文本（留空读同名 .txt）")
    ap.add_argument("--text", default="", help="自定义 demo 文本")
    ap.add_argument("--from-md", type=Path, default=None, help="从这篇文稿取开头当 demo 文本")
    ap.add_argument("--seconds", type=float, default=8.0, help="每个 demo 的目标时长（5~10 秒）")
    ap.add_argument("--count", type=int, default=3, help="出几个候选")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--top-p", type=float, default=0.9)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--attn", default="sdpa")
    args = ap.parse_args()

    if args.seconds < 3 or args.seconds > 20:
        print("! --seconds 建议 5~10；超出 3~20 会给模型过多或过少的生成空间")
    descs = [d.strip() for d in args.desc_set.split("|") if d.strip()]
    if args.mode == "describe" and not descs and not args.desc.strip():
        raise SystemExit("! describe 模式需要 --desc 或 --desc-set（音色描述）")
    if args.mode == "mimic":
        if not args.sample or not Path(args.sample).exists():
            raise SystemExit("! mimic 模式需要 --sample 指向一段 5~20 秒的干净人声")
        if not args.sample_text.strip():
            raise SystemExit("! mimic 模式需要 --sample-text：样例音频里念的原文，一字不差")

    upstream = Path(args.upstream).resolve()
    if not (upstream / "breeze_infer").exists():
        raise SystemExit(f"! 找不到上游代码：{upstream}/breeze_infer\n"
                         f"  先用 scripts/00_setup_autodl.sh 装好上游，或用 --upstream 指定路径")
    sys.path.insert(0, str(upstream))

    from breeze_infer.runtime import (
        load_runtime,
        set_all_seeds,
        update_generation_config_for_breeze,
    )
    from breeze_infer.templates import get_template, prepare_inputs, select_template_name

    model_dir = Path(args.model).resolve()
    if not model_dir.exists():
        raise SystemExit(f"! 模型目录不存在：{model_dir}")

    # ---------- 1. 定 demo 文本 ----------
    if args.text.strip():
        text = args.text.strip()
    elif args.from_md:
        raw = Path(args.from_md).read_text(encoding="utf-8")
        text = re.sub(r"^#.*$", "", raw, flags=re.M).strip()
        text = re.sub(r"\s+", "", text)
    else:
        text = DEFAULT_TEXT
    text = pick_text_by_seconds(text, args.seconds)

    # ---------- 2. 定 instruction 与参考音频 ----------
    instruction = args.desc.strip()
    ref_audio: Path | None = None
    ref_text: str | None = None

    if args.mode == "mimic":
        ref_audio, ref_text = Path(args.sample).resolve(), args.sample_text.strip()
    elif args.mode == "refine":
        ref_audio = Path(args.ref).resolve()
        if not ref_audio.exists():
            raise SystemExit(f"! refine 模式找不到锚点：{ref_audio}")
        ref_text = args.ref_text.strip() or ref_audio.with_suffix(".txt").read_text(encoding="utf-8").strip()
    # describe 模式：无参考音频，纯靠 instruction
    if args.tone.strip():
        instruction = (instruction + "，" + args.tone.strip()).strip("，")

    # ---------- 3. 输出目录 ----------
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out) / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 4. 加载模型 ----------
    dev = args.device if (args.device != "cuda" or torch.cuda.is_available()) else "cpu"
    print(f"[加载] device={dev}  model={model_dir}")
    if dev == "cpu":
        print("! 没有 GPU，CPU 生成一段 8 秒要几分钟。只建议用来验证流程是否通。")
    t0 = time.time()
    tokenizer, model, audio_tokenizer = load_runtime(model_dir, device=dev, attn_implementation=args.attn)
    update_generation_config_for_breeze(model)
    sr = int(model.config.codec_config.sampling_rate)
    print(f"[加载] 完成 {time.time() - t0:.1f}s  采样率 {sr}\n")

    print("=" * 66)
    print(f"  模式      : {args.mode}")
    if instruction:
        print(f"  音色/语气 : {instruction}")
    if ref_audio:
        print(f"  参考音频  : {ref_audio}（{len(ref_text)} 字文本）")
    print(f"  demo 文本 : {len(text)} 字，约 {len(text) / 4.2:.1f} 秒")
    print(f"  文本内容  : {text}")
    print(f"  温度      : {args.temperature}（这个值会写进 session.env，全量时保持一致）")
    print(f"  候选数    : {args.count}")
    print("=" * 66 + "\n")

    mt = max(120, min(int(len(text) * 4.5) + 120, 3000))
    made = []
    used = []
    for i in range(1, args.count + 1):
        seed = args.seed + i * 131
        # 多方向：每个候选用 --desc-set 里对应的那条，否则都用同一条描述
        if descs:
            base = descs[(i - 1) % len(descs)]
            this_instr = (base + "，" + args.tone.strip()).strip("，") if args.tone.strip() else base
        else:
            this_instr = instruction
        cand_desc = descs[(i - 1) % len(descs)] if descs else args.desc.strip()
        used.append({"id": f"c{i:02d}", "desc": cand_desc,
                     "tone": args.tone.strip(), "instruction": this_instr})
        if descs:
            print(f"  c{i:02d} 方向：{this_instr}")
        request = {
            "id": f"c{i:02d}",
            "text": text,
            "speaker": "S0",
            "instruction": this_instr,
            "ref_audio_path": str(ref_audio) if ref_audio else None,
            "ref_text": ref_text,
        }
        template = get_template(select_template_name(request))
        set_all_seeds(seed)
        inputs = prepare_inputs(
            tokenizer, audio_tokenizer, model, [request], template,
            guidance_scale=1.0, guidance_scale_ref=None, guidance_scale_ins=None,
        )
        t1 = time.time()
        out = model.generate(
            **inputs, output_audio=True, audio_tokenizer=audio_tokenizer,
            repetition_penalty=1.1, max_new_tokens=mt, do_sample=True,
            temperature=args.temperature, top_p=args.top_p,
        )
        wav = out[0] if isinstance(out, (list, tuple)) else out
        wav = np.asarray(wav, dtype=np.float32).squeeze()
        # 首尾静音必须裁：留着会让模型以为"开口前先停半秒"
        from batch_tts import trim_edges
        wav = trim_edges(wav, sr, head_keep=0.02, tail_keep=0.08)

        w = out_dir / f"c{i:02d}.wav"
        sf.write(str(w), wav, sr, format="WAV")
        w.with_suffix(".txt").write_text(text, encoding="utf-8")
        made.append(w)
        print(f"  c{i:02d}.wav  {len(wav) / sr:5.1f}s  seed={seed}  "
              f"md5={md5_8(w)}  耗时 {time.time() - t1:.1f}s")

    # 记录每个候选对应的描述，固化时按"用户选中的那个"写回 session.env
    meta = {"mode": args.mode, "temperature": args.temperature,
            "text": text, "candidates": used, "created": stamp}
    (out_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 66)
    print(f"候选在：{out_dir}")
    print("在文件树里双击试听（或下载听）。听的时候按这六项判断：")
    print("  1 音色厚薄   2 年龄感   3 语速   4 情绪（有没有笑意/紧绷）")
    print("  5 口音与吐字 6 像不像 AI（有没有播音腔）")
    print()
    print("觉得都不对，就这么说（AI 会照这个改指令重出）：")
    print("  「第 2 个方向对，再沉一点、慢一点，别那么甜」")
    print("  「都太像配音了，要更随意，像跟人聊天」")
    print("  「音色可以，但我要它是男声、中低音」")
    print()
    # 真的写进 config/session.env —— 否则全量用的是别的值，demo 白做
    proj = Path(__file__).resolve().parent.parent
    sess = proj / "config" / "session.env"
    if not sess.exists():
        ex = proj / "config" / "session.env.example"
        if ex.exists():
            sess.write_text(ex.read_text(encoding="utf-8"), encoding="utf-8")
    if sess.exists():
        kv = {"TEMP": str(args.temperature), "VOICE_SOURCE": args.mode}
        if not descs:
            # 单方向：直接写；多方向时由 11_anchor_freeze.sh 按选中的候选写，
            # 否则选了 c02 却把 c01 的描述写进去，音色方向会被拉错
            kv["VOICE_DESC"] = args.desc.strip()
            if args.tone.strip():
                kv["TONE"] = args.tone.strip()
        lines = sess.read_text(encoding="utf-8").splitlines()
        for k, v in kv.items():
            new = f'{k}="{v}"'
            pat = re.compile(rf"^{k}=.*$")
            for i, ln in enumerate(lines):
                if pat.match(ln):
                    lines[i] = new
                    break
            else:
                lines.append(new)
        sess.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # 多方向（--desc-set）时 descs 非空、kv 里没有 VOICE_DESC，
        # 直接取 kv['VOICE_DESC'] 会 KeyError，demo 明明跑完了却报失败。
        if "VOICE_DESC" in kv:
            print(f"已写入 {sess.relative_to(proj)}：TEMP={kv['TEMP']}，"
                  f"VOICE_DESC=「{kv['VOICE_DESC'][:30]}…」")
        else:
            print(f"已写入 {sess.relative_to(proj)}：TEMP={kv['TEMP']}")
            print("  音色描述暂不写回——多方向候选时按你选中的那个定（下一步固化会写）")

    print("选定了就跑固化（把这段变成正式锚点，并验证自举后音色没漂）：")
    print(f"  bash scripts/11_anchor_freeze.sh {out_dir}/c02.wav")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
