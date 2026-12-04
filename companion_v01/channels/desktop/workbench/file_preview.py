"""Bounded inline text/table projections. Binary viewers fetch verified bytes separately."""
import codecs
import csv
import io
from itertools import islice
from pathlib import Path


TEXT_BYTES = 256 * 1024
CSV_ROWS, CSV_COLUMNS, CSV_CELL_CHARS = 100, 24, 512
TEXT_SUFFIXES = frozenset(".txt .log .md .markdown .html .htm .css .js .jsx .mjs .cjs .ts .tsx .vue .py .rs .go .java .c .h .cpp .hpp .cs .sh .ps1 .bat .cmd .json .jsonl .xml .yaml .yml .toml .ini .sql .diff .patch .srt .vtt .tex".split())


def inline_preview(path: Path, name: str, mime: str) -> dict:
    mime = mime.partition(";")[0].strip().lower()
    if mime.startswith(("image/", "audio/", "video/")) or mime == "application/pdf":
        return {}
    ext = Path(name).suffix.lower()
    table = ext in {".csv", ".tsv"} or mime in {"text/csv", "text/tab-separated-values"}
    if not (table or mime.startswith("text/") or ext in TEXT_SUFFIXES or mime in {"application/json", "application/xml", "application/javascript"}):
        return {"preview_unavailable": "unsupported_format"}
    with path.open("rb") as stream:
        raw = stream.read(TEXT_BYTES + 1)
    truncated = len(raw) > TEXT_BYTES
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(raw[:TEXT_BYTES], final=not truncated)
    except UnicodeDecodeError:
        return {"preview_unavailable": "non_utf8_or_binary"}
    if "\0" in text:
        return {"preview_unavailable": "non_utf8_or_binary"}
    if not table:
        return {"text": text, "truncated": truncated}
    delimiter = "\t" if ext == ".tsv" or mime == "text/tab-separated-values" else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    rows = []
    clipped = truncated
    try:
        for row in islice(reader, CSV_ROWS + 1):
            if len(rows) == CSV_ROWS:
                clipped = True
                break
            clipped |= len(row) > CSV_COLUMNS or any(len(s) > CSV_CELL_CHARS for s in row[:CSV_COLUMNS])
            rows.append([s[:CSV_CELL_CHARS] for s in row[:CSV_COLUMNS]])
    except csv.Error:
        if not (truncated and rows):
            return {"preview_unavailable": "table_parse_failed"}
    return {"table_rows": rows, "truncated": clipped}
