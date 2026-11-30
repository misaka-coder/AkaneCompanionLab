import { describe, expect, it } from "vitest";
import {
  DEMO_QUICK_MEMORIES,
  detectAtMemoryQuery,
  filterQuickMemoriesLocal,
  formatQuickMemoryPeriodLabel,
  formatQuickMemoryShortDate,
  normalizeQuickMemoryCards,
  removeAtMemoryToken,
  toRequestedMemoryRef,
} from "./composer-memories-trigger";

describe("detectAtMemoryQuery", () => {
  it("detects @ at start or after whitespace", () => {
    expect(detectAtMemoryQuery("@", 1)).toEqual({ start: 0, end: 1, query: "" });
    expect(detectAtMemoryQuery("@樱之诗", 4)).toEqual({ start: 0, end: 4, query: "樱之诗" });
    expect(detectAtMemoryQuery("还记得 @音乐", 7)).toEqual({ start: 4, end: 7, query: "音乐" });
    expect(detectAtMemoryQuery("前面\n@回忆 后面", 6)).toEqual({ start: 3, end: 6, query: "回忆" });
  });

  it("ignores email addresses and tokens containing extra @", () => {
    expect(detectAtMemoryQuery("alice@example.com", 17)).toBeNull();
    expect(detectAtMemoryQuery("foo@bar", 5)).toBeNull();
    expect(detectAtMemoryQuery("@@double", 8)).toBeNull();
    expect(detectAtMemoryQuery("普通文本", 4)).toBeNull();
  });
});

describe("removeAtMemoryToken", () => {
  it("cleans up token and collapses redundant spaces", () => {
    expect(removeAtMemoryToken("@记忆 聊聊这个", { start: 0, end: 3 })).toEqual({
      text: "聊聊这个",
      caret: 0,
    });
    expect(removeAtMemoryToken("聊聊 @记忆 吧", { start: 3, end: 6 })).toEqual({
      text: "聊聊 吧",
      caret: 3,
    });
    expect(removeAtMemoryToken("聊聊 @记忆", { start: 3, end: 6 })).toEqual({
      text: "聊聊 ",
      caret: 3,
    });
  });
});

describe("normalizeQuickMemoryCards & formatting", () => {
  it("inherits top-level conversation and formats dates safely", () => {
    const cards = normalizeQuickMemoryCards({
      conversation: "master",
      cards: [
        {
          memory_id: "mem_1",
          title: "窗边听歌",
          hint: "一起听《櫻ノ詩》",
          node_type: "episodic",
          period_start_at: "2026-11-22T22:10:00+08:00",
          period_end_at: "2026-11-22T22:45:00+08:00",
          mood_tags: ["warm"],
          matched_terms: ["听歌"],
        },
        {
          memory_id: "mem_1",
          title: "重复应去重",
        },
      ],
    });

    expect(cards).toHaveLength(1);
    expect(cards[0].conversation).toBe("master");
    expect(cards[0].period_label).toBe("2026-11-22 晚上");
    expect(formatQuickMemoryShortDate(cards[0])).toBe("11-22");
    expect(toRequestedMemoryRef(cards[0])).toEqual({
      memory_id: "mem_1",
      conversation: "master",
      title: "窗边听歌",
      period_label: "2026-11-22 晚上",
      node_type: "episodic",
    });
  });

  it("formats cross-day ranges cleanly and filters demo memories by node type and query", () => {
    expect(
      formatQuickMemoryPeriodLabel("2026-11-18T22:16:00+08:00", "2026-11-22T09:38:00+08:00"),
    ).toBe("2026-11-18 ~ 2026-11-22");
    expect(filterQuickMemoriesLocal(DEMO_QUICK_MEMORIES, "episodic", "手账")).toHaveLength(1);
    expect(filterQuickMemoriesLocal(DEMO_QUICK_MEMORIES, "semantic", "壁纸")).toHaveLength(1);
    expect(filterQuickMemoriesLocal(DEMO_QUICK_MEMORIES, "semantic", "手账")).toHaveLength(0);
  });
});
