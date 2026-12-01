"""整本书一次性批量合成 —— 扫描文稿目录树，逐篇生成 wav。

与 batch_tts.py 的区别：
    batch_tts.py 一次只处理一篇，每次都要重新加载 7GB 模型（GPU 上约 25 秒）；
    本脚本只加载一次模型，然后顺序跑完整本书，66 篇能省下半小时左右的重复加载。

目录约定（源）：
    正式文稿/
      第01章_互联网的产品与运营入门_v1.0/
        01_产品与运营怎样解决问题.txt
        02_怎样看懂岗位和练习基本功.txt
      第02章_工作方法_20260909_v1.0/
        02.01_用户说要一个功能_怎样找到真实需求.txt
    → 只认 *.txt，说明文件（.md）自动忽略

输出结构：
    audio/
      第01章_互联网的产品与运营入门/
        01_产品与运营怎样解决问题.wav
      第02章_工作方法/
        02.01_用户说要一个功能_怎样找到真实需求.wav
      _cache/            分句缓存，断点续跑靠它
      _progress.log      每篇一行记录，可随时查看进度

用法：
    # 先看计划，不跑
    python make_book.py ../breeze-tts-2 --src /root/autodl-tmp/book/正式文稿 \
        --out /root/autodl-tmp/book/audio --dry-run

    # 只跑第 1 章（先验证语气和速度）
    python make_book.py ../breeze-tts-2 --src ... --out ... --chapter 1

    # 只跑某一篇
    python make_book.py ../breeze-tts-2 --src ... --out ... --only 01.01

    # 全书（放后台跑，关浏览器也不会停）
    nohup python make_book.py ../breeze-tts-2 --src ... --out ... \
        --device cuda --cfg-scale 1 > run.log 2>&1 &
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from batch_tts import merge_units, normalize_device, pause_for, split_script, trim_edges
from manuscripts import discover, select_episodes

# 参考音色目录：固定跟着脚本走（脚本在 <根>/breeze-tts/，音色就在 <根>/voice/）。
# 不能用 ../ 相对 cwd —— 换个目录运行就会算到别处，白跑一遍还找不到文件。
ROOT_DIR = Path(__file__).resolve().parent.parent
VOICE_DIR = ROOT_DIR / "voice"

# 中性兜底：不带性别、年龄、情绪倾向。
# 真正的音色描述由 session.env 的 VOICE_DESC 在阶段 3（音色设计）得出，
# run.sh 会通过 --instruction 传进来。原来这里写的是"三十岁左右的男性……带一点笑意"，
# 用户选女声时锚点与指令会冲突，成品既不像男也不像女。
DEFAULT_VOICE = "自然平稳的中等音色，吐字清楚，不要播音腔，不要刻意强调。"

# ---------------- 片头 / 片尾 ----------------
# 文案由 session.env 的 INTRO_LINE / OUTRO_NEXT / OUTRO_END 提供（支持 {title} {next_q}）。
# 三者的语义统一为：
#   未设置该环境变量 / 设成空串  → 都不念（默认就是不出片头片尾）
#   设了非空文案                → 照文案念，{title} {next_q} 会被替换
# 为什么默认改成"不念"：原来这里写死"这里是产品和运营那些事""路上这十几分钟"，
# 换个人用、或每集只有 8 分钟时，片头会念错节目名和错误时长；而且文档写的是
# "不填就不念"，与代码行为正好相反，空白执行者会据此判断错。
_INTRO_DEFAULT = ""
# 想用一套固定措辞的话，把下面这句粘进 config/session.env 的 INTRO_LINE 里，
# 再把节目名换成你自己的（注意只有 {title} {next_q} 两个占位符会被替换）：
#   "路上这十几分钟，让我们聊聊。这里是你的节目名。这一节我们聊：{title}。"
_INTRO_EXAMPLE = (
    "路上这十几分钟，让我们聊聊。"
    "这里是你的节目名。这一节我们聊：{title}。"
)

_env_intro = os.environ.get("INTRO_LINE")
INTRO_LINE = _INTRO_DEFAULT if _env_intro is None else _env_intro

INTRO_VARIANTS = [INTRO_LINE] if INTRO_LINE else []

# 片尾：不复述"下一节我们聊某某"，而是先收住本节，再用一个问句把下一节勾出来。
# {title}=本节标题，{next_q}=下一节标题改写的问句
_OUTRO_NEXT_DEFAULT = ""
_OUTRO_END_DEFAULT = ""
_OUTRO_EXAMPLE = (
    "这一节，我们聊的是{title}。{next_q}"
    "这个问题，我们下期接着聊。"
)
_env_on = os.environ.get("OUTRO_NEXT")
_env_oe = os.environ.get("OUTRO_END")
OUTRO_NEXT = _OUTRO_NEXT_DEFAULT if _env_on is None else _env_on
OUTRO_END = _OUTRO_END_DEFAULT if _env_oe is None else _env_oe

# 原本就是问句的标题，加个"呢"就有问句语调
WH_WORDS = ("怎样", "怎么", "如何", "为什么", "什么", "哪些", "哪里", "哪", "多少", "谁")
AB_NOT = re.compile(r"(赚不赚|是不是|能不能|要不要|有没有|会不会|值不值|对不对)")

# 段落级局部语气标记：段首写 【语气：放缓一点，像在回忆】 或 [语气: ...]
# 会自动剥离标记（不念出来），并将该段的 instruction 临时切换为 base_instr + 该局部语气
TONE_TAG_RE = re.compile(r"^\s*[【\[](?:语气|情绪)[：:]\s*([^】\]]+)[】\]]\s*")


def split_body_with_tone(
    text: str,
    min_chars: int,
    max_chars: int,
    sentence_only: bool,
    unit: str,
    unit_chars: int,
    cross_para: bool,
    base_instr: str,
    default_instr: str,
) -> list[tuple[list[tuple[str, str]], str]]:
    """按段落解析可选的 【语气：...】 标记，返回 [(单元句列表, 该单元instruction), ...]。

    无标记的连续自然段照常跨段合并（保持 240 字连贯度）；
    带 【语气：...】 的自然段剥离标记后单独成组，不与前后普通段混拼。
    """
    raw_paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    groups: list[tuple[str | None, list[str]]] = []
    for rp in raw_paras:
        if rp.startswith("#"):
            continue
        m = TONE_TAG_RE.match(rp)
        if m:
            local_tone = m.group(1).strip()
            clean_p = rp[m.end():].strip()
            if not clean_p:
                continue
            groups.append((local_tone, [clean_p]))
        else:
            if groups and groups[-1][0] is None:
                groups[-1][1].append(rp)
            else:
                groups.append((None, [rp]))

    out: list[tuple[list[tuple[str, str]], str]] = []
    for local_tone, p_list in groups:
        block_text = "\n\n".join(p_list)
        sub_paras = split_script(block_text, min_chars, max_chars, sentence_only=sentence_only)
        if unit == "para":
            sub_paras = merge_units(sub_paras, unit_chars, cross_para)
        ins = (
            (base_instr + "，" + local_tone).strip("，")
            if local_tone
            else default_instr
        )
        for sp in sub_paras:
            out.append((sp, ins))
    return out


def spoken_title(title: str) -> str:
    """把文件名里的标题转成适合朗读的形式。

    02_用户说要一个功能_怎样找到真实需求 -> 用户说要一个功能，怎样找到真实需求
    """
    s = title.replace("_", "，").replace("-", "，")
    s = re.sub(r"[，,、]{2,}", "，", s)
    return s.strip("，。！？ ")


def question_from_title(title: str) -> str:
    """把下一节标题改写成一句口语化的问句，用来做片尾勾子。

    怎样看懂岗位和练习基本功   -> 怎样看懂岗位和练习基本功呢？
    把业务指标读成用户经历     -> 把业务指标读成用户经历，具体该怎么做呢？
    """
    s = spoken_title(title).rstrip("。！？")
    if not s:
        return "下一节，我们接着往下聊呢？"
    # 整句带疑问词的，加个"呢"就有问句语调，不动词序
    if any(w in s for w in WH_WORDS) or AB_NOT.search(s):
        return f"{s}呢？"
    # 陈述型标题：改成"这件事该怎么做"
    return f"{s}，具体该怎么做呢？"



def text_stats(path: Path) -> tuple[str, int]:
    raw = path.read_bytes()
    try:
        t = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        t = raw.decode("gbk", errors="replace")
        print(f"    !! {path.name} 不是 UTF-8，已按 GBK 兜底读取（可能有个别乱码）")
    t_clean = re.sub(r"(?m)^\s*[【\[](?:语气|情绪)[：:][^】\]]+[】\]]\s*", "", t)
    cn = len(re.findall(r"[\u4e00-\u9fff]", t_clean))
    return t, cn


def wav_ok(path: Path, min_seconds: float) -> bool:
    if not path.is_file():
        return False
    try:
        info = sf.info(str(path))
        return info.frames > 0 and info.frames / info.samplerate >= min_seconds
    except Exception:  # noqa: BLE001
        return False


def load_voice_ref(
    voice_dir: Path, ref_audio: Path | None, ref_text: str | None
) -> tuple[Path | None, str | None, str]:
    """找参考音色，返回 (wav 路径, 配套文字, 指纹)。

    make_book.py 和 demo_voice.py 共用这一处，避免两边各写一份再慢慢跑偏。
    找不到时只警告、不退出：退回纯文字描述，音色会逐句漂，但任务能跑完。
    """
    ra = Path(ref_audio) if ref_audio else (Path(voice_dir) / "ref.wav")
    if not ra.exists():
        if ref_audio:
            raise SystemExit(f"指定的参考音频不存在：{ra}")
        print(f"[音色] 未找到 {ra} —— 退回纯文字描述，音色会逐句漂移")
        print("        要锚定音色，请按语音参考指南准备 ref.wav 和同名 ref.txt\n")
        return None, None, "noref"

    rt = ref_text
    if rt is None:
        txt = ra.with_suffix(".txt")
        if txt.exists():
            rt = txt.read_text(encoding="utf-8-sig").strip()
    if not rt:
        raise SystemExit(
            f"找到参考音频 {ra}，但没有配套文字。\n"
            f"请把这段录音说的内容写进 {ra.with_suffix('.txt')}，"
            f"或用 --ref-text \"...\" 指定。"
        )
    tag = hashlib.md5(ra.read_bytes()).hexdigest()[:8]
    try:
        dur = sf.info(str(ra)).duration
    except Exception:  # noqa: BLE001
        dur = 0.0
    print(f"[音色] 参考音频 {ra}  {dur:.1f}s  文字 {len(rt)} 字  锚点 {tag}\n")
    return ra, rt, tag


def main() -> None:
    ap = argparse.ArgumentParser(description="整本书批量合成")
    ap.add_argument("model", type=Path, help="模型目录")
    ap.add_argument("--src", type=Path, required=True, help="正式文稿根目录")
    ap.add_argument("--out", type=Path, required=True, help="音频输出根目录")
    ap.add_argument("--instruction", default=DEFAULT_VOICE, help="音色描述")
    ap.add_argument("--tone", default="",
                    help="在默认音色描述后追加一句语气微调，"
                         "如「说话时收一点，像在认真讲一件事，但别念稿」")
    ap.add_argument("--intro-tone", default="",
                    help="片头/片尾单独的语气微调（不叠加 --tone）。"
                         "开场想更有精神就单独给这一句，正文保持平实")
    ap.add_argument("--gap-jitter", type=float, default=0.07,
                    help="句间停顿的随机抖动秒数（默认 0.07）。"
                         "人说话不会每句都停得一样长，全均匀听着就像机器")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--attn", default="auto",
                    choices=["auto", "eager", "sdpa", "flash_attention_2"])
    ap.add_argument("--cfg-scale", type=float, default=1.0,
                    help="GPU 上 1 最稳最快；1.5 语气更贴但约 1.7 倍耗时")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--gap", type=float, default=0.48, help="句末（。/？/！）后停顿秒")
    ap.add_argument("--comma-gap", type=float, default=0.20, help="逗号后停顿秒")
    ap.add_argument("--para-gap", type=float, default=0.80, help="段间静音秒")
    ap.add_argument("--min-chars", type=int, default=10,
                    help="逗号切分门槛（--split-clause 时才生效）")
    ap.add_argument("--max-chars", type=int, default=80,
                    help="单句上限字数，超长句才在逗号处兜底切开")
    ap.add_argument("--head-keep", type=float, default=0.02, help="片段首部保留静音秒数")
    ap.add_argument("--tail-keep", type=float, default=0.10, help="片段尾部保留静音秒数")
    ap.add_argument("--no-trim", action="store_true", help="关闭片段首尾静音裁剪")
    ap.add_argument("--batch", type=int, default=4,
                    help="每批合成几句（显存不够会自动下调）。1=逐句，GPU 空转时可调到 4~12")
    ap.add_argument("--max-silence", type=float, default=2.5,
                    help="单个单元内允许的最长静音秒数，超过判定生成失败并重做（默认 2.5）。"
                         "模型偶尔会在一句话中间吐出一大段静音，时长完全正常，"
                         "只查时长永远发现不了，必须单独查能量")
    # ---- 音色锚定：给模型一段参考音频，每句都照着这个声音读 ----
    ap.add_argument("--ref-audio", type=Path, default=None,
                    help="参考音色 wav（默认自动找 <根>/voice/ref.wav）")
    ap.add_argument("--ref-text", default=None,
                    help="参考音频对应的文字（默认自动找 <根>/voice/ref.txt）")
    ap.add_argument("--voice-dir", type=Path, default=VOICE_DIR,
                    help=f"参考音色目录（默认 {VOICE_DIR}）")
    ap.add_argument("--no-ref", action="store_true", help="不用参考音频，退回纯文字描述音色")
    ap.add_argument("--temperature", type=float, default=0.7, help="采样温度，越小越稳")
    ap.add_argument("--top-p", type=float, default=0.9, help="核采样阈值")
    # ---- 双分支 CFG：把「音色」和「咬字/语气」拆成两个独立强度 ----
    # 公式：logits = uncond + cfg_ref*(ref-uncond) + cfg_ins*(ins-uncond)
    #   cfg_ref 高 → 更像参考音频（音色+它的咬字习惯都在内）
    #   cfg_ins 高 → 更听 instruction 的话（吐字清楚、别含糊）
    # 两个都不给 = 关闭（默认，等于现在的纯条件生成）
    ap.add_argument("--cfg-ref", type=float, default=None,
                    help="参考音频分支强度（双CFG）。默认关闭；1.0≈只靠 ref，"
                         "1.3~1.6 音色更贴但会把 ref 的含糊一起放大")
    ap.add_argument("--cfg-ins", type=float, default=None,
                    help="指令分支强度（双CFG）。要「更清楚」就提这个，"
                         "1.5~2.0 有效；太高会变生硬。与 --cfg-ref 必须同时给")
    ap.add_argument("--rep-penalty", type=float, default=1.1,
                    help="重复惩罚。语音 token 天然大量重复，1.1 有时会让咬字发散，"
                         "含糊时可试 1.02~1.05")
    ap.add_argument("--sentence-only", action="store_true", default=True,
                    help="只按句号切分，逗号不切（默认开，句子完整、语气连贯）")
    ap.add_argument("--split-clause", dest="sentence_only", action="store_false",
                    help="退回按逗号切分（碎片多，语气易断，仅对比用）")
    # ---- 生成单元：决定"一句一句念"还是"一段连着说" ----
    ap.add_argument("--unit", choices=["para", "sent"], default="para",
                    help="para=一个自然段一次合成（默认，段内由模型自己连句，"
                         "听感连贯）；sent=逐句合成再拼（每句独立起调，会出现"
                         "「每句和每句没关系」）")
    ap.add_argument("--unit-chars", type=int, default=240,
                    help="单个生成单元的字数上限（默认 240，约 50 秒）。"
                         "跨段攒够这么多才断；超长部分按句边界切，不切半句")
    ap.add_argument("--no-cross-para", dest="cross_para", action="store_false",
                    help="关闭跨段合并，退回「按自然段切分」的旧行为"
                         "（段落中位数 71 字 → 每 15 秒重新起调，A/B 对比用）")
    ap.add_argument("--tail-silence", type=float, default=1.2,
                    help="每篇末尾补的静音秒数（默认 1.2）；0=不补"
                         "（旧版不补，最后一个字说完立刻结束，听感是戛然而止）")
    ap.add_argument("--chapter", default=None, help="只跑某一章，如 1 或 01")
    ap.add_argument("--only", default=None,
                    help="只跑某几篇，如 01.01 或 02_，多篇用逗号分隔：01.01,10.04")
    ap.add_argument("--limit", type=int, default=0, help="最多跑几篇，0=不限")
    ap.add_argument("--force", action="store_true", help="忽略已存在的成品，重跑")
    ap.add_argument("--dry-run", action="store_true", help="只列计划，不合成")
    ap.add_argument("--no-intro", action="store_true", help="不加片头")
    ap.add_argument("--no-outro", action="store_true", help="不加片尾")
    ap.add_argument("--no-preview", action="store_true", help="片尾不预告下一篇")
    args = ap.parse_args()

    # 语气微调：音色由 ref 音频锚定，instruction 只负责"怎么说"。
    # 必须放在最前面（早于 --dry-run 返回），否则 dry-run 时看不到这行确认。
    # 改写后缓存键和请求体都会跟着变，旧句子缓存不会误命中。
    base_instr = args.instruction.strip()
    if args.tone.strip():
        # 与 scripts/10_voice_design.py 的拼法必须逐字一致（都是「，」连接），
        # 否则 demo 听的是 A 指令、全量用的是 B 指令，音色对不上还查不出原因
        args.instruction = (base_instr + "，" + args.tone.strip()).strip("，")
        print(f"\n[语气] 在默认音色描述后追加：{args.tone.strip()}")
    # 片头/片尾单独一套：开场要提气，不该跟着正文"收着"
    intro_instr = args.instruction
    if args.intro_tone.strip():
        intro_instr = (base_instr + "，" + args.intro_tone.strip()).strip("，")
        print(f"[语气] 片头片尾单独用：{args.intro_tone.strip()}")

    # 双分支 CFG：两个强度必须成对出现，否则 prepare_inputs 会退回单分支、白调
    if (args.cfg_ref is None) != (args.cfg_ins is None):
        raise SystemExit(
            "--cfg-ref 和 --cfg-ins 必须同时给（双分支 CFG 需要两条引导都在）。\n"
            "想只提清晰度：--cfg-ref 1.0 --cfg-ins 1.6"
        )
    if args.cfg_ref is not None:
        print(f"[清晰度] 双分支 CFG：ref={args.cfg_ref}  ins={args.cfg_ins} "
              f"（前向次数×3，显存和耗时会涨，建议 BATCH 降到 3~4）")

    if not args.src.is_dir():
        raise SystemExit(f"文稿目录不存在: {args.src}")

    try:
        items = discover(args.src)
        selected = select_episodes(items, args.only) if args.only else items
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    positions = {item["out"]: index for index, item in enumerate(items)}
    if args.chapter:
        want = args.chapter.zfill(2)
        selected = [i for i in selected
                    if i["chapter_dir"].startswith(f"第{want}章")
                    or i["chapter_dir"].startswith(f"第{args.chapter}章")]

    if not selected:
        raise SystemExit("没有匹配到任何 txt 文稿，检查 --src / --chapter / --only")

    manifest_path = args.out / "_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("清单应为 JSON 对象")
    except FileNotFoundError:
        manifest = {}
    except ValueError:
        print(f"  ! 清单无法读取，将根据文稿与单元缓存重建：{manifest_path}")
        manifest = {}

    ref_audio, ref_text, ref_tag = None, None, "noref"
    if not args.no_ref and (not args.dry_run or (args.ref_audio or args.voice_dir / "ref.wav").is_file()):
        ref_audio, ref_text, ref_tag = load_voice_ref(
            args.voice_dir, args.ref_audio, args.ref_text
        )

    settings = vars(args).copy()
    for key in ("src", "out", "chapter", "only", "limit", "force", "dry_run"):
        settings.pop(key)
    settings["reference"] = (ref_tag, ref_text)
    settings["episode_lines"] = (INTRO_LINE, OUTRO_NEXT, OUTRO_END)
    model_config = args.model / "config.json"
    settings["model_config"] = (
        hashlib.sha256(model_config.read_bytes()).hexdigest() if model_config.is_file() else None
    )
    model_revision = args.model / ".pipeline-revision"
    settings["model_revision"] = (
        model_revision.read_text(encoding="utf-8").strip() if model_revision.is_file() else ""
    )
    generation_revision = hashlib.sha256(
        Path(__file__).read_bytes() + Path(__file__).with_name("batch_tts.py").read_bytes()
    ).hexdigest()
    settings["pipeline_revision"] = generation_revision
    settings_key = json.dumps(settings, sort_keys=True, ensure_ascii=False, default=str)

    # 预读字数与完成状态
    plan = []
    total_cn = 0
    done_cnt = 0
    for it in selected:
        content, cn = text_stats(it["src"])
        index = positions[it["out"]]
        next_title = items[index + 1]["title"] if index + 1 < len(items) else ""
        fingerprint = hashlib.sha256(
            json.dumps([settings_key, content, it["title"], next_title],
                       ensure_ascii=False).encode()
        ).hexdigest()
        previous = manifest.get(it["out"].as_posix()) or {}
        out_abs = args.out / it["out"]
        done = (not args.force and isinstance(previous, dict)
                and previous.get("fingerprint") == fingerprint and wav_ok(out_abs, 0.0))
        if done:
            done_cnt += 1
        else:
            total_cn += cn
        plan.append({**it, "cn": cn, "done": done, "out_abs": out_abs,
                     "text": content, "fingerprint": fingerprint})

    print("=" * 68)
    print(f"  文稿根目录 : {args.src}")
    print(f"  输出根目录 : {args.out}")
    print(f"  匹配篇数   : {len(plan)}  （已完成 {done_cnt}，待合成 {len(plan) - done_cnt}）")
    print(f"  待合成字数 : {total_cn:,} 汉字，预计音频约 {total_cn / 4.3 / 60:.1f} 分钟")
    print("=" * 68)
    for p in plan:
        mark = "✔ 跳过" if p["done"] else "  待跑"
        print(f"  {mark}  {p['chapter']}/{p['out'].name}  ({p['cn']} 字)")

    if args.dry_run:
        print("\n（--dry-run，未开始合成）")
        return

    todo = [p for p in plan if not p["done"]]
    if args.limit > 0:
        todo = todo[: args.limit]
    if not todo:
        print("\n全部已完成，无需再跑。要重跑请加 --force")
        return

    # 恢复轮只针对失效的输出换种子，保留其他集的完成状态。
    args.seed += int(os.environ.get("RECOVERY_SEED_OFFSET", "0"))

    # ---------- 加载模型（只加载一次） ----------
    import torch
    from breeze_infer.runtime import (
        load_runtime,
        set_all_seeds,
        update_generation_config_for_breeze,
    )
    from breeze_infer.templates import get_template, prepare_inputs, select_template_name

    cache_dir = args.out / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    log_path = args.out / "_progress.log"

    # torch>=2.1 的 set_device() 不接受 "cuda" 这种不带序号的写法，统一补成 cuda:0
    # 注意：args.model 必须保持 Path，runtime 内部要用 ckpt_dir / "audio_tokenizer"
    args.device = normalize_device(args.device)

    attn = "sdpa" if (args.attn == "auto" and str(args.device).startswith("cuda")) else args.attn
    if attn == "auto":
        attn = "eager"
    print(f"\n[加载] device={args.device} attn={attn} cfg={args.cfg_scale}")
    t0 = time.time()
    tokenizer, model, audio_tokenizer = load_runtime(
        args.model, device=args.device, attn_implementation=attn
    )
    update_generation_config_for_breeze(model)
    sr = int(model.config.codec_config.sampling_rate)
    print(f"[加载] 完成 {time.time() - t0:.1f}s，采样率 {sr}\n")

    # ---- 静音体检 ----
    # 模型偶尔会在一个单元中间退化成一长段静音（实测第 03 篇有 32.5 秒静音插在
    # 两句话之间），时长和字数完全对得上，只查时长的自检永远发现不了。必须查能量。
    MAX_SIL = float(args.max_silence)

    def longest_silence(w: np.ndarray, thr: float = 3e-3) -> float:
        """返回这段音频里最长的连续静音秒数。thr≈-50dBFS，正常说话的间隙远达不到 2.5s。"""
        a = np.abs(np.asarray(w, dtype=np.float32))
        q = (a < thr).astype(np.int8)
        d = np.diff(np.concatenate((np.zeros(1, np.int8), q, np.zeros(1, np.int8))))
        st = np.flatnonzero(d == 1)
        en = np.flatnonzero(d == -1)
        if st.size == 0:
            return 0.0
        return float((en - st).max()) / float(sr)

    def cache_file(sentence: str, instr: str) -> Path:
        identity = (
            sentence, instr, args.cfg_scale, args.seed, ref_tag, ref_text,
            args.temperature, args.top_p, args.cfg_ref, args.cfg_ins,
            args.rep_penalty, str(args.model.resolve()), settings["model_config"],
            settings["model_revision"], generation_revision, args.device, attn,
        )
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        return cache_dir / f"{key}.wav"

    def read_cache(cf: Path) -> np.ndarray:
        try:
            data, cache_sr = sf.read(cf, dtype="float32")
        except (OSError, RuntimeError):
            return None
        if cache_sr != sr or data.ndim != 1 or not data.size or not np.isfinite(data).all():
            return None
        return data

    def write_cache(cf: Path, wav: np.ndarray) -> None:
        # 先写临时文件再改名：中途 Ctrl+C / 断线不会留下半截 wav 被下次当成有效缓存
        part = cf.with_suffix(".part")
        sf.write(part, wav, sr, format="WAV")
        part.replace(cf)

    def gen_group(group: list[tuple[str, str]]) -> list[np.ndarray]:
        """一次前向合成多句。group 内元素是 (句子, 该句的 instruction)。"""
        requests = [
            {"id": "b%02d" % i, "text": s, "speaker": "S0",
             "instruction": ins,
             "ref_audio_path": str(ref_audio) if ref_audio else None,
             "ref_text": ref_text}
            for i, (s, ins) in enumerate(group)
        ]
        template = get_template(select_template_name(requests[0]))
        set_all_seeds(args.seed)
        inputs = prepare_inputs(
            tokenizer, audio_tokenizer, model, requests, template,
            guidance_scale=args.cfg_scale,
            guidance_scale_ref=args.cfg_ref,
            guidance_scale_ins=args.cfg_ins,
        )
        # 段级单元比单句长得多，token 上限要给够，否则长段会被硬截断。
        # 注意 group 的元素是 (句子, instruction) 元组，必须解包后再取字数：
        # 写成 `for s in group` 会拿到元组本身，len() 恒为 2，上限被算成 212 帧
        # （正好 17 秒），长单元会被悄悄砍掉大半。
        # 上限 1200 帧 = 96 秒 ≈ 440 字：240 字单元只需 652 帧，宽裕；
        # 再高会让「参考+正文+输出」越过 2048 的上下文窗口。
        mt = max(160, min(max(int(len(t) * 6.0) + 200 for t, _ in group), 1200))
        out = model.generate(
            **inputs, output_audio=True, audio_tokenizer=audio_tokenizer,
            repetition_penalty=args.rep_penalty, max_new_tokens=mt, do_sample=True,
            temperature=args.temperature, top_p=args.top_p,
        )
        if not isinstance(out, (list, tuple)):
            raise RuntimeError("批量生成返回的不是音频列表")
        waves = [np.asarray(w, dtype=np.float32).squeeze() for w in out]
        if any(w.ndim != 1 or not w.size or not np.isfinite(w).all() for w in waves):
            raise RuntimeError("批量生成返回空音频、非单声道或无效样本")
        return waves

    # 显存不够时自动降批，不改命令行参数
    state = {"batch": max(1, int(args.batch))}
    if args.cfg_ref is not None:
        # 双分支 CFG 每一步要同时算 uncond / ref / ins 三条前向，
        # 显存约等于 batch×3，先按 1/3 起步；不够还会继续自动降
        state["batch"] = max(1, state["batch"] // 3)
        print(f"[清晰度] 双分支 CFG 显存约 3 倍，批量自动降到 {state['batch']} 句/次")

    def synth_many(items: list[tuple[str, str]]) -> list[np.ndarray]:
        """按需合成一批句子，返回与输入等长、顺序一致的 wav 列表。

        调用方会把整篇铺平后一次传进来，这样一批才能塞满；批内按字数排队，
        避免一句很长的碰上几句很短的、白白把 max_new_tokens 撑高。
        items 元素是 (句子, instruction) —— 片头片尾可以和正文用不同语气。
        """
        results: list[np.ndarray | None] = [None] * len(items)
        misses: list[tuple[int, str, str]] = []
        n_silent_cache = 0
        for i, (s, ins) in enumerate(items):
            cf = cache_file(s, ins)
            w = read_cache(cf) if cf.is_file() else None
            if w is not None:
                sil = longest_silence(w)
                if sil > MAX_SIL:
                    # 缓存里就是坏片：不删也不删，直接当未命中重做，
                    # 否则以后每次重跑都会命中这条静音，永远好不了
                    n_silent_cache += 1
                    print(f"  ! 缓存单元含 {sil:.1f}s 静音，作废重做：{s[:20]}…", flush=True)
                    misses.append((i, s, ins))
                else:
                    results[i] = w
            else:
                misses.append((i, s, ins))
        hit = len(items) - len(misses)
        if n_silent_cache:
            print(f"  ! 作废 {n_silent_cache} 个静音缓存单元（不计入命中）", flush=True)
        if not misses:
            return [r for r in results if r is not None]

        pending = sorted(misses, key=lambda x: len(x[1]))
        done = 0
        retries: list[tuple[int, str, str]] = []   # 输出静音、需要换种子重做的单元
        fallback: dict[int, np.ndarray] = {}        # 万一重做也失败，留着有个能用的
        t_start = time.time()
        report = max(state["batch"] * 6, 32)
        next_report = report
        while pending:
            group = pending[: min(state["batch"], len(pending))]
            names = {
                select_template_name(
                    {"id": "x", "text": s, "speaker": "S0",
                     "instruction": ins,
                     "ref_audio_path": str(ref_audio) if ref_audio else None,
                     "ref_text": ref_text}
                )
                for _, s, ins in group
            }
            if len(names) > 1:  # 模板不一致，先单独做这一句
                group = pending[:1]
            try:
                wavs = gen_group([(s, ins) for _, s, ins in group])
                if len(wavs) != len(group):
                    raise RuntimeError(f"批量返回数量不符 {len(wavs)} != {len(group)}")
            except torch.cuda.OutOfMemoryError:
                if len(group) == 1:
                    raise
                torch.cuda.empty_cache()
                state["batch"] = max(1, len(group) // 2)
                print(f"  ! 显存不足，批量下调到 {state['batch']} 句/次", flush=True)
                continue
            except RuntimeError as exc:
                if len(group) == 1 or "批量" not in str(exc):
                    raise
                state["batch"] = max(1, len(group) // 2)
                print(f"  ! {exc}，批量下调到 {state['batch']} 句/次", flush=True)
                continue
            for (i, s, ins), w in zip(group, wavs):
                need = len(s) / 4.6
                got = len(w) / float(sr)
                sil = longest_silence(w)
                if sil > MAX_SIL:
                    # 时长可能完全正常，但中间是空的 —— 不写缓存，留待重做
                    print(f"  ! 单元输出 {sil:.1f}s 静音（{len(s)} 字 / {got:.0f}s），"
                          f"稍后换种子重做：{s[:18]}…", flush=True)
                    fallback[i] = w
                    retries.append((i, s, ins))
                    continue
                results[i] = w
                write_cache(cache_file(s, ins), w)
                # 兜底自检：截断不会报错，程序会以为成功（66 篇那次就是这样过去的）。
                # 按 4.6 字/秒估算应有时长，明显偏短就喊出来，别等人工听才发现。
                if need > 3 and got < need * 0.75:
                    print(f"  ! 疑似截断：{len(s)} 字应有 {need:.0f}s，实得 {got:.0f}s",
                          flush=True)
            done += len(group)
            pending = pending[len(group):]
            if done >= next_report or not pending:
                el = time.time() - t_start
                speed = done / max(el, 1e-6) * 60
                print(f"    生成 {done}/{len(misses)} 句（缓存命中 {hit}）"
                      f"  {speed:.0f} 句/分钟  批量 {state['batch']}", flush=True)
                next_report = done + report

        # ---- 静音单元重做：换随机种子重采样 ----
        # 用同一个种子重跑只会得到同一段静音，必须换种子；成功后按「原种子」的键
        # 写回缓存，这样以后重跑仍然命中，不用再重做一遍。
        base_seed = args.seed
        rnd = 0
        while retries and rnd < 3:
            rnd += 1
            print(f"  ! {len(retries)} 个单元输出过静音，换种子重做（第 {rnd} 轮）", flush=True)
            still: list[tuple[int, str, str]] = []
            for i, s, ins in retries:
                args.seed = base_seed + 7919 * rnd
                try:
                    w = gen_group([(s, ins)])[0]
                except Exception as exc:      # 显存等异常不该拖垮整篇
                    print(f"  ! 重做失败：{exc}", flush=True)
                    still.append((i, s, ins))
                    continue
                args.seed = base_seed
                sil = longest_silence(w)
                if sil > MAX_SIL:
                    fallback[i] = w
                    still.append((i, s, ins))
                    continue
                results[i] = w
                write_cache(cache_file(s, ins), w)   # 用原种子写回，下次直接命中
            args.seed = base_seed
            retries = still

        for i, s, ins in retries:
            print(f"  !! 重做 3 次仍有 {MAX_SIL:.1f}s 以上静音，先保留原输出：{s[:22]}…",
                  flush=True)
            if i not in results or results[i] is None:
                results[i] = fallback.get(i)

        missing = [i for i, r in enumerate(results) if r is None]
        if missing:
            # 宁可整篇报错，也不要把短一截的文件静静写出去（v1 的 66 篇就是这么过去的）
            raise RuntimeError(f"{len(missing)} 个单元始终没有产出（索引 {missing[:5]}），请重跑本篇")
        return [r for r in results if r is not None]

    # ---------- 逐篇合成 ----------
    book_start = time.time()
    audio_total = 0.0
    finished = 0
    interrupted = False

    for idx, p in enumerate(todo, 1):
        head = f"[{idx}/{len(todo)}] {p['chapter']}/{p['out'].name}"
        print("=" * 68)
        print(head)
        try:
            text, cn = p["text"], p["cn"]
            body_pairs = split_body_with_tone(
                text, args.min_chars, args.max_chars,
                sentence_only=args.sentence_only,
                unit=args.unit, unit_chars=args.unit_chars, cross_para=args.cross_para,
                base_instr=base_instr, default_instr=args.instruction.strip(),
            )

            # ---- 拼片头 / 片尾 ----
            cur_title = spoken_title(p["title"])
            body_cn = cn
            i = positions[p["out"]]
            intro_paras: list[list[tuple[str, str]]] = []
            outro_paras: list[list[tuple[str, str]]] = []
            if not args.no_intro and INTRO_LINE.strip():
                tmpl = INTRO_VARIANTS[i % len(INTRO_VARIANTS)]
                intro = tmpl.format(title=cur_title)
                intro_paras = split_script(intro, args.min_chars, args.max_chars,
                                           sentence_only=args.sentence_only)
                cn += len(re.findall(r"[\u4e00-\u9fff]", intro))
            if not args.no_outro and (OUTRO_NEXT.strip() or OUTRO_END.strip()):
                if not args.no_preview and i + 1 < len(items):
                    outro = OUTRO_NEXT.format(
                        title=cur_title,
                        next_q=question_from_title(items[i + 1]["title"]),
                    )
                else:
                    outro = OUTRO_END.format(title=cur_title)
                outro_paras = split_script(outro, args.min_chars, args.max_chars,
                                           sentence_only=args.sentence_only)
                cn += len(re.findall(r"[\u4e00-\u9fff]", outro))

            # ---- 合并成生成单元 ----
            # para：一个自然段一次生成，段内的停顿/连读由模型自己处理，
            #       拼出来才是"一个人在连着说"，而不是"一句一句念"
            # sent：退回逐句合成再拼静音（只有做对比时才用）
            if args.unit == "para":
                intro_paras = merge_units(intro_paras, args.unit_chars, args.cross_para)
                outro_paras = merge_units(outro_paras, args.unit_chars, args.cross_para)

            para_pairs = (
                [(sp, intro_instr) for sp in intro_paras]
                + body_pairs
                + [(sp, intro_instr) for sp in outro_paras]
            )
            paras = [sp for sp, _ in para_pairs]

            n_unit = sum(len(x) for x in paras)
            if not body_pairs:
                raise ValueError("文稿没有可朗读的正文")
            unit_label = "段" if args.unit == "para" else "句"
            print(f"  {body_cn} 汉字正文 + 片头片尾，共 {n_unit} 个生成单元"
                  f"（{unit_label}级，平均 {cn // max(n_unit, 1)} 字/单元，"
                  f"上限 {args.unit_chars} 字，跨段合并 {'开' if args.cross_para else '关'}），"
                  f"预计音频 {cn / 4.3 / 60:.1f} 分钟")

            t_file = time.time()
            # 整篇铺平后一次批量合成：段落平均只有 4~5 句，按段切批永远填不满
            # 片头片尾走 intro_instr，正文默认走 args.instruction（若段首带 【语气：...】 则走局部语气）
            n_para = len(paras)
            flat = [
                (pi, si, sent, punct, p_ins)
                for pi, (para, p_ins) in enumerate(para_pairs)
                for si, (sent, punct) in enumerate(para)
            ]
            t_gen = time.time()
            segs = synth_many([(sent, ins) for _, _, sent, _, ins in flat])
            if len(segs) != len(flat):
                raise RuntimeError(f"分句数量不符 {len(segs)} != {len(flat)}")
            print(f"  合成完成，耗时 {(time.time() - t_gen) / 60:.1f} 分钟，开始拼接", flush=True)

            # 停顿加一点随机抖动：人说话不会每句都停得一模一样，全均匀听着就像机器
            rng = random.Random(args.seed)

            def jitter(g: float, amp: float) -> float:
                if amp <= 0:
                    return g
                return max(0.04, g + rng.uniform(-amp, amp))

            chunks: list[np.ndarray] = []
            for k, (pi, si, sent, punct, _ins) in enumerate(flat):
                seg = segs[k]
                if not args.no_trim:
                    seg = trim_edges(seg, sr, head_keep=args.head_keep,
                                     tail_keep=args.tail_keep)
                chunks.append(seg)
                if si != len(paras[pi]) - 1:
                    g = jitter(pause_for(punct, args.comma_gap, args.gap),
                               args.gap_jitter)
                    chunks.append(np.zeros(int(sr * g), dtype=np.float32))
                elif pi != n_para - 1:
                    g = jitter(args.para_gap, args.gap_jitter * 2)
                    chunks.append(np.zeros(int(sr * g), dtype=np.float32))

            audio = np.concatenate(chunks)
            # 篇末补静音：最后一个单元后面原本什么都不加，trim 只留 0.10s，
            # 说完最后一个字立刻结束，听感是"话没说完就断了"。给个收尾的气口。
            if args.tail_silence > 0:
                audio = np.concatenate([
                    audio,
                    np.zeros(int(sr * args.tail_silence), dtype=np.float32),
                ])
            peak = float(np.abs(audio).max())
            # 拼接后再复查一次：如果还有长静音，说明问题不在单元层（比如片段本身异常）
            sil = longest_silence(audio)
            if sil > MAX_SIL:
                print(f"  ! 整篇最长静音 {sil:.1f}s，超过 {MAX_SIL:.1f}s，请人工复核："
                      f"{p['out'].name}", flush=True)
            if peak > 0:
                audio = audio * (0.89 / peak)

            p["out_abs"].parent.mkdir(parents=True, exist_ok=True)
            tmp = p["out_abs"].with_suffix(".tmp.wav")
            sf.write(tmp, audio.astype(np.float32), sr)
            tmp.replace(p["out_abs"])

            dur = len(audio) / sr
            el = time.time() - t_file
            audio_total += dur
            key = p["out"].as_posix()
            manifest[key] = {"file": key, "chars": cn, "seconds": round(dur, 1),
                             "fingerprint": p["fingerprint"]}
            temp_manifest = manifest_path.with_suffix(".json.tmp")
            temp_manifest.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            temp_manifest.replace(manifest_path)
            finished += 1
            line = (f"{time.strftime('%H:%M:%S')} OK {p['out']} "
                    f"chars={cn} dur={dur / 60:.2f}min gen={el / 60:.2f}min "
                    f"rtf={el / max(dur, 1e-6):.2f}")
            print(f"  ✔ 完成 {dur / 60:.2f} 分钟音频，耗时 {el / 60:.1f} 分钟，"
                  f"RTF={el / max(dur, 1e-6):.2f}")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()

            spent = time.time() - book_start
            remain_items = len(todo) - idx
            if finished:
                avg = spent / finished
                print(f"  进度：已完成 {finished}/{len(todo)}，"
                      f"平均每篇 {avg / 60:.1f} 分钟，"
                      f"预计剩余 {avg * remain_items / 3600:.1f} 小时")
        except KeyboardInterrupt:
            print("\n收到中断，当前篇未完成（分句缓存已保留），停止。")
            interrupted = True
            break
        except Exception as e:  # noqa: BLE001
            print(f"  !! 失败：{type(e).__name__}: {e}")
            if "out of memory" in str(e).lower():
                torch.cuda.empty_cache()
                print("  （已清显存缓存，建议降低 --cfg-scale 后重跑本篇）")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} FAIL {p['out']} {e}\n")
            continue

    # ---------- 汇总 ----------
    spent = time.time() - book_start
    print("\n" + "=" * 68)
    print(f"  本次完成 {finished} 篇，音频合计 {audio_total / 60:.1f} 分钟"
          f"（{audio_total / 3600:.2f} 小时）")
    print(f"  总耗时 {spent / 3600:.2f} 小时"
          + (f"，平均 RTF={spent / max(audio_total, 1e-6):.2f}" if audio_total else ""))
    if interrupted:
        print("  （被手动中断，重跑同一命令会自动跳过已完成的篇目）")
    print(f"  输出目录 {args.out}")
    print("=" * 68)

    if interrupted:
        raise SystemExit(130)
    if finished != len(todo):
        raise SystemExit(f"合成未完成：{finished}/{len(todo)} 篇成功，请检查日志并重跑")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
