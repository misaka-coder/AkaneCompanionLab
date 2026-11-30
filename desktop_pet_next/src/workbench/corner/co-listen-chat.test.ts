import { describe, expect, it } from "vitest";
import {
  buildCoListenChipLabel,
  composeCoListenMessage,
  extractRecentCornerTurns,
  stripCoListenPrefix,
} from "./co-listen-chat";
import type { MessageView } from "../app/models";

describe("co-listen-chat helpers", () => {
  const sampleContext = {
    hasActiveTrack: true,
    title: "櫻ノ詩",
    artist: "はな",
    activeLyric: "花びらが舞い落ちる坂道で",
  };

  it("composes natural co-listen prefix when enabled and active track exists", () => {
    const out = composeCoListenMessage("这句旋律好温柔", sampleContext, true);
    expect(out).toBe("（正在一起听《櫻ノ詩》 - はな，唱到「花びらが舞い落ちる坂道で」）\n这句旋律好温柔");
  });

  it("omits artist or lyric gracefully when missing", () => {
    const out = composeCoListenMessage(
      "陪我听完这首吧",
      { hasActiveTrack: true, title: "一样的月光", artist: "", activeLyric: "" },
      true,
    );
    expect(out).toBe("（正在一起听《一样的月光》）\n陪我听完这首吧");
  });

  it("returns raw text when context toggle is off or no track is playing", () => {
    expect(composeCoListenMessage("晚安", sampleContext, false)).toBe("晚安");
    expect(
      composeCoListenMessage(
        "晚安",
        { hasActiveTrack: false, title: "櫻ノ詩", artist: "はな", activeLyric: "" },
        true,
      ),
    ).toBe("晚安");
  });

  it("does not double-prefix already formatted messages and strips cleanly for display", () => {
    const formatted = composeCoListenMessage("好好听", sampleContext, true);
    expect(composeCoListenMessage(formatted, sampleContext, true)).toBe(formatted);
    expect(stripCoListenPrefix(formatted)).toBe("好好听");
    expect(stripCoListenPrefix("普通聊天内容")).toBe("普通聊天内容");
  });

  it("builds compact chip labels for lyric, title-only, and disabled states", () => {
    expect(buildCoListenChipLabel(sampleContext, true)).toContain("附这句「花びらが舞い落ちる坂道で」");
    expect(
      buildCoListenChipLabel({ ...sampleContext, activeLyric: "" }, true),
    ).toBe("附曲目《櫻ノ詩》");
    expect(buildCoListenChipLabel(sampleContext, false)).toBe("不附带曲目语境");
  });

  it("extracts recent user and assistant turns while stripping co-listen prefix and keeping streaming state", () => {
    const messages: MessageView[] = [
      { id: "m1", role: "event", speaker: "系统", time: "12:00", text: "ignored" },
      { id: "m2", role: "user", speaker: "我", time: "12:01", text: "第一句" },
      { id: "m3", role: "assistant", speaker: "塞西莉亚", time: "12:01", text: "第一句回复" },
      {
        id: "m4",
        role: "user",
        speaker: "我",
        time: "12:02",
        text: "（正在一起听《櫻ノ詩》 - はな，唱到「花びらが舞い落ちる坂道で」）\n这句真好听",
      },
      {
        id: "m5",
        role: "assistant",
        speaker: "塞西莉亚",
        time: "12:02",
        text: "嗯，我也很喜欢这一段",
        phase: "streaming",
      },
    ];
    const turns = extractRecentCornerTurns(messages, 3);
    expect(turns).toEqual([
      { id: "m3", role: "assistant", text: "第一句回复", streaming: false },
      { id: "m4", role: "user", text: "这句真好听", streaming: false },
      { id: "m5", role: "assistant", text: "嗯，我也很喜欢这一段", streaming: true },
    ]);
  });
});
