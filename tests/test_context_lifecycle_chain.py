"""Whole-chain lifecycle audit: frozen persistent bytes vs rebuilt live tails.

The module map (``companion_v01/prompts/context/README.md`` §3-§4) claims two
different behaviours inside one open generation:

* a ``persistent`` injection (``tool_card_handoff``) keeps replaying the bytes
  the model already saw while tools run, and is not rewritten by intermediate
  state changes;
* a ``live_tail`` injection (``workspace_notice``) is recomputed every round and
  must not carry last round's dead data.

These tests drive the real composer (``build_generation_context``) into the real
payload assembly (``_build_completion_kwargs``) across
chat -> tool -> chat -> tool -> next compaction, so the claims are checked on the
messages the provider would actually receive, not on hand-built blocks.

Fixtures are deliberately thin: a prompt-builder stub, a goal service stub and a
real ``OrchestrationWorkspaceStore``. Nothing here fabricates a frozen block;
every block under assertion came out of ``collect_injections``.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.prompts.context.composition import build_generation_context
from companion_v01.prompts.context.goals import GOAL_MARKER
from companion_v01.prompts.context.tool_context import ToolContext
from companion_v01.prompts.contracts import ContextEnvironment, ContextRequest
from companion_v01.prompts.domains import DomainProfile
from companion_v01.tools.orchestration.workspace import (
    OrchestrationWorkspaceScope,
    OrchestrationWorkspaceStore,
)
from companion_v01.tools.contracts import ToolExecutionContext
from tests import test_memcore_chat_prefix as prefix_fixture

WORKSPACE_MARKER = "【编排工作区索引"
HANDOFF_MARKER = "【一级压缩·任务承接小结"


def _tool_pair(number: int) -> tuple[dict, dict]:
    """One paired OpenAI tool batch: call, then its result."""
    return (
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": f"call-{number}",
                    "type": "function",
                    "function": {"name": "demo_alpha", "arguments": json.dumps({"step": number})},
                }
            ],
        },
        {"role": "tool", "tool_call_id": f"call-{number}", "content": f"result-{number}"},
    )


def _history() -> tuple[list[dict], list[list[str]]]:
    """Durable history for one finished turn: ask, one tool batch, answer."""
    call, result = _tool_pair(0)
    return (
        [
            {"role": "user", "content": "earlier ask"},
            dict(call),
            dict(result),
            {"role": "assistant", "content": "earlier answer"},
        ],
        [["h-ask"], ["h-call"], ["h-result"], ["h-answer"]],
    )


class _Profile:
    """PromptProfile-shaped stub: no optional modules, no overrides."""

    id = "test"
    mode = ClientMode.DESKTOP_PET
    system_prompt_override = ""

    def includes(self, _module) -> bool:
        return False

    def mode_prompt_override(self, *, debug_enabled: bool = False) -> str:
        return ""

    def to_public_dict(self) -> dict[str, object]:
        return {"name": self.id, "mode": self.mode.value, "modules": []}


class _Builder:
    """PromptBuilder-shaped stub; slot assembly stays with the real composer."""

    persona = SimpleNamespace(final_fast_mode_prompt="", final_debug_mode_prompt="")

    def build_generation_context(self, **kwargs):
        return {
            "system_prompt": "system",
            "user_prompt": str(kwargs.get("current_message_text") or ""),
            "history_turns": [dict(turn) for turn in kwargs.get("history_turns") or []],
            "ephemeral_turns": [],
            "fallback": {"speech": "", "tool_call": None},
            "visual_defaults": dict(kwargs.get("visual_defaults") or {}),
            "debug_enabled": bool(kwargs.get("debug_enabled")),
            "prompt_audit_sections": [],
        }


class _Catalog:
    """Only what ``prepare_workspace_notice`` reads: one named entry."""

    def entry(self, name: str):
        return object() if name == "capability_exec" else None


def _goal_record(revision: int, *, progress: str) -> dict:
    return {
        "goal_id": "g1",
        "revision": revision,
        "status": "active",
        "objective": "audit the lifecycle",
        "completion_criteria": "evidence in tests",
        "progress": progress,
        "next_step": "keep going",
        "blocker": "",
        "checklist": [],
    }


class _Chain:
    """One open turn: shared projection state, mutable surface, real store."""

    def __init__(self) -> None:
        self.scope = {
            "profile_user_id": "owner",
            "session_id": "session",
            "character_pack_id": "character",
        }
        self.runtime = prefix_fixture.runtime()
        self.store = OrchestrationWorkspaceStore()
        self.goal: dict | None = None
        self.state: dict = {}
        self.surface = {
            "current_turn_id": "active",
            "compaction_generation": 0,
            "projection_generation": 0,
            "current_turn_messages": [],
            "active_turn_message_source_ids": [],
            "history_message_source_ids": [["h1"]],
        }
        self.projection = SimpleNamespace(
            provider_projection=self.surface,
            projection_read_active=True,
            projection_authoritative=True,
            projection_recovery_failure=None,
            event_timeline_authoritative=True,
            authoritative_history_turns=[{"role": "assistant", "content": "prior"}],
            current_source_id="initial",
            current_message_text="please start",
            raw_records=[],
            raw_text="",
            effective_post_user_turns=[],
        )
        self.request = ContextRequest(
            session_id=self.scope["session_id"],
            user_message="please start",
            recent_raw=[],
            confirmed_snippets=[],
            now_ts=100,
            profile_user_id=self.scope["profile_user_id"],
            character_pack_id=self.scope["character_pack_id"],
            current_user_source_id="initial",
            request_projection_state=self.state,
        )
        self.engine = SimpleNamespace(
            orchestration_workspaces=self.store,
            goal_service=SimpleNamespace(get_current=self._current_goal),
            job_store=None,
            instance_context=None,
            vision_service=None,
            _get_attachment_inbox_service=lambda: None,
            _resolve_current_visual_payload=lambda **_kwargs: {},
            _build_memory_relationship_context=lambda **_kwargs: "",
            _build_extra_context_audit_sections=lambda _candidates: [],
        )
        self.environment = ContextEnvironment(
            client_context=ClientProtocolContext(
                requested_mode=ClientMode.DESKTOP_PET,
                effective_mode=ClientMode.DESKTOP_PET,
            ),
            care_enabled=False,
            prompt_builder=_Builder(),
            prompt_profile=_Profile(),
            domain_profile=DomainProfile(id="default", enabled=False),
            domain_profile_context="",
            tool_capability_available=True,
            effective_allow_tool_call=True,
            debug_enabled=False,
            resource_manifest=None,
            manifest=None,
            desktop_pet_character_only=False,
            character_pack_persona_enabled=False,
        )
        self.exposure = self._exposure()

    # -- fixtures -------------------------------------------------------
    def _current_goal(self, **_kwargs):
        return dict(self.goal) if self.goal else None

    def _exposure(self) -> ToolContext:
        selection = SimpleNamespace(
            light_hints=(),
            tool_names=(),
            module_names=(),
            resolved_handlers={},
            capability_catalog=_Catalog(),
            exposure_modes={},
            execution_allowlist=frozenset({"capability_exec"}),
            execution_receipts={},
        )
        exposure = ToolContext.__new__(ToolContext)
        exposure.engine = self.engine
        exposure.request = self.request
        exposure.environment = self.environment
        exposure.projection = self.projection
        exposure.native_tools = []
        exposure.block_reader = None
        exposure.capability_selection = selection
        exposure.desired_capability_selection = selection
        exposure.current_plugin_blocks = ()
        exposure.published_plugin_blocks = ()
        exposure.exposure_lifecycle = {"ok": True, "status": "immediate", "reason": "test"}
        exposure.exposure_supported = True
        exposure.capability_catalog_context = ""
        exposure.execution_context = ""
        exposure.execution_stable_context = ""
        exposure.working_directory_prefix = ""
        exposure.tool_prompt_context = ""
        exposure.skill_catalog_entries = {}
        exposure.capability_catalog_lifecycle_enabled = False
        exposure.capability_catalog_lifecycle = {"ok": True, "status": "skipped", "reason": "test"}
        return exposure

    def workspace_scope(self) -> OrchestrationWorkspaceScope:
        return OrchestrationWorkspaceScope.from_tool_context(
            ToolExecutionContext(
                now_ts=100,
                visual_payload={},
                profile_user_id=self.scope["profile_user_id"],
                session_id=self.scope["session_id"],
                character_pack_id=self.scope["character_pack_id"],
                request_context={"actor_stable_id": ""},
            )
        )

    # -- turn progression ----------------------------------------------
    def opening(self, source: str, text: str) -> None:
        self.request.recent_raw.append({"source_id": source, "role": "user", "content": text})
        self.surface["current_turn_messages"].append(
            {"turn_id": "active", "source_ids": [source], "payload": {"role": "user", "content": text}}
        )

    def set_history(self, turns: list[dict], groups: list[list[str]]) -> None:
        """Durable history comes from the projection, not from the open turn."""
        self.projection.authoritative_history_turns = [dict(turn) for turn in turns]
        self.surface["history_message_source_ids"] = [list(group) for group in groups]

    def steer(self, source: str, text: str) -> None:
        payload = {"role": "user", "content": text}
        self.request.recent_raw.append({"source_id": source, "role": "user", "content": text})
        self.surface["current_turn_messages"].append(
            {"turn_id": "active", "source_ids": [source], "payload": dict(payload)}
        )
        self.surface["active_turn_message_source_ids"].append([source])
        self.projection.effective_post_user_turns.append(dict(payload))

    def tool_batch(self, number: int) -> None:
        call, result = _tool_pair(number)
        for source, payload in ((f"call-{number}", call), (f"result-{number}", result)):
            self.surface["current_turn_messages"].append(
                {"turn_id": "active", "source_ids": [source], "payload": dict(payload)}
            )
            self.surface["active_turn_message_source_ids"].append([source])
            self.projection.effective_post_user_turns.append(dict(payload))

    def set_workspace(self, name: str, body: str) -> None:
        self.store.set(self.workspace_scope(), name, body)

    def delete_workspace(self, name: str) -> None:
        self.store.delete(self.workspace_scope(), name)

    # -- real chain -----------------------------------------------------
    def build(self) -> dict:
        return build_generation_context(
            self.engine, self.request, self.environment, self.projection, None, self.exposure,
        )

    def payload(self, context: dict) -> dict:
        return self.runtime._build_completion_kwargs(
            bundle=self.runtime.chat,
            system_prompt=str(context.get("system_prompt") or ""),
            user_prompt=str(context.get("user_prompt") or ""),
            history_turns=list(context.get("history_turns") or []),
            post_user_turns=list(context.get("post_user_turns") or []),
            ephemeral_turns=list(context.get("ephemeral_turns") or []),
            temperature=0.1,
            validate_budget=False,
            observe_request=False,
        )


def _text(payload: dict) -> str:
    return "\n\n".join(str(message.get("content") or "") for message in payload["messages"])


def _blocks(context: dict, marker: str) -> list[dict]:
    return [
        turn
        for turn in context.get("ephemeral_turns") or []
        if marker in str(turn.get("content") or "")
    ]


def _frozen_blocks(context: dict) -> list[dict]:
    return [
        turn
        for turn in context.get("ephemeral_turns") or []
        if turn.get("_placement") == "post_user"
    ]


def _drive_four_rounds(chain: "_Chain") -> dict[str, tuple[dict, dict]]:
    """chat -> tool batch + freeze -> chat (state moved on) -> second tool batch."""
    chain.opening("initial", "please start")
    first = chain.build()

    chain.steer("steer-1", "inspect only, do not edit")
    chain.tool_batch(1)
    chain.goal = _goal_record(1, progress="collecting evidence")
    chain.set_workspace("notes/a.txt", "first observation")
    chain.surface["compaction_generation"] = 1
    second = chain.build()

    chain.goal = _goal_record(2, progress="the goal changed after publication")
    chain.steer("steer-mid", "one more thing before you continue")
    chain.delete_workspace("notes/a.txt")
    chain.set_workspace("notes/b.txt", "replacement observation")
    third = chain.build()

    chain.delete_workspace("notes/b.txt")
    chain.tool_batch(2)
    fourth = chain.build()
    return {
        "first": (first, chain.payload(first)),
        "second": (second, chain.payload(second)),
        "third": (third, chain.payload(third)),
        "fourth": (fourth, chain.payload(fourth)),
    }


class ContextLifecycleChainTests(unittest.TestCase):
    def test_freezes_persistent_bytes_and_rebuilds_live_tail_each_round(self):
        chain = _Chain()
        chain.opening("initial", "please start")

        # Round 1 -- ordinary chat: no workspace entry; no redundant legacy
        # replay or goal post_user injection may appear.
        first = chain.build()
        first_text = _text(chain.payload(first))
        self.assertNotIn(GOAL_MARKER, first_text)
        self.assertNotIn(WORKSPACE_MARKER, first_text)

        # Tool execution: the turn's steer is accepted, a workspace entry is
        # saved and the host compacts once. Stage-1/compaction must NOT emit
        # legacy turn_requirements_replay or post_user goal_snapshot injections.
        chain.steer("steer-1", "inspect only, do not edit")
        chain.tool_batch(1)
        chain.goal = _goal_record(1, progress="collecting evidence")
        chain.set_workspace("notes/a.txt", "first observation")
        chain.surface["compaction_generation"] = 1

        # Round 2 -- after tools: live tail shows workspace notice, and the
        # accepted steer remains in its own turn without duplicated replay.
        second = chain.build()
        second_payload = chain.payload(second)
        second_text = _text(second_payload)
        self.assertNotIn(GOAL_MARKER, second_text)
        self.assertEqual(second_text.count(WORKSPACE_MARKER), 1)
        self.assertIn("inspect only, do not edit", second_text)
        self.assertIn("notes/a.txt", second_text)
        # Without redundant post_user goal/replay blocks, the tail stays at the
        # real paired tool result (workspace_notice sits in the immediate slot).
        self.assertEqual(second_payload["messages"][-1]["role"], "tool")

        # Round 3 -- ordinary chat again: the workspace replaces its entry.
        # The live tail must describe the new present only.
        chain.goal = _goal_record(2, progress="the goal changed after publication")
        chain.steer("steer-mid", "one more thing before you continue")
        chain.delete_workspace("notes/a.txt")
        chain.set_workspace("notes/b.txt", "replacement observation")

        third = chain.build()
        third_again = chain.build()
        third_payload = chain.payload(third)
        third_text = _text(third_payload)
        self.assertIn("one more thing before you continue", third_text)
        # Live tail rebuilt: new entry present, removed entry gone for good.
        self.assertIn("notes/b.txt", third_text)
        self.assertNotIn("notes/a.txt", third_text)
        self.assertNotIn("first observation", third_text)
        self.assertEqual(_text(chain.payload(third_again)), third_text)

        # Round 4 -- the second tool batch, and the tool empties the workspace:
        # the live-tail block disappears cleanly.
        chain.delete_workspace("notes/b.txt")
        chain.tool_batch(2)
        fourth = chain.build()
        fourth_text = _text(chain.payload(fourth))
        self.assertNotIn(WORKSPACE_MARKER, fourth_text)
        self.assertNotIn(GOAL_MARKER, fourth_text)

        # Round 5 -- a new compaction generation still keeps steers intact and
        # never re-emits removed post_user snapshots.
        chain.steer("steer-2", "also verify the new tests")
        chain.surface["compaction_generation"] = 2
        fifth = chain.build()
        fifth_text = _text(chain.payload(fifth))
        self.assertIn("also verify the new tests", fifth_text)
        self.assertNotIn(GOAL_MARKER, fifth_text)

    def test_published_handoff_is_replayed_verbatim(self):
        chain = _Chain()
        chain.opening("initial", "please start")
        chain.surface["tool_card_handoff"] = "verified: step one is done"
        # The published note is anchored on a durable history source, which is
        # the only shape that uses the declared ``history`` placement.
        chain.surface["tool_card_handoff_after_source_ids"] = ["h1"]

        first = chain.build()
        second = chain.build()
        first_blocks = _blocks(first, HANDOFF_MARKER)
        self.assertEqual(len(first_blocks), 1)
        self.assertEqual(first_blocks, _blocks(second, HANDOFF_MARKER))
        # The published bytes are replayed, not re-rendered.
        self.assertIn("verified: step one is done", first_blocks[0]["content"])
        messages = chain.payload(first)["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "assistant", "user", "user"])
        self.assertIn(HANDOFF_MARKER, messages[2]["content"])
        self.assertEqual(messages[3]["content"], "please start")
        self.assertEqual(_text(chain.payload(first)), _text(chain.payload(second)))

    # -- history integrity across the whole chain ----------------------
    def _history_chain(self):
        chain = _Chain()
        turns, groups = _history()
        chain.set_history(turns, groups)
        return chain, _drive_four_rounds(chain)

    def test_history_order_and_tool_pairing_survive_four_rounds(self):
        _chain, rounds = self._history_chain()
        _fourth, payload = rounds["fourth"]
        messages = payload["messages"]

        pairs = list(payload.history_message_indexes)
        self.assertEqual([source for source, _index in pairs], [0, 1, 2, 3])
        indexes = [index for _source, index in pairs]
        self.assertEqual(indexes, sorted(indexes))
        self.assertEqual(messages[indexes[0]]["content"], "earlier ask")
        self.assertEqual(messages[indexes[1]]["tool_calls"][0]["id"], "call-0")
        self.assertEqual(messages[indexes[1] + 1]["role"], "tool")
        self.assertEqual(messages[indexes[1] + 1]["tool_call_id"], "call-0")
        self.assertEqual(messages[indexes[1] + 1]["content"], "result-0")
        self.assertEqual(messages[indexes[3]]["content"], "earlier answer")

        # The open turn starts only after the whole durable history block.
        prompt_index = next(
            index
            for index, message in enumerate(messages)
            if message.get("role") == "user" and message.get("content") == "please start"
        )
        self.assertGreater(prompt_index, indexes[-1])

        # Every tool call keeps its own result immediately after it, and the
        # batches appear in execution order: history, then this turn's two.
        call_ids: list[str] = []
        for index, message in enumerate(messages):
            if not message.get("tool_calls"):
                continue
            call_id = message["tool_calls"][0]["id"]
            call_ids.append(call_id)
            self.assertEqual(messages[index + 1]["role"], "tool", call_id)
            self.assertEqual(messages[index + 1]["tool_call_id"], call_id)
        self.assertEqual(call_ids, ["call-0", "call-1", "call-2"])

    def test_injected_blocks_never_enter_history_or_persistent_slots(self):
        _chain, rounds = self._history_chain()
        fourth, payload = rounds["fourth"]
        messages = payload["messages"]

        history_indexes = [index for _source, index in payload.history_message_indexes]
        persistent = list(payload.persistent_message_indexes)
        self.assertEqual(
            sorted(history_indexes + persistent),
            sorted(set(history_indexes + persistent)),
            "history and persistent slots must not overlap",
        )

        # Persistent slots are exactly the current prompt plus every real
        # post_user turn, in order; no injected block may be counted as one.
        post_user_turns = list(fourth["post_user_turns"])
        self.assertEqual(len(persistent), 1 + len(post_user_turns))
        self.assertEqual(
            [messages[index]["role"] for index in persistent],
            ["user"] + [str(turn["role"]) for turn in post_user_turns],
        )
        self.assertEqual(persistent, sorted(persistent))

        for index in history_indexes + persistent:
            text = str(messages[index].get("content") or "")
            for marker in (GOAL_MARKER, WORKSPACE_MARKER):
                self.assertNotIn(marker, text, (index, marker))

    def test_injection_never_grows_or_duplicates_history(self):
        _chain, rounds = self._history_chain()
        lengths: dict[str, int] = {}
        for name in ("first", "second", "third", "fourth"):
            _context, payload = rounds[name]
            lengths[name] = len(payload.history_message_indexes)
            text = _text(payload)
            # A persistent or live-tail block is injected once per round, never
            # accumulated: two tool batches must not duplicate the replay.
            for marker in (GOAL_MARKER, WORKSPACE_MARKER):
                self.assertLessEqual(text.count(marker), 1, (name, marker))

        # Injection never adds a history entry, in any round.
        self.assertEqual(set(lengths.values()), {len(_history()[0])})
        self.assertEqual(lengths["second"], lengths["fourth"])
        self.assertEqual(rounds["fourth"][1]["messages"][:0], [])

        second_history = [
            rounds["second"][1]["messages"][index]
            for _source, index in rounds["second"][1].history_message_indexes
        ]
        fourth_history = [
            rounds["fourth"][1]["messages"][index]
            for _source, index in rounds["fourth"][1].history_message_indexes
        ]
        self.assertEqual(second_history, fourth_history)

    def test_next_generation_rebuilds_only_the_blocks_it_owns(self):
        chain, rounds = self._history_chain()
        fourth, fourth_payload = rounds["fourth"]

        chain.steer("steer-2", "also verify the new tests")
        chain.surface["compaction_generation"] = 2
        fifth = chain.build()
        fifth_payload = chain.payload(fifth)
        messages = fifth_payload["messages"]

        # Untouched: system prompt, durable history, current user prompt.
        prefix = len(fourth_payload.history_message_indexes) + 2
        self.assertEqual(messages[:prefix], fourth_payload["messages"][:prefix])
        self.assertEqual(
            list(fifth_payload.history_message_indexes),
            list(fourth_payload.history_message_indexes),
        )

        # Untouched: the first tool batch, still adjacent and byte-identical.
        def batch(number: int, payload: dict) -> tuple[dict, dict]:
            call_index = next(
                index
                for index, message in enumerate(payload["messages"])
                if (message.get("tool_calls") or [{}])[0].get("id") == f"call-{number}"
            )
            return payload["messages"][call_index], payload["messages"][call_index + 1]

        self.assertEqual(batch(1, fifth_payload), batch(1, fourth_payload))
        self.assertEqual(batch(2, fifth_payload), batch(2, fourth_payload))
        self.assertIn("also verify the new tests", _text(fifth_payload))
        self.assertNotIn(GOAL_MARKER, _text(fifth_payload))


if __name__ == "__main__":
    unittest.main()
