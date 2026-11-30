import { describe, expect, it } from "vitest";
import {
  formatMemoryChipLabel,
  MAX_SELECTED_MEMORIES,
  normalizeRequestedMemories,
  toRequestedMemoryPayload,
} from "./composer-memories";

describe("composer-memories", () => {
  it("normalizes, deduplicates by (conversation, memory_id), and caps at 2 items", () => {
    const items = normalizeRequestedMemories([
      { memory_id: " ep-1 ", conversation: "", title: "深夜台灯", period_label: "2026-11-20 21:00", node_type: "episodic" },
      { memory_id: "ep-1", conversation: "current", title: "重复忽略" },
      { memory_id: "ep-2", conversation: "group:123", title: "群里夜聊", node_type: "episodic" },
      { memory_id: "ep-3", conversation: "current", title: "超出上限" },
      { memory_id: "   ", conversation: "current" },
    ]);
    expect(items).toHaveLength(MAX_SELECTED_MEMORIES);
    expect(items[0]).toEqual({
      memory_id: "ep-1",
      conversation: "current",
      title: "深夜台灯",
      period_label: "2026-11-20 21:00",
      node_type: "episodic",
    });
    expect(toRequestedMemoryPayload(items)).toEqual([
      { memory_id: "ep-1", conversation: "current" },
      { memory_id: "ep-2", conversation: "group:123" },
    ]);
  });

  it("formats compact chip labels with short MM-DD date and bounded title", () => {
    expect(
      formatMemoryChipLabel({
        memory_id: "ep-1",
        conversation: "current",
        title: "雨夜听着《櫻ノ詩》整理书桌角落直到很晚很晚",
        period_label: "2026-11-22 19:10 – 20:05",
      }),
    ).toBe("11-22 · 雨夜听着《櫻ノ詩》整理书桌角落直到很晚…");

    expect(
      formatMemoryChipLabel({
        memory_id: "sem-1",
        conversation: "current",
        title: "一直记得的书桌美学",
      }),
    ).toBe("一直记得的书桌美学");
  });
});
