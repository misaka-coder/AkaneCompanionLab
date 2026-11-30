"""QQ-only plain text presentation and shared sentence boundaries."""
from __future__ import annotations

import re

from memcore import segment_speech


def _strip_prose_emphasis(text: str) -> str:
    # A marker followed by a path prefix is a glob, not prose emphasis.
    text = re.sub(r"(?<!\*)(\*{2,3})(?![\s*./\\])([^*\n]+?)(?<=\S)\1(?!\*)", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?![\s./\\])([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", text)
    return re.sub(r"(?<!\w)(_{1,3})(?=\S)([^_\n]+?)(?<=\S)\1(?!\w)", r"\2", text)


def _plain_prose_line(line: str) -> str:
    """Remove prose markup without rewriting inline code or literal symbols."""
    if re.fullmatch(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})", line):
        return ""
    line = re.sub(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$", r"\1", line)
    line = re.sub(r"^(\s*)\*[ \t]+", r"\1• ", line)
    parts, start = [], 0
    for code in re.finditer(r"(`+).*?\1(?!`)", line):
        parts.extend((_strip_prose_emphasis(line[start:code.start()]), code[0]))
        start = code.end()
    parts.append(_strip_prose_emphasis(line[start:]))
    return "".join(parts)


def plain_reply_text(text: str) -> str:
    """Normalize QQ prose while leaving code layout untouched."""
    lines = []
    fence = ""
    for line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            line = _plain_prose_line(line)
        lines.append(line)
    return "\n".join(lines).strip()


def reply_text_segments(text: str) -> list[str]:
    """Apply the common speech segmenter to prose, keeping code and technical lines whole."""
    parts, prose, code = [], [], []
    fence = ""

    def flush_prose():
        paragraph = "\n".join(prose).strip()
        if paragraph:
            parts.extend(segment_speech(paragraph, min_chars=1, max_chars=180, max_segments=None))
        prose.clear()

    for line in plain_reply_text(text).splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            code.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                parts.append("\n".join(code))
                code, fence = [], ""
        elif marker:
            flush_prose()
            code, fence = [line], marker[1]
        elif re.search(r"https?://\S+|\*{1,2}[./\\]\S*", line):
            # Bare URLs and globs contain punctuation that is not a sentence
            # boundary. Keep this line whole without changing adjacent prose.
            flush_prose()
            parts.append(line)
        else:
            prose.append(line)
    flush_prose()
    if code:
        parts.append("\n".join(code))
    return parts
