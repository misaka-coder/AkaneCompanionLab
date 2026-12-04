"""A displayed final is branchable only through the exact source committed by the real engine."""
import asyncio
import unittest
from unittest.mock import patch

from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from tests.test_custom_prompt_api_wire import CustomPromptApiWireTests as _Wire


class WorkbenchNodeForkWireTests(unittest.TestCase):
    setUp = _Wire.setUp
    wire_jobs = _Wire.wire_jobs
    wire_model = _Wire.wire_model
    mount = _Wire.mount

    def test_committed_role_final_proves_actual_history_node(self):
        _, _, desk, svc, scope = self.mount([{'role':'assistant','content':'<line>exact-role-answer</line>'}])
        out = self.engine.process_turn({**desk, 'client_mode':'desktop_pet','message':'role-cut-input',
            '_memory_desktop_ref':scope.conversation_ref,'source_message_id':'role-cut'})
        self.assertTrue(out.get('_workbench_final_source'), out)
        final = svc.final_data(out)
        self.assertEqual(final['fork_after_source_id'], out['_workbench_final_source'])
        history = svc.history(scope,'',view='conversation')['messages']
        self.assertTrue(next(r for r in history if r['source_id']==final['fork_after_source_id'])['fork_after_available'])

    def test_work_final_to_idle_fork_to_next_sdk_request(self):
        http, _, desk, svc, scope = self.mount([{'role':'assistant','content':t} for t in ('wire-early-answer','wire-future-answer','wire-child-answer')])
        self.engine.agent_reply_senders.register('desktop_workbench',build_workbench_reply_sender(svc))
        agent=svc.sessions.create(scope,name='Source',request_id='s',working_directory=str(self.root))['agent_id']
        def send(a, text, rid):
            with patch.object(svc,'history_boundary',return_value=0):
                receipt=asyncio.run(svc.submit(scope,agent_id=a,text=text,request_id=rid))
            self.assertTrue(receipt['ok'],receipt)
            self.assertTrue(self.background.wait_idle(lane='subagents',timeout=20))
            self.assertEqual(self.jobs.get(receipt['job_id'],owner=scope.owner).status,'succeeded')
        send(agent,'wire-early-input','a')
        events=svc.events(scope,agent,limit=200)['events']
        final=next(e for e in events if e['type']=='final')
        self.assertTrue(final['data'].get('fork_after_available'),final)
        self.assertTrue(any(e['type']=='input' and e['data'].get('fork_after_available') for e in events),events)
        send(agent,'wire-future-input','b')
        response=http.post('/api/bots/one/workbench/branches',json={**desk,'agent_id':agent,'request_id':'fork','mode':'fork_after','event_id':f"event:{final['sequence']}"})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len(self.wire_requests),2)
        fork = response.json()
        self.assertIs(fork['branch']['prefix_history_available'], True)
        child = fork['agent_id']
        def get(path, target=child, **params):
            return http.get('/api/bots/one/workbench/'+path, params={**desk, 'agent_id':target, **params})
        def prefix(target=child, **params):
            page = get('history',target,view='fork_prefix',**params)
            self.assertEqual(page.status_code, 200, page.text)
            return page.json()
        # Do not inspect the live ancestor, initialize an agent, or borrow any historical
        # checkpoint to render this pure-fork view (including older finals with no event anchor).
        with patch.object(svc.branches,'lineage', side_effect=AssertionError('unexpected lineage read')), \
             patch.object(svc.engine.memcore_manager,'_get_system', side_effect=AssertionError('unexpected runtime')):
            self.assertEqual(get('events',view='local',latest=True).json()['events'], [])
            newest = prefix(limit=1)
            self.assertTrue(newest['has_more'], newest)
            self.assertEqual(newest['messages'][0]['content'],'wire-early-answer')
            older = prefix(limit=1,before=newest['next_before_seq'])
            self.assertFalse(older['has_more'],older)
            self.assertEqual(older['messages'][0]['content'],'wire-early-input')
            self.assertEqual(set(older['messages'][0]), {'seq_no','role','content','timestamp'})
        self.assertEqual(get('history',agent,view='fork_prefix').status_code,400)
        self.assertEqual(get('history',view='fork_prefix',user_id='wrong-desktop').status_code,400)
        send(child,'wire-child-input','c')
        rows = get('events',view='local',latest=True).json()['events']
        self.assertNotIn('wire-early-',str(rows)); self.assertNotIn('wire-future-',str(rows))
        self.assertIn('wire-child-input',str(rows)); self.assertIn('wire-child-answer',str(rows))
        self.assertEqual([r['content'] for r in prefix(before=999999)['messages']],['wire-early-input','wire-early-answer'])
        own_input = next(e for e in rows if e['type']=='input')
        nested = http.post('/api/bots/one/workbench/branches',json={**desk,'agent_id':child,'request_id':'nested',
            'mode':'fork_after','event_id':f"event:{own_input['sequence']}"})
        self.assertEqual(nested.status_code,200,nested.text)
        grandchild = nested.json()['agent_id']
        self.assertEqual(get('events',grandchild,view='local').json()['events'],[])
        self.assertEqual([r['content'] for r in prefix(grandchild)['messages']],
                         ['wire-early-input','wire-early-answer','wire-child-input'])
        wire=str(self.wire_requests[-1]['messages'])
        self.assertIn('wire-early-answer',wire); self.assertIn('wire-early-input',wire)
        self.assertNotIn('wire-future-input',wire); self.assertNotIn('wire-future-answer',wire)

del _Wire
