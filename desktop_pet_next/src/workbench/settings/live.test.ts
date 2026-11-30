import { describe, expect, it } from "vitest";
import {
  describePetFailure,
  readLiveDesk,
  sameVolume,
  volumeFromPercent,
  volumePercent,
  waitForLive,
} from "./live";

/**
 * Shapes copied from pet/settings.js buildSettingsSnapshot(). Only the fields
 * the desk reads are kept, so a missing one is visibly missing.
 */
function snapshot(state: Record<string, unknown> = {}) {
  return {
    state: {
      voiceEnabled: true,
      voiceInputEnabled: false,
      voiceVolume: 0.65,
      ...state,
    },
    active: { speaking: false },
    tts: { active: false, queueLength: 0 },
    realtimeVoice: { active: false },
    resource: { health: "online", tts: { enabled: true, endpoint: "/tts" } },
  };
}

function fakeClock() {
  let elapsed = 0;
  return {
    now: () => elapsed,
    sleep: async (ms: number) => {
      elapsed += ms;
    },
  };
}

describe("readLiveDesk", () => {
  it("reads the switches the pet window actually reports", () => {
    const desk = readLiveDesk(snapshot());
    expect(desk.available).toBe(true);
    expect(desk.voice).toEqual({
      enabled: true,
      inputEnabled: false,
      volume: 0.65,
      speaking: false,
      ttsActive: false,
      queueLength: 0,
      realtimeActive: false,
      serviceEnabled: true,
      serviceEndpoint: "/tts",
      resourceHealth: "online",
    });
  });

  it("keeps an unreported field null instead of calling it off", () => {
    // This is the honesty rule: "关着" and "没报" must not look the same, or the
    // page shows a switch that claims to know a value nobody sent.
    const desk = readLiveDesk({ state: {} });
    expect(desk.available).toBe(true);
    expect(desk.voice?.enabled).toBeNull();
    expect(desk.voice?.inputEnabled).toBeNull();
    expect(desk.voice?.volume).toBeNull();
    expect(desk.voice?.serviceEnabled).toBeNull();
  });

  it("reports an unknown volume as unknown rather than zero", () => {
    const desk = readLiveDesk(snapshot({ voiceVolume: "loud" }));
    expect(desk.voice?.volume).toBeNull();
  });

  it("stays unavailable until a snapshot with runtime data arrives", () => {
    expect(readLiveDesk(null).available).toBe(false);
    expect(readLiveDesk(null).message).toContain("还没收到");
    expect(readLiveDesk([]).available).toBe(false);
    expect(readLiveDesk({ active: {} }).available).toBe(false);
    expect(readLiveDesk({ active: {} }).message).toContain("运行数据");
  });

  it("survives missing sub-blocks without inventing activity", () => {
    const desk = readLiveDesk({ state: { voiceEnabled: true } });
    expect(desk.voice?.speaking).toBe(false);
    expect(desk.voice?.queueLength).toBe(0);
    expect(desk.voice?.resourceHealth).toBe("");
  });

  it("reads the screen-vision switch and its runtime status as separate facts", () => {
    const desk = readLiveDesk({
      state: {
        screenVisionEnabled: true,
        screenVisionPacking: "frames",
        screenVisionSampleIntervalSec: 5,
        screenVisionWindowSec: 60,
        screenVisionMaxEdge: 960,
        screenVisionSheetCount: 2,
        screenVisionFrameCount: 3,
      },
      active: {
        screenVision: "error",
        screenVisionError: "当前 WebView 不支持屏幕捕获",
        screenVisionFrameBufferSize: 4,
      },
    });
    expect(desk.perception?.enabled).toBe(true);
    expect(desk.perception?.status).toBe("error");
    expect(desk.perception?.error).toContain("不支持");
    expect(desk.perception?.frameBufferSize).toBe(4);
    expect(desk.perception?.packing).toBe("frames");
    expect(desk.perception?.sampleIntervalSec).toBe(5);
    expect(desk.perception?.sheetCount).toBe(2);
  });

  it("reads the proactive phase out of the nested status object", () => {
    // proactiveWakeStatus is an object, not a word: reading it as a string would
    // silently produce "" and make the page look like nothing is happening.
    const desk = readLiveDesk({
      state: { proactiveWakeEnabled: true, proactiveWakeIntervalSec: 90 },
      active: {
        proactiveWakeRunning: true,
        proactiveWakeStatus: {
          phase: "evaluating",
          waitingReason: "presence_error",
          lastOutcome: "silent",
          error: "",
        },
      },
    });
    expect(desk.perception?.proactiveEnabled).toBe(true);
    expect(desk.perception?.proactiveIntervalSec).toBe(90);
    expect(desk.perception?.proactiveRunning).toBe(true);
    expect(desk.perception?.proactivePhase).toBe("evaluating");
    expect(desk.perception?.proactiveWaitingReason).toBe("presence_error");
    expect(desk.perception?.proactiveLastOutcome).toBe("silent");
  });

  it("keeps perception fields null when the snapshot never sent them", () => {
    const desk = readLiveDesk({ state: {} });
    expect(desk.perception?.enabled).toBeNull();
    expect(desk.perception?.sampleIntervalSec).toBeNull();
    expect(desk.perception?.proactiveEnabled).toBeNull();
    expect(desk.perception?.frameBufferSize).toBeNull();
  });
});

describe("volume units", () => {
  it("keeps the stored 0-1 volume as stored and converts only at the edge", () => {
    // pet/voice.js setVoiceVolume clamps to 0..1, so 0.82 means 82 percent.
    const desk = readLiveDesk(snapshot({ voiceVolume: 0.82 }));
    expect(desk.voice?.volume).toBe(0.82);
    expect(volumePercent(desk.voice!.volume)).toBe(82);
    expect(volumeFromPercent(82)).toBeCloseTo(0.82, 5);
  });

  it("clamps a percent that cannot be stored and keeps 0 and 1 exact", () => {
    expect(volumeFromPercent(140)).toBe(1);
    expect(volumeFromPercent(-20)).toBe(0);
    expect(volumeFromPercent(0)).toBe(0);
    expect(volumeFromPercent(100)).toBe(1);
    expect(volumePercent(null)).toBeNull();
  });

  it("accepts a stored float as having taken the requested percent", () => {
    // Exact equality would call a correct 65% a failure: 65/100 is not 0.65.
    expect(sameVolume(0.65, 0.65)).toBe(true);
    expect(sameVolume(0.6500001, 0.65)).toBe(true);
    expect(sameVolume(1, 0.65)).toBe(false);
    expect(sameVolume(null, 0.65)).toBe(false);
  });
});

describe("describePetFailure", () => {
  it("words the reasons a switch can actually fail with", () => {
    expect(describePetFailure("pet_command_unreached", "unreached")).toContain("没回报");
    expect(describePetFailure("screen_capture_unavailable", "failed")).toContain("抓屏");
    expect(describePetFailure("unknown_settings_command", "failed")).toContain("不认识");
  });

  it("passes an unknown code through instead of hiding it", () => {
    expect(describePetFailure("something_new", "failed")).toBe("something_new");
  });

  it("falls back to the status, then to saying there is no reason", () => {
    expect(describePetFailure("", "unreached")).toContain("没回报");
    expect(describePetFailure("", "failed")).toBe("failed");
    expect(describePetFailure("", "")).toBe("没有拿到原因");
  });
});

describe("waitForLive", () => {
  it("waits through stale snapshots until the requested value arrives", async () => {
    // The pet window re-broadcasts after applying, so the first snapshot after
    // a command can still carry the old value.
    const clock = fakeClock();
    const pushed = [30, 30, 40];
    let index = 0;
    const result = await waitForLive({
      read: () => ({ volume: pushed[Math.min(index++, pushed.length - 1)] }),
      accept: (value) => value.volume === 40,
      now: clock.now,
      sleep: clock.sleep,
      timeoutMs: 1000,
      intervalMs: 120,
    });
    expect(result.ok).toBe(true);
    expect(result.value).toEqual({ volume: 40 });
    expect(index).toBe(3);
  });

  it("reports the value it really saw when the deadline passes", async () => {
    const clock = fakeClock();
    const result = await waitForLive({
      read: () => ({ volume: 12 }),
      accept: (value) => value.volume === 55,
      now: clock.now,
      sleep: clock.sleep,
      timeoutMs: 500,
      intervalMs: 120,
    });
    expect(result.ok).toBe(false);
    // Quoting the real value lets the page say "落成了 12" instead of "失败".
    expect(result.value).toEqual({ volume: 12 });
  });

  it("treats 'nothing pushed yet' as not accepted rather than as a value", async () => {
    const clock = fakeClock();
    let calls = 0;
    const result = await waitForLive<{ enabled: boolean }>({
      read: () => {
        calls += 1;
        return calls < 3 ? null : { enabled: true };
      },
      accept: (value) => value.enabled === true,
      now: clock.now,
      sleep: clock.sleep,
      timeoutMs: 1000,
      intervalMs: 100,
    });
    expect(result.ok).toBe(true);
    expect(calls).toBe(3);
  });

  it("still reads once when there is no time left to wait", async () => {
    const result = await waitForLive({
      read: () => ({ enabled: false }),
      accept: (value) => value.enabled,
      now: () => 10,
      sleep: async () => {},
      timeoutMs: 0,
    });
    expect(result.ok).toBe(false);
    expect(result.value).toEqual({ enabled: false });
  });
});
