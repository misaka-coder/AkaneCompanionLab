"""Live-tail merging: several transient blocks travel as one message.

The Responses prefix cache on this route tolerates exactly one changed item at
the tail of a warm request. Several separately appended ``user`` blocks would
each count as their own change, so transient blocks that sit in the same safe
insertion slot are joined into a single message instead.

What must never merge: anything carrying provider continuation state, tool
messages, and any block separated by a non-transient message.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from tests import test_memcore_chat_prefix as prefix_fixture


def _responses_bundle():
    return SimpleNamespace(
        client=SimpleNamespace(_akane_protocol="responses", base_url="https://api.example.test/v1"),
        model="gpt-6.1-sol",
    )


def _payload(runtime, ephemeral, *, bundle=None, history=None):
    return runtime._build_completion_kwargs(
        bundle=bundle or _responses_bundle(),
        system_prompt="system",
        history_turns=history if history is not None else [{"role": "assistant", "content": "prior"}],
        user_prompt="hello",
        ephemeral_turns=ephemeral,
        temperature=0.1,
        validate_budget=False,
        observe_request=False,
    )


class LiveTailMergeTests(unittest.TestCase):
    def test_several_transient_blocks_become_one_message(self):
        runtime = prefix_fixture.runtime()
        payload = _payload(
            runtime,
            [
                # No marker at all -> immediate slot (the current default).
                {"role": "user", "content": "【工作台索引】\nentries: 1"},
                {"role": "user", "content": "【可用能力已更新】\nreload: yes"},
                {"role": "user", "content": "retry hint", "_placement": "tail"},
            ],
        )
        roles = [message["role"] for message in payload["messages"]]
        self.assertEqual(roles, ["system", "assistant", "user", "user"])
        self.assertEqual(payload["messages"][2], {"role": "user", "content": "hello"})
        merged = payload["messages"][3]["content"]
        self.assertEqual(
            merged,
            "【工作台索引】\nentries: 1\n\n【可用能力已更新】\nreload: yes\n\nretry hint",
        )
        # Order inside the merged block follows declaration order.
        self.assertLess(merged.index("工作台索引"), merged.index("可用能力已更新"))
        self.assertLess(merged.index("可用能力已更新"), merged.index("retry hint"))

    def test_a_non_transient_message_breaks_the_merge(self):
        runtime = prefix_fixture.runtime()
        payload = _payload(
            runtime,
            [
                {"role": "user", "content": "notice A"},
                # An assistant line in between is real conversation, not a
                # transient block: joining across it would rewrite the order.
                {"role": "assistant", "content": "mid"},
                {"role": "user", "content": "notice B"},
            ],
        )
        tail = [m for m in payload["messages"][3:]]
        self.assertEqual([m["role"] for m in tail], ["user", "assistant", "user"])
        self.assertEqual(tail[0]["content"], "notice A")
        self.assertEqual(tail[2]["content"], "notice B")

    def test_only_bare_transient_blocks_are_mergeable(self):
        runtime = prefix_fixture.runtime()
        merge = runtime._merge_adjacent_ephemeral_messages

        # Two bare transient blocks: exactly what the tail slots hold.
        merged = merge([
            {"role": "user", "content": "notice A"},
            {"role": "user", "content": "notice B"},
        ])
        self.assertEqual(merged, [{"role": "user", "content": "notice A\n\nnotice B"}])

        # Any extra key means the block carries its own routing or provider
        # state; joining it would attach that state to unrelated text.
        for extra in ({"_placement": "tail"}, {"_provider_continuation": object()}):
            kept = merge([
                {"role": "user", "content": "notice A", **extra},
                {"role": "user", "content": "notice B"},
            ])
            self.assertEqual(len(kept), 2, extra)

        # Non-user roles and empty content never merge.
        self.assertEqual(
            len(merge([{"role": "assistant", "content": "x"}, {"role": "assistant", "content": "y"}])),
            2,
        )
        self.assertEqual(
            len(merge([{"role": "user", "content": ""}, {"role": "user", "content": "y"}])),
            2,
        )

    def test_merged_tail_is_not_persisted_as_history(self):
        runtime = prefix_fixture.runtime()
        ephemeral = [
            {"role": "user", "content": "【工作台索引】\nentries: 1"},
            {"role": "user", "content": "【可用能力已更新】\nreload: yes"},
        ]
        history = [{"role": "assistant", "content": "prior"}]
        payload = _payload(runtime, ephemeral, history=history)
        persistent = runtime._persistent_turn_messages_from_payload(
            payload=payload,
            bundle=_responses_bundle(),
            history_turns=history,
            ephemeral_turns=ephemeral,
            post_user_turns=[],
        )
        self.assertEqual(persistent, [{"role": "user", "content": "hello"}])

    def test_two_turns_differ_by_exactly_one_tail_block(self):
        runtime = prefix_fixture.runtime()
        first = _payload(
            runtime,
            [
                {"role": "user", "content": "【工作台索引】\nentries: 1"},
                {"role": "user", "content": "【可用能力已更新】\nreload: yes"},
            ],
        )
        second = _payload(
            runtime,
            [
                {"role": "user", "content": "【工作台索引】\nentries: 2"},
                {"role": "user", "content": "【可用能力已更新】\nreload: no"},
            ],
        )
        # Same shape, so the only tail difference is the single merged block.
        self.assertEqual(
            [m["role"] for m in first["messages"]],
            [m["role"] for m in second["messages"]],
        )
        differing = [
            index
            for index, (left, right) in enumerate(zip(first["messages"], second["messages"]))
            if left != right
        ]
        self.assertEqual(differing, [len(first["messages"]) - 1])


if __name__ == "__main__":
    unittest.main()
