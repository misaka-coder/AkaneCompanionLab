"""Declared output contracts for the B-tier workspace/media tools.

Each case drives a real handler branch and validates the published
``output_schema`` against the structured payload the program consumer receives.
The point is not to re-test business logic but to keep the declaration honest:
every branch that really exists must validate, and a shape that never occurs
must still be rejected.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from capcore import CapabilityResult, validate_tool_spec_result

from companion_v01.characters.stickers import StickerAssetService, StickerResolution
from companion_v01.materials.generated.service import GeneratedFileService
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.materials.workspace.service import WorkspaceFileService
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import (
    TaskExecutionScope,
    ToolExecutionContext,
    ToolExecutionAdmission,
    ToolExecutionResult,
)
from companion_v01.tools.definitions.delivery import (
    ONEBOT_ACTION_TOOL_SPEC,
    SEND_STICKER_TOOL_SPEC,
)
from companion_v01.tools.definitions.workspace import (
    LIST_WORKSPACE_TOOL_SPEC,
    MANAGE_GENERATED_FILE_TOOL_SPEC,
    READ_WORKSPACE_TOOL_SPEC,
    REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
)
from companion_v01.tools.handlers.generated_media import (
    ManageGeneratedFileToolHandler,
    SendStickerToolHandler,
)
from companion_v01.tools.handlers.qq_onebot import OneBotActionToolHandler
from companion_v01.tools.handlers.workspace import (
    ListWorkspaceToolHandler,
    ReadWorkspaceToolHandler,
    RegisterWorkspaceItemsToolHandler,
)

PROJECT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_DIR / "web" / "assets"

_SPECS = {
    "list_material_directory": LIST_WORKSPACE_TOOL_SPEC,
    "read_material_files": READ_WORKSPACE_TOOL_SPEC,
    "register_material_files": REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
    "manage_generated_file": MANAGE_GENERATED_FILE_TOOL_SPEC,
    "send_sticker": SEND_STICKER_TOOL_SPEC,
    "onebot_action": ONEBOT_ACTION_TOOL_SPEC,
}

_REASON_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _context(**overrides) -> ToolExecutionContext:
    base = {
        "profile_user_id": "p1",
        "session_id": "s1",
        "now_ts": 1_700_000_000,
        "visual_payload": {},
    }
    base.update(overrides)
    return ToolExecutionContext(**base)


def _services(root: Path):
    store = MemoryStore(str(root / "db"))
    attachments = AttachmentInboxService(store=store, base_dir=root / "attachments")
    generated = GeneratedFileService(
        base_dir=root / "managed",
        store=store,
        attachment_service=attachments,
    )
    workspace = WorkspaceFileService(root_dir=root / "ws", store=store)
    return store, generated, workspace


def _add_generated(store: MemoryStore, root: Path, *, relpath: str = "p1/s1/result.txt") -> dict:
    path = root / "managed" / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("result", encoding="utf-8")
    return store.add_generated_file(
        profile_user_id="p1",
        session_id="s1",
        output_title="生成结果",
        output_format="txt",
        storage_relpath=relpath,
        mime_type="text/plain",
        file_ext="txt",
        file_size=path.stat().st_size,
        content_card={"summary": "result"},
        created_by_tool="compose_file",
        timestamp=100,
    )


class _Ingest:
    """Minimal attachment ingest surface used by the registration handler."""

    def __init__(self, *, missing: set[str] | None = None, failing: bool = False) -> None:
        self.missing = set(missing or ())
        self.failing = failing
        self.calls: list[str] = []

    def register_workspace_file(self, *, workspace_uri: str, **_kwargs) -> dict:
        self.calls.append(workspace_uri)
        if workspace_uri in self.missing:
            raise FileNotFoundError(workspace_uri)
        if self.failing:
            raise RuntimeError("ingest exploded")
        return {
            "status": "registered",
            "item": {"status": "ready", "attachment_handle": f"file_{len(self.calls):03d}"},
        }


class _StickerResolver:
    """Deterministic sticker surface for the branches a real pack lacks."""

    def __init__(self, resolution: StickerResolution) -> None:
        self.resolution = resolution

    def resolve(self, _target):
        return self.resolution

    def build_prompt_list(self) -> str:
        return "biexiao(憋笑)"


class _Port:
    def __init__(self, payload: dict | None = None, *, raises: bool = False) -> None:
        self.payload = payload or {"ok": True, "status": "success", "action": "group_poke"}
        self.raises = raises
        self.calls: list[dict] = []

    def call_onebot_action(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises:
            raise RuntimeError("transport exploded")
        return dict(self.payload)


class _ContractAssertions(unittest.TestCase):
    def contract(self, spec, result) -> dict:
        """Validate one real branch and return the structured payload."""

        capability = result.capability_result
        self.assertIsInstance(capability, CapabilityResult, result.followup_context)
        payload = capability.value if not capability.is_error else capability.content
        self.assertIsInstance(payload, dict, result.followup_context)
        validation = validate_tool_spec_result(spec, payload)
        self.assertTrue(
            validation.ok,
            [f"{error.argument}: {error.detail}" for error in validation.errors[:4]],
        )
        if capability.is_error:
            self.assertFalse(capability.has_value, "a failure must not carry a success value")
            self.assertTrue(capability.reason)
            self.assertRegex(capability.reason, _REASON_PATTERN)
            self.assertEqual(payload["ok"], False)
            self.assertEqual(capability.status, payload["status"])
        else:
            self.assertTrue(capability.has_value)
            self.assertEqual(capability.content, capability.value)
            self.assertEqual(payload["ok"], True)
            self.assertEqual(capability.status, payload["status"])
        return payload


class WorkspaceListingContractTests(_ContractAssertions):
    def test_directory_page_reports_entries_and_no_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            (root / "ws" / "Inbox" / "a.md").write_text("hello", encoding="utf-8")
            handler = ListWorkspaceToolHandler(workspace_service=workspace)
            call = handler.normalize_call(
                {"type": "list_material_directory", "paths": ["workspace:/Inbox"]}
            )
            self.assertIsNotNone(call)

            payload = self.contract(
                LIST_WORKSPACE_TOOL_SPEC,
                handler.execute(call=call or {}, context=_context()),
            )

            self.assertEqual(payload["status"], "ok")
            self.assertTrue(payload["complete"])
            self.assertEqual(payload["next_cursor"], "")
            self.assertIsNone(payload["continuation"])
            self.assertEqual(payload["results"][0]["status"], "ok")
            self.assertEqual(
                payload["results"][0]["entries"][0]["uri"], "workspace:/Inbox/a.md"
            )
            self.assertEqual(payload["total_entries"], 1)

    def test_bad_cursor_keeps_failure_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            handler = ListWorkspaceToolHandler(workspace_service=workspace)

            payload = self.contract(
                LIST_WORKSPACE_TOOL_SPEC,
                handler.execute(
                    call={"type": "list_material_directory", "cursor": "not-a-cursor"},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "cursor_invalid")
            self.assertEqual(payload["reason"], "cursor_invalid")


class ReadWorkspaceContractTests(_ContractAssertions):
    def test_read_page_carries_items_and_cursor_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            (root / "ws" / "Inbox" / "report.md").write_text("正文" * 50, encoding="utf-8")
            handler = ReadWorkspaceToolHandler(workspace_service=workspace)

            payload = self.contract(
                READ_WORKSPACE_TOOL_SPEC,
                handler.execute(
                    call={"type": "read_material_files", "targets": ["workspace:/Inbox/report.md"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "ok")
            self.assertTrue(payload["items"])
            item = payload["items"][0]
            self.assertEqual(item["uri"], "workspace:/Inbox/report.md")
            self.assertEqual(item["status"], "ok")
            self.assertIn("正文", item["content"])
            self.assertTrue(payload["complete"])
            self.assertFalse(payload["extraction_capped"])
            self.assertEqual(payload["file_count"], 1)

    def test_missing_file_is_a_structured_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            handler = ReadWorkspaceToolHandler(workspace_service=workspace)

            payload = self.contract(
                READ_WORKSPACE_TOOL_SPEC,
                handler.execute(
                    call={"type": "read_material_files", "targets": ["workspace:/Inbox/none.md"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "source_missing")
            self.assertEqual(payload["requested"], "workspace:/Inbox/none.md")


class RegisterWorkspaceContractTests(_ContractAssertions):
    def _handler(self, workspace, ingest) -> RegisterWorkspaceItemsToolHandler:
        return RegisterWorkspaceItemsToolHandler(
            workspace_service=workspace, attachment_ingest_service=ingest
        )

    def test_registered_handles_become_business_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            (root / "ws" / "Inbox" / "a.md").write_text("x", encoding="utf-8")

            payload = self.contract(
                REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
                self._handler(workspace, _Ingest()).execute(
                    call={"type": "register_material_files", "targets": ["workspace:/Inbox/a.md"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "registered")
            self.assertEqual(payload["handle_count"], 1)
            self.assertEqual(payload["items"][0]["handle"], "file_001")
            self.assertEqual(payload["items"][0]["status"], "registered")
            self.assertTrue(payload["complete"])
            self.assertIsNone(payload["continuation"])
            self.assertEqual(payload["targets"][0]["status"], "resolved")

    def test_partial_registration_keeps_both_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)
            (root / "ws" / "Inbox" / "a.md").write_text("x", encoding="utf-8")
            (root / "ws" / "Inbox" / "b.md").write_text("y", encoding="utf-8")
            ingest = _Ingest(missing={"workspace:/Inbox/b.md"})

            payload = self.contract(
                REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
                self._handler(workspace, ingest).execute(
                    call={
                        "type": "register_material_files",
                        "targets": ["workspace:/Inbox/a.md", "workspace:/Inbox/b.md"],
                    },
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["handle_count"], 1)
            self.assertEqual(
                [item["status"] for item in payload["items"]], ["registered", "missing"]
            )

    def test_no_resolved_files_is_an_explicit_empty_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)

            payload = self.contract(
                REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
                self._handler(workspace, _Ingest()).execute(
                    call={"type": "register_material_files", "targets": ["workspace:/Inbox/none.md"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "empty")
            self.assertEqual(payload["total_files"], 0)
            self.assertEqual(payload["items"], [])

    def test_bad_cursor_failure_is_declared(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, _generated, workspace = _services(root)

            payload = self.contract(
                REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
                self._handler(workspace, _Ingest()).execute(
                    call={"type": "register_material_files", "cursor": "not-a-cursor"},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "cursor_invalid")


class ManageGeneratedFileContractTests(_ContractAssertions):
    def _register_handler(self, root: Path):
        store, generated, _workspace = _services(root)
        service = ProjectWorkspaceService(
            store=store, execution_workspace_root=root / "ws_root"
        )
        scope = service.scope_for(
            profile_user_id="p1", session_id="s1", client_mode="desktop_pet"
        )
        project = root / "project"
        project.mkdir()
        service.bind_existing(scope=scope, host_directory=str(project))
        handler = ManageGeneratedFileToolHandler(
            generated_file_service=generated, project_workspace_service=service
        )
        context = _context(
            client_mode="desktop_pet",
            execution_scope=TaskExecutionScope(str(project), "task-1"),
        )
        return handler, project, context

    def test_register_returns_handle_name_size_and_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            handler, project, context = self._register_handler(root)
            (project / "report.md").write_text("# report", encoding="utf-8")
            call = handler.normalize_call(
                {"type": "manage_generated_file", "action": "register", "path": "report.md"}
            )
            self.assertIsNotNone(call)

            payload = self.contract(
                MANAGE_GENERATED_FILE_TOOL_SPEC,
                handler.execute(call=call or {}, context=context),
            )

            self.assertEqual(payload["action"], "register")
            self.assertEqual(payload["status"], "succeeded")
            self.assertTrue(payload["handle"].startswith("gen_"))
            self.assertEqual(payload["name"], "report.md")
            self.assertEqual(len(payload["sha256"]), 64)

    def test_register_failure_names_the_reason_without_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            handler, _project, context = self._register_handler(root)

            result = handler.execute(
                call={"type": "manage_generated_file", "action": "register", "path": "missing.md"},
                context=context,
            )
            payload = self.contract(MANAGE_GENERATED_FILE_TOOL_SPEC, result)

            self.assertEqual(payload["action"], "register")
            self.assertEqual(payload["status"], "failed")
            self.assertNotIn(str(root), json.dumps(payload))

    def test_archive_keeps_the_managed_record_valid(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store, generated, _workspace = _services(root)
            record = _add_generated(store, root)
            handler = ManageGeneratedFileToolHandler(generated_file_service=generated)

            payload = self.contract(
                MANAGE_GENERATED_FILE_TOOL_SPEC,
                handler.execute(
                    call={"type": "manage_generated_file", "action": "archive", "targets": ["latest"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["action"], "archive")
            self.assertEqual(payload["status"], "completed")
            self.assertEqual(payload["managed"][0]["generated_id"], record["generated_id"])
            self.assertEqual(payload["managed"][0]["delivery_status"], "archive")
            self.assertFalse(payload["managed"][0]["file_deleted"])

    def test_purge_reports_real_file_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store, generated, _workspace = _services(root)
            _add_generated(store, root)
            handler = ManageGeneratedFileToolHandler(generated_file_service=generated)

            payload = self.contract(
                MANAGE_GENERATED_FILE_TOOL_SPEC,
                handler.execute(
                    call={"type": "manage_generated_file", "action": "purge", "targets": ["latest"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "completed")
            self.assertTrue(payload["managed"][0]["file_deleted"])
            self.assertFalse((root / "managed" / "p1" / "s1" / "result.txt").exists())

    def test_delete_filesystem_failure_is_visible(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store, generated, _workspace = _services(root)
            _add_generated(store, root)
            handler = ManageGeneratedFileToolHandler(generated_file_service=generated)

            with patch.object(
                generated, "_delete_generated_file_on_disk", return_value=(False, "delete_failed")
            ):
                payload = self.contract(
                    MANAGE_GENERATED_FILE_TOOL_SPEC,
                    handler.execute(
                        call={"type": "manage_generated_file", "action": "delete", "targets": ["latest"]},
                        context=_context(),
                    ),
                )

            self.assertEqual(payload["status"], "failed")
            self.assertEqual(payload["failures"][0]["code"], "delete_failed")
            self.assertFalse(payload["failures"][0]["file_deleted"])

    def test_missing_target_is_an_empty_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, generated, _workspace = _services(root)
            handler = ManageGeneratedFileToolHandler(generated_file_service=generated)

            payload = self.contract(
                MANAGE_GENERATED_FILE_TOOL_SPEC,
                handler.execute(
                    call={"type": "manage_generated_file", "action": "archive", "targets": ["latest"]},
                    context=_context(),
                ),
            )

            self.assertEqual(payload["status"], "empty")
            self.assertEqual(payload["managed"], [])

    def test_admission_stop_gains_a_declared_failure_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _store, generated, _workspace = _services(root)
            handler = ManageGeneratedFileToolHandler(generated_file_service=generated)
            stopped = ToolExecutionResult(
                tool_type="manage_generated_file",
                followup_context="拒绝登记",
                stream_events=[
                    {"type": "artifact_registration_rejected", "reason": "output_outside_workspace"}
                ],
            )
            with patch(
                "companion_v01.tools.handlers.file_registration.admit_file_registration",
                return_value=ToolExecutionAdmission.stop(stopped),
            ):
                admission = handler.admit_execution(
                    call={"type": "manage_generated_file", "action": "register", "path": "a.md"},
                    context=_context(),
                )

            self.assertIsNotNone(admission.result)
            self.assertIsNot(admission.result, stopped, "the admitted receipt must be a new result")
            payload = self.contract(MANAGE_GENERATED_FILE_TOOL_SPEC, admission.result)
            self.assertEqual(payload["reason"], "output_outside_workspace")
            self.assertEqual(payload["action"], "register")


class SendStickerContractTests(_ContractAssertions):
    def test_real_sticker_success_exposes_only_public_facts(self) -> None:
        handler = SendStickerToolHandler(
            sticker_service=StickerAssetService(assets_dir=ASSETS_DIR)
        )
        call = handler.normalize_call({"type": "send_sticker", "sticker": "装死"})
        self.assertIsNotNone(call)

        payload = self.contract(
            SEND_STICKER_TOOL_SPEC,
            handler.execute(call=call or {}, context=_context(client_mode="qq_text")),
        )

        self.assertEqual(payload["status"], "ready")
        self.assertTrue(payload["send_to_user"])
        self.assertEqual(payload["sticker"]["display_name"], "装死")
        self.assertNotIn("absolute_path", json.dumps(payload))

    def test_ambiguous_target_lists_candidates(self) -> None:
        resolver = _StickerResolver(
            StickerResolution(
                ok=False,
                candidates=(
                    {"id": "a", "display_name": "甲"},
                    {"id": "b", "display_name": "乙"},
                ),
                reason="ambiguous",
            )
        )
        handler = SendStickerToolHandler(sticker_service=resolver)

        payload = self.contract(
            SEND_STICKER_TOOL_SPEC,
            handler.execute(call={"type": "send_sticker", "sticker": "笑"}, context=_context()),
        )

        self.assertEqual(payload["status"], "ambiguous")
        self.assertEqual([item["id"] for item in payload["candidates"]], ["a", "b"])
        self.assertEqual(payload["target"], "笑")

    def test_unknown_target_is_not_found(self) -> None:
        handler = SendStickerToolHandler(
            sticker_service=_StickerResolver(StickerResolution(ok=False, reason="not_found"))
        )

        payload = self.contract(
            SEND_STICKER_TOOL_SPEC,
            handler.execute(
                call={"type": "send_sticker", "sticker": "不存在"}, context=_context()
            ),
        )

        self.assertEqual(payload["status"], "not_found")
        self.assertEqual(payload["target"], "不存在")

    def test_missing_local_png_is_named(self) -> None:
        handler = SendStickerToolHandler(
            sticker_service=_StickerResolver(
                StickerResolution(
                    ok=True,
                    sticker={
                        "id": "biexiao",
                        "display_name": "憋笑",
                        "public_path": "/assets/stickers/akane_v1/biexiao.png",
                        "absolute_path": "/host/only/path.png",
                        "exists": False,
                    },
                )
            )
        )

        payload = self.contract(
            SEND_STICKER_TOOL_SPEC,
            handler.execute(
                call={"type": "send_sticker", "sticker": "biexiao"}, context=_context()
            ),
        )

        self.assertEqual(payload["status"], "asset_missing")
        self.assertNotIn("/host/only/path.png", json.dumps(payload))


class OneBotActionContractTests(_ContractAssertions):
    def test_desktop_mode_reports_unavailable(self) -> None:
        handler = OneBotActionToolHandler(delivery_port=_Port())

        payload = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            handler.execute(
                call={"type": "onebot_action", "action": "group_poke", "params": {}},
                context=_context(client_mode="desktop_pet"),
            ),
        )

        self.assertEqual(payload["status"], "unavailable")
        self.assertEqual(payload["reason"], "qq_only")

    def test_capabilities_manifest_is_the_business_value(self) -> None:
        handler = OneBotActionToolHandler()

        payload = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            handler.execute(
                call={"type": "onebot_action", "action": "capabilities", "params": {}},
                context=_context(client_mode="qq_text"),
            ),
        )

        self.assertEqual(payload["status"], "available")
        self.assertEqual(payload["action"], "capabilities")
        self.assertTrue(payload["actions"])

    def test_transport_receipt_keeps_message_data(self) -> None:
        port = _Port({"ok": True, "status": "success", "action": "send_group_msg",
                      "data": {"message_id": 77}})
        handler = OneBotActionToolHandler(delivery_port=port)

        payload = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            handler.execute(
                call={"type": "onebot_action", "action": "send_group_msg", "params": {"message": "hi"}},
                context=_context(client_mode="qq_text"),
            ),
        )

        self.assertEqual(payload["data"]["message_id"], 77)
        self.assertNotIn("current_conversation_text", payload)

    def test_host_bookkeeping_text_never_reaches_the_value(self) -> None:
        port = _Port({"ok": True, "status": "success", "action": "send_group_msg",
                      "current_conversation_text": "只给宿主看的文本"})
        handler = OneBotActionToolHandler(delivery_port=port)

        result = handler.execute(
            call={"type": "onebot_action", "action": "send_group_msg", "params": {"message": "hi"}},
            context=_context(client_mode="qq_text"),
        )
        payload = self.contract(ONEBOT_ACTION_TOOL_SPEC, result)

        self.assertNotIn("current_conversation_text", payload)
        self.assertNotIn("只给宿主看的文本", json.dumps(payload))
        self.assertEqual(result.stream_events[0]["current_conversation_text"], "只给宿主看的文本")

    def test_chinese_failure_reason_becomes_a_token(self) -> None:
        port = _Port({"ok": False, "status": "failed", "action": "group_poke",
                      "reason": "QQ_BRIDGE_ENABLED 未启用；请配置 NapCat。"})
        handler = OneBotActionToolHandler(delivery_port=port)

        payload = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            handler.execute(
                call={"type": "onebot_action", "action": "group_poke", "params": {}},
                context=_context(client_mode="qq_text"),
            ),
        )

        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["reason"], "qq_bridge_enabled_napcat")

    def test_oversized_params_and_transport_exceptions_are_declared(self) -> None:
        handler = OneBotActionToolHandler(delivery_port=_Port())
        oversized = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            handler.execute(
                call={"type": "onebot_action", "action": "send_group_msg",
                      "params": {"message": "长" * 200_000}},
                context=_context(client_mode="qq_text"),
            ),
        )
        exploded = self.contract(
            ONEBOT_ACTION_TOOL_SPEC,
            OneBotActionToolHandler(delivery_port=_Port(raises=True)).execute(
                call={"type": "onebot_action", "action": "group_poke", "params": {}},
                context=_context(client_mode="qq_text"),
            ),
        )

        self.assertEqual(oversized["status"], "invalid")
        self.assertEqual(oversized["reason"], "params_too_large")
        self.assertEqual(exploded["status"], "failed")
        self.assertEqual(exploded["reason"], "qq_onebot_transport_exception")


class DeclaredContractShapeTests(unittest.TestCase):
    def test_every_tool_publishes_an_output_schema(self) -> None:
        for name, spec in _SPECS.items():
            with self.subTest(tool=name):
                self.assertTrue(spec.output_schema, name)
                self.assertEqual(spec.output_schema.get("required"), ["ok", "status"]
                                 if name != "manage_generated_file"
                                 else ["ok", "action", "status"])

    def test_impossible_payloads_are_still_rejected(self) -> None:
        impossible = (
            (LIST_WORKSPACE_TOOL_SPEC, {"ok": "yes"}),
            (READ_WORKSPACE_TOOL_SPEC, {"ok": True, "items": "not-a-list"}),
            (REGISTER_WORKSPACE_ITEMS_TOOL_SPEC, {"ok": True, "handle_count": "many"}),
            (
                MANAGE_GENERATED_FILE_TOOL_SPEC,
                {"ok": True, "action": "register", "status": "succeeded", "managed": {"generated_id": "g"}},
            ),
            (SEND_STICKER_TOOL_SPEC, {"ok": True, "status": "ready", "sticker": "biexiao"}),
            (ONEBOT_ACTION_TOOL_SPEC, {"ok": True, "status": "success", "actions": {"action": "group_poke"}}),
        )
        for spec, payload in impossible:
            with self.subTest(tool=spec.capability_id, payload=payload):
                self.assertFalse(validate_tool_spec_result(spec, payload).ok)

    def test_continuation_is_the_real_call_parameters(self) -> None:
        self.assertTrue(LIST_WORKSPACE_TOOL_SPEC.output_schema["properties"]["continuation"])
        self.assertTrue(READ_WORKSPACE_TOOL_SPEC.output_schema["properties"]["continuation"])
        self.assertTrue(REGISTER_WORKSPACE_ITEMS_TOOL_SPEC.output_schema["properties"]["continuation"])


if __name__ == "__main__":
    unittest.main()
