import { describe, expect, it } from "vitest";
import { createDemoState } from "./demo-state";
import { demoFixture } from "./demo-fixture";

describe("explicit workbench prototype", () => {
  it("creates an idle empty session without a project or model response", () => {
    const c = createDemoState(demoFixture());
    c.create("  新的工作会话  ");
    expect(c.selected.value).toMatchObject({
      name: "新的工作会话",
      status: "idle",
      kind: "agent",
    });
    expect(c.messages.value).toEqual([]);
    expect(c.resources.value).toEqual([]);
    const id = c.selectedId.value;
    c.rename("改过的名称");
    expect(c.selectedId.value).toBe(id);
    expect(c.selected.value?.name).toBe("改过的名称");
  });

  it("archives a running view without stopping its task or deleting its history", () => {
    const c = createDemoState(demoFixture());
    const original = c.state.messages.scene;
    c.archive();
    expect(c.selectedId.value).not.toBe("scene");
    expect(c.state.sessions.find((s) => s.id === "scene")).toMatchObject({
      archived: true,
      status: "running",
    });
    expect(c.state.messages.scene).toBe(original);
    c.archived.value = true;
    expect(c.sessions.value.some((s) => s.id === "scene")).toBe(true);
    c.selectedId.value = "scene";
    c.archive();
    expect(c.state.sessions.find((s) => s.id === "scene")?.archived).toBe(
      false,
    );
    expect(original[1].tools?.at(-1)?.status).toBe("running");
  });

  it("keeps messages and stop effects bound to the selected session", () => {
    const c = createDemoState(demoFixture());
    const originalSceneCount = c.messages.value.length;
    c.selectedId.value = "character";
    expect(c.send("一段带有\n换行的示例消息")).toBe(true);
    expect(c.send("   ")).toBe(false);
    c.stop();
    expect(c.state.sessions.find((s) => s.id === "scene")?.status).toBe(
      "running",
    );
    expect(c.state.messages.scene).toHaveLength(originalSceneCount);
    expect(c.messages.value.at(-1)).toMatchObject({
      role: "user",
      text: "一段带有\n换行的示例消息",
    });
    c.selectedId.value = "scene";
    c.stop();
    expect(c.selected.value?.status).toBe("stopped");
    expect(c.messages.value[1].tools?.at(-1)?.status).toBe("stopped");
    expect(c.state.messages.character).toHaveLength(2);
  });

  it("does not rewrite historical speakers or leak changes into another preview", () => {
    const fixture = demoFixture();
    const c = createDemoState(fixture);
    c.rename("新的讨论标题");
    expect(c.messages.value[1].speaker).toBe("场景助手");
    c.stop();
    const second = createDemoState(fixture);
    expect(second.selected.value?.name).toBe("樱花街角");
    expect(second.selected.value?.status).toBe("running");
  });
});
