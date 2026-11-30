import { describe, expect, it } from "vitest";
import { normalizeScreenObservationSettings as petNormalize } from "../../screen-observation.js";
import {
  PERCEPTION_FIELDS,
  PERCEPTION_SWITCH_COMMANDS,
  describeProactiveWake,
  describeScreenVision,
  perceptionValues,
  planPerceptionChange,
  samePerceptionValue,
} from "./perception";
import type { LivePerception } from "./live";

function perception(overrides: Partial<LivePerception> = {}): LivePerception {
  return {
    enabled: true,
    status: "watching",
    error: "",
    frameBufferSize: 3,
    packing: "contact_sheet",
    sampleIntervalSec: 2,
    windowSec: 30,
    maxEdge: 1280,
    sheetCount: 1,
    frameCount: 4,
    proactiveEnabled: false,
    proactiveIntervalSec: 30,
    proactiveRunning: false,
    proactivePhase: "off",
    proactiveWaitingReason: "",
    proactiveLastOutcome: "",
    proactiveError: "",
    ...overrides,
  };
}

describe("perception fields", () => {
  it("takes every command name from the pet window's own table", () => {
    // A second copy of these names would drift silently: the page would send a
    // command the pet window does not know and look broken.
    for (const field of PERCEPTION_FIELDS) {
      expect(field.command).not.toBe("");
      expect(field.command.startsWith("setScreenVision")).toBe(true);
    }
    expect(PERCEPTION_SWITCH_COMMANDS.screenVision).toBe("setScreenVisionEnabled");
    expect(PERCEPTION_SWITCH_COMMANDS.proactiveWake).toBe("setProactiveWakeEnabled");
    expect(PERCEPTION_SWITCH_COMMANDS.clear).toBe("clearScreenVision");
  });

  it("advertises the same range the pet window actually clamps to", () => {
    for (const field of PERCEPTION_FIELDS) {
      if (field.kind !== "number" || field.min === undefined || field.max === undefined) continue;
      expect(planPerceptionChange({}, field.key, field.min).value).toBe(field.min);
      expect(planPerceptionChange({}, field.key, field.max).value).toBe(field.max);
      expect(planPerceptionChange({}, field.key, field.max + 1000).value).toBe(field.max);
    }
  });

  it("mirrors the pet window's fallback for a non-positive number", () => {
    // The pet's normalizer treats "not a positive number" as "use the default",
    // not "clamp to the minimum". The page must plan for that, not guess.
    for (const field of PERCEPTION_FIELDS) {
      if (field.kind !== "number") continue;
      const planned = planPerceptionChange({}, field.key, field.min! - 1000);
      expect(planned.value).toBe(petNormalize({})[field.key]);
      expect(planned.clamped).toBe(true);
    }
  });
});

describe("planPerceptionChange", () => {
  it("clamps on this side so the page and the pet window quote one number", () => {
    const plan = planPerceptionChange({}, "screenVisionSampleIntervalSec", 60);
    expect(plan.value).toBe(30);
    expect(plan.clamped).toBe(true);
    expect(plan.issue).toBe("");
  });

  it("leaves a value inside the range untouched and unflagged", () => {
    const plan = planPerceptionChange({}, "screenVisionWindowSec", 45);
    expect(plan.value).toBe(45);
    expect(plan.clamped).toBe(false);
  });

  it("refuses the combination the pet window would reject", () => {
    // contact_sheet + more than one sheet cannot have a sample interval wider
    // than the observation window; sending it would fail with a raw error.
    const plan = planPerceptionChange(
      { screenVisionPacking: "contact_sheet", screenVisionSheetCount: 4, screenVisionWindowSec: 10 },
      "screenVisionSampleIntervalSec",
      30,
    );
    expect(plan.issue).toContain("采样间隔");
    expect(plan.value).toBe(30);
  });

  it("allows the same interval once only one sheet is used", () => {
    const plan = planPerceptionChange(
      { screenVisionPacking: "contact_sheet", screenVisionSheetCount: 1, screenVisionWindowSec: 10 },
      "screenVisionSampleIntervalSec",
      5,
    );
    expect(plan.issue).toBe("");
  });

  it("falls back to the pet window's own default for values it cannot read", () => {
    const plan = planPerceptionChange({}, "screenVisionMaxEdge", "wide");
    expect(plan.value).toBe(petNormalize({}).screenVisionMaxEdge);
    expect(plan.clamped).toBe(true);
  });

  it("keeps a packing choice only when it is one of the two real modes", () => {
    expect(planPerceptionChange({}, "screenVisionPacking", "frames").value).toBe("frames");
    expect(planPerceptionChange({}, "screenVisionPacking", "mosaic").value).toBe("contact_sheet");
  });

  it("normalizes current values the same way the pet window does", () => {
    const values = perceptionValues({ screenVisionFrameCount: 99, screenVisionMaxEdge: 1 });
    const pet = petNormalize({ screenVisionFrameCount: 99, screenVisionMaxEdge: 1 });
    expect(values.screenVisionFrameCount).toBe(pet.screenVisionFrameCount);
    expect(values.screenVisionMaxEdge).toBe(pet.screenVisionMaxEdge);
  });
});

describe("samePerceptionValue", () => {
  it("matches numbers and choices separately instead of stringifying everything", () => {
    expect(samePerceptionValue(30, 30)).toBe(true);
    expect(samePerceptionValue("30", 30)).toBe(false);
    expect(samePerceptionValue("frames", "frames")).toBe(true);
    expect(samePerceptionValue("", "frames")).toBe(false);
    expect(samePerceptionValue(null, 30)).toBe(false);
  });
});

describe("describeScreenVision", () => {
  it("does not call a failed capture a success", () => {
    const summary = describeScreenVision(
      perception({ enabled: true, status: "error", error: "当前 WebView 不支持屏幕捕获" }),
    );
    expect(summary.tone).toBe("err");
    expect(summary.head).toContain("没有成功");
    expect(summary.detail).toContain("不支持屏幕捕获");
  });

  it("says which it is when the switch is off", () => {
    const summary = describeScreenVision(perception({ enabled: false, status: "off" }));
    expect(summary.head).toContain("看不到屏幕");
    expect(summary.tone).toBe("neutral");
  });

  it("never guesses a switch the snapshot did not report", () => {
    const summary = describeScreenVision(perception({ enabled: null, status: "" }));
    expect(summary.head).toContain("没有回报");
  });

  it("quotes how many frames are buffered when it knows", () => {
    expect(describeScreenVision(perception({ frameBufferSize: 3 })).detail).toContain("3 张");
    expect(describeScreenVision(perception({ frameBufferSize: 0 })).detail).toContain("还没有");
  });

  it("stays neutral before any snapshot arrives", () => {
    expect(describeScreenVision(null).head).toContain("还没收到");
  });
});

describe("describeProactiveWake", () => {
  it("reports an off switch as off rather than running", () => {
    const summary = describeProactiveWake(perception({ proactiveEnabled: false }));
    expect(summary.head).toContain("不会自己找话说");
  });

  it("surfaces an evaluation error instead of claiming it is fine", () => {
    const summary = describeProactiveWake(
      perception({ proactiveEnabled: true, proactiveError: "presence_error" }),
    );
    expect(summary.tone).toBe("err");
    expect(summary.detail).toContain("presence_error");
  });

  it("marks a running evaluation as running", () => {
    const summary = describeProactiveWake(
      perception({ proactiveEnabled: true, proactivePhase: "evaluating", proactiveRunning: true }),
    );
    expect(summary.tone).toBe("ok");
    expect(summary.head).toContain("评估");
  });

  it("keeps an unreported switch null", () => {
    expect(describeProactiveWake(perception({ proactiveEnabled: null })).head).toContain("没有回报");
  });
});
