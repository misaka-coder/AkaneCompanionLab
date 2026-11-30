/**
 * 系统页的本机设备控制：「电脑操作」与「个人 Chrome」。
 *
 * 这两项直接通过受信任桌面进程与本机执行器通信，不依赖模型队列或后端实例连接：
 * 即使后端暂时未连上，也可以开关电脑输入、急停或管理个人 Chrome。
 *
 * 刻意投影原则：
 * - 个人 Chrome 仅投影状态码、就绪布尔值与标签页数量，绝不把标签页标题、网址或
 *   网页正文放进设置状态；
 * - 错误码先过固定白名单再翻译成中文，未知内部错误统一回落到安全提示；
 * - 电脑操作与个人 Chrome 各自持有独立修订号（revision / chromeRevision）及轮询
 *   代次（pollGeneration），防止并发刷新或切页后旧回报覆盖新状态。
 */

import type { DeviceControlPort } from "../transport/api";

export const CHROME_ERRORS = new Set<string>([
  "chrome_adapter_node_missing",
  "chrome_adapter_npm_missing",
  "chrome_adapter_cache_missing",
  "chrome_adapter_environment_unsupported",
  "chrome_adapter_access_denied",
  "chrome_adapter_start_failed",
  "chrome_adapter_initialize_timeout",
  "chrome_adapter_initialize_failed",
  "chrome_adapter_exited",
  "chrome_adapter_timeout",
  "chrome_adapter_disconnected",
  "chrome_adapter_protocol_error",
  "chrome_adapter_contract_unsupported",
  "chrome_adapter_tools_invalid",
  "chrome_adapter_job_failed",
  "chrome_adapter_stdin_missing",
  "chrome_adapter_stdout_missing",
  "chrome_adapter_stderr_missing",
  "chrome_connection_pending_check_browser",
  "chrome_action_failed_or_permission_required",
  "chrome_pages_unavailable",
  "browser_busy",
  "desktop_busy",
  "device_epoch_expired",
  "desktop_owned_by_other_session",
  "tool_handoff_required",
  "control_reselection_required",
  "personal_chrome_disabled",
  "browser_session_expired",
  "device_preferences_save_failed",
  "local_executor_unavailable",
  "local_control_timeout_state_unknown",
]);

export const CHROME_ERROR_LABELS: Record<string, string> = {
  chrome_adapter_cache_missing:
    "本机缺少 Chrome 连接器缓存。请先运行连接器安装检查，再重试；在 Chrome 点允许不能修复此问题。",
  chrome_adapter_node_missing: "未找到 Node.js，Chrome 连接器尚未就绪。",
  chrome_adapter_npm_missing: "未找到 npm/npx，Chrome 连接器尚未就绪。",
  chrome_adapter_environment_unsupported: "本机 Node.js 版本不符合连接器要求。",
  chrome_adapter_access_denied: "本机连接器或缓存不可访问，请检查本机安装权限。",
  chrome_adapter_initialize_timeout: "连接器初始化超时，请检查本机连接器后重试。",
  chrome_adapter_initialize_failed: "连接器初始化失败，请检查本机连接器后重试。",
  chrome_adapter_exited: "本机 Chrome 连接器已退出，请重新检查连接。",
  chrome_adapter_disconnected: "本机 Chrome 连接器已断开，请重新检查连接。",
  chrome_action_failed_or_permission_required:
    "Chrome 尚未允许连接或当前连接失败。请检查 Chrome 的远程调试设置与许可提示，再检查连接。",
  browser_busy: "当前网页任务正在执行，请稍后检查；可随时断开或停用。",
  desktop_busy: "当前电脑任务正在执行，请稍后检查连接。",
  desktop_owned_by_other_session: "当前连接由另一个任务使用，未切换该任务的范围。",
  tool_handoff_required: "当前任务已交接给电脑操作，请先结束或交回网页任务。",
  device_epoch_expired: "设备连接已更换，请断开后重新检查。",
  local_executor_unavailable: "本机执行器未连接，暂时无法检查 Chrome。",
  personal_chrome_disabled: "个人 Chrome 已停用，请先允许使用。",
};

const COMPUTER_USE_STATUS_LABELS: Record<string, string> = {
  connecting: "正在连接本机",
  idle: "等待任务选择窗口",
  selected: "已选择窗口",
  running: "正在操作",
  paused: "输入活动后，等待任务重新观察",
  stopped: "已明确停止",
  stopping: "正在停止",
};

const WORKFLOW_LABELS: Record<string, string> = {
  running: "连续流程正在执行",
  awaiting_approval: "连续流程等待本步批准",
  paused: "连续流程已暂停",
  unknown: "本步输入结果待核实",
  completed: "连续流程已完成",
};

const COMPUTER_USE_ERROR_LABELS: Record<string, string> = {
  desktop_input_disabled: "请先开启电脑输入",
  no_control_session: "当前没有可恢复的任务",
  desktop_busy: "当前步骤尚未结束，可随时停止",
  local_executor_unavailable: "本机执行器未连接，暂时无法读取设备状态。",
  desktop_control_failed: "电脑操作命令没有成功，请稍后重试。",
};

export type DeviceAction =
  | "refresh"
  | "enable"
  | "disable"
  | "stop"
  | "resume"
  | "refresh_targets"
  | "set_target"
  | "chrome_enable"
  | "chrome_disable"
  | "chrome_connect"
  | "chrome_disconnect";

export interface ComputerUseTarget {
  id: string;
  title: string;
  application?: string;
}

export interface ComputerUseWorkflow {
  state: string;
  next_step?: number;
  total_steps?: number;
}

export interface DeviceControlState {
  available: boolean;
  input_enabled: boolean | null;
  status: string;
  error: string;
  busy: boolean;
  window_title: string;
  target_id: string;
  target_title: string;
  targets: ComputerUseTarget[];
  workflow: ComputerUseWorkflow | null;
  chrome_busy: boolean;
  chrome_enabled: boolean | null;
  chrome_connected: boolean;
  chrome_adapter_ready: boolean;
  chrome_status: string;
  chrome_checking: boolean;
  chrome_tab_count: number | null;
  chrome_error: string;
  preference_error: string;
}

export type DeviceActionResult =
  | ({ ok: true } & Record<string, unknown>)
  | { ok: false; reason: string };

export interface DeviceControlControllerOptions {
  port?: DeviceControlPort;
  onChange?: (state: DeviceControlState) => void;
  schedule?: (fn: () => void, delayMs: number) => ReturnType<typeof setTimeout>;
  cancel?: (handle: ReturnType<typeof setTimeout>) => void;
}

export interface DeviceControlController {
  snapshot(): DeviceControlState;
  run(action: DeviceAction, payload?: { targetId?: string }): Promise<DeviceActionResult>;
  start(): void;
  stop(): void;
}

type UnknownRecord = Record<string, unknown>;

export function safeChromeError(value: unknown): string {
  const raw = typeof value === "string" ? value.trim() : "";
  if (!raw) return "";
  return CHROME_ERRORS.has(raw) ? raw : "chrome_connection_check_failed";
}

function asRecord(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as UnknownRecord) : {};
}

function asText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function projectTargets(raw: unknown): ComputerUseTarget[] {
  if (!Array.isArray(raw)) return [];
  const items: ComputerUseTarget[] = [];
  for (const entry of raw) {
    const row = asRecord(entry);
    const id = asText(row.id);
    if (!id) continue;
    const title = asText(row.title);
    const application = asText(row.application);
    items.push({ id, title, ...(application ? { application } : {}) });
  }
  return items;
}

function projectWorkflow(raw: unknown): ComputerUseWorkflow | null {
  const row = asRecord(raw);
  const state = asText(row.state);
  if (!state && Object.keys(row).length === 0) return null;
  return {
    state,
    ...(typeof row.next_step === "number" && Number.isFinite(row.next_step) ? { next_step: row.next_step } : {}),
    ...(typeof row.total_steps === "number" && Number.isFinite(row.total_steps) ? { total_steps: row.total_steps } : {}),
  };
}

function projectDesktopStatus(raw: unknown): Partial<DeviceControlState> {
  const desktop = asRecord(raw);
  return {
    input_enabled: typeof desktop.input_enabled === "boolean" ? desktop.input_enabled : null,
    status: asText(desktop.status) || "unavailable",
    window_title: asText(desktop.window_title),
    target_id: asText(desktop.target_id),
    target_title: asText(desktop.target_title),
    ...(Array.isArray(desktop.targets) ? { targets: projectTargets(desktop.targets) } : {}),
    workflow: projectWorkflow(desktop.workflow),
    preference_error: asText(desktop.preference_error),
  };
}

function projectChromeStatus(raw: unknown): Partial<DeviceControlState> {
  const chrome = asRecord(raw);
  return {
    chrome_enabled: chrome.enabled === true,
    chrome_connected: chrome.connected === true,
    chrome_adapter_ready: chrome.adapter_ready === true,
    chrome_status: asText(chrome.status) || "unavailable",
    chrome_checking: chrome.check_in_progress === true,
    chrome_tab_count:
      typeof chrome.tab_count === "number" && Number.isSafeInteger(chrome.tab_count) && chrome.tab_count >= 0
        ? chrome.tab_count
        : null,
    chrome_error: safeChromeError(chrome.error),
    preference_error: asText(chrome.preference_error),
  };
}

function withoutChrome(patch: Partial<DeviceControlState>): Partial<DeviceControlState> {
  const next: Partial<DeviceControlState> = {};
  for (const [key, value] of Object.entries(patch)) {
    if (!key.startsWith("chrome_")) {
      (next as UnknownRecord)[key] = value;
    }
  }
  return next;
}

export function describeComputerUseStatus(state: DeviceControlState): { label: string; tone: "ok" | "warn" | "err" | "neutral" } {
  if (!state.available) return { label: "需要桌面应用", tone: "neutral" };
  if (state.status === "unavailable") return { label: "本机执行器未连接", tone: "warn" };
  const label = COMPUTER_USE_STATUS_LABELS[state.status] || "状态尚未读取";
  const tone =
    state.status === "stopped" || state.status === "stopping"
      ? "warn"
      : state.status === "running" || state.status === "selected" || state.status === "idle"
        ? "ok"
        : "neutral";
  return { label, tone };
}

export function describeWorkflow(workflow: ComputerUseWorkflow | null): string {
  if (!workflow) return "";
  const label = WORKFLOW_LABELS[workflow.state] || "连续流程准备中";
  const total = Math.max(0, Number(workflow.total_steps || 0));
  const done = Math.min(Math.max(0, Number(workflow.next_step || 0)), total);
  return `${label} · ${done}/${total} 步已核实`;
}

export function describeComputerUseError(code: string): string {
  const trimmed = asText(code);
  if (!trimmed) return "";
  return COMPUTER_USE_ERROR_LABELS[trimmed] || trimmed;
}

export function describeChromeStatus(state: DeviceControlState): { label: string; tone: "ok" | "warn" | "err" | "neutral" } {
  if (!state.available) return { label: "需要桌面应用", tone: "neutral" };
  if (state.chrome_enabled === null) return { label: "连接状态未知", tone: "neutral" };
  if (!state.chrome_enabled) return { label: "个人 Chrome 已停用", tone: "neutral" };
  const count = state.chrome_tab_count;
  const labels: Record<string, string> = {
    connected: `Chrome 已连接${count !== null ? ` · ${count} 个标签页` : ""} · 按任务选择标签页`,
    adapter_starting: "正在启动本机连接器",
    adapter_ready: "连接器已就绪 · 尚未检查 Chrome 许可",
    checking: "正在检查连接 · 若 Chrome 显示许可提示，请点允许",
    connecting: "等待 Chrome 连接许可 · 允许后点击「连接 / 检查连接」，继续同一次连接",
    connection_failed: "Chrome 连接失败",
    disconnected: "已断开 · 仍允许下次连接",
    idle: "已允许使用 · 尚未连接",
  };
  const label = labels[state.chrome_status] || "连接状态待检查";
  const tone =
    state.chrome_status === "connected"
      ? "ok"
      : state.chrome_status === "connection_failed"
        ? "err"
        : state.chrome_status === "checking" || state.chrome_status === "connecting"
          ? "warn"
          : "neutral";
  return { label, tone };
}

export function describeChromeError(code: string): string {
  const trimmed = asText(code);
  if (!trimmed || trimmed === "chrome_connection_pending_check_browser") return "";
  return CHROME_ERROR_LABELS[trimmed] || "连接检查未完成，请重试；仍失败时请检查本机连接器。";
}

export function describePreferenceError(code: string): string {
  const trimmed = asText(code);
  if (!trimmed) return "";
  if (trimmed === "device_preferences_save_failed") {
    return "本次开关已应用，但未能保存；重启后可能恢复之前的选择。请重新设置。";
  }
  return "未能读取已保存的开关，当前保持关闭；请重新设置。";
}

export function createDeviceControlController({
  port,
  onChange,
  schedule = setTimeout,
  cancel = clearTimeout,
}: DeviceControlControllerOptions): DeviceControlController {
  const available = Boolean(port);
  let state: DeviceControlState = {
    available,
    input_enabled: available ? false : null,
    status: available ? "connecting" : "unavailable",
    error: "",
    busy: false,
    window_title: "",
    target_id: "",
    target_title: "",
    targets: [],
    workflow: null,
    chrome_busy: false,
    chrome_enabled: null,
    chrome_connected: false,
    chrome_adapter_ready: false,
    chrome_status: "unavailable",
    chrome_checking: false,
    chrome_tab_count: null,
    chrome_error: "",
    preference_error: "",
  };
  let revision = 0;
  let chromeRevision = 0;
  let pollGeneration = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let disposed = false;

  function publish(patch: Partial<DeviceControlState>) {
    if (disposed) return;
    state = { ...state, ...patch };
    onChange?.({ ...state, targets: [...state.targets] });
  }

  async function readChromeStatus(): Promise<Partial<DeviceControlState>> {
    if (!port) throw new Error("local_executor_unavailable");
    const chrome = await port.invoke("get_personal_browser_status");
    if (chrome?.ok !== true) {
      throw new Error(safeChromeError(chrome?.reason || "local_executor_unavailable"));
    }
    return projectChromeStatus(chrome);
  }

  async function readStatus(): Promise<Partial<DeviceControlState>> {
    if (!port) throw new Error("local_executor_unavailable");
    const [desktop, chrome] = await Promise.all([
      port.invoke("get_computer_use_status"),
      readChromeStatus(),
    ]);
    if (desktop?.ok !== true) {
      throw new Error(asText(desktop?.reason) || "local_executor_unavailable");
    }
    const desktopPatch = projectDesktopStatus(desktop);
    return {
      ...desktopPatch,
      ...chrome,
      preference_error: desktopPatch.preference_error || chrome.preference_error || "",
    };
  }

  function armPoll(delayMs: number) {
    const generation = ++pollGeneration;
    if (timer !== null) {
      cancel(timer);
      timer = null;
    }
    if (!disposed && available) {
      timer = schedule(() => {
        if (generation !== pollGeneration || disposed) return;
        timer = null;
        void poll(generation);
      }, delayMs);
    }
  }

  async function poll(generation: number): Promise<void> {
    if (disposed || !available) return;
    const ticket = revision;
    const chromeTicket = chromeRevision;
    if (!state.busy) {
      try {
        const fresh = await readStatus();
        if (ticket === revision && generation === pollGeneration && !disposed) {
          const patch: Partial<DeviceControlState> = {
            ...(chromeTicket === chromeRevision ? fresh : withoutChrome(fresh)),
            error: "",
          };
          if (JSON.stringify({ ...state, ...patch }) !== JSON.stringify(state)) {
            publish(patch);
          }
        }
      } catch (failure) {
        if (ticket === revision && generation === pollGeneration && !disposed) {
          const reason = failure instanceof Error ? failure.message : String(failure ?? "local_executor_unavailable");
          const patch: Partial<DeviceControlState> = {
            status: "unavailable",
            input_enabled: null,
            workflow: null,
            window_title: "",
            error: reason,
            ...(chromeTicket === chromeRevision
              ? {
                  chrome_enabled: null,
                  chrome_connected: false,
                  chrome_adapter_ready: false,
                  chrome_status: "unavailable",
                  chrome_checking: false,
                  chrome_tab_count: null,
                  chrome_error: "local_executor_unavailable",
                }
              : {}),
          };
          if (JSON.stringify({ ...state, ...patch }) !== JSON.stringify(state)) {
            publish(patch);
          }
        }
      }
    }
    const interval =
      state.chrome_checking || state.chrome_status === "checking" || state.chrome_status === "adapter_starting"
        ? 1000
        : state.workflow || state.status === "running" || state.status === "stopping"
          ? 2000
          : 10000;
    if (!disposed && generation === pollGeneration) armPoll(interval);
  }

  async function runChrome(action: DeviceAction): Promise<DeviceActionResult> {
    if (!port) return { ok: false, reason: "desktop_required" };
    if (state.chrome_busy && action !== "chrome_disable" && action !== "chrome_disconnect") {
      return { ok: false, reason: "operation_in_progress" };
    }
    if (state.chrome_checking && action === "chrome_connect") {
      return { ok: false, reason: "operation_in_progress" };
    }
    const ticket = ++chromeRevision;
    publish({ chrome_busy: true, chrome_error: "" });
    const commands: Partial<Record<DeviceAction, string>> = {
      chrome_enable: "configure_personal_browser",
      chrome_disable: "configure_personal_browser",
      chrome_connect: "check_personal_browser_connection",
      chrome_disconnect: "disconnect_personal_browser",
    };
    const command = commands[action];
    try {
      if (!command) throw new Error("chrome_connection_check_failed");
      const parameters =
        action === "chrome_enable" || action === "chrome_disable"
          ? { enabled: action === "chrome_enable" }
          : {};
      const result = await port.invoke(command, parameters);
      if (result?.ok !== true) {
        throw new Error(safeChromeError(result?.reason || "chrome_connection_check_failed"));
      }
      const fresh = await readChromeStatus();
      if (ticket === chromeRevision && !disposed) {
        publish({ ...fresh, chrome_busy: false });
        armPoll(250);
      }
      return { ok: true };
    } catch (failure) {
      let fresh: Partial<DeviceControlState> = {};
      try {
        fresh = await readChromeStatus();
      } catch {
        /* keep the original fixed-code failure */
      }
      const reason = safeChromeError(failure instanceof Error ? failure.message : String(failure ?? ""));
      if (ticket === chromeRevision && !disposed) {
        publish({ ...fresh, chrome_busy: false, chrome_error: reason });
        armPoll(250);
      }
      return { ok: false, reason };
    }
  }

  async function run(action: DeviceAction, payload: { targetId?: string } = {}): Promise<DeviceActionResult> {
    if (disposed || !port || !available) return { ok: false, reason: "desktop_required" };
    if (action.startsWith("chrome_")) return runChrome(action);
    if (state.busy && action !== "stop") return { ok: false, reason: "operation_in_progress" };

    const ticket = ++revision;
    const chromeTicket = chromeRevision;
    publish({ busy: true, error: "" });

    const commands: Partial<Record<DeviceAction, string>> = {
      refresh: "get_computer_use_status",
      enable: "configure_computer_use",
      disable: "configure_computer_use",
      stop: "stop_computer_use",
      resume: "resume_computer_use",
      refresh_targets: "get_computer_use_targets",
      set_target: "configure_computer_use_target",
    };
    const command = commands[action];
    const currentFresh = (fresh: Partial<DeviceControlState>) =>
      chromeTicket === chromeRevision ? fresh : withoutChrome(fresh);

    try {
      if (!command) throw new Error("unknown_computer_use_action");
      const parameters =
        action === "enable" || action === "disable"
          ? { inputEnabled: action === "enable" }
          : action === "set_target"
            ? { targetId: String(payload.targetId || "") }
            : {};
      const result = await port.invoke(command, parameters);
      if (result?.ok !== true) {
        throw new Error(asText(result?.reason) || "desktop_control_failed");
      }
      const fresh = await readStatus();
      const targets = Array.isArray(result.targets) ? { targets: projectTargets(result.targets) } : {};
      if (ticket === revision && !disposed) {
        publish({ ...currentFresh(fresh), ...targets, busy: false, error: "" });
      }
      return { ok: true, ...result };
    } catch (failure) {
      let fresh: Partial<DeviceControlState> = {};
      try {
        fresh = await readStatus();
      } catch {
        /* keep the original failure */
      }
      const reason = failure instanceof Error ? failure.message : String(failure ?? "desktop_control_failed");
      if (ticket === revision && !disposed) {
        publish({ ...currentFresh(fresh), busy: false, error: reason });
      }
      return { ok: false, reason };
    }
  }

  return {
    snapshot: () => ({ ...state, targets: [...state.targets] }),
    run,
    start: () => {
      if (!disposed && available) void poll(++pollGeneration);
    },
    stop: () => {
      disposed = true;
      revision += 1;
      chromeRevision += 1;
      pollGeneration += 1;
      if (timer !== null) {
        cancel(timer);
        timer = null;
      }
    },
  };
}
