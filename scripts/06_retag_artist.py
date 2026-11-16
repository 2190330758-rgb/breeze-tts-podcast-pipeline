#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
06 · 只改 mp3 的 ID3 标签，不动音频（用于改主播名 / 专辑名，免得重新合成）

原理：ID3 文本帧可以尾部补 0x00 填充，所以只要新值不比原值长，
就能**原地等长改写**，音频数据一个字节都不动。

用法：
    python scripts/06_retag_artist.py --in audio_mp3_20261116.zip --out new.zip --artist 主播
    python scripts/06_retag_artist.py --in new.zip --artist 主播 --album 产品和运营那些事

注意：
  · 新值必须**不短于**原值能容纳的字节空间；中文按 UTF-8 每字 3 字节
    "旧名字"(9B) → "主播"(6B) ✅ 变短可以，变长不行
  · 值变长时会报出来并跳过该篇，请改用重新转码的方式
  · 校验：脚本会断言改写后音频段与原文件逐字节相同
"""
from __future__ import annotations

import argparse
import pathlib
import zipfile


def synchsafe(b: bytes) -> int:
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def patch(data: bytes, mapping: dict[bytes, bytes]) -> tuple[bytes, list[str], list[str]]:
    """在 ID3v2 tag 内原地替换若干文本帧，返回 (新数据, 已改, 放不下)"""
    if data[:3] != b"ID3":
        return data, [], []
    ver = data[3]
    tag_end = synchsafe(data[6:10]) + 10
    buf = bytearray(data)
    pos, done, skipped = 10, [], []
    while pos + 10 <= tag_end:
        fid = bytes(buf[pos:pos + 4])
        if not fid.strip(b"\x00"):
            break
        fsz = synchsafe(buf[pos + 4:pos + 8]) if ver == 4 else int.from_bytes(buf[pos + 4:pos + 8], "big")
        if fsz <= 0 or pos + 10 + fsz > tag_end:
            break
        if fid in mapping and buf[pos + 10] == 0x03:          # UTF-8 文本帧
            room = fsz - 1
            new = mapping[fid]
            if len(new) <= room:
                buf[pos + 11:pos + 10 + fsz] = new + b"\x00" * (room - len(new))
                done.append(fid.decode())
            else:
                skipped.append("%s 放不下（需 %d 字节，只有 %d）" % (fid.decode(), len(new), room))
        pos += 10 + fsz
    assert len(buf) == len(data)
    return bytes(buf), done, skipped


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    ap.add_argument("--artist", help="主播名，会同时写 TPE1（artist）与 TPE2（album_artist）")
    ap.add_argument("--album", help="专辑名，写 TALB")
    args = ap.parse_args()

    mapping: dict[bytes, bytes] = {}
    if args.artist:
        mapping[b"TPE1"] = mapping[b"TPE2"] = args.artist.encode("utf-8")
    if args.album:
        mapping[b"TALB"] = args.album.encode("utf-8")
    if not mapping:
        print("没给 --artist / --album，什么都不做")
        return 2

    src, dst = pathlib.Path(args.src), pathlib.Path(args.dst)
    z_in = zipfile.ZipFile(src)
    n_ok = n_skip = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z_out:
        for info in z_in.infolist():
            data = z_in.read(info.filename)
            if info.filename.lower().endswith(".mp3"):
                new, done, skipped = patch(data, mapping)
                old_audio = data[10 + synchsafe(data[6:10]):]
                new_audio = new[10 + synchsafe(new[6:10]):]
                assert old_audio == new_audio, "音频段被改动，已中止：%s" % info.filename
                if done:
                    n_ok += 1
                else:
                    n_skip += 1
                    print("  !", info.filename, skipped or "没有匹配的帧")
                data = new
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.flag_bits |= 0x800
            zi.external_attr = info.external_attr
            z_out.writestr(zi, data)

    print("改好 %d 篇，跳过 %d 篇" % (n_ok, n_skip))
    print("输出 %.0f MB / %d 条：%s" % (dst.stat().st_size / 1048576,
                                     len(zipfile.ZipFile(dst).infolist()), dst))
    return 0 if n_skip == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
