import { describe, expect, it } from "vitest";
import {
  DEMO_WORKBENCH_SKILLS,
  detectSlashSkillQuery,
  filterWorkbenchSkills,
  normalizeSkillNames,
  removeSlashSkillToken,
} from "./composer-skills";

describe("composer-skills", () => {
  it("detects `/` triggers only at start or after whitespace and ignores paths/urls", () => {
    expect(detectSlashSkillQuery("/", 1)).toEqual({ start: 0, end: 1, query: "" });
    expect(detectSlashSkillQuery("/draw", 5)).toEqual({ start: 0, end: 5, query: "draw" });
    expect(detectSlashSkillQuery("帮我 /cod", 7)).toEqual({ start: 3, end: 7, query: "cod" });
    expect(detectSlashSkillQuery("第一行\n/bro", 8)).toEqual({ start: 4, end: 8, query: "bro" });
    expect(detectSlashSkillQuery("https://example.com", 19)).toBeNull();
    expect(detectSlashSkillQuery("src/app.ts", 10)).toBeNull();
    expect(detectSlashSkillQuery("/api/v1", 7)).toBeNull();
    expect(detectSlashSkillQuery("普通文本", 4)).toBeNull();
  });

  it("removes the slash token cleanly and places the caret naturally", () => {
    expect(removeSlashSkillToken("/draw", { start: 0, end: 5 })).toEqual({ text: "", caret: 0 });
    expect(removeSlashSkillToken("/draw 帮我画一张", { start: 0, end: 5 })).toEqual({
      text: "帮我画一张",
      caret: 0,
    });
    expect(removeSlashSkillToken("请用 /cod 改一下", { start: 3, end: 7 })).toEqual({
      text: "请用 改一下",
      caret: 3,
    });
    expect(removeSlashSkillToken("先看这个\n/bro", { start: 5, end: 9 })).toEqual({
      text: "先看这个\n",
      caret: 5,
    });
  });

  it("filters skills prioritizing exact/prefix name matches before description matches", () => {
    const hits = filterWorkbenchSkills(DEMO_WORKBENCH_SKILLS, "draw");
    expect(hits.map((s) => s.name)).toEqual(["draw-cecilia"]);

    const descHits = filterWorkbenchSkills(DEMO_WORKBENCH_SKILLS, "Chrome");
    expect(descHits.map((s) => s.name)).toEqual(["browser-automation"]);

    const ordered = filterWorkbenchSkills(
      [
        { name: "alpha", description: "contains draw" },
        { name: "my-draw", description: "middle" },
        { name: "draw-art", description: "prefix" },
        { name: "draw", description: "exact" },
      ],
      "draw",
    );
    expect(ordered.map((s) => s.name)).toEqual(["draw", "draw-art", "my-draw", "alpha"]);
  });

  it("normalizes and caps requested skill names cleanly", () => {
    expect(normalizeSkillNames([" draw-cecilia ", "", "draw-cecilia", "coding-project", "a", "b"])).toEqual([
      "draw-cecilia",
      "coding-project",
      "a",
    ]);
    expect(normalizeSkillNames(null)).toEqual([]);
  });
});
