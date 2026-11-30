import { describe, expect, it, beforeEach } from "vitest";
import {
  buildMemorySnapshotKey,
  clearMemorySnapshots,
  getMemorySnapshot,
  setMemorySnapshot,
  type MemoryViewSnapshot,
} from "./memory-cache";

function sampleSnapshot(title: string): MemoryViewSnapshot {
  return {
    conversations: [{ conversation: "current", display_name: "主人私聊", current: true }],
    coverage: { earliest_date: "2026-10-01", latest_date: "2026-11-22", total_cards: 1 },
    cards: [
      {
        memory_id: "m1",
        node_type: "episodic",
        title,
        hint: "",
        period_start_at: "2026-11-22 20:00",
        period_end_at: "2026-11-22 20:30",
        period_start_ts: 1795348800,
        period_end_ts: 1795350600,
        importance: 0.9,
        topics: [],
        entities: [],
        source_turn_count: 4,
        has_content: true,
        has_sources: true,
        matched_terms: [],
        match_preview: "",
      },
    ],
    nextCursor: null,
    pageComplete: true,
    selectedCardId: "m1",
    details: {},
  };
}

describe("memory-cache", () => {
  beforeEach(() => {
    clearMemorySnapshots();
  });

  it("isolates snapshots by scope, agent, conversation, tab, month, and query", () => {
    const kChar = buildMemorySnapshotKey({
      scopeTarget: "character",
      agentId: "",
      conversation: "current",
      tab: "episodic",
      month: "",
      query: "",
    });
    const kAgent = buildMemorySnapshotKey({
      scopeTarget: "agent",
      agentId: "subagent_1",
      conversation: "current",
      tab: "episodic",
      month: "",
      query: "",
    });
    const kGroup = buildMemorySnapshotKey({
      scopeTarget: "character",
      agentId: "",
      conversation: "group:123",
      tab: "episodic",
      month: "",
      query: "",
    });

    setMemorySnapshot(kChar, sampleSnapshot("角色私聊"));
    setMemorySnapshot(kAgent, sampleSnapshot("工作助手"));
    setMemorySnapshot(kGroup, sampleSnapshot("授权群聊"));

    expect(getMemorySnapshot(kChar)?.cards[0].title).toBe("角色私聊");
    expect(getMemorySnapshot(kAgent)?.cards[0].title).toBe("工作助手");
    expect(getMemorySnapshot(kGroup)?.cards[0].title).toBe("授权群聊");
  });

  it("evicts least recently used snapshots beyond capacity", () => {
    for (let i = 0; i < 20; i += 1) {
      const k = buildMemorySnapshotKey({
        scopeTarget: "character",
        agentId: "",
        conversation: `group:${i}`,
        tab: "episodic",
        month: "",
        query: "",
      });
      setMemorySnapshot(k, sampleSnapshot(`card-${i}`));
    }
    const oldest = buildMemorySnapshotKey({
      scopeTarget: "character",
      agentId: "",
      conversation: "group:0",
      tab: "episodic",
      month: "",
      query: "",
    });
    const newest = buildMemorySnapshotKey({
      scopeTarget: "character",
      agentId: "",
      conversation: "group:19",
      tab: "episodic",
      month: "",
      query: "",
    });
    expect(getMemorySnapshot(oldest)).toBeUndefined();
    expect(getMemorySnapshot(newest)?.cards[0].title).toBe("card-19");
  });
});
