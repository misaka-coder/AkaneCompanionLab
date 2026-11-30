"""Persistent domain handles and append-only prompt snapshots use one mapping."""
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.prompts.context.goals import resolve_goal_snapshot
from companion_v01.tools.protocol.references import (
    object_reference, resolve_object_reference, memory_reference_scope,
)
from tests.test_goal_prompt_snapshot import goal


class ModelObjectReferenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'jobs.db'
        self.store = HostJobStore(self.db)
        self.coords = dict(profile_user_id='worker', session_id='worker', character_pack_id='')

    def reference(self, identifier, kind='goal'):
        return object_reference(self.store, kind=kind, identifier=identifier, coordinates=self.coords)

    def test_reopen_keeps_reference_and_original_id_compatibility(self):
        identity = 'goal_' + 'a' * 32
        self.assertEqual(self.reference(identity), 'goal1')
        reopened = HostJobStore(self.db)
        self.assertEqual(object_reference(reopened, kind='goal', identifier=identity, coordinates=self.coords), 'goal1')
        for value in ('goal1', identity):
            self.assertEqual(resolve_object_reference(reopened, kind='goal', reference=value,
                                                     coordinates=self.coords), identity)
        self.assertEqual(self.reference('question_' + 'b' * 32, 'question'), 'question1')

    def test_reference_uses_domain_scope_and_does_not_claim_foreign_object(self):
        self.reference('goal-original')
        with self.assertRaisesRegex(ValueError, 'goal_reference_unknown'):
            resolve_object_reference(self.store, kind='goal', reference='goal1',
                                     coordinates={**self.coords, 'session_id': 'different'})
        # A same-number memory/card handle is independent from the domain object.
        self.assertEqual(self.store.tool_reference(scope=memory_reference_scope(**self.coords),
                                                  kind='mem', target='tool-source'), 'mem1')
        self.assertEqual(self.reference('goal-original'), 'goal1')

    def test_goal_snapshot_spec_uses_short_handle_and_tracks_content_hash(self):
        raw = goal(goal_id='goal_' + 'c' * 32)
        engine = NS(goal_service=NS(get_current=lambda **_: raw), job_store=self.store)
        request = NS(**self.coords)
        first = resolve_goal_snapshot(engine, request)
        self.assertIsNotNone(first)
        self.assertEqual(first.goal_ref, 'goal1')
        self.assertIn('"goal_id": "goal1"', first.full_snapshot_text)
        self.assertNotIn(raw['goal_id'], first.full_snapshot_text)
        self.assertNotIn('profile_user_id', first.full_snapshot_text)

        raw['revision'], raw['status'] = 2, 'paused'
        paused = resolve_goal_snapshot(engine, request)
        self.assertIsNotNone(paused)
        self.assertEqual(paused.content_hash, first.content_hash)
        self.assertIn('goal1 (rev=2): status -> paused', paused.status_delta_text)
        self.assertNotIn(raw['objective'], paused.status_delta_text)

        raw['revision'], raw['objective'] = 3, 'Changed by a real later action'
        updated = resolve_goal_snapshot(engine, request)
        self.assertIsNotNone(updated)
        self.assertNotEqual(updated.content_hash, first.content_hash)
        self.assertIn('"goal_id": "goal1"', updated.full_snapshot_text)
        self.assertIn('"revision": 3', updated.full_snapshot_text)

        raw['status'] = 'complete'
        closed = resolve_goal_snapshot(engine, request)
        self.assertIsNotNone(closed)
        self.assertIn('goal1 (rev=3): status -> complete', closed.status_delta_text)
        self.assertNotIn('Changed by a real later action', closed.status_delta_text)
        self.assertEqual(raw['goal_id'], 'goal_' + 'c' * 32)


if __name__ == '__main__':
    unittest.main()
