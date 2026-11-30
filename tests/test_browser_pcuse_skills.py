"""Bundled manuals are atomic dependencies; pure script helpers preserve evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers
from companion_v01.tools.handlers.computer_use import ComputerUseToolHandler
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler

ROOT = Path(__file__).parents[1]


class BrowserPcUseSkillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SkillRegistry(bundled_root=ROOT/'skills', managed_root=Path(self.temp.name)/'managed',
                                      execution_workspace_root=Path(self.temp.name))
        self.handlers = {'browser_page':BrowserPageToolHandler(), 'computer_use':ComputerUseToolHandler()}
        self.addCleanup(self.handlers['browser_page'].browser_runner.shutdown)
        self.context = ToolExecutionContext(profile_user_id='p', session_id='s', now_ts=1,
                                             visual_payload={}, client_mode='desktop_pet')

    def test_real_bundled_manifests_and_cyclic_manual_dependencies_load_once(self):
        discovery, _ = build_capability_discovery_handlers(self.handlers, profile_user_id='p',session_id='s',
                                                           skill_registry=self.registry)
        for tool, skill in [('browser_page','browser-automation'),('computer_use','pc-use')]:
            for selected in (tool, 'skill:'+skill):
                result = discovery['capability_load'].execute(call={'type':'capability_load','capability_ids':[selected]},context=self.context)
                receipt = json.loads(result.followup_context.split('\n',1)[1])
                self.assertEqual(receipt['status'], 'ok', receipt)
                self.assertEqual(set(receipt['accepted_ids']), {tool,'skill:'+skill})
                self.assertEqual(len(result.tool_instruction_documents), 1)
                doc = result.tool_instruction_documents[0]
                self.assertEqual(len(doc['members']), 2)
                loaded = self.registry.load(skill)
                self.assertEqual(loaded.status, 'loaded')
                self.assertIn(loaded.content, doc['content'])
                self.assertIn('ToolCallResult', doc['content'])
                self.assertNotIn('computer_use guide v16', doc['content'])
                self.assertNotIn('Filter saved', doc['content'])  # script bodies stay on demand

    def test_missing_or_over_budget_manual_rejects_the_entire_load(self):
        for registry, limit in [(None,524288),(self.registry,64)]:
            discovery, catalog = build_capability_discovery_handlers(self.handlers, profile_user_id='p',session_id='s',
                skill_registry=registry, load_max_bytes=limit)
            result = discovery['capability_load'].execute(call={'type':'capability_load','capability_ids':['browser_page']},context=self.context)
            receipt = catalog.load(['browser_page'])
            self.assertEqual(receipt['status'], 'rejected',receipt)
            self.assertEqual(receipt['accepted_ids'], [])
            self.assertFalse(result.tool_instruction_documents)

    def _script(self, skill, filename, data, *extra):
        resource = 'scripts/'+filename
        loaded = self.registry.load(skill,resource=resource)
        self.assertEqual(loaded.status, 'loaded')
        self.assertEqual(loaded.execution_path, skill+'/'+resource)
        path = Path(self.temp.name)/'data.json'
        path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        return subprocess.run([sys.executable,str(ROOT/'skills'/skill/resource), '--input',str(path),
            '--contains','Ready',*extra],capture_output=True,text=True,encoding='utf-8')

    def test_browser_filter_is_bounded_and_marks_unknown_completeness(self):
        p = self._script('browser-automation','filter_capture.py',{'pages':[{'text':'Ready 甲\nother\nReady 乙',
            'candidates':[{'candidate_index':1,'title':'Ready','url':'https://example.com'}]}]},'--limit','1')
        self.assertEqual(p.returncode,0,p.stderr)
        value = json.loads(p.stdout)
        self.assertEqual(value['matching_lines'],2)
        self.assertEqual(value['lines'],['Ready 甲'])
        self.assertFalse(value['complete'])
        self.assertTrue(value['limited'])
        self.assertEqual(value['rows'][0]['candidate_index'],1)
        bad = self._script('browser-automation','filter_capture.py',{'text':False})
        self.assertEqual(bad.returncode,2)

    def test_pc_filter_preserves_null_false_and_does_not_accept_columns_presentation(self):
        row = {'element_id':'element','name':'Ready','enabled':False,'value':None}
        p = self._script('pc-use','filter_elements.py',{'elements':[row], 'context_ref':'context', 'text_complete':False})
        self.assertEqual(p.returncode,0,p.stderr)
        value = json.loads(p.stdout)
        self.assertEqual(value['elements'],[row])
        self.assertFalse(value['text_complete'])
        bad = self._script('pc-use','filter_elements.py',{'elements':{'format':'columns-v1','groups':[]}})
        self.assertEqual(bad.returncode,2)
