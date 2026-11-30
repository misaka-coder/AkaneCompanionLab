import { describe, expect, it } from "vitest";
import type { DeviceControlPort } from "../transport/api";
import {
  createDeviceControlController,
  describeChromeError,
  describeChromeStatus,
  describeComputerUseError,
  describeComputerUseStatus,
  describePreferenceError,
  describeWorkflow,
  safeChromeError,
} from "./device-control";

function createHarness(initial: {
  desktop?: Record<string, unknown>;
  chrome?: Record<string, unknown>;
  overrides?: Record<string, (args?: Record<string, unknown>) => Promise<Record<string, unknown>>>;
} = {}) {
  const calls: Array<{ command: string; args?: Record<string, unknown> }> = [];
  let desktop = initial.desktop ?? {
    ok: true,
    status: "idle",
    input_enabled: true,
    window_title: "",
    target_id: "",
    target_title: "",
    workflow: null,
  };
  let chrome = initial.chrome ?? {
    ok: true,
    enabled: false,
    connected: false,
    adapter_ready: false,
    status: "idle",
    check_in_progress: false,
    tab_count: null,
    error: "",
  };
  const timers = new Map<number, () => void>();
  let nextTimer = 1;
  const port: DeviceControlPort = {
    async invoke(command, args) {
      calls.push({ command, args });
      if (initial.overrides?.[command]) {
        return initial.overrides[command](args);
      }
      if (command === "get_computer_use_status") return desktop;
      if (command === "get_personal_browser_status") return chrome;
      if (command === "configure_computer_use") {
        desktop = { ...desktop, input_enabled: Boolean(args?.inputEnabled) };
        return { ok: true };
      }
      if (command === "stop_computer_use") {
        desktop = { ...desktop, status: "stopped" };
        return { ok: true };
      }
      if (command === "resume_computer_use") {
        desktop = { ...desktop, status: "idle" };
        return { ok: true };
      }
      if (command === "get_computer_use_targets") {
        return { ok: true, targets: [{ id: "win_1", title: "编辑器" }] };
      }
      if (command === "configure_computer_use_target") {
        desktop = { ...desktop, target_id: String(args?.targetId || ""), target_title: "编辑器" };
        return { ok: true };
      }
      if (command === "configure_personal_browser") {
        chrome = { ...chrome, enabled: Boolean(args?.enabled), status: args?.enabled ? "idle" : "idle" };
        return { ok: true };
      }
      if (command === "check_personal_browser_connection") {
        chrome = { ...chrome, enabled: true, connected: true, status: "connected", tab_count: 3 };
        return { ok: true };
      }
      if (command === "disconnect_personal_browser") {
        chrome = { ...chrome, connected: false, status: "disconnected", tab_count: null };
        return { ok: true };
      }
      return { ok: false, reason: "unknown_command" };
    },
  };
  const controller = createDeviceControlController({
    port,
    schedule: (fn) => {
      const id = nextTimer++;
      timers.set(id, fn);
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    cancel: (handle) => {
      timers.delete(handle as unknown as number);
    },
  });
  return {
    controller,
    calls,
    timers,
    setDesktop: (next: Record<string, unknown>) => {
      desktop = next;
    },
    setChrome: (next: Record<string, unknown>) => {
      chrome = next;
    },
  };
}

describe("device-control", () => {
  it("stays honestly unavailable without a native port", async () => {
    const controller = createDeviceControlController({});
    expect(controller.snapshot().available).toBe(false);
    expect(describeComputerUseStatus(controller.snapshot()).label).toBe("需要桌面应用");
    expect(describeChromeStatus(controller.snapshot()).label).toBe("需要桌面应用");
    const result = await controller.run("enable");
    expect(result).toEqual({ ok: false, reason: "desktop_required" });
  });

  it("drops raw tab lists and unknown chrome error details from state projection", async () => {
    const harness = createHarness({
      chrome: {
        ok: true,
        enabled: true,
        connected: true,
        adapter_ready: true,
        status: "connected",
        check_in_progress: false,
        tab_count: 4,
        error: "raw_internal_stack_trace_do_not_leak",
        tabs: [{ title: "Secret Bank Tab", url: "https://private.example" }],
      },
    });
    harness.controller.start();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const snap = harness.controller.snapshot();
    expect(snap.chrome_tab_count).toBe(4);
    expect(snap.chrome_error).toBe("chrome_connection_check_failed");
    expect(JSON.stringify(snap)).not.toContain("Secret Bank Tab");
    expect(JSON.stringify(snap)).not.toContain("raw_internal_stack_trace");
    harness.controller.stop();
  });

  it("executes computer-use and personal-browser commands and translates errors", async () => {
    const harness = createHarness();
    await harness.controller.run("disable");
    expect(harness.controller.snapshot().input_enabled).toBe(false);

    await harness.controller.run("refresh_targets");
    expect(harness.controller.snapshot().targets).toEqual([{ id: "win_1", title: "编辑器" }]);

    await harness.controller.run("set_target", { targetId: "win_1" });
    expect(harness.controller.snapshot().target_id).toBe("win_1");

    await harness.controller.run("chrome_enable");
    await harness.controller.run("chrome_connect");
    expect(harness.controller.snapshot().chrome_connected).toBe(true);
    expect(describeChromeStatus(harness.controller.snapshot()).label).toContain("3 个标签页");

    await harness.controller.run("chrome_disconnect");
    expect(harness.controller.snapshot().chrome_connected).toBe(false);

    expect(safeChromeError("chrome_action_failed_or_permission_required")).toBe(
      "chrome_action_failed_or_permission_required",
    );
    expect(describeChromeError("chrome_connection_pending_check_browser")).toBe("");
    expect(describeChromeError("unknown_raw_reason")).toContain("连接检查未完成");
    expect(describeComputerUseError("desktop_input_disabled")).toBe("请先开启电脑输入");
    expect(describePreferenceError("device_preferences_save_failed")).toContain("未能保存");
    expect(describeWorkflow({ state: "running", next_step: 2, total_steps: 5 })).toBe("连续流程正在执行 · 2/5 步已核实");
    harness.controller.stop();
  });

  it("prevents stale computer-use refresh from overwriting newer chrome action state", async () => {
    let releaseDesktop!: (value: Record<string, unknown>) => void;
    let calls = 0;
    const harness = createHarness({
      overrides: {
        get_computer_use_status: () => {
          calls += 1;
          if (calls === 1) {
            return new Promise((resolve) => {
              releaseDesktop = resolve;
            });
          }
          return Promise.resolve({ ok: true, status: "idle", input_enabled: true });
        },
      },
    });
    const refreshPromise = harness.controller.run("refresh");
    await new Promise((resolve) => setTimeout(resolve, 0));
    await harness.controller.run("chrome_enable");
    expect(harness.controller.snapshot().chrome_enabled).toBe(true);

    releaseDesktop({ ok: true, status: "idle", input_enabled: true });
    await refreshPromise;
    // The stale desktop refresh read chrome=false before chrome_enable ran, so
    // chrome_enabled must stay true.
    expect(harness.controller.snapshot().chrome_enabled).toBe(true);
    harness.controller.stop();
  });

  it("cancels scheduled polls when stopped", async () => {
    const harness = createHarness();
    harness.controller.start();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(harness.timers.size).toBe(1);
    harness.controller.stop();
    expect(harness.timers.size).toBe(0);
  });
});
