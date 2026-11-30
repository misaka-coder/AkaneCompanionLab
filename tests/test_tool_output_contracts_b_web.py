"""Declared output contracts for the B-tier web tools.

``web_search`` and ``open_music_search`` previously published only model-facing
text, so a program consumer could read nothing but ``{"text": ...}``.  These
cases run the real handlers against deterministic search/desktop fakes and
validate the ``CapabilityResult`` each branch now publishes: the parsed entries
plus page cursor for ``web_search``, and the accepted search request for
``open_music_search``.  A branch that really exists must validate; a shape that
no branch produces must stay rejected.
"""

from __future__ import annotations

import re
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import config
from capcore import CapabilityResult, validate_tool_spec_result

from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.browser import WEB_SEARCH_TOOL_SPEC
from companion_v01.tools.definitions.media import OPEN_MUSIC_SEARCH_TOOL_SPEC
from companion_v01.tools.handlers.web_browser import (
    OpenMusicSearchToolHandler,
    WebSearchToolHandler,
)


class FakeSearchRestClient:
    """Deterministic REST stand-in that records the real outbound arguments."""

    def __init__(self, payload_by_key: dict) -> None:
        self.payload_by_key = payload_by_key
        self.calls: list[tuple[str, dict]] = []

    @property
    def endpoint(self) -> str:
        return "https://contract-fake-search.test"

    def call(self, *, action: str, arguments: dict) -> dict:
        self.calls.append((action, dict(arguments)))
        if action == "search":
            return self.payload_by_key.get(str(arguments.get("query") or ""), {"results": []})
        if action == "extract":
            return self.payload_by_key.get(str(arguments.get("url") or ""), {"text": ""})
        if action == "get_sub_domains":
            return self.payload_by_key.get("domains", {"results": []})
        return {"results": []}


def _web_context(profile_user_id: str = "p1", session_id: str = "s1") -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id=profile_user_id,
        session_id=session_id,
        now_ts=1_700_000_000,
        visual_payload={},
        client_mode="desktop_pet",
    )


class WebSearchOutputContractTests(unittest.TestCase):
    def setUp(self) -> None:
        # These cases describe the AnySearch REST path; never let the ambient
        # .env pick DeepSeek.
        for name, value in (("WEB_SEARCH_PROVIDER", "anysearch"), ("DEEPSEEK_SEARCH_API_KEY", "")):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _handler(self, client: FakeSearchRestClient, **kwargs) -> WebSearchToolHandler:
        temp_dir = tempfile.mkdtemp(prefix="akane_ws_contract_")
        return WebSearchToolHandler(
            config_base_dir=temp_dir,
            search_rest_client=client,
            readiness_probe_in_background=False,
            **kwargs,
        )

    def _assert_capability(self, capability, *, is_error: bool) -> dict:
        self.assertIsInstance(capability, CapabilityResult)
        self.assertEqual(capability.is_error, is_error)
        self.assertTrue(capability.status)
        if is_error:
            self.assertFalse(capability.has_value)
            self.assertRegex(capability.reason, r"^[A-Za-z0-9_.:-]+$")
            payload = capability.content
        else:
            self.assertEqual(capability.has_value, True)
            self.assertEqual(capability.reason, "")
            payload = capability.value
            self.assertEqual(capability.content, payload)
        self.assertIsInstance(payload, dict)
        validation = validate_tool_spec_result(WEB_SEARCH_TOOL_SPEC, payload)
        self.assertTrue(
            validation.ok,
            [f"{error.argument}: {error.detail}" for error in validation.errors[:4]],
        )
        self.assertEqual(payload["status"], capability.status)
        return payload

    def test_structured_page_publishes_real_entries_and_the_page_cursor(self) -> None:
        client = FakeSearchRestClient(
            {
                "quiet": {
                    "results": [
                        {
                            "title": "真实结果 A",
                            "url": "https://example.test/a",
                            "snippet": "摘要 A",
                            "published_at": "2026-08-01",
                        },
                        {"title": "真实结果 B", "url": "https://example.test/b"},
                    ]
                }
            }
        )
        handler = self._handler(client)
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "quiet"}) or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["provider"], "anysearch")
        self.assertEqual(payload["action"], "search")
        self.assertEqual(payload["query"], "quiet")
        self.assertEqual(payload["entry_count"], 2)
        self.assertEqual(payload["shown_entries"], 2)
        self.assertEqual(payload["start_entry"], 0)
        self.assertTrue(payload["complete"])
        self.assertIsNone(payload["next_cursor"])
        self.assertEqual(
            [(entry["index"], entry["title"], entry["url"]) for entry in payload["entries"]],
            [(1, "真实结果 A", "https://example.test/a"), (2, "真实结果 B", "https://example.test/b")],
        )
        # Source falls back to the URL host when the provider omits it.
        self.assertEqual(payload["entries"][0]["source"], "example.test")
        self.assertEqual(payload["providers_attempted"], ["rest"])
        self.assertFalse(payload["fallback_used"])

    def test_continuation_pages_report_their_offset_and_next_cursor(self) -> None:
        fat_results = [
            {
                "title": f"结果 {index}",
                "url": f"https://example.test/{index}",
                "snippet": "字" * 4000,
            }
            for index in range(10)
        ]
        handler = self._handler(FakeSearchRestClient({"fat": {"results": fat_results}}))

        first = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "fat", "max_results": 10}) or {},
            context=_web_context(),
        )
        first_payload = self._assert_capability(first.capability_result, is_error=False)
        self.assertEqual(first_payload["entry_count"], 10)
        self.assertFalse(first_payload["complete"])
        cursor = first_payload["next_cursor"]
        self.assertIsInstance(cursor, str)
        self.assertEqual(cursor, first.followup_envelope.continuation["cursor"])
        self.assertEqual(first_payload["shown_entries"], len(first_payload["entries"]))

        second = handler.execute(call={"type": "web_search", "cursor": cursor}, context=_web_context())
        second_payload = self._assert_capability(second.capability_result, is_error=False)
        self.assertTrue(second_payload["complete"])
        self.assertIsNone(second_payload["next_cursor"])
        self.assertEqual(second_payload["start_entry"], first_payload["shown_entries"])
        self.assertEqual(
            second_payload["entries"][0]["index"],
            first_payload["shown_entries"] + 1,
        )

    def test_explicit_empty_result_publishes_no_results_without_entries(self) -> None:
        handler = self._handler(FakeSearchRestClient({"quiet": {"results": []}}))
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "quiet"}) or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["status"], "no_results")
        self.assertEqual(payload["entries"], [])
        self.assertEqual(payload["entry_count"], 0)
        self.assertTrue(payload["complete"])

    def test_unstructured_document_is_published_with_its_format_and_page_text(self) -> None:
        raw = "# 搜索服务原始回答\n" + "\n".join(f"证据行 {index}" for index in range(40))
        handler = self._handler(FakeSearchRestClient({"raw": {"results": raw}}))
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "raw"}) or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["format"], "markdown_raw")
        self.assertIn("证据行 0", payload["text"])
        self.assertEqual(payload["shown_chars"], len(payload["text"]))
        self.assertEqual(payload["total_chars"], len(raw))
        self.assertTrue(payload["complete"])

    def test_extract_publishes_the_article_body_and_its_url(self) -> None:
        url = "https://example.test/paper"
        handler = self._handler(FakeSearchRestClient({url: {"title": "论文页", "text": "正文第一段\n正文第二段"}}))
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "action": "extract", "url": url}) or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["action"], "extract")
        self.assertEqual(payload["url"], url)
        self.assertEqual(payload["title"], "论文页")
        self.assertIn("正文第一段", payload["text"])
        self.assertTrue(payload["complete"])

    def test_sub_domain_result_publishes_the_queried_domains(self) -> None:
        handler = self._handler(
            FakeSearchRestClient({"domains": {"results": {"sub_domains": ["a.example.test", "b.example.test"]}}})
        )
        result = handler.execute(
            call=handler.normalize_call(
                {"type": "web_search", "action": "get_sub_domains", "domains": ["example.test"]}
            )
            or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["action"], "get_sub_domains")
        self.assertEqual(payload["domains"], ["example.test"])
        self.assertIn("a.example.test", payload["text"])

    def test_cursor_failure_publishes_an_error_status_without_a_success_value(self) -> None:
        handler = self._handler(FakeSearchRestClient({}))
        result = handler.execute(call={"type": "web_search", "cursor": "not-a-real-cursor"}, context=_web_context())

        payload = self._assert_capability(result.capability_result, is_error=True)
        self.assertEqual(result.capability_result.status, "cursor_invalid")
        self.assertEqual(result.capability_result.reason, "cursor_invalid")
        self.assertEqual(payload["status"], "cursor_invalid")
        self.assertEqual(payload["provider"], "anysearch")

    def test_provider_configuration_error_is_an_error_with_the_real_reason(self) -> None:
        handler = self._handler(FakeSearchRestClient({}), search_provider="no_such_provider")
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "anything"}) or {},
            context=_web_context(),
        )

        payload = self._assert_capability(result.capability_result, is_error=True)
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(payload["status"], result.state_updates["web_search_reason"])
        self.assertEqual(payload["provider"], "no_such_provider")
        self.assertEqual(result.capability_result.status, payload["status"])

    def test_shapes_no_branch_produces_are_still_rejected(self) -> None:
        rejected = (
            # Every branch publishes a status.
            {"entries": [], "complete": True},
            # status is always a string.
            {"status": 7},
            # entries carry real result fields, not bare strings.
            {"status": "ok", "entries": ["https://example.test/a"]},
            # next_cursor is a cursor string or null, never a number.
            {"status": "ok", "next_cursor": 12},
            # shown_chars/total_chars are integers.
            {"status": "ok", "shown_chars": "12"},
        )
        for payload in rejected:
            with self.subTest(payload=payload):
                self.assertFalse(validate_tool_spec_result(WEB_SEARCH_TOOL_SPEC, payload).ok)


class OpenMusicSearchOutputContractTests(unittest.TestCase):
    def _context(self) -> ToolExecutionContext:
        return ToolExecutionContext(
            profile_user_id="master",
            session_id="desktop",
            now_ts=1_700_000_000,
            visual_payload={},
            client_mode="desktop_pet",
            invocation_id=f"music-contract-{time.time_ns()}",
        )

    def _handler(self, *, status="succeeded", reason=""):
        from companion_v01.execution.broker.contracts import BrokerExecutionResult, ExecutionReceipt
        from companion_v01.execution.broker.service import ExecutorBroker
        from companion_v01.tools.definitions.browser import OPEN_BROWSER_TOOL_SPEC

        receipt = ExecutionReceipt(
            instance_id="music-contract",
            tool_id="open_browser",
            offer_id="browser-offer",
            lease_epoch="music-contract-lease",
            offer_expires_at=time.time() + 60,
            spec_version=OPEN_BROWSER_TOOL_SPEC.spec_version,
            schema_version=OPEN_BROWSER_TOOL_SPEC.schema_version,
            schema_hash=OPEN_BROWSER_TOOL_SPEC.schema_hash,
        )
        dispatched: list[dict] = []

        def dispatch(**kwargs):
            dispatched.append(kwargs)
            return BrokerExecutionResult(status=status, reason=reason)

        source = SimpleNamespace(
            resolve_receipt=lambda spec: receipt,
            validate_receipt=lambda spec, value: "",
            dispatch=dispatch,
        )
        handler = OpenMusicSearchToolHandler(offer_source=source, executor_broker=ExecutorBroker(source))
        return handler, dispatched

    def _assert_capability(self, capability, *, is_error: bool) -> dict:
        self.assertIsInstance(capability, CapabilityResult)
        self.assertEqual(capability.is_error, is_error)
        self.assertTrue(capability.status)
        if is_error:
            self.assertFalse(capability.has_value)
            self.assertRegex(capability.reason, r"^[A-Za-z0-9_.:-]+$")
            payload = capability.content
        else:
            self.assertEqual(capability.has_value, True)
            self.assertEqual(capability.reason, "")
            payload = capability.value
            self.assertEqual(capability.content, payload)
        self.assertIsInstance(payload, dict)
        validation = validate_tool_spec_result(OPEN_MUSIC_SEARCH_TOOL_SPEC, payload)
        self.assertTrue(
            validation.ok,
            [f"{error.argument}: {error.detail}" for error in validation.errors[:4]],
        )
        self.assertEqual(payload["status"], capability.status)
        return payload

    def test_accepted_request_publishes_the_exact_search_request(self) -> None:
        handler, dispatched = self._handler()
        call = handler.normalize_call(
            {"type": "open_music_search", "title": "晴天", "artist": "周杰伦", "platform": "qq_music"}
        )
        self.assertIsNotNone(call)
        result = handler.execute(call=call, context=self._context())

        payload = self._assert_capability(result.capability_result, is_error=False)
        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["platform"], "qq_music")
        self.assertEqual(payload["title"], "晴天")
        self.assertEqual(payload["artist"], "周杰伦")
        self.assertEqual(payload["query"], "晴天 周杰伦")
        self.assertEqual(payload["url"], dispatched[0]["arguments"]["url"])
        self.assertIn("y.qq.com", payload["url"])
        self.assertNotIn("reason", payload)

    def test_desktop_failure_keeps_the_real_status_and_reason(self) -> None:
        handler, _ = self._handler(status="failed", reason="os_open_failed")
        call = handler.normalize_call({"type": "open_music_search", "title": "搁浅", "platform": "netease_music"})
        result = handler.execute(call=call, context=self._context())

        payload = self._assert_capability(result.capability_result, is_error=True)
        self.assertEqual(result.capability_result.status, "failed")
        self.assertEqual(result.capability_result.reason, "os_open_failed")
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["reason"], "os_open_failed")
        self.assertEqual(payload["platform"], "netease_music")
        self.assertIn("music.163.com", payload["url"])
        self.assertEqual(result.state_updates["music_request_status"], "failed")

    def test_blocked_delivery_keeps_the_gate_status_instead_of_a_generic_failure(self) -> None:
        handler, _ = self._handler(status="blocked", reason="device_action_requires_owner")
        call = handler.normalize_call({"type": "open_music_search", "title": "夜に駆ける"})
        result = handler.execute(call=call, context=self._context())

        payload = self._assert_capability(result.capability_result, is_error=True)
        self.assertEqual(result.capability_result.status, "blocked")
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["reason"], "device_action_requires_owner")
        self.assertEqual(payload["platform"], "qq_music")

    def test_unconfigured_executor_is_never_published_as_success(self) -> None:
        handler = OpenMusicSearchToolHandler()
        call = handler.normalize_call({"type": "open_music_search", "title": "搁浅"})
        result = handler.execute(call=call, context=self._context())

        payload = self._assert_capability(result.capability_result, is_error=True)
        self.assertNotEqual(payload["status"], "succeeded")
        self.assertEqual(payload["reason"], result.state_updates["capability_execution"]["reason"])

    def test_shapes_no_branch_produces_are_still_rejected(self) -> None:
        rejected = (
            # Every branch publishes a status, platform and url.
            {"platform": "qq_music", "url": "https://y.qq.com/"},
            {"status": "succeeded", "platform": "qq_music"},
            # platform is one of the four real platform IDs.
            {"status": "succeeded", "platform": "spotify", "url": "https://example.test/"},
            # status is always a string.
            {"status": 1, "platform": "qq_music", "url": "https://y.qq.com/"},
        )
        for payload in rejected:
            with self.subTest(payload=payload):
                self.assertFalse(validate_tool_spec_result(OPEN_MUSIC_SEARCH_TOOL_SPEC, payload).ok)


if __name__ == "__main__":
    unittest.main()
