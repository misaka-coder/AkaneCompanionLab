"""Filter saved raw computer_use .data; never operate the device."""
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
        if not isinstance(data, dict) or not isinstance(data.get('elements'), list):
            raise ValueError('expected raw data.elements object rows, not model presentation')
        rows = data['elements']
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError('elements must contain only object rows')
        needle = args.contains.casefold()
        matches = [row for row in rows if needle in json.dumps(row, ensure_ascii=False).casefold()]
        print(json.dumps({'elements': matches[:args.limit], 'matching_count': len(matches),
                          'limited': len(matches) > args.limit,
                          'text_complete': data.get('text_complete') is True,
                          'ax_status': data.get('ax_status'), 'context_ref': data.get('context_ref')}, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f'invalid input: {exc}\n')


if __name__ == '__main__':
    main()
