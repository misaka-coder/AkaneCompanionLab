"""Declared output contracts for the B-tier attachment / character-context tools.

``load_images``, ``clear_attachment_focus`` and ``load_character_context`` used to
return only model-facing prose, so a program consumer (``capability_exec`` or a
job result) fell back to ``{"text": ...}`` and could not tell an empty clear from
a real one.  Every case below drives the real handler through a real service
branch and validates the payload the handler now publishes.

Failure branches are asserted against the ``CapabilityResult`` contract
(``is_error``, snake_case ``reason``, evidence ``content``, no success ``value``)
instead of ``output_schema``: the declared schema describes the success value, and
the host only validates ``value`` because these specs declare no ``error_schema``.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from capcore import validate_tool_spec_result
from charpack_core.context_library import CharacterContextLibraryService

from companion_v01.materials.generated.service import GeneratedFileService
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.materials.references.images import SessionImageMaterialResolver
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.attachment import (
    CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC,
    LOAD_MATERIAL_TOOL_SPEC,
)
from companion_v01.tools.definitions.memory import LOAD_CHARACTER_CONTEXT_TOOL_SPEC
from companion_v01.tools.handlers.attachments import (
    ClearAttachmentFocusToolHandler,
    LoadMaterialToolHandler,
)
from companion_v01.tools.handlers.character_world import LoadCharacterContextToolHandler


PNG_BYTES = b"\x89PNG\r\n\x1a\nsynthetic-image-bytes"
REASON_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]+$")

DECLARED_SPECS = (
    LOAD_MATERIAL_TOOL_SPEC,
    CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC,
    LOAD_CHARACTER_CONTEXT_TOOL_SPEC,
)

# Shapes no branch produces must stay rejected, otherwise the declaration would
# silently accept a wrong reading.
IMPOSSIBLE_PAYLOADS = (
    # handles is a list of handles, never one bare string
    (
        LOAD_MATERIAL_TOOL_SPEC,
        {"ok": True, "status": "ready", "handles": "img_001", "image_count": 1, "unresolved": []},
    ),
    # every successful load states how many images it produced
    (
        LOAD_MATERIAL_TOOL_SPEC,
        {"ok": True, "status": "ready", "handles": ["img_001"], "unresolved": []},
    ),
    # an unresolved entry always carries the stable reason
    (
        LOAD_MATERIAL_TOOL_SPEC,
        {
            "ok": True,
            "status": "ready",
            "handles": ["img_001"],
            "image_count": 1,
            "unresolved": [{"target": "img_002"}],
        },
    ),
    # cleared holds handles, not raw store records
    (
        CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC,
        {"ok": True, "status": "cleared", "cleared": [{"attachment_id": "att-1"}], "cleared_count": 1},
    ),
    # a loaded character entry always carries its body
    (
        LOAD_CHARACTER_CONTEXT_TOOL_SPEC,
        {
            "ok": True,
            "status": "loaded",
            "loaded": [{"target": "relationships/魔理沙"}],
            "loaded_targets": ["relationships/魔理沙"],
            "failed": [],
        },
    ),
    # loaded is an array of entries, never one target string
    (
        LOAD_CHARACTER_CONTEXT_TOOL_SPEC,
        {
            "ok": True,
            "status": "loaded",
            "loaded": "relationships/魔理沙",
            "loaded_targets": ["relationships/魔理沙"],
            "failed": [],
        },
    ),
)


def _context(**overrides) -> ToolExecutionContext:
    base = {
        "profile_user_id": "user",
        "session_id": "session",
        "now_ts": 200,
        "visual_payload": {},
    }
    base.update(overrides)
    return ToolExecutionContext(**base)


class ContractAssertions:
    """Shared checks for the two honest shapes a branch may publish."""

    def assert_success_contract(self, spec, result):
        capability = result.capability_result
        self.assertIsNotNone(capability, f"{result.tool_type} must publish a CapabilityResult")
        self.assertFalse(capability.is_error)
        self.assertTrue(capability.has_value, "a successful branch must carry a business value")
        self.assertEqual(capability.content, capability.value)
        self.assertTrue(capability.status)
        self.assertFalse(capability.reason)
        validation = validate_tool_spec_result(spec, capability.value)
        self.assertTrue(
            validation.ok,
            [f"{error.argument}: {error.detail}" for error in validation.errors[:4]],
        )
        return capability

    def assert_error_contract(self, result):
        capability = result.capability_result
        self.assertIsNotNone(capability, f"{result.tool_type} must publish a CapabilityResult")
        self.assertTrue(capability.is_error)
        self.assertFalse(capability.has_value, "a failed branch must not carry a success value")
        self.assertTrue(capability.status)
        self.assertTrue(REASON_TOKEN.match(capability.reason), capability.reason)
        self.assertIsInstance(capability.content, dict)
        self.assertIs(capability.content.get("ok"), False)
        return capability


class DeclaredSchemaTests(unittest.TestCase):
    def test_every_declared_tool_publishes_an_output_schema(self):
        for spec in DECLARED_SPECS:
            with self.subTest(spec=spec.capability_id):
                self.assertTrue(spec.output_schema, spec.capability_id)
                self.assertEqual(spec.spec_version, "1.1.0")
                self.assertEqual(spec.schema_version, 2)

    def test_impossible_payloads_are_still_rejected(self):
        for spec, payload in IMPOSSIBLE_PAYLOADS:
            with self.subTest(spec=spec.capability_id, payload=payload):
                self.assertFalse(validate_tool_spec_result(spec, payload).ok)


class _AttachmentFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.root = Path(self._temp_dir.name)
        store = MemoryStore(self.root / "store")
        self.attachment_service = AttachmentInboxService(store=store, base_dir=self.root / "inbox")
        self.generated_service = GeneratedFileService(
            base_dir=self.root / "outputs",
            store=store,
            attachment_service=self.attachment_service,
            work_dir=self.root / "work",
        )
        self.resolver = SessionImageMaterialResolver(
            attachment_service=self.attachment_service,
            generated_file_service=self.generated_service,
        )

    def add_image(self, name: str, title: str) -> dict:
        image_path = self.root / "inbox" / "user" / "session" / name
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(PNG_BYTES)
        item = self.attachment_service.create_pending(
            profile_user_id="user",
            session_id="session",
            source="qq",
            kind="image",
            origin_name=name,
            mime_type="image/png",
            storage_relpath=f"user/session/{name}",
            timestamp=100,
        )
        return (
            self.attachment_service.mark_ready(
                profile_user_id="user",
                session_id="session",
                attachment_id=item["attachment_id"],
                summary_title=title,
                short_hint="合成测试图片",
                timestamp=101,
            )
            or item
        )


class LoadImagesOutputContractTests(_AttachmentFixture, ContractAssertions):
    def handler(self) -> LoadMaterialToolHandler:
        return LoadMaterialToolHandler(image_material_resolver=self.resolver)

    def test_ready_and_partial_branches_publish_handles_and_reasons(self):
        attachment = self.add_image("reference.png", "参考图")
        handle = attachment["attachment_handle"]
        handler = self.handler()

        ready = handler.execute(
            call={"type": "load_images", "targets": [handle]},
            context=_context(),
        )
        capability = self.assert_success_contract(LOAD_MATERIAL_TOOL_SPEC, ready)
        self.assertEqual(capability.status, "ready")
        self.assertEqual(capability.value["handles"], [handle])
        self.assertEqual(capability.value["image_count"], 1)
        self.assertEqual(capability.value["unresolved"], [])
        self.assertEqual(capability.value["total_bytes"], len(PNG_BYTES))
        self.assertEqual(ready.stream_events[0]["status"], "ready")
        self.assertEqual(len(ready.model_image_inputs), 1)

        partial = handler.execute(
            call={"type": "load_images", "targets": [handle, "img_999"]},
            context=_context(),
        )
        capability = self.assert_success_contract(LOAD_MATERIAL_TOOL_SPEC, partial)
        self.assertEqual(capability.status, "partial")
        self.assertEqual(
            capability.value["unresolved"],
            [{"target": "img_999", "reason": "image_not_found"}],
        )
        self.assertEqual(partial.stream_events[0]["unresolved_count"], 1)

    def test_unavailable_and_invalid_branches_are_errors_without_a_value(self):
        handler = self.handler()

        unavailable = handler.execute(
            call={"type": "load_images", "targets": ["img_999"]},
            context=_context(),
        )
        capability = self.assert_error_contract(unavailable)
        self.assertEqual(capability.status, "unavailable")
        self.assertEqual(capability.reason, "image_not_found")
        self.assertEqual(
            capability.content["unresolved"],
            [{"target": "img_999", "reason": "image_not_found"}],
        )
        self.assertEqual(capability.content["targets"], ["img_999"])
        self.assertIn("<tool_use_error>", unavailable.followup_context)
        self.assertEqual(unavailable.model_image_inputs, [])

        invalid = handler.execute(call={"type": "load_images", "targets": []}, context=_context())
        capability = self.assert_error_contract(invalid)
        # build_model_image_inputs 会把解析器内部的 invalid_arguments 归一成 unavailable，
        # 这里按真实返回断言，不按解析器的中间状态断言。
        self.assertEqual(capability.status, "unavailable")
        self.assertEqual(capability.reason, "image_material_unavailable")
        self.assertEqual(capability.content["unresolved"], [])


class ClearAttachmentFocusOutputContractTests(_AttachmentFixture, ContractAssertions):
    def handler(self) -> ClearAttachmentFocusToolHandler:
        return ClearAttachmentFocusToolHandler(attachment_service=self.attachment_service)

    def test_success_branch_publishes_handles_and_storage_facts(self):
        first = self.add_image("one.png", "临时图一")
        second = self.add_image("two.png", "临时图二")
        handler = self.handler()

        result = handler.execute(
            call=handler.normalize_call(
                {
                    "type": "clear_attachment_focus",
                    "targets": [first["attachment_handle"], "不存在的图"],
                    "kind": "image",
                    "reason": "契约测试",
                }
            )
            or {},
            context=_context(),
        )
        capability = self.assert_success_contract(CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC, result)
        self.assertEqual(capability.status, "cleared")
        self.assertEqual(capability.value["cleared"], [first["attachment_handle"]])
        self.assertEqual(capability.value["cleared_count"], 1)
        self.assertEqual(capability.value["unresolved"], ["不存在的图"])
        self.assertEqual(capability.value["ambiguous_targets"], [])
        self.assertEqual(capability.value["purged_files"], [])
        self.assertEqual(capability.value["purge_failures"], [])
        self.assertEqual(result.stream_events[0]["type"], "attachment_focus_cleared")

        purged = handler.execute(
            call=handler.normalize_call(
                {
                    "type": "clear_attachment_focus",
                    "targets": [second["attachment_handle"]],
                    "kind": "image",
                    "delete_storage": True,
                }
            )
            or {},
            context=_context(),
        )
        capability = self.assert_success_contract(CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC, purged)
        self.assertEqual(capability.value["purged_files"], [second["attachment_handle"]])
        self.assertEqual(capability.value["purge_failures"], [])
        self.assertFalse((self.root / "inbox" / "user" / "session" / "two.png").exists())

    def test_missing_and_ambiguous_targets_are_errors(self):
        self.add_image("breakfast-menu.png", "早餐菜单图")
        self.add_image("dinner-menu.png", "晚餐菜单图")
        handler = self.handler()

        missing = handler.execute(
            call=handler.normalize_call({"type": "clear_attachment_focus", "target": "不存在的图"}) or {},
            context=_context(),
        )
        capability = self.assert_error_contract(missing)
        # 单个 target 走 store 直清路径，服务不回显未解析目标，只能报告没有匹配材料。
        self.assertEqual(capability.status, "not_found")
        self.assertEqual(capability.reason, "no_matching_material")
        self.assertEqual(capability.content["unresolved"], [])
        self.assertEqual(missing.stream_events, [])
        self.assertIn("没有找到", missing.followup_context)

        unresolved = handler.execute(
            call=handler.normalize_call(
                {"type": "clear_attachment_focus", "targets": ["不存在的图"], "kind": "image"}
            )
            or {},
            context=_context(),
        )
        capability = self.assert_error_contract(unresolved)
        self.assertEqual(capability.status, "not_found")
        self.assertEqual(capability.reason, "target_not_found")
        self.assertEqual(capability.content["unresolved"], ["不存在的图"])

        ambiguous = handler.execute(
            call=handler.normalize_call(
                {"type": "clear_attachment_focus", "targets": ["菜单图"], "kind": "image"}
            )
            or {},
            context=_context(),
        )
        capability = self.assert_error_contract(ambiguous)
        self.assertEqual(capability.status, "ambiguous_target")
        self.assertEqual(capability.reason, "ambiguous_target")
        self.assertEqual(capability.content["unresolved"], [])
        self.assertEqual(len(capability.content["ambiguous_targets"]), 1)
        self.assertTrue(capability.content["ambiguous_targets"][0].startswith("菜单图"))


class LoadCharacterContextOutputContractTests(ContractAssertions):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.characters_dir = Path(self._temp_dir.name) / "characters"
        pack_dir = self.characters_dir / "reimu"
        (pack_dir / "relationships").mkdir(parents=True)
        (pack_dir / "character.json").write_text(
            json.dumps(
                {
                    "context_libraries": [
                        {
                            "folder": "relationships",
                            "name": "人物关系",
                            "description": "角色关系。",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (pack_dir / "relationships" / "魔理沙.md").write_text(
            "魔理沙是常来神社的朋友。", encoding="utf-8"
        )
        self.service = CharacterContextLibraryService(characters_dir=self.characters_dir)

    def execute(self, handler, targets):
        return handler.execute(
            call={"type": "load_character_context", "targets": targets},
            context=_context(
                profile_user_id="master",
                session_id="desktop",
                character_pack_id="reimu",
            ),
        )

    def test_loaded_and_partial_branches_publish_entry_bodies(self):
        handler = LoadCharacterContextToolHandler(context_library_service=self.service)

        loaded = self.execute(handler, ["relationships/魔理沙"])
        capability = self.assert_success_contract(LOAD_CHARACTER_CONTEXT_TOOL_SPEC, loaded)
        self.assertEqual(capability.status, "loaded")
        self.assertEqual(capability.value["loaded_targets"], ["relationships/魔理沙"])
        self.assertEqual(
            capability.value["loaded"],
            [
                {
                    "target": "relationships/魔理沙",
                    "library": "人物关系",
                    "name": "魔理沙",
                    "content": "魔理沙是常来神社的朋友。",
                }
            ],
        )
        self.assertEqual(capability.value["failed"], [])
        self.assertIn("魔理沙是常来神社的朋友。", loaded.followup_context)
        self.assertNotIn(str(self.characters_dir), json.dumps(capability.value, ensure_ascii=False))

        partial = self.execute(handler, ["relationships/魔理沙", "../outside"])
        capability = self.assert_success_contract(LOAD_CHARACTER_CONTEXT_TOOL_SPEC, partial)
        self.assertEqual(capability.status, "partial")
        self.assertEqual(capability.value["loaded_targets"], ["relationships/魔理沙"])
        self.assertEqual(
            capability.value["failed"],
            [
                {
                    "target": "../outside",
                    "status": "not_found",
                    "reason": "target_not_in_character_manifest",
                }
            ],
        )
        self.assertEqual(
            partial.state_updates["character_context"],
            {
                "status": "partial",
                "loaded": ["relationships/魔理沙"],
                "failed": capability.value["failed"],
            },
        )

    def test_unavailable_and_missing_service_branches_are_errors(self):
        handler = LoadCharacterContextToolHandler(context_library_service=self.service)

        unavailable = self.execute(handler, ["relationships/不存在"])
        capability = self.assert_error_contract(unavailable)
        self.assertEqual(capability.status, "unavailable")
        self.assertEqual(capability.reason, "target_not_in_character_manifest")
        self.assertEqual(capability.content["targets"], ["relationships/不存在"])
        self.assertEqual(
            capability.content["failed"],
            [
                {
                    "target": "relationships/不存在",
                    "status": "not_found",
                    "reason": "target_not_in_character_manifest",
                }
            ],
        )
        self.assertEqual(
            unavailable.state_updates["character_context"],
            {"status": "unavailable", "loaded": [], "failed": capability.content["failed"]},
        )

        missing_service = self.execute(
            LoadCharacterContextToolHandler(context_library_service=None),
            ["relationships/魔理沙"],
        )
        capability = self.assert_error_contract(missing_service)
        self.assertEqual(capability.status, "unavailable")
        self.assertEqual(capability.reason, "context_library_service_unavailable")
        self.assertEqual(capability.content["targets"], ["relationships/魔理沙"])
        self.assertIn("context_library_service_unavailable", missing_service.followup_context)
        self.assertEqual(
            missing_service.state_updates["character_context"],
            {"status": "unavailable", "loaded": [], "failed": ["relationships/魔理沙"]},
        )


if __name__ == "__main__":
    unittest.main()
