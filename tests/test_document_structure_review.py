"""Regression checks for parser-owned facts and preserved material boundaries."""

from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import json
import unittest
from unittest.mock import patch

from companion_v01.materials.kinds import (
    DOCUMENT_KINDS, MATERIAL_KINDS, STORAGE_KIND_ALIASES, STORAGE_KINDS,
    WORKSPACE_KINDS, normalize_material_kind,
)
from companion_v01.model_runtime.contracts import ChatJSONResult, ChatJSONStreamResult
from companion_v01.model_runtime.parsing import (
    document_facts, json_structure_facts, speech_confirmed_in_raw,
)
from companion_v01.tools.handlers.attachments import InspectAttachmentToolHandler
from tests.test_final_response_contract import build_engine, drain, generation_args


class DocumentStructureReviewTests(unittest.TestCase):
    def test_retired_tool_fields_are_not_document_structure_facts(self):
        for damaged in ('broken', '[1,]', '{"bad":}', 'NaN,'):
            raw = '{"speech":"I will check.","metadata":' + damaged + ',"tool_call":{'
            with self.subTest(damaged=damaged):
                self.assertFalse(json_structure_facts(raw).external_text)
                self.assertFalse(hasattr(json_structure_facts(raw), "tool_call_pending"))

    def test_nested_and_quoted_tool_examples_do_not_become_intent(self):
        for raw in (
            '{"speech":"an example: \\"tool_call\\": {}","metadata":broken}',
            '{"speech":"done","metadata":{"tool_call":{}},"tail":broken}',
            '{"speech":"done","metadata":broken,"tool_call":null',
        ):
            with self.subTest(raw=raw):
                self.assertFalse(json_structure_facts(raw).external_text)

    def test_valid_result_facts_parse_once_at_construction(self):
        with patch('companion_v01.model_runtime.parsing.json.loads', wraps=json.loads) as loads:
            result = ChatJSONResult(parsed={"speech": "done"}, raw_text='{"speech":"done"}')
            self.assertEqual(loads.call_count, 1)
            self.assertFalse(document_facts(result).external_text)
            self.assertFalse(hasattr(document_facts(result), "tool_call_pending"))
            self.assertEqual(loads.call_count, 1)

    def test_stream_result_carries_the_same_document_facts(self):
        raw = '{"speech":"I will check.","metadata":broken,"tool_call":{'
        sync = ChatJSONResult(parsed={}, raw_text=raw)
        stream = ChatJSONStreamResult(
            parsed={}, raw_text=raw, elapsed_ms=0, error="",
            latest_emotion="", latest_speech="",
        )
        self.assertEqual(document_facts(sync), document_facts(stream))
        self.assertFalse(stream.external_text)

    def test_retired_json_field_does_not_force_either_transport_to_retry_proven_speech(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                class LLM:
                    calls = 0

                    def call_chat_json_result(self, **_kwargs):
                        self.calls += 1
                        if self.calls == 1:
                            return ChatJSONResult(
                                parsed={"speech": "I will check."},
                                raw_text='{"speech":"I will check.","metadata":broken,"tool_call":{',
                                fallback_used=True,
                            )
                        return ChatJSONResult(
                            parsed={"speech": "Finished."}, raw_text='{"speech":"Finished."}',
                        )

                    def stream_chat_json(self, **kwargs):
                        yield from ()
                        return self.call_chat_json_result(**kwargs)

                    def record_metric(self, _name):
                        pass

                llm = LLM()
                engine = build_engine(llm)
                engine._generation_max_attempts = lambda: 2
                if streaming:
                    _, output = drain(engine._stream_model_response(
                        inputs=ContextRequest(
                            **generation_args(),
                        ),
                    ))
                else:
                    output = engine._generate_model_response(
                        inputs=ContextRequest(
                            **generation_args(),
                        ),
                    )
                self.assertEqual(llm.calls, 1)
                self.assertEqual(output['speech'], 'I will check.')

    def test_recovered_json_speech_accepts_escaped_slashes(self):
        self.assertTrue(speech_confirmed_in_raw(r'{"speech":"see https:\/\/example.test\/a"', 'see https://example.test/a'))
        self.assertFalse(speech_confirmed_in_raw('{"speech":"other"}', 'host invented text'))


class MaterialAliasBoundaryReviewTests(unittest.TestCase):
    def test_record_alias_remains_specific_to_storage(self):
        self.assertEqual(
            normalize_material_kind('record', allowed=STORAGE_KINDS, fallback='file', aliases=STORAGE_KIND_ALIASES),
            'audio',
        )
        for allowed, fallback in ((MATERIAL_KINDS, 'any'), (WORKSPACE_KINDS, 'any'), (DOCUMENT_KINDS, 'document')):
            with self.subTest(allowed=allowed):
                self.assertEqual(normalize_material_kind('record', allowed=allowed, fallback=fallback), fallback)
        handler = InspectAttachmentToolHandler(attachment_service=None)
        self.assertEqual(handler.normalize_call({'type': 'inspect_attachment', 'kind': 'record'})['kind'], 'any')

    def test_existing_common_aliases_and_caller_fallbacks_are_preserved(self):
        for value, expected in ((' PIC ', 'image'), ('pdf', 'document'), ('voice', 'audio'), ('unknown', 'any')):
            with self.subTest(value=value):
                self.assertEqual(normalize_material_kind(value, allowed=MATERIAL_KINDS, fallback='any'), expected)
        self.assertEqual(normalize_material_kind('image', allowed=DOCUMENT_KINDS, fallback='document'), 'document')


if __name__ == '__main__':
    unittest.main()
