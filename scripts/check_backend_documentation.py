"""Check documentation links and explicit source evidence without importing code.

Run from any directory: python scripts/check_backend_documentation.py [--json].
Checks backend maps, mechanism notes, development entries and source doc links.
This static check does not prove runtime relationships or documentation completeness.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from functools import cache
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


# Inline links, including angle-delimited paths, optional titles and parentheses.
LINK = re.compile(r'\[[^\]\n]*\]\(\s*(?:<([^>]+)>|((?:[^\s()\\]|\\.|\([^()]*\))+))(?:\s+["\'][^\n]*?["\'])?\s*\)')
INLINE_CODE = re.compile(r'(`+).*?\1')


def markdown_lines(text):
    """Exclude fenced examples; preserve line numbers for diagnostics."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None:
            yield number, line


def links(text):
    """Read inline and defined reference links, not literal code examples."""
    lines = [(number, INLINE_CODE.sub("", line)) for number, line in markdown_lines(text)]
    definitions = {}
    for number, line in lines:
        match = re.match(r'^\s*\[([^]]+)\]:\s*(?:<([^>]+)>|(\S+))', line)
        if match:
            target = match[2] or match[3]
            definitions[match[1].casefold()] = target
            yield number, target
    for number, line in lines:
        if re.match(r'^\s*\[[^]]+\]:', line):
            continue
        for match in LINK.finditer(line):
            yield number, match[1] or match[2]
        for match in re.finditer(r'\[([^]]+)\]\[([^]]*)\]', LINK.sub("", line)):
            key = (match[2] or match[1]).casefold()
            if key in definitions:
                yield number, definitions[key]


@cache
def heading_anchors(text):
    anchors, seen = set(), Counter()
    previous = ""
    for _, line in markdown_lines(text):
        anchors.update(re.findall(r'<(?:a|h[1-6])\b[^>]*\b(?:id|name)=["\']([^"\']+)["\']', line, re.I))
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        heading = match[1] if match else previous if re.fullmatch(r'\s*(?:=+|-+)\s*', line) else ""
        previous = line.strip()
        if not heading:
            continue
        heading = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", heading)
        heading = re.sub(r'<[^>]+>', '', heading)
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        count = seen[slug]
        seen[slug] += 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


@cache
def source_symbols(tree):
    found = set()

    def visit(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                found.update((child.name, name))
                visit(child, name + ".")
            elif isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            found.update((name.id, prefix + name.id))
            else:
                visit(child, prefix)

    visit(tree)
    return found


def source_documentation(text, tree):
    """Only the module docstring and leading comments can declare doc links."""
    lines = text.splitlines()
    first = tree.body[0] if tree.body else None
    end = first.lineno - 1 if first else len(lines)
    header = [line.lstrip().removeprefix('#').lstrip() for line in lines[:end]]
    if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)):
        # Preserve physical line positions, including a one-line docstring.
        header.extend(first.value.value.splitlines())
    return '\n'.join(header)


def relationship_links(text):
    for number, line in markdown_lines(text):
        if '[关系说明]' not in line:
            continue
        declaration = line.partition('[关系说明]')[2].strip()
        matches = list(links(declaration))
        if matches:
            for _, target in matches:
                yield number, target
        else:
            match = re.match(r'`?([^\s`<>]+?\.md(?:#[\w\-]+)?)', declaration)
            if match:
                yield number, match[1]


def check(root):
    root = Path(root).resolve()
    backend = root / "companion_v01"
    errors = []
    result = dict(cards=0, source_files=0, relations=0, documents=0, local_links=0,
                  source_doc_links=0, metrics={}, errors=errors, advisories=[])
    if not backend.is_dir():
        errors.append("companion_v01: 后端目录不存在")
        return result

    @cache
    def read(path):
        return path.read_text(encoding="utf-8-sig")

    def issue(document, message, number=None):
        location = os.path.relpath(document, root).replace('\\', '/')
        errors.append(f"{location}{':' + str(number) if number else ''}: {message}")

    @cache
    def local(document, target):
        url = urlsplit(target)
        if url.scheme or url.netloc:
            return None, None
        path = unquote(url.path)
        destination = Path(os.path.abspath(document.parent / path)) if path else document
        return destination, unquote(url.fragment)

    @cache
    def tree(source):
        try:
            return ast.parse(read(source), filename=str(source))
        except SyntaxError as exc:
            issue(source, f"源码无法解析: {exc.msg}", exc.lineno)
            return None

    def check_link(document, number, value):
        destination, anchor = local(document, value)
        if destination is None:
            return
        result['local_links'] += 1
        if not destination.exists():
            issue(document, f"链接目标不存在: {value}", number)
        elif anchor and destination.is_file() and destination.suffix.lower() == ".md":
            if anchor not in heading_anchors(read(destination)):
                issue(document, f"Markdown 锚点不存在: {value}", number)

    # Discovery is independent of whether a module has any per-file cards.
    documents = set(backend.rglob('README.md'))
    documents.update(backend.glob('**/docs/**/*.md'))
    for name in ('AGENTS.md', 'docs/README.md', 'docs/DEVELOPMENT.md', 'docs/PROJECT_MAP.md',
                 'docs/reference/development_documentation.md'):
        path = root / name
        if path.is_file():
            documents.add(path)
    result['documents'] = len(documents)
    result['cards'] = len(list(backend.glob('**/docs/files/**/*.md')))
    for document in sorted(documents):
        text = read(document)
        for number, value in links(text):
            check_link(document, number, value)
        # Optional explicit evidence syntax: [依据] [source](file.py)：`Symbol`.
        # Ordinary prose/code spans never acquire a symbol-validation obligation.
        for number, line in markdown_lines(text):
            if '[依据]' not in line:
                continue
            matches = list(LINK.finditer(line))
            for index, match in enumerate(matches):
                destination, _ = local(document, match[1] or match[2])
                if (destination is None or destination.suffix != '.py'
                        or not destination.is_file() or not destination.is_relative_to(root)):
                    continue
                tail = line[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(line)]
                evidence = re.match(r'\s*[：:]([^；;]*)', tail)
                if not evidence:
                    continue
                parsed = tree(destination)
                if parsed is None:
                    continue
                for symbol in re.findall(r'`([^`]+)`', evidence[1]):
                    if not re.fullmatch(r'[A-Za-z_]\w*(?:\.\w+)*', symbol):
                        continue
                    # Instance/runtime attributes still require source review.
                    if '.' in symbol and symbol[0].islower():
                        continue
                    if symbol not in source_symbols(parsed):
                        issue(document, f"依据符号不存在: {destination.relative_to(root).as_posix()}:{symbol}", number)

    sources = sorted(backend.rglob('*.py'))
    result['source_files'] = len(sources)
    for source in sources:
        if '[关系说明]' not in read(source):
            continue
        parsed = tree(source)
        if parsed is None:
            continue
        for number, target in relationship_links(source_documentation(read(source), parsed)):
            result['source_doc_links'] += 1
            check_link(source, number, target)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true", help="输出完整检查结果")
    args = parser.parse_args(argv)
    result = check(args.root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"documents={result['documents']} links={result['local_links']} source_doc_links={result['source_doc_links']} errors={len(result['errors'])}")
        for error in result["errors"]:
            print(error)
        print("核对模块地图、机制说明和开发入口的链接及显式源码依据；运行时关系仍需源码与行为验证。")
    return bool(result["errors"])


if __name__ == "__main__":
    raise SystemExit(main())
