"""文稿发现与篇号筛选，供合成、扫描和交付共用。"""

import re
from pathlib import Path


def clean_dir_name(name: str) -> str:
    """第02章_工作方法_20261110_v1.0 -> 第02章_工作方法"""
    s = re.sub(r"_20\d{6}", "", name)
    s = re.sub(r"_v[\d.]+$", "", s)
    return s.strip("_")


FLAT_CHAPTER = "第01章"


def discover(src: Path) -> list[dict]:
    """扫描目录树，返回按章节/小节排序的清单。

    支持两种摆放，避免"文稿平铺就报没找到"：
      分章  manuscript/第01章_开场/01_标题.txt
      平铺  manuscript/01_标题.txt        → 整体当「第01章」处理
    """
    items: list[dict] = []
    chapters = sorted([d for d in src.iterdir() if d.is_dir()])
    loose = sorted([f for f in src.iterdir()
                    if f.is_file() and f.suffix.lower() == ".txt"])
    if loose:
        print(f"  [提示] {src} 下有 {len(loose)} 个 txt 是平铺的，"
              f"统一按「{FLAT_CHAPTER}」处理；想分章请放进子目录")
        chapters = [src] + chapters
    for ch_dir in chapters:
        flat = (ch_dir == src)
        chapter_dir_name = FLAT_CHAPTER if flat else ch_dir.name
        chapter_clean = clean_dir_name(chapter_dir_name)
        files = sorted([f for f in ch_dir.iterdir() if f.is_file() and f.suffix.lower() == ".txt"])
        for f in files:
            stem = f.stem
            m = re.match(r"^(\d+(?:\.\d+)?)[_\-\s]*(.*)$", stem)
            if m:
                num, title = m.group(1), (m.group(2) or stem)
            else:
                num, title = "", stem
            safe = re.sub(r'[\\/:*?"<>|]', "_", title)
            out_name = f"{num}_{safe}.wav" if num else f"{safe}.wav"
            items.append({
                "chapter_dir": chapter_dir_name,
                "chapter": chapter_clean,
                "num": num,
                "title": title,
                "src": f,
                "out": Path(chapter_clean) / out_name,
            })
    seen = {}
    for item in items:
        key = item["out"].as_posix().casefold()
        if key in seen:
            raise ValueError(f"输出文件名冲突：{seen[key]} 与 {item['src']} → {item['out']}")
        seen[key] = item["src"]
    return items


def select_episodes(items: list[dict], only: str) -> list[dict]:
    """匹配完整集号，或用末尾的点明确选择某个系列（如 03.）。"""
    keys = [key.strip().removesuffix("_") for key in only.split(",") if key.strip()]
    selected = []
    for key in keys:
        matches = [
            item for item in items
            if item["num"] == key or (key.endswith(".") and item["num"].startswith(key))
        ]
        if not matches:
            raise ValueError(f"没有匹配到集号 {key}")
        selected.extend(matches)
    if not selected:
        raise ValueError("请提供至少一个集号")
    paths = {item["out"] for item in selected}
    return [item for item in items if item["out"] in paths]
