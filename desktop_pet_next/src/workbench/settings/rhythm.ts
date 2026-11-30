/**
 * Shaping and transport calls for the 「执行节律」 settings page.
 */
import type { SettingsData } from "./data";

export const RHYTHM_PATHS = {
  read: "/control-center/execution-rhythm",
  write: "/control-center/execution-rhythm",
} as const;

export type InjectionMode = "append_event" | "ephemeral_once";
export type TriggerOrigin = "parent_chat" | "human_working_session" | "delegated_by_agent";

export interface ExecutionRhythmRule {
  id: string;
  title: string;
  description: string;
  enabled: boolean;
  injectionMode: InjectionMode;
  thresholdPct?: number;
  hysteresisPct?: number;
  streakThreshold?: number;
  cooldownRounds: number;
  maxTriggersPerTurn: number;
  scopes: TriggerOrigin[];
  suppressIfActiveGoal: boolean;
  suppressIfRunningSubagent: boolean;
  promptTemplate: string;
  placeholders: string[];
}

export interface ExecutionRhythmConfig {
  enabled: boolean;
  rules: ExecutionRhythmRule[];
}

export interface ExecutionRhythmEvent {
  timestamp: number;
  sessionId: string;
  triggerOrigin: TriggerOrigin | string;
  ruleId: string;
  ruleTitle: string;
  outcome: "triggered" | "suppressed" | string;
  reason: string;
  injectionMode: InjectionMode | string;
  deliveryChannel: string;
  detail: Record<string, unknown>;
}

export interface ExecutionRhythmRuntimeInfo {
  botId: string;
  processId: number;
  toolRoundHardLimit: number;
  toolCardInputTokenTrigger: number;
  historyInputTokenTrigger: number;
  characterToolCardInputTokenTrigger?: number;
  characterHistoryInputTokenTrigger?: number;
  characterInheritWork?: boolean;
}

export interface ExecutionRhythmView {
  available: boolean;
  message: string;
  revision: string;
  defaultRevision: string;
  config: ExecutionRhythmConfig | null;
  defaults: ExecutionRhythmConfig | null;
  recentEvents: ExecutionRhythmEvent[];
  runtimeInfo: ExecutionRhythmRuntimeInfo | null;
}

export interface ExecutionRhythmMutationResult {
  ok: boolean;
  conflict: boolean;
  reason: string;
  message: string;
  view: ExecutionRhythmView;
}

export const TRIGGER_ORIGIN_LABELS: Record<TriggerOrigin, string> = {
  parent_chat: "主对话",
  human_working_session: "人工工作会话",
  delegated_by_agent: "Agent 委派子会话",
};

export const INJECTION_MODE_OPTIONS: { value: InjectionMode; label: string }[] = [
  { value: "append_event", label: "工具轮尾部事件（持久至工作压缩）" },
  { value: "ephemeral_once", label: "仅下一轮瞬时尾注" },
];

const REASON_LABELS: Record<string, string> = {
  matched: "已注入",
  active_goal_present: "已有活跃目标，跳过",
  running_subagent_present: "已有运行中子代理，跳过",
  turn_limit_reached: "已达本回合提醒上限",
  hysteresis_latched: "同水位边沿已提醒，等待压缩回落",
  cooldown_active: "冷却轮数未满",
  "scope_excluded:parent_chat": "未启用主对话范围",
  "scope_excluded:human_working_session": "未启用人工工作会话范围",
  "scope_excluded:delegated_by_agent": "未启用 Agent 委派子会话范围",
};

type UnknownRecord = Record<string, unknown>;
const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const num = (value: unknown, fallback: number) => {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? Math.trunc(n) : fallback;
};

export function describeTriggerOrigin(origin: string): string {
  return TRIGGER_ORIGIN_LABELS[origin as TriggerOrigin] || origin || "未知来源";
}

export function describeRhythmReason(reason: string): string {
  return REASON_LABELS[reason] || reason || "已处理";
}

export function describeInjectionMode(mode: string): string {
  return INJECTION_MODE_OPTIONS.find((item) => item.value === mode)?.label || mode;
}

function parseRule(raw: unknown): ExecutionRhythmRule | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.id);
  if (!id) return null;
  const modeRaw = text(raw.injectionMode);
  const injectionMode: InjectionMode = modeRaw === "ephemeral_once" ? "ephemeral_once" : "append_event";
  const scopes = Array.isArray(raw.scopes)
    ? raw.scopes
        .map((item) => text(item))
        .filter((item): item is TriggerOrigin =>
          item === "parent_chat" || item === "human_working_session" || item === "delegated_by_agent",
        )
    : [];
  const placeholders = Array.isArray(raw.placeholders)
    ? raw.placeholders.map((item) => text(item)).filter(Boolean)
    : [];

  const rule: ExecutionRhythmRule = {
    id,
    title: text(raw.title) || id,
    description: text(raw.description),
    enabled: raw.enabled !== false,
    injectionMode,
    cooldownRounds: Math.max(0, num(raw.cooldownRounds, 0)),
    maxTriggersPerTurn: Math.max(0, num(raw.maxTriggersPerTurn, id === "context_pressure" ? 0 : 2)),
    scopes,
    suppressIfActiveGoal: raw.suppressIfActiveGoal === true,
    suppressIfRunningSubagent: raw.suppressIfRunningSubagent === true,
    promptTemplate: typeof raw.promptTemplate === "string" ? raw.promptTemplate : "",
    placeholders,
  };
  if (id === "context_pressure") {
    rule.thresholdPct = num(raw.thresholdPct, 85);
    rule.hysteresisPct = num(raw.hysteresisPct, 70);
  } else {
    rule.streakThreshold = num(raw.streakThreshold, 6);
  }
  return rule;
}

function parseConfig(raw: unknown): ExecutionRhythmConfig | null {
  if (!isRecord(raw) || !Array.isArray(raw.rules)) return null;
  const rules = raw.rules.map(parseRule).filter((item): item is ExecutionRhythmRule => item !== null);
  return {
    enabled: raw.enabled !== false,
    rules,
  };
}

function parseEvent(raw: unknown): ExecutionRhythmEvent | null {
  if (!isRecord(raw)) return null;
  const ruleId = text(raw.ruleId);
  if (!ruleId) return null;
  return {
    timestamp: num(raw.timestamp, 0),
    sessionId: text(raw.sessionId),
    triggerOrigin: text(raw.triggerOrigin),
    ruleId,
    ruleTitle: text(raw.ruleTitle) || ruleId,
    outcome: text(raw.outcome) || "triggered",
    reason: text(raw.reason),
    injectionMode: text(raw.injectionMode),
    deliveryChannel: text(raw.deliveryChannel),
    detail: isRecord(raw.detail) ? raw.detail : {},
  };
}

export function parseExecutionRhythm(raw: unknown): ExecutionRhythmView {
  if (!isRecord(raw)) {
    return {
      available: false,
      message: "执行节律返回格式无效。",
      revision: "",
      defaultRevision: "",
      config: null,
      defaults: null,
      recentEvents: [],
      runtimeInfo: null,
    };
  }
  const config = parseConfig(raw.config);
  const defaults = parseConfig(raw.defaults);
  const isConflictSnapshot = text(raw.status) === "conflict" && config !== null;
  if ((raw.ok !== true && !isConflictSnapshot) || !config) {
    return {
      available: false,
      message: text(raw.reason) || "执行节律暂不可用。",
      revision: text(raw.revision),
      defaultRevision: text(raw.defaultRevision),
      config,
      defaults,
      recentEvents: [],
      runtimeInfo: null,
    };
  }
  const recentEvents = Array.isArray(raw.recentEvents)
    ? raw.recentEvents.map(parseEvent).filter((item): item is ExecutionRhythmEvent => item !== null)
    : [];
  const rt = isRecord(raw.runtimeInfo)
    ? {
        botId: text(raw.runtimeInfo.botId),
        processId: num(raw.runtimeInfo.processId, 0),
        toolRoundHardLimit: num(raw.runtimeInfo.toolRoundHardLimit, 0),
        toolCardInputTokenTrigger: num(raw.runtimeInfo.toolCardInputTokenTrigger, 0),
        historyInputTokenTrigger: num(raw.runtimeInfo.historyInputTokenTrigger, 0),
        ...(raw.runtimeInfo.characterToolCardInputTokenTrigger !== undefined
          ? { characterToolCardInputTokenTrigger: num(raw.runtimeInfo.characterToolCardInputTokenTrigger, 0) }
          : {}),
        ...(raw.runtimeInfo.characterHistoryInputTokenTrigger !== undefined
          ? { characterHistoryInputTokenTrigger: num(raw.runtimeInfo.characterHistoryInputTokenTrigger, 0) }
          : {}),
        ...(typeof raw.runtimeInfo.characterInheritWork === "boolean"
          ? { characterInheritWork: raw.runtimeInfo.characterInheritWork }
          : {}),
      }
    : null;
  return {
    available: true,
    message: "",
    revision: text(raw.revision),
    defaultRevision: text(raw.defaultRevision),
    config,
    defaults,
    recentEvents,
    runtimeInfo: rt,
  };
}

export function cloneRhythmConfig(config: ExecutionRhythmConfig): ExecutionRhythmConfig {
  return {
    enabled: config.enabled,
    rules: config.rules.map((rule) => ({
      ...rule,
      scopes: [...rule.scopes],
      placeholders: [...rule.placeholders],
    })),
  };
}

export function rhythmConfigDiffers(a: ExecutionRhythmConfig | null, b: ExecutionRhythmConfig | null): boolean {
  if (!a || !b) return false;
  return JSON.stringify(a) !== JSON.stringify(b);
}

export async function readExecutionRhythm(data: SettingsData): Promise<ExecutionRhythmView> {
  const raw = await data.get<unknown>(RHYTHM_PATHS.read);
  return parseExecutionRhythm(raw);
}

function parseMutationResult(raw: unknown): ExecutionRhythmMutationResult {
  const view = parseExecutionRhythm(raw);
  if (isRecord(raw) && raw.ok === true && view.available) {
    return {
      ok: true,
      conflict: false,
      reason: "",
      message: "",
      view,
    };
  }
  const reason = isRecord(raw) ? text(raw.reason) : "";
  const conflict = reason === "execution_rhythm_revision_conflict";
  return {
    ok: false,
    conflict,
    reason,
    message: conflict ? "配置已被其他窗口更新，已刷新为最新状态，请确认后再保存。" : reason || "保存执行节律失败。",
    view,
  };
}

export async function saveExecutionRhythm(
  data: SettingsData,
  config: ExecutionRhythmConfig,
  revision: string,
): Promise<ExecutionRhythmMutationResult> {
  try {
    const raw = await data.post<unknown>(RHYTHM_PATHS.write, {
      action: "save",
      revision,
      config,
    });
    return parseMutationResult(raw);
  } catch (failure) {
    const reason = failure instanceof Error ? text(failure.message) : text(failure);
    if (reason === "execution_rhythm_revision_conflict") {
      const refreshed = await readExecutionRhythm(data).catch(() => parseExecutionRhythm(null));
      return {
        ok: false,
        conflict: true,
        reason,
        message: "配置已被其他窗口更新，已刷新为最新状态，请确认后再保存。",
        view: refreshed,
      };
    }
    throw failure;
  }
}

export async function restoreExecutionRhythmDefaults(
  data: SettingsData,
  revision: string,
  ruleId?: string,
): Promise<ExecutionRhythmMutationResult> {
  const body: Record<string, unknown> = {
    action: "restore_defaults",
    revision,
  };
  if (ruleId) body.ruleId = ruleId;
  try {
    const raw = await data.post<unknown>(RHYTHM_PATHS.write, body);
    return parseMutationResult(raw);
  } catch (failure) {
    const reason = failure instanceof Error ? text(failure.message) : text(failure);
    if (reason === "execution_rhythm_revision_conflict") {
      const refreshed = await readExecutionRhythm(data).catch(() => parseExecutionRhythm(null));
      return {
        ok: false,
        conflict: true,
        reason,
        message: "配置已被其他窗口更新，已刷新为最新状态，请确认后再恢复默认。",
        view: refreshed,
      };
    }
    throw failure;
  }
}

export async function clearExecutionRhythmEvents(data: SettingsData): Promise<ExecutionRhythmMutationResult> {
  const raw = await data.post<unknown>(RHYTHM_PATHS.write, {
    action: "clear_events",
  });
  return parseMutationResult(raw);
}
