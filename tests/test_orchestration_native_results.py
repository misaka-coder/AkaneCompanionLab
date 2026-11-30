"""Real host project/goal structured results are not display-text parsing."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


class OrchestrationNativeResultsTests(unittest.TestCase):
    def test_parallel_read_previews_keep_original_lines_and_independent_readback(self):
        with tempfile.TemporaryDirectory() as tmp, patch("config.DATA_DIR", tmp):
            engine = _build_real_engine(tmp)
            base = Path(tmp)
            for name in ("left", "right"):
                (base / f"{name}.txt").write_text(
                    "\n".join(f"{name}-{i:03d}: " + name * 95 for i in range(1, 241)), encoding="utf-8",
                )
            (base / "unused.txt").write_text("UNSELECTED_CHILD_BODY", encoding="utf-8")
            source = {name: str(base / f"{name}.txt") for name in ("left", "right", "unused", "missing")}
            code = f"""
                const paths = {json.dumps(source)};
                const read = (name, start_line) => tools.call('project_inspect',
                    {{action:'read', path:paths[name], start_line, line_count:210}});
                const [left, right, missing, unused] = await Promise.all([
                    read('left', 11), read('right', 21), read('missing', 1), read('unused', 1)
                ]);
                return {{left: left.data, right, missing, note: 'one\\ntwo'}};
            """
            call = {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code": code}}
            try:
                result, _ = _dispatch_model_call(engine, call, profile_user_id="alice", session_id="parallel-pages",
                                                 now_ts=1712400000, client_context=_desktop_client())
                structured = result.capability_result.value
                self.assertEqual(structured["value"]["left"]["lines"][0]["line"], 11)
                self.assertEqual(structured["value"]["right"]["data"]["lines"][0]["line"], 21)
                self.assertEqual(structured["value"]["note"], "one\ntwo")
                feedback = result.followup_context
                self.assertIn("11 | left-011:", feedback)
                self.assertIn("21 | right-021:", feedback)
                self.assertIn("\none\ntwo", feedback)
                self.assertIn("project_inspect · call · rejected", feedback)
                self.assertNotIn("UNSELECTED_CHILD_BODY", feedback)
                self.assertNotIn('"lines":[', feedback)
                self.assertLessEqual(len(feedback.split("【结果展示不完整】")[0].rstrip()), 16000)
                self.assertFalse(result.followup_envelope.complete)
                self.assertEqual(result.followup_envelope.continuation["type"], "inspect_generated_file")

                sections = feedback.split("【子调用 ")
                for name, other in (("left", "right"), ("right", "left")):
                    section = next(section for section in sections if f" | {name}-" in section)
                    self.assertIn(f"{name}.txt", section)
                    self.assertIn("本项仅显示预览", section)
                    self.assertIn("原工具后续页", section)
                    self.assertIn("project_inspect({", section)
                    ref = next(row["task_ref"] for row in structured["subcalls"] if section.startswith(row["call_ref"] + "】"))
                    self.assertIn("回读本项", section)
                    self.assertIn(f'read_task_output({{"task_ref":"{ref}"}})', section)
                    readback, _ = _dispatch_model_call(
                        engine, {"type": "read_task_output", "task_ref": ref},
                        profile_user_id="alice", session_id="parallel-pages", now_ts=1712400001,
                        client_context=_desktop_client(),
                    )
                    self.assertIn(f"{name}-060:", readback.followup_context)
                    self.assertNotIn(f"{other}-060:", readback.followup_context)
            finally:
                engine.close()

    def test_read_pages_reconstruct_source_without_display_headers(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            source = Path(tmp) / 'large.txt'
            body = '甲乙' * 30000 + '\nfinal'
            source.write_text(body, encoding='utf-8')
            try:
                code = """
let args = {action:'read',path:SOURCE};
let text = '';
let pages = 0;
let complete = false;
do {
  const page = await tools.call('project_inspect',args);
  if(page.kind !== 'ok') return page;
  text += page.data.lines.map(line => line.text + (line.complete ? '\\n' : '')).join('');
  complete = page.data.complete;
  args = page.data.continuation;
  if(args) delete args.type;
  pages++;
} while(!complete && pages < 20);
return {pages,complete,text};
""".replace('SOURCE', json.dumps(str(source)))
                result, _ = _dispatch_model_call(engine,
                    {'type':'capability_invoke','capability_id':'capability_exec',
                     'arguments':{'code':code,'timeout_seconds':40}},
                    profile_user_id='alice',session_id='native-pages',
                    now_ts=1712400000,client_context=_desktop_client())
                cap = result.capability_result
                payload = cap.value if cap.has_value else cap.content
                self.assertEqual(payload['status'], 'completed', payload)
                self.assertTrue(payload['value']['complete'], payload)
                self.assertGreater(payload['value']['pages'], 1)
                self.assertEqual(payload['value']['text'], body + '\n')
            finally:
                engine.close()

    def test_project_read_search_write_and_goal_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            source = Path(tmp) / 'input.txt'
            source.write_text('alpha\nbeta\ngamma\n', encoding='utf-8')
            try:
                code = """
const read = await tools.call('project_inspect', {action:'read',path:SOURCE,line_count:2});
const search = await tools.call('project_inspect', {action:'search',path:SOURCE,query:'beta'});
const write = await tools.call('write_file', {path:OUTPUT,content:'written'});
const edit = await tools.call('edit', {path:OUTPUT,old_string:'written',new_string:'edited',expected_revision:write.data.revision});
const patch = await tools.call('apply_patch', {cwd:ROOT,patch:`*** Begin Patch\n*** Update File: output.txt\n@@\n-edited\n+patched\n*** End Patch`});
const created = await tools.call('manage_goal', {action:'create',objective:'test program goal'});
const found = await tools.call('manage_goal', {action:'get',goal_id:created.data.goal.goal_id});
const cancelled = await tools.call('manage_goal', {action:'cancel',goal_id:found.data.goal.goal_id,expected_revision:found.data.goal.revision});
return {read,search,write,edit,patch,created,found,cancelled};
""".replace('SOURCE', json.dumps(str(source))).replace('OUTPUT', json.dumps(str(Path(tmp) / 'output.txt'))).replace('ROOT', json.dumps(tmp))
                result, _ = _dispatch_model_call(engine,
                    {'type':'capability_invoke','capability_id':'capability_exec',
                     'arguments':{'code':code,'timeout_seconds':40}},
                    profile_user_id='alice',session_id='native-results',
                    now_ts=1712400000,client_context=_desktop_client())
                cap = result.capability_result
                payload = cap.value if cap.has_value else cap.content
                self.assertEqual(payload['status'], 'completed', payload)
                values = payload['value']
                for name, child in values.items():
                    self.assertEqual(child['status'], 'succeeded', (name,child))
                self.assertEqual([row['text'] for row in values['read']['data']['lines']], ['alpha','beta'])
                self.assertTrue(values['read']['data']['revision'].startswith('rev'))
                self.assertIn('next_range_call', values['read']['data']['diagnostics'])
                self.assertEqual(values['search']['data']['entries'][0]['value']['line'], 2)
                self.assertTrue(values['found']['data']['goal']['goal_id'].startswith('goal'))
                self.assertNotIn('profile_user_id', values['found']['data']['goal'])
                self.assertTrue(values['patch']['data']['files'][0]['revision'].startswith('rev'))
                self.assertEqual((Path(tmp) / 'output.txt').read_text(encoding='utf-8'), 'patched')
            finally:
                engine.close()
