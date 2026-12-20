#!/usr/bin/env python3
"""
无依赖解包电子书（支持 .mobi / .epub / .txt）并按章节切分输出纯文本。
仅使用 Python 标准库。
"""
from __future__ import annotations

import argparse
import html
import os
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path


def palmdoc_decompress(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0:
            out.append(0)
        elif 1 <= c <= 8:
            out.extend(data[i : i + c])
            i += c
        elif c <= 0x7F:
            out.append(c)
        elif c >= 0xC0:
            out.append(0x20)
            out.append(c ^ 0x80)
        else:
            if i >= n:
                break
            c2 = data[i]
            i += 1
            pair = ((c << 8) | c2) & 0x3FFF
            dist = pair >> 3
            length = (pair & 0x07) + 3
            if dist == 0 or dist > len(out):
                continue
            for _ in range(length):
                out.append(out[-dist])
    return bytes(out)


def strip_trailing_entries(record: bytes, extra_flags: int) -> bytes:
    flags = extra_flags >> 1
    while flags:
        if flags & 1:
            size = 0
            shift = 0
            pos = len(record) - 1
            while pos >= 0:
                b = record[pos]
                size |= (b & 0x7F) << shift
                shift += 7
                pos -= 1
                if b & 0x80:
                    break
            if size <= len(record):
                record = record[:-size]
        flags >>= 1
    if extra_flags & 1 and record:
        mb_size = (record[-1] & 0x03) + 1
        record = record[:-mb_size]
    return record


class SimpleTextExtractor(HTMLParser):
    BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "br", "li", "mbp:pagebreak"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def get_text(self) -> str:
        text = html.unescape("".join(self.parts))
        lines = [line.strip().replace("\u3000", "") for line in text.splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(raw_html: str) -> str:
    parser = SimpleTextExtractor()
    parser.feed(raw_html)
    return parser.get_text()


def extract_mobi(mobi_path: Path) -> str:
    with mobi_path.open("rb") as f:
        hdr = f.read(78)
        num_rec = struct.unpack(">H", hdr[76:78])[0]
        rec_offsets = [struct.unpack(">II", f.read(8))[0] for _ in range(num_rec)]
        rec_offsets.append(mobi_path.stat().st_size)

        f.seek(rec_offsets[0])
        r0 = f.read(rec_offsets[1] - rec_offsets[0])
        comp, _, text_len, text_rec_cnt, _, enc = struct.unpack(">HHIHHH", r0[:14])
        if enc != 0:
            raise SystemExit(f"MOBI 文件已加密 (enc={enc})，无法直接解包")

        extra_flags = 0
        if len(r0) >= 244 and r0[16:20] == b"MOBI":
            mobi_hdr_len = struct.unpack(">I", r0[20:24])[0]
            if mobi_hdr_len >= 228:
                extra_flags = struct.unpack(">I", r0[240:244])[0]

        chunks: list[bytes] = []
        for idx in range(1, text_rec_cnt + 1):
            f.seek(rec_offsets[idx])
            raw = f.read(rec_offsets[idx + 1] - rec_offsets[idx])
            if extra_flags:
                raw = strip_trailing_entries(raw, extra_flags)
            if comp == 2:
                chunks.append(palmdoc_decompress(raw))
            elif comp == 1:
                chunks.append(raw)
            else:
                raise SystemExit(f"不支持的 MOBI 压缩格式 comp={comp}")

        raw_html = b"".join(chunks)[:text_len].decode("utf-8", errors="replace")
        return html_to_text(raw_html)


def extract_epub(epub_path: Path) -> str:
    with zipfile.ZipFile(epub_path, "r") as zf:
        container_xml = zf.read("META-INF/container.xml")
        root = ET.fromstring(container_xml)
        opf_elem = root.find(".//{*}rootfile")
        if opf_elem is None:
            raise SystemExit("EPUB 缺少 OPF rootfile")
        opf_path = opf_elem.attrib["full-path"]
        opf_dir = os.path.dirname(opf_path)
        opf_root = ET.fromstring(zf.read(opf_path))

        manifest = {}
        for item in opf_root.findall(".//{*}manifest/{*}item"):
            manifest[item.attrib["id"]] = item.attrib["href"]

        texts = []
        for itemref in opf_root.findall(".//{*}spine/{*}itemref"):
            href = manifest.get(itemref.attrib["idref"])
            if not href:
                continue
            full_href = os.path.normpath(os.path.join(opf_dir, href)).replace("\\", "/")
            if full_href in zf.namelist():
                raw_html = zf.read(full_href).decode("utf-8", errors="replace")
                t = html_to_text(raw_html)
                if t:
                    texts.append(t)
        return "\n\n".join(texts)


def extract_txt(txt_path: Path) -> str:
    raw = txt_path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    lines = [line.strip().replace("\u3000", "") for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def split_chapters(full_text: str, min_chars: int = 300) -> list[tuple[str, str]]:
    pattern = re.compile(
        r"^(第[一二三四五六七八九十百千万零〇0-9]+[章节回部卷][^\n]{0,40}"
        r"|Chapter\s+[0-9IVXLC]+[^\n]{0,60}"
        r"|序[章言幕]?[^\n]{0,20}|楔子[^\n]{0,20}|引子[^\n]{0,20})$",
        re.M | re.I,
    )
    matches = list(pattern.finditer(full_text))
    chapters: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(full_text)
        title = m.group(1).strip()
        body = full_text[m.end() : end].strip()
        if len(body) >= min_chars:
            chapters.append((title, body))
    if not chapters and full_text.strip():
        chapters.append(("全文", full_text.strip()))
    return chapters


def main() -> None:
    parser = argparse.ArgumentParser(description="解包电子书（.mobi / .epub / .txt）并按章节提取纯文本")
    parser.add_argument("input", type=Path, help="电子书文件路径")
    parser.add_argument("out_dir", type=Path, help="输出章节目录")
    parser.add_argument("--min-chars", type=int, default=300, help="过滤目录条目的最小章节字数（默认 300）")
    args = parser.parse_args()

    suffix = args.input.suffix.lower()
    if suffix == ".mobi":
        full_text = extract_mobi(args.input)
    elif suffix == ".epub":
        full_text = extract_epub(args.input)
    elif suffix in (".txt", ".md"):
        full_text = extract_txt(args.input)
    else:
        raise SystemExit(f"暂不支持的文件格式：{suffix}（支持 .mobi / .epub / .txt）")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "full_text.txt").write_text(full_text, encoding="utf-8")

    chapters = split_chapters(full_text, min_chars=args.min_chars)
    print(f"总字符数: {len(full_text)}，识别到正文章节数: {len(chapters)}")
    for idx, (title, body) in enumerate(chapters, 1):
        safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", title)[:40]
        fname = f"{idx:03d}_{safe_title}.txt"
        (args.out_dir / fname).write_text(f"{title}\n\n{body}\n", encoding="utf-8")
        if idx <= 20:
            print(f"  {fname} ({len(body)} 字)")
    if len(chapters) > 20:
        print(f"  ... 共 {len(chapters)} 章已输出到 {args.out_dir}")


if __name__ == "__main__":
    main()
