"""Documentation checks use disposable files and never import the backend."""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.check_backend_documentation import check, heading_anchors, links, main, source_symbols


class BackendDocumentationChecks(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.write('companion_v01/README.md', '# Module\n')

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_module_without_cards_is_valid_and_never_imported(self):
        self.write('companion_v01/work.py', "raise RuntimeError('must never import')\ndef run(): pass\n")
        self.write('companion_v01/new_module/README.md', '# A free module map\nPlain prose.\n')
        result = check(self.root)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['cards'], 0)
        self.assertEqual(result['documents'], 2)
        self.assertEqual(result['source_files'], 1)
        self.assertEqual(result['advisories'], [])

    def test_readme_without_cards_is_still_checked(self):
        self.write('companion_v01/new_module/README.md', '[missing](gone.py)\n')
        errors = check(self.root)['errors']
        self.assertEqual(len(errors), 1)
        self.assertIn('new_module/README.md:1: 链接目标不存在', errors[0])

    def test_free_mechanism_notes_and_legacy_cards_have_no_template_gate(self):
        for name in ('docs/mechanism.md', 'new_module/docs/notes/flow.md', 'docs/files/old.md'):
            self.write('companion_v01/' + name, '# Free headings\n\nProse without tags.\n### R01\n### R01\n')
        result = check(self.root)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['documents'], 4)
        self.assertEqual(result['cards'], 1)

    def test_all_mechanism_notes_are_checked_without_readme_links(self):
        self.write('companion_v01/new_module/docs/notes/flow.md', '[bad](gone.md)')
        self.assertIn('new_module/docs/notes/flow.md:1', check(self.root)['errors'][0])

    def test_existing_development_entries_are_checked_not_historical_records(self):
        entries = ('AGENTS.md', 'docs/README.md', 'docs/DEVELOPMENT.md', 'docs/PROJECT_MAP.md',
                   'docs/reference/development_documentation.md')
        for name in entries:
            self.write(name, '[missing](gone.md)')
        self.write('docs/plans/history.md', '[historical link](old-file.py)')
        result = check(self.root)
        self.assertEqual(result['documents'], 6)
        self.assertEqual(len(result['errors']), 5)
        self.assertFalse(any('history.md' in error for error in result['errors']))

    def test_existing_historical_target_is_not_recursively_checked(self):
        self.write('companion_v01/README.md', '[history](../docs/plans/history.md)')
        self.write('docs/plans/history.md', '[old](gone.py)')
        self.assertEqual(check(self.root)['errors'], [])

    def test_documentation_index_checks_anchors_without_expanding_history(self):
        self.write('docs/README.md', '[current](reference/current.md#checks)\n'
                   '[history](plans/history.md)\n')
        self.write('docs/reference/current.md', '# Checks\n')
        self.write('docs/plans/history.md', '[old](gone.py)\n')
        self.assertEqual(check(self.root)['errors'], [])
        self.write('docs/reference/current.md', '# Renamed\n')
        errors = check(self.root)['errors']
        self.assertEqual(len(errors), 1)
        self.assertIn('docs/README.md:1: Markdown 锚点不存在', errors[0])

    def test_directory_external_and_percent_encoded_links(self):
        self.write('companion_v01/space name.md', '# 标题\n')
        self.write('companion_v01/README.md', '[dir](.)\n[space](space%20name.md#%E6%A0%87%E9%A2%98)\n'
                   '[web](https://example.test/missing)\n[mail](mailto:test@example.test)\n')
        result = check(self.root)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['local_links'], 2)

    def test_missing_target_and_anchor_have_precise_locations(self):
        self.write('companion_v01/README.md', '# Module\n[bad](gone.md)\n[anchor](#missing)\n')
        errors = check(self.root)['errors']
        self.assertEqual(len(errors), 2)
        self.assertIn('README.md:2: 链接目标不存在', errors[0])
        self.assertIn('README.md:3: Markdown 锚点不存在', errors[1])

    def test_fenced_examples_and_inline_code_are_not_links(self):
        self.write('companion_v01/README.md', '```md\n[bad](gone.md)\n```\n'
                   '~~~md\n[bad](gone.md)\n~~~\n`[bad](gone.md)`\n')
        self.assertEqual(check(self.root)['errors'], [])

    def test_source_symbols_are_optional_but_explicit_evidence_is_checked(self):
        self.write('companion_v01/work.py', 'class Service:\n    def run(self): pass\nVALUE = 1\n')
        self.write('companion_v01/docs/flow.md', '[依据] [source](../work.py)：`Service.run`、`VALUE`。\n')
        self.assertEqual(check(self.root)['errors'], [])
        self.write('companion_v01/docs/flow.md', '[依据] [source](../work.py)：`Service.missing`。\n')
        self.assertIn('依据符号不存在: companion_v01/work.py:Service.missing', check(self.root)['errors'][0])

    def test_test_source_outside_backend_can_supply_explicit_evidence(self):
        self.write('tests/check_example.py', 'def test_behavior(): pass\n')
        self.write('companion_v01/README.md', '[依据] [test](../tests/check_example.py): `test_behavior`\n')
        self.assertEqual(check(self.root)['errors'], [])
        self.write('companion_v01/README.md', '[依据] [test](../tests/check_example.py): `invented`\n')
        self.assertIn('依据符号不存在', check(self.root)['errors'][0])

    def test_fenced_evidence_and_unmarked_prose_do_not_validate_symbols(self):
        self.write('companion_v01/work.py', 'def run(): pass\n')
        self.write('companion_v01/README.md', '```md\n[依据] [source](work.py)：`invented`\n```\n'
                   '[source](work.py)：`invented` is an example, not declared evidence.\n')
        self.assertEqual(check(self.root)['errors'], [])

    def test_source_header_bare_markdown_and_comment_links_are_checked(self):
        self.write('companion_v01/docs/flow.md', '# Flow\n')
        self.write('companion_v01/bare.py', '"""Purpose.\n[关系说明] docs/flow.md#flow\n"""\n')
        self.write('companion_v01/link.py', '"""[关系说明] [flow](docs/flow.md#flow)\n"""\n')
        self.write('companion_v01/comment.py', '# [关系说明] docs/flow.md\ndef run(): pass\n')
        result = check(self.root)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['source_doc_links'], 3)
        self.write('companion_v01/bare.py', '"""Purpose.\n[关系说明] docs/gone.md\n"""\n')
        self.write('companion_v01/link.py', '"""[关系说明] [flow](docs/flow.md#gone)\n"""\n')
        errors = check(self.root)['errors']
        self.assertEqual(len(errors), 2)
        self.assertIn('bare.py:2: 链接目标不存在', errors[0])
        self.assertIn('link.py:1: Markdown 锚点不存在', errors[1])

    def test_source_strings_function_docstrings_and_fenced_examples_are_ignored(self):
        self.write('companion_v01/work.py', '''"""Purpose.
```md
[关系说明] docs/missing.md
```
Ordinary [example](missing.md).
"""
EXAMPLE = "[关系说明] missing.md"
def run():
    """[关系说明] missing.md"""
    # [关系说明] missing.md
    return "[example](missing.md)"
''')
        result = check(self.root)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['source_doc_links'], 0)

    def test_only_referenced_or_header_documented_source_is_parsed(self):
        self.write('companion_v01/unrelated.py', 'def broken(:\n')
        self.assertEqual(check(self.root)['errors'], [])
        self.write('companion_v01/README.md', '[依据] [source](unrelated.py)：`broken`\n')
        self.assertIn('源码无法解析', check(self.root)['errors'][0])

    def test_header_parse_failure_and_missing_backend_are_diagnostics(self):
        self.write('companion_v01/bad.py', '# [关系说明] docs/gone.md\ndef broken(:\n')
        self.assertIn('源码无法解析', check(self.root)['errors'][0])
        self.assertIn('后端目录不存在', check(self.root / 'missing')['errors'][0])

    def test_cli_json_and_plain_output_report_exit_status(self):
        for json_mode in (False, True):
            output = io.StringIO()
            with redirect_stdout(output):
                exit_code = main(['--root', str(self.root)] + (['--json'] if json_mode else []))
            self.assertFalse(exit_code)
            if json_mode:
                self.assertEqual(json.loads(output.getvalue())['errors'], [])
            else:
                self.assertIn('documents=1', output.getvalue())
        self.write('companion_v01/README.md', '[missing](gone.md)')
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(main(['--root', str(self.root), '--json']))
        self.assertEqual(len(json.loads(output.getvalue())['errors']), 1)

    def test_cli_runs_from_another_directory(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/check_backend_documentation.py'
        run = subprocess.run([sys.executable, str(script), '--root', str(self.root), '--json'],
                             cwd=self.directory.name, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['errors'], [])

    def test_markdown_titles_references_and_heading_anchors(self):
        text = '# 标题 `One`\n# 标题 One\n~~~md\n[x](missing.md)\n~~~\n[x](real.md#标题-one "title")\n'
        self.assertEqual(heading_anchors(text), {'标题-one', '标题-one-1'})
        self.assertEqual(list(links(text)), [(6, 'real.md#标题-one')])
        self.assertEqual(heading_anchors('Title\n=====\n<a id="explicit"></a>\n'), {'title', 'explicit'})
        self.assertEqual(list(links('[x](<space name.md>)')), [(1, 'space name.md')])
        self.assertEqual(list(links('[x](name(part).md)')), [(1, 'name(part).md')])
        self.assertIn((1, 'real.md'), list(links('[x][ref]\n[ref]: real.md\n')))

    def test_symbol_inventory_is_static(self):
        tree = ast.parse('VALUE = 1\nclass Service:\n    def run(self): pass\n')
        self.assertTrue({'VALUE', 'Service', 'Service.run'}.issubset(source_symbols(tree)))


if __name__ == '__main__':
    unittest.main()
