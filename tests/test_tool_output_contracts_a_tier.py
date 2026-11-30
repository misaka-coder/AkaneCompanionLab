"""Declared output contracts for the A-tier tools that already returned dicts.

Each case mirrors a real branch of the handler/service that feeds
``operation_tool_result``.  The point is not to re-test business logic but to
keep the published ``output_schema`` honest: a branch that really exists must
validate, and a shape that never occurs must still be rejected.
"""

import importlib
import unittest

from capcore import validate_tool_spec_result

_MODULES = {
    name: importlib.import_module(f"companion_v01.tools.definitions.{name}")
    for name in (
        "attachment",
        "media",
        "workspace",
        "memory_notes",
        "delivery",
        "text_cards",
        "initiative",
    )
}

# (definition module, spec constant, real payload branches)
REAL_PAYLOADS = (
    (
        "attachment",
        "INSPECT_ATTACHMENT_TOOL_SPEC",
        (
            {"ok": True, "status": "found", "item": {"id": "file_1", "name": "a.pdf"}},
            {
                "ok": False,
                "status": "current_attachment_kind_unavailable",
                "text": "本轮没有符合 kind 的材料",
            },
            {"ok": True, "status": "listed", "item": None, "ambiguous_targets": ["a", "b"]},
        ),
    ),
    (
        "attachment",
        "READ_ATTACHMENT_SECTION_TOOL_SPEC",
        (
            {
                "ok": True,
                "content": "正文",
                "item": {"id": "file_1"},
                "page": {
                    "fingerprint": "f",
                    "start_offset": 0,
                    "next_offset": 10,
                    "total_chars": 100,
                    "complete": False,
                    "window_done": False,
                    "source_truncated": False,
                },
            },
            {"ok": False, "text": "附件原文件暂时无法读取"},
        ),
    ),
    (
        "attachment",
        "RETRY_ATTACHMENT_TOOL_SPEC",
        (
            {
                "ok": True,
                "status": "retried",
                "item": {"id": "file_1"},
                "locator_available": True,
                "retry_source": "source_changed",
            },
            {
                "ok": False,
                "status": "locator_missing",
                "item": None,
                "locator_available": False,
                "text": "原始文件已不可定位",
            },
        ),
    ),
    (
        "media",
        "FETCH_MEDIA_FROM_URL_TOOL_SPEC",
        (
            {"ok": True, "items": [{"id": "audio_1"}], "failed": []},
            {
                "ok": False,
                "items": [],
                "failed": [
                    {"url": "example.com", "error": "链接不可访问", "index_label": "第1个链接"}
                ],
                "text": "未获取到媒体",
            },
        ),
    ),
    (
        "media",
        "INSPECT_MEDIA_INFO_TOOL_SPEC",
        (
            {
                "ok": True,
                "source": {"id": "audio_1"},
                "media_info": {"duration_seconds": 183.2, "codec": "aac"},
            },
            {
                "ok": False,
                "source": None,
                "media_info": None,
                "error": "source_not_found",
                "text": "没找到来源",
            },
        ),
    ),
    (
        "workspace",
        "INSPECT_GENERATED_FILE_TOOL_SPEC",
        (
            {"ok": True, "generated": {"generated_id": "gen_1"}, "inspection": None},
            {
                "ok": True,
                "generated": {"generated_id": "gen_1"},
                "inspection": {"section": "content", "shown_chars": 400},
            },
            {
                "ok": False,
                "error": "generated_file_not_found",
                "generated": None,
                "inspection": None,
                "text": "没有找到",
            },
        ),
    ),
    (
        "memory_notes",
        "REMEMBER_EXPERIENCE_TOOL_SPEC",
        (
            {"ok": True, "status": "accepted", "text": '{"status":"accepted"}'},
            {"ok": True, "status": "saved", "text": "{}"},
            {"ok": False, "status": "failed", "reason": "memory_note_turn_not_open", "text": "{}"},
        ),
    ),
    (
        "delivery",
        "SEND_AUDIO_TOOL_SPEC",
        (
            {"ok": True, "text": "音频已通过 QQ 语音真实发送成功。"},
            {"ok": False, "error": "transport_failed", "text": "没有发送成功"},
        ),
    ),
    (
        "delivery",
        "SEND_MUSIC_CARD_TOOL_SPEC",
        (
            {"ok": True, "text": "音乐卡片已真实发送成功。"},
            # Parameter rejection never reaches the transport and carries no ``ok``.
            {"text": "音乐交付参数无效：原生卡片当前只支持 netease_music。"},
        ),
    ),
    (
        "text_cards",
        "RENDER_CARD_TOOL_SPEC",
        (
            {"text": '{"ok": true, "status": "queued", "handles": ["gen_9"]}'},
            {"ok": False, "reason": "card_render_failed", "text": "图卡没有完成"},
        ),
    ),
    (
        "initiative",
        "INITIATIVE_RULE_TOOL_SPEC",
        (
            {"text": "规则列表…"},
            {"ok": False, "reason": "initiative_rule_not_found", "text": "主动规则操作未完成"},
        ),
    ),
)

# Shapes that no branch produces must stay rejected, otherwise the declaration
# would silently accept a wrong reading.
IMPOSSIBLE_PAYLOADS = (
    ("delivery", "SEND_AUDIO_TOOL_SPEC", {"ok": "yes"}),
    ("attachment", "INSPECT_ATTACHMENT_TOOL_SPEC", {"ok": 1}),
    ("memory_notes", "REMEMBER_EXPERIENCE_TOOL_SPEC", {"ok": True, "status": "weird"}),
    ("workspace", "INSPECT_GENERATED_FILE_TOOL_SPEC", {"generated": {}}),
)


class ToolOutputContractTests(unittest.TestCase):
    def spec(self, module_name: str, spec_name: str):
        return getattr(_MODULES[module_name], spec_name)

    def test_every_declared_tool_publishes_an_output_schema(self):
        for module_name, spec_name, _ in REAL_PAYLOADS:
            with self.subTest(spec=spec_name):
                self.assertTrue(self.spec(module_name, spec_name).output_schema, spec_name)

    def test_real_branches_satisfy_the_declared_contract(self):
        for module_name, spec_name, payloads in REAL_PAYLOADS:
            for payload in payloads:
                with self.subTest(spec=spec_name, payload=payload):
                    result = validate_tool_spec_result(self.spec(module_name, spec_name), payload)
                    self.assertTrue(
                        result.ok,
                        [f"{err.argument}: {err.detail}" for err in result.errors[:4]],
                    )

    def test_impossible_payloads_are_still_rejected(self):
        for module_name, spec_name, payload in IMPOSSIBLE_PAYLOADS:
            with self.subTest(spec=spec_name, payload=payload):
                self.assertFalse(validate_tool_spec_result(self.spec(module_name, spec_name), payload).ok)

    def test_nullable_objects_accept_null_and_reject_scalars(self):
        spec = self.spec("attachment", "INSPECT_ATTACHMENT_TOOL_SPEC")
        self.assertTrue(validate_tool_spec_result(spec, {"ok": True, "item": None}).ok)
        self.assertFalse(validate_tool_spec_result(spec, {"ok": True, "item": "file_1"}).ok)


if __name__ == "__main__":
    unittest.main()
