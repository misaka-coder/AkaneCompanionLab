import { describe, expect, it } from "vitest";
import {
  filterQqGroups,
  formatQqGroupsError,
  normalizeManualGroupId,
  readQqGroups,
  sortQqGroups,
} from "./qq-groups";

const samplePayload = () => ({
  ok: true,
  status: "available",
  botId: "personal",
  qqAvailable: true,
  qqEnabled: true,
  groupNamesAvailable: true,
  defaults: {
    attentionMode: "off",
    visionEnabled: true,
    emotionEnabled: true,
    characterPackId: "reimu",
  },
  availableCharacters: [
    { id: "reimu", name: "博丽灵梦" },
    { id: "cecilia", name: "塞西莉亚" },
  ],
  groups: [
    {
      groupId: "900010001",
      name: "示例测试交流群",
      attentionMode: "adaptive",
      attentionModeOverride: "adaptive",
      visionEnabled: true,
      emotionEnabled: true,
      characterPackId: "reimu",
      characterPackOverride: null,
      privateMemoryEnabled: false,
      hasCustomSettings: true,
    },
    {
      groupId: "800020002",
      name: "日常小群",
      attentionMode: "off",
      attentionModeOverride: null,
      visionEnabled: false,
      emotionEnabled: true,
      characterPackId: "reimu",
      characterPackOverride: null,
      privateMemoryEnabled: true,
      hasCustomSettings: true,
    },
    {
      groupId: "900030003",
      name: "普通群",
      attentionMode: "off",
      attentionModeOverride: null,
      visionEnabled: true,
      emotionEnabled: true,
      characterPackId: "reimu",
      characterPackOverride: null,
      privateMemoryEnabled: false,
      hasCustomSettings: false,
    },
  ],
});

describe("readQqGroups", () => {
  it("parses live defaults, characters and per-group settings", () => {
    const view = readQqGroups(samplePayload());
    expect(view.available).toBe(true);
    expect(view.defaults.attentionMode).toBe("off");
    expect(view.defaults.characterPackId).toBe("reimu");
    expect(view.availableCharacters).toHaveLength(2);
    expect(view.groups).toHaveLength(3);
    expect(view.groups[0]).toMatchObject({
      groupId: "900010001",
      name: "示例测试交流群",
      attentionMode: "adaptive",
      attentionModeOverride: "adaptive",
      hasCustomSettings: true,
    });
  });

  it("returns unavailable view on bad payload", () => {
    const view = readQqGroups({ ok: false, reason: "qq_group_settings_read_failed" });
    expect(view.available).toBe(false);
    expect(view.groups).toEqual([]);
    expect(view.reason).toBe("qq_group_settings_read_failed");
  });
});

describe("filterQqGroups & sortQqGroups", () => {
  it("filters by active proactive mode, custom overrides, name and group id", () => {
    const { groups } = readQqGroups(samplePayload());
    expect(filterQqGroups(groups, "", "active").map((g) => g.groupId)).toEqual(["900010001"]);
    expect(filterQqGroups(groups, "", "custom").map((g) => g.groupId)).toEqual(["900010001", "800020002"]);
    expect(filterQqGroups(groups, "10001", "all").map((g) => g.groupId)).toEqual(["900010001"]);
    expect(filterQqGroups(groups, "日常", "all").map((g) => g.groupId)).toEqual(["800020002"]);
  });

  it("sorts custom groups before default groups and then by numeric group id", () => {
    const { groups } = readQqGroups(samplePayload());
    const reversed = [...groups].reverse();
    expect(sortQqGroups(reversed).map((g) => g.groupId)).toEqual(["800020002", "900010001", "900030003"]);
  });
});

describe("normalizeManualGroupId & formatQqGroupsError", () => {
  it("accepts only positive numeric QQ group IDs", () => {
    expect(normalizeManualGroupId(" 900010001 ")).toBe("900010001");
    expect(normalizeManualGroupId("0")).toBe("");
    expect(normalizeManualGroupId("01234")).toBe("");
    expect(normalizeManualGroupId("abc")).toBe("");
  });

  it("distinguishes 404 unsupported backend from general errors", () => {
    const missing = formatQqGroupsError(new Error("HTTP 404 Not Found"));
    expect(missing.unsupported).toBe(true);
    expect(missing.message).toContain("重启后端");

    const other = formatQqGroupsError(new Error("network down"));
    expect(other.unsupported).toBe(false);
    expect(other.message).toBe("network down");
  });
});
