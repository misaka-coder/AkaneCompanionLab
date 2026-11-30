import { describe, expect, it } from "vitest";
import {
  buildMemoryRecallPrompt,
  buildMonthWindows,
  cardMatchesMood,
  collectMoodOptions,
  DEMO_EPISODIC_CARDS,
  DEMO_MEMORY_DETAILS,
  formatCoverageLabel,
  formatMoodTags,
  formatTimeSpan,
  groupCardsByDay,
  isHighlightImportance,
} from "./memory-format";

describe("memory-format", () => {
  it("translates known English mood tags into gentle Chinese labels and skips unknown raw tokens", () => {
    const badges = formatMoodTags(["warm / proud", "unknown_token", "CALM", "warm"]);
    expect(badges.map((b) => b.label)).toEqual(["暖意", "小得意", "安心"]);
  });

  it("builds descending month windows from coverage dates", () => {
    const windows = buildMonthWindows({
      earliest_date: "2026-09-14",
      latest_date: "2026-11-22",
      total_cards: 24,
    });
    expect(windows.map((w) => w.key)).toEqual(["2026-11", "2026-10", "2026-09"]);
    expect(windows[0]).toMatchObject({
      dateFrom: "2026-11-01",
      dateTo: "2026-11-30",
      shortLabel: "11 月",
    });
    expect(formatCoverageLabel({ earliest_date: "2026-10-28", latest_date: "2026-11-22", total_cards: 18 })).toBe(
      "2026.10 – 2026.11 · 18 段记忆",
    );
  });

  it("groups episodic cards by day in newest-first order and formats time spans cleanly", () => {
    const groups = groupCardsByDay([...DEMO_EPISODIC_CARDS].reverse());
    expect(groups.map((g) => g.dateKey)).toEqual(["2026-11-22", "2026-11-20", "2026-10-28"]);
    expect(groups[0].cards.map((c) => c.memory_id)).toEqual(["demo-ep-1", "demo-ep-2"]);
    expect(formatTimeSpan(DEMO_EPISODIC_CARDS[0])).toBe("19:10 – 20:05");
    expect(isHighlightImportance(0.92)).toBe(true);
    expect(isHighlightImportance(0.65)).toBe(false);
  });

  it("collects real mood options across card summaries/details and builds gentle recall prompts", () => {
    const options = collectMoodOptions(DEMO_EPISODIC_CARDS, DEMO_MEMORY_DETAILS);
    expect(options.find((opt) => opt.label === "暖意")?.count).toBeGreaterThanOrEqual(2);
    expect(options.find((opt) => opt.label === "欢喜")?.count).toBe(1);
    expect(cardMatchesMood(DEMO_EPISODIC_CARDS[1], DEMO_MEMORY_DETAILS["demo-ep-2"], "欢喜")).toBe(true);
    expect(cardMatchesMood(DEMO_EPISODIC_CARDS[0], DEMO_MEMORY_DETAILS["demo-ep-1"], "欢喜")).toBe(false);

    const epPrompt = buildMemoryRecallPrompt({
      title: "雨夜听着《櫻ノ詩》整理书桌角落",
      timeLabel: "2026-11-22 19:10",
      nodeType: "episodic",
    });
    expect(epPrompt).toBe("刚才翻到「2026-11-22 · 雨夜听着《櫻ノ詩》整理书桌角落」那段回忆，突然想和你接着聊聊：");

    const semPrompt = buildMemoryRecallPrompt({
      title: "一直记得的书桌美学",
      nodeType: "semantic",
    });
    expect(semPrompt).toBe("刚才看到你一直记着的「一直记得的书桌美学」，想和你接着聊聊：");
  });
});
