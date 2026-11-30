"""Filter saved browser .data. No host bridge, network, or page code execution."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True)
    parser.add_argument('--contains', required=True)
    parser.add_argument('--limit', type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.limit <= 500:
        parser.error('limit must be 1..500')
    try:
        data = json.loads(Path(args.input).read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError('expected an object containing browser data')
        pages = data.get('pages', [data])
        if not isinstance(pages, list) or not all(isinstance(p, dict) for p in pages):
            raise ValueError('pages must be object rows')
        needle = args.contains.casefold()
        lines, rows = [], []
        for page in pages:
            text = page.get('text', '')
            if not isinstance(text, str):
                raise ValueError('text must be a string')
            lines.extend(line for line in text.splitlines() if needle in line.casefold())
            for field in ('candidates', 'elements'):
                values = page.get(field, [])
                if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):
                    raise ValueError(f'{field} must be object rows')
                rows.extend(row for row in values if needle in json.dumps(row, ensure_ascii=False).casefold())
        print(json.dumps({'lines': lines[:args.limit], 'rows': rows[:args.limit],
                          'matching_lines': len(lines), 'matching_rows': len(rows),
                          'complete': data.get('complete') is True,
                          'limited': len(lines) > args.limit or len(rows) > args.limit}, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f'invalid input: {exc}\n')


if __name__ == '__main__':
    main()
