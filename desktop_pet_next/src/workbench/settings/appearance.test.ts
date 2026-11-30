import { describe, expect, it } from "vitest";
import {
  SCALE_MAX,
  SCALE_MIN,
  OPACITY_MAX,
  OPACITY_MIN,
  SCALE_PRESETS,
  OPACITY_PRESETS,
} from "../../pet/constants.js";
import {
  APPEARANCE_RANGES,
  describePreviewFailure,
  expressionChoices,
  opacityFromPercent,
  outfitChoices,
  percentOf,
  sameOpacity,
  sameScale,
  scaleFromPercent,
} from "./appearance";
import { readLiveDesk } from "./live";

describe("外观页的取值范围", () => {
  it("直接取自桌宠窗口的常量，不在书桌另抄一份", () => {
    expect(APPEARANCE_RANGES.scaleMin).toBe(SCALE_MIN);
    expect(APPEARANCE_RANGES.scaleMax).toBe(SCALE_MAX);
    expect(APPEARANCE_RANGES.opacityMin).toBe(OPACITY_MIN);
    expect(APPEARANCE_RANGES.opacityMax).toBe(OPACITY_MAX);
  });

  it("预设值都落在窗口接受的范围内，否则按钮点了会没反应", () => {
    for (const scale of SCALE_PRESETS) {
      expect(scale).toBeGreaterThanOrEqual(SCALE_MIN);
      expect(scale).toBeLessThanOrEqual(SCALE_MAX);
    }
    for (const opacity of OPACITY_PRESETS) {
      expect(opacity).toBeGreaterThanOrEqual(OPACITY_MIN);
      expect(opacity).toBeLessThanOrEqual(OPACITY_MAX);
    }
  });
});

describe("scaleFromPercent / opacityFromPercent", () => {
  it("范围内的百分比原样发出去", () => {
    expect(scaleFromPercent(115)).toEqual({ value: 1.15, clamped: false });
    expect(opacityFromPercent(70)).toEqual({ value: 0.7, clamped: false });
  });

  it("超出范围的先自己夹好，并说明夹过", () => {
    const tooBig = scaleFromPercent(300);
    expect(tooBig.value).toBe(SCALE_MAX);
    expect(tooBig.clamped).toBe(true);

    const tooSmall = scaleFromPercent(10);
    expect(tooSmall.value).toBe(SCALE_MIN);
    expect(tooSmall.clamped).toBe(true);

    const tooClear = opacityFromPercent(120);
    expect(tooClear.value).toBe(OPACITY_MAX);
    expect(tooClear.clamped).toBe(true);

    const tooFaint = opacityFromPercent(1);
    expect(tooFaint.value).toBe(OPACITY_MIN);
    expect(tooFaint.clamped).toBe(true);
  });

  it("输入不是数字时不把 NaN 发给窗口", () => {
    const plan = scaleFromPercent(Number.NaN);
    expect(Number.isFinite(plan.value)).toBe(true);
    expect(plan.value).toBe(SCALE_MIN);
  });
});

describe("percentOf 与生效判定", () => {
  it("浮点比例显示成整百分比", () => {
    expect(percentOf(1.15)).toBe(115);
    expect(percentOf(0.82)).toBe(82);
    expect(percentOf(null)).toBeNull();
  });

  it("窗口存的是浮点，差一点也要算生效", () => {
    expect(sameScale(1.15, 1.15)).toBe(true);
    expect(sameScale(1.15 + 0.0004, 1.15)).toBe(true);
    expect(sameScale(1.3, 1.15)).toBe(false);
    expect(sameOpacity(0.7, 0.7)).toBe(true);
    expect(sameOpacity(null, 0.7)).toBe(false);
  });
});

describe("outfitChoices / expressionChoices", () => {
  const outfits = [
    { id: "default", emotions: ["normal", "smile", "sleep"] },
    { id: "winter", emotions: ["normal", "cold"] },
  ];

  it("服装用 id 发送、用角色包给的名字显示", () => {
    const choices = outfitChoices(outfits, (id) => (id === "winter" ? "冬装" : ""));
    expect(choices).toEqual([
      { id: "default", name: "default" },
      { id: "winter", name: "冬装" },
    ]);
  });

  it("读不到资源时返回空列表，而不是编一套默认服装", () => {
    expect(outfitChoices(null)).toEqual([]);
    expect(outfitChoices([])).toEqual([]);
  });

  it("表情只给当前这套服装的，不混进其它服装的", () => {
    expect(expressionChoices(outfits, "winter")).toEqual(["normal", "cold"]);
    expect(expressionChoices(outfits, "missing")).toEqual([]);
  });
});

describe("describePreviewFailure", () => {
  it("回话中和没选表情是两种原因，不能读成同一句", () => {
    expect(describePreviewFailure("reply_in_progress", "busy")).toContain("正在回话");
    expect(describePreviewFailure("emotion_required", "busy")).toContain("没选表情");
  });

  it("其它原因交给通用翻译，不在这里编造", () => {
    expect(describePreviewFailure("unknown_settings_command", "failed")).toBe("");
  });
});

describe("readLiveDesk 的外观部分", () => {
  const snapshot = {
    state: { scale: 1.15, opacity: 0.82, outfit: "winter" },
    currentExpression: { id: "smile", name: "微笑" },
  };

  it("大小、透明度、服装与当前表情各读各的", () => {
    const desk = readLiveDesk(snapshot);
    expect(desk.appearance).toEqual({
      scale: 1.15,
      opacity: 0.82,
      outfit: "winter",
      expressionId: "smile",
      expressionName: "微笑",
    });
  });

  it("没有表情名时退回 id，不显示空字符串", () => {
    const desk = readLiveDesk({ state: { scale: 1 }, currentExpression: { id: "sleep" } });
    expect(desk.appearance?.expressionName).toBe("sleep");
  });

  it("快照没带的字段是 null，不会显示成 0 或关着", () => {
    const desk = readLiveDesk({ state: {} });
    expect(desk.appearance?.scale).toBeNull();
    expect(desk.appearance?.opacity).toBeNull();
    expect(desk.appearance?.outfit).toBe("");
  });

  it("根本没有快照时不给出外观数据", () => {
    expect(readLiveDesk(null).appearance).toBeNull();
    expect(readLiveDesk({}).appearance).toBeNull();
  });
});
