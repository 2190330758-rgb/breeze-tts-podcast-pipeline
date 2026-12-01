"""长篇文稿批量合成 —— 把 15 分钟播客稿拆句合成后拼接成一个 wav。

为什么不一次性生成整篇：
    Breeze TTS 2 是自回归生成，单次 max_new_tokens 有上限，且长文本中途
    出错会整段报废。按句/按段合成，单句失败只重跑那一句，也方便中断续跑。

用法（Windows 本机 CPU）：
    .venv/Scripts/python.exe batch_tts.py ../breeze-tts-2 \
        --script ../scripts/ep01.txt \
        --instruction "一位三十二岁的男性播客主播，中低音……" \
        --out "E:/桌面/ep01.wav"

用法（Linux / 4090 云主机）：
    python batch_tts.py /root/autodl-tmp/breeze-tts-2 \
        --script ep01.txt --out ep01.wav --device cuda

特点：
    - 按句切分，自动合并过短的句子（默认 12 字以下并入上一句），避免语气断裂
    - 断点续跑：已合成的句子缓存在 cache 目录，重跑时自动跳过
    - 句间插入可调静音（默认 0.35 秒），段间（空行分隔）插入 0.8 秒
    - 简单的响度归一化，避免拼接处忽大忽小
"""
from __future__ import annotations

import argparse
import hashlib
import re
import time
from pathlib import Path

import numpy as np
import soundfile as sf

# ---------------- 标点级停顿 ----------------
# 模型自己也会在标点处停顿，但时长不可控、偏短、且每次不一样。
# 这里改为「把文本按标点切开，标点后插固定长度的静音」，停顿就完全可控。
SENT_PUNCT = set("。！？；!?;…")      # 句末：一定切
MID_PUNCT = set("，、,：:—")            # 句中：攒够长度才切，避免碎片化

PUNCT_PAUSE = {
    "，": 0.20, ",": 0.20,          # 逗号：短气口
    "、": 0.15,                      # 顿号：更短，并列词之间
    "：": 0.28, ":": 0.28,          # 冒号：引出下文
    "；": 0.36, ";": 0.36,          # 分号：并列分句
    "—": 0.42,                      # 破折号
    "。": 0.48, ".": 0.48,          # 句号：完整停顿
    "！": 0.52, "!": 0.52,          # 感叹
    "？": 0.52, "?": 0.52,          # 问句，留出反应时间
    "…": 0.60,                      # 省略号：最长
}

# (正文, 尾标点) 序列；正文不含标点
TOKEN_RE = re.compile(r"([^。！？；：，、,.!?;:…—]+)([。！？；：，、,.!?;:…—]*)")


def normalize_device(device: str | None) -> str:
    """把 "cuda" / "gpu" / "" 归一成 torch 能接受的设备名。

    torch>=2.1 的 torch.cuda.set_device() 只认整数或带序号的 "cuda:N"，
    传裸 "cuda" 会抛 "Expected a torch.device with a specified index"。
    """
    d = (device or "").strip()
    if not d:
        return "cpu"
    low = d.lower()
    if low in {"cuda", "gpu"}:
        return "cuda:0"
    if low == "cpu":
        return "cpu"
    return d


def desktop_dir() -> Path:
    """取用户真实桌面路径（Windows 桌面可能被重定向）。"""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf)
        if buf.value:
            return Path(buf.value)
    except Exception:  # noqa: BLE001 - 非 Windows 或 API 不可用时回退
        pass
    return Path.home() / "Desktop"


def pause_for(punct: str, comma_gap: float, sent_gap: float) -> float:
    """按标点类型返回停顿秒数，未识别的交给句末默认值。"""
    if not punct:
        return sent_gap
    p = punct[-1]
    if p in ("，", ",", "、", "：", ":", "—"):
        return comma_gap
    base = PUNCT_PAUSE.get(p, sent_gap)
    # 用户显式给了 --gap 时，按比例缩放句末类停顿
    return base * (sent_gap / 0.48) if sent_gap != 0.48 else base


def split_script(
    text: str,
    clause_min: int = 14,
    max_chars: int = 60,
    sentence_only: bool = False,
) -> list[list[tuple[str, str]]]:
    """把文稿切成 [[(句子, 尾标点), ...], ...]。

    - 空行 = 段落边界（段间停顿更长）
    - 句末标点（。！？；…）一定切开
    - 逗号类标点只在当前已攒够 clause_min 字时才切，避免把
      "但是，" "所以，" 这种碎片单独送去合成，导致语调发飘
    - sentence_only=True 时逗号完全不切，整句送去合成。朗读类内容必须
      开这个：一句话被切成三四段独立合成，每段都从"开头"重新起调，
      听起来就是上气不接下气、每段像换了个人
    - 返回的文本保留原标点（TTS 需要标点判断语气），
      另带一个尾标点字段，用来决定后面插多长的静音
    """
    if max_chars < 1:
        raise ValueError("max_chars 必须大于 0")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    result: list[list[tuple[str, str]]] = []

    for para in paragraphs:
        if para.startswith("#"):
            continue
        para = re.sub(r"(?<=[A-Za-z0-9])\n(?=[A-Za-z0-9])", " ", para)
        para = para.replace("\n", "")
        tokens = TOKEN_RE.findall(para)

        pieces: list[tuple[str, str]] = []
        buf = ""
        for body, punct in tokens:
            buf += body + punct
            if not punct:
                continue
            last = punct[-1]
            if last in SENT_PUNCT:
                pieces.append((buf.strip(), last))
                buf = ""
            elif (not sentence_only) and last in MID_PUNCT and len(buf) >= clause_min:
                pieces.append((buf.strip(), last))
                buf = ""
        if buf.strip():
            pieces.append((buf.strip(), ""))

        # 优先在标点处切，遇到无标点的长文也保证每个生成单元有上限。
        out: list[tuple[str, str]] = []
        for txt, punct in pieces:
            while len(txt) > max_chars:
                cut = max_chars
                for index in range(max_chars - 1, max_chars // 2 - 1, -1):
                    if txt[index] in MID_PUNCT or txt[index].isspace():
                        cut = index + 1
                        break
                chunk = txt[:cut].strip()
                if chunk:
                    out.append((chunk, chunk[-1] if chunk[-1] in MID_PUNCT else ""))
                txt = txt[cut:]
            if txt.strip():
                out.append((txt.strip(), punct))

        # 过短片段并入前一段，避免"好，"这种碎片单独送去合成导致语调发飘
        merged: list[tuple[str, str]] = []
        for txt, punct in out:
            if not txt:
                continue
            # 极短片段（"又算了。"这种 4 个字）单独送去合成会语调发飘，
            # 并回前一段更连贯；标点沿用短片段自己的
            if merged and len(txt) < 6 and len(merged[-1][0]) + len(txt) <= max_chars:
                prev_txt, prev_punct = merged[-1]
                merged[-1] = (prev_txt + txt, punct or prev_punct)
            else:
                merged.append((txt, punct))

        if merged:
            result.append(merged)

    return result


def merge_units(
    paras: list[list[tuple[str, str]]],
    max_chars: int = 240,
    cross_para: bool = True,
) -> list[list[tuple[str, str]]]:
    """把句子合并成「生成单元」，攒够 max_chars 字才断。

    为什么必须合并：逐句合成时，每句都从"开头"重新起调，句与句之间没有任何
    韵律关联，全靠事后拼静音，听感就是"一句一句念"。整段一次生成，模型自己
    会把段内的停顿、连读、语气延续处理顺，才是"一个人在说话"。

    cross_para=True（默认）：不受自然段限制，上一段没攒够就接着往下攒。
        这一条是 2026-11-15 补的，因为原来的实现按自然段独立合并，而书稿
        段落中位数只有 71 字、最长 200 字，max_chars=400 永远达不到 ——
        等于「每 71 字（约 15 秒）就重新起调一次」，全书 3177 次。听感表现
        为上下语气接不上、每段末尾都像把话收干净了硬刹车。
        cross_para=False 退回旧行为（按段独立），做 A/B 对比时用。

    超过 max_chars 的部分按句子边界切开，不切半句；max_chars<=0 表示不合并。
    """
    if max_chars <= 0:
        return paras
    groups = (
        [[s for para in paras for s in para]] if cross_para else paras
    )
    out: list[list[tuple[str, str]]] = []
    for group in groups:
        buf, punct = "", ""
        for sent, p in group:
            sep = " " if buf and buf[-1].isascii() and sent[0].isascii() else ""
            if buf and len(buf) + len(sep) + len(sent) > max_chars:
                out.append([(buf, punct)])
                buf, sep = "", ""
            buf += sep + sent
            punct = p
        if buf:
            out.append([(buf, punct or "。")])
    return out


def trim_edges(
    wav: np.ndarray,
    sample_rate: int,
    head_keep: float = 0.02,
    tail_keep: float = 0.10,
    thresh: float = 0.02,
) -> np.ndarray:
    """把片段首尾的静音裁到固定长度。

    模型每句自带 0.01~0.25s 不等的首尾静音，若不清掉，我们插的停顿
    就被它盖住：逗号想给 0.2s，实际听成 0.5s，句号和逗号听不出区别。
    裁成固定值后再插静音，停顿才真正由代码控制。
    """
    if len(wav) == 0:
        return wav
    win = max(1, int(sample_rate * 0.01))
    m = len(wav) // win * win
    if m < win * 3:
        return wav
    rms = np.sqrt(np.mean(wav[:m].reshape(-1, win) ** 2, axis=1))
    peak = float(rms.max())
    if peak <= 0:
        return wav
    voiced = np.where(rms > peak * thresh)[0]
    if len(voiced) == 0:
        return wav

    head_need = int(sample_rate * head_keep)
    tail_need = int(sample_rate * tail_keep)
    # 起点尽量早、终点尽量晚，只裁掉超出 head_keep/tail_keep 的静音
    start = max(0, voiced[0] * win - head_need)
    end = min(len(wav), (voiced[-1] + 1) * win + tail_need)
    return wav[start:end]


def main() -> None:
    ap = argparse.ArgumentParser(description="长文稿批量 TTS 合成")
    ap.add_argument("model", type=Path, help="模型目录")
    ap.add_argument("--script", type=Path, required=True, help="txt/md 文稿")
    ap.add_argument("--instruction", default=None, help="音色描述（声音设计模式）")
    ap.add_argument("--ref-audio", type=Path, default=None, help="参考音频（音色克隆模式）")
    ap.add_argument("--ref-text", default=None)
    ap.add_argument("--out", type=Path, default=None, help="输出 wav；不填则按 --output-desktop 规则生成")
    ap.add_argument("--output-desktop", action="store_true", help="输出到桌面，自动命名 BreezePaodcast_时间戳.wav")
    ap.add_argument("--open", action="store_true", help="生成完成后自动播放")
    ap.add_argument("--cache", type=Path, default=None, help="分句缓存目录，默认输出旁 cache/")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--attn", default="auto",
                    choices=["auto", "eager", "sdpa", "flash_attention_2"],
                    help="注意力实现。GPU 上用 sdpa 或 flash_attention_2 明显更快；CPU 只能用 eager")
    ap.add_argument("--cfg-scale", type=float, default=2.0,
                    help="指令遵循强度。CPU 建议 1（快），GPU 建议 4（语气更准）")
    ap.add_argument("--max-new-tokens", type=int, default=0,
                    help="每句音频 token 上限。0=按该句字数自动估算（推荐），手动给太大会产生多余内容")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--gap", type=float, default=0.48,
                    help="句末（。/？/！）后的停顿秒数")
    ap.add_argument("--comma-gap", type=float, default=0.20,
                    help="逗号后的停顿秒数，比句号短一半左右")
    ap.add_argument("--para-gap", type=float, default=0.85, help="段间静音秒数")
    ap.add_argument("--head-keep", type=float, default=0.02,
                    help="每片段首部保留的静音秒数（其余裁掉，保证停顿可控）")
    ap.add_argument("--tail-keep", type=float, default=0.10,
                    help="每片段尾部保留的静音秒数（其余裁掉）")
    ap.add_argument("--no-trim", action="store_true", help="关闭片段首尾静音裁剪")
    ap.add_argument("--min-chars", type=int, default=10,
                    help="逗号处切分的最小片段长度，太短不切（避免碎片化）")
    ap.add_argument("--max-chars", type=int, default=60)
    ap.add_argument("--no-normalize", action="store_true", help="关闭响度归一化")
    args = ap.parse_args()

    if args.out is None:
        out_dir = desktop_dir() if args.output_desktop else Path(".")
        args.out = out_dir / f"BreezePodcast_{time.strftime('%Y%m%d_%H%M%S')}.wav"

    text = args.script.read_text(encoding="utf-8")
    paras = split_script(text, args.min_chars, args.max_chars)
    total = sum(len(p) for p in paras)
    if total == 0:
        raise SystemExit("文稿为空或全部被当成标题跳过")

    est_chars = sum(len(s) for p in paras for s in p)
    print(f"共 {len(paras)} 段 / {total} 句 / {est_chars} 字，"
          f"预计音频约 {est_chars / 4.3 / 60:.1f} 分钟", flush=True)

    cache_dir = args.cache or (args.out.parent / "cache")
    cache_dir.mkdir(parents=True, exist_ok=True)

    args.device = normalize_device(args.device)
    print(f"[1/3] 加载模型 (device={args.device}) ...", flush=True)
    t0 = time.time()
    if args.attn == "auto":
        attn = "sdpa" if str(args.device).startswith("cuda") else "eager"
    else:
        attn = args.attn
    print(f"      attn_implementation={attn}", flush=True)
    from breeze_infer.runtime import (
        load_runtime,
        set_all_seeds,
        update_generation_config_for_breeze,
    )
    from breeze_infer.templates import get_template, prepare_inputs, select_template_name

    tokenizer, model, audio_tokenizer = load_runtime(
        args.model, device=args.device, attn_implementation=attn
    )
    update_generation_config_for_breeze(model)
    sample_rate = int(model.config.codec_config.sampling_rate)
    print(f"      加载完成 {time.time() - t0:.1f}s，采样率 {sample_rate}", flush=True)

    def synth(sentence: str) -> np.ndarray:
        key = hashlib.md5(
            f"{sentence}|{args.instruction}|{args.cfg_scale}|{args.seed}".encode()
        ).hexdigest()[:16]
        cache_file = cache_dir / f"{key}.wav"
        if cache_file.exists():
            data, _ = sf.read(cache_file, dtype="float32")
            print(f"      [缓存] {sentence[:18]}...", flush=True)
            return np.asarray(data, dtype=np.float32).squeeze()

        request = {"id": key, "text": sentence, "speaker": "S0"}
        if args.instruction:
            request["instruction"] = args.instruction.strip()
        if args.ref_audio is not None:
            request["ref_audio_path"] = str(args.ref_audio)
            request["ref_text"] = args.ref_text.strip()

        template = get_template(select_template_name(request))
        set_all_seeds(args.seed)
        inputs = prepare_inputs(
            tokenizer, audio_tokenizer, model, [request], template,
            guidance_scale=args.cfg_scale,
            guidance_scale_ref=None,
            guidance_scale_ins=None,
        )
        if args.max_new_tokens > 0:
            mt = args.max_new_tokens
        else:
            mt = max(40, min(int(len(sentence) * 3.0) + 20, 1500))
        audio = model.generate(
            **inputs, output_audio=True, audio_tokenizer=audio_tokenizer,
            repetition_penalty=1.1, max_new_tokens=mt, do_sample=True,
        )
        wav = audio[0] if isinstance(audio, (list, tuple)) else audio
        wav = np.asarray(wav, dtype=np.float32).squeeze()
        part = cache_file.with_suffix(".part")
        sf.write(part, wav, sample_rate, format="WAV")
        part.replace(cache_file)
        print(f"      [新生成] {sentence[:18]}...  {len(wav) / sample_rate:.1f}s", flush=True)
        return wav

    print("[2/3] 逐句合成 ...", flush=True)
    t_gen = time.time()
    chunks: list[np.ndarray] = []
    done = 0
    for pi, para in enumerate(paras):
        last_i = len(para) - 1
        for si, (sent, punct) in enumerate(para):
            done += 1
            print(f"  {done}/{total} ({pi + 1}-{si + 1})", flush=True)
            chunks.append(synth(sent))
            if not args.no_trim:
                chunks[-1] = trim_edges(
                    chunks[-1], sample_rate,
                    head_keep=args.head_keep, tail_keep=args.tail_keep,
                )
            if si == last_i:
                # 段内最后一句：后面的停顿交给段间静音处理
                continue
            gap = pause_for(punct, args.comma_gap, args.gap)
            chunks.append(np.zeros(int(sample_rate * gap), dtype=np.float32))
        if pi != len(paras) - 1:
            chunks.append(np.zeros(int(sample_rate * args.para_gap), dtype=np.float32))

    audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)

    if not args.no_normalize and len(audio) > 0:
        peak = float(np.abs(audio).max())
        if peak > 0:
            audio = audio * (0.89 / peak)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, audio.astype(np.float32), sample_rate)

    dur = len(audio) / sample_rate
    gen = time.time() - t_gen
    print(f"[3/3] 完成：{args.out}")
    print(f"OUTPATH={args.out.resolve()}")
    print(f"      音频 {dur / 60:.2f} 分钟（{dur:.0f}s），合成耗时 {gen / 60:.1f} 分钟，"
          f"RTF={gen / max(dur, 1e-6):.2f}")

    if args.open:
        try:
            import os as _os

            _os.startfile(str(args.out))
        except Exception:  # noqa: BLE001 - 播放失败不影响产物
            pass


if __name__ == "__main__":
    main()
