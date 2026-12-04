from pathlib import Path
import re
import tempfile
import unittest

from companion_v01.skills.registry import SkillRegistry


class AkaneHandbookTests(unittest.TestCase):
    def test_bundled_map_loads_each_reference_without_a_shell(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            registry = SkillRegistry(bundled_root=root / 'skills', managed_root=Path(temp) / 'managed',
                                     execution_workspace_root=Path(temp) / 'workspace')
            name = 'akane-handbook'
            catalog = registry.prompt_catalog(available_tool_names={'load_skill'})
            self.assertIn(name, catalog)
            self.assertNotIn('DEEPSEEK_SEARCH_API_KEY', catalog)
            guide = registry.load(name)
            self.assertEqual((guide.source, guide.status), ('bundled', 'loaded'))
            refs = set(re.findall(r'`(references/[a-z]+\.md)`', guide.content))
            self.assertEqual(refs, set(guide.files))
            self.assertIn('references/search.md', refs)
            for ref in refs:
                result = registry.load(name, resource=ref)
                self.assertEqual(result.status, 'loaded', ref)
                self.assertTrue(result.content.strip(), ref)
