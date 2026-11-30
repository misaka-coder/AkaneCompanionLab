/**
 * Shaping and writes for the 记忆 settings page.
 *
 * Direction matters here and is taken from the backend, not guessed:
 * OWNER_PRIVATE_GROUP_MEMORY_MIRROR copies *finished private conversation*
 * into groups that opted in (private -> group, one way), and
 * OWNER_PRIVATE_SESSION_SHARED makes the pet share memory with the owner's
 * QQ private chat. Mirroring requires the shared switch, so the view exposes
 * that dependency instead of letting a lone switch look sufficient.
 *
 * The switches go through the generic settings catalog; per-group receiving
 * has its own route because the backend re-reads the known-group list first;
 * MemCore character/work context profiles have a dedicated atomic JSON route
 * because both session classes are validated together and applied on restart.
 */
import type { SettingsData } from "./data";
import { profileQuery, type SettingsIdentity } from "./capabilities";

export const MEMORY_PATHS = {
  read: "/control-center/memory-settings",
  contextProfiles: "/control-center/memory-settings/context-profiles",
  group: (groupId: string) => `/control-center/memory-settings/groups/${encodeURIComponent(groupId)}`,
  setting: (key: string) => `/control-center/settings-catalog/${encodeURIComponent(key)}`,
} as const;

export type BackendRestartAction = "detect" | "restart";

export interface BackendRestartPort {
  run(action: BackendRestartAction): Promise<Record<string, unknown>>;
}

const RESTART_ERROR_LABELS: Record<string, string> = {
  managed_launcher_unavailable: "当前连接不支持在这里重启，请通过本地启动入口重启后端。",
  backend_restart_busy: "已有重启任务正在进行中，请稍候。",
  invalid_runtime_binding: "当前运行时绑定信息不完整，无法安全重启。",
  client_state_unavailable: "桌宠本地状态暂时不可读，无法校验绑定关系。",
  invalid_backend_url: "后端地址格式不支持在这里重启。",
  backend_restart_binding_mismatch: "当前 Bot 不属于本地受控启动配置，已拒绝跨实例重启。",
  backend_restart_log_unavailable: "无法创建重启日志目录或文件。",
  backend_instance_not_verified: "未能校验当前本机后端实例，已取消重启。",
  backend_restart_prepare_failed: "后端未进入可重启状态，原设置已保留。",
  backend_restart_wait_timeout: "当前仍有任务在执行，未强制中断。设置已保存，可稍后再试。",
  backend_restart_launch_failed: "拉起新后端进程失败，请通过本地启动入口检查。",
  backend_restart_launch_timeout: "启动器等待超时，请检查后端连接状态。",
  backend_restart_not_confirmed: "尚未确认新后端启动成功，请稍后刷新检查。",
  http_client_unavailable: "本地 HTTP 客户端不可用，无法执行重启探针。",
  invalid_restart_action: "不支持的重启操作。",
};

export function isBackendRestartAvailable(raw: unknown): boolean {
  return isRecord(raw) && raw.ok === true && text(raw.status) === "available";
}

export function describeBackendRestartFailure(raw: unknown): string {
  if (typeof raw === "string") {
    const code = raw.trim();
    return RESTART_ERROR_LABELS[code] || code || "重启未完成，请稍后重试。";
  }
  if (isRecord(raw)) {
    const reason = text(raw.reason);
    if (reason) return RESTART_ERROR_LABELS[reason] || `重启未完成：${reason}`;
  }
  return "重启未完成，请通过本地启动入口检查。";
}

export type Tone = "ok" | "warn" | "err" | "neutral";

type UnknownRecord = Record<string, unknown>;

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const flag = (value: unknown) => value === true;
const num = (value: unknown, fallback: number): number => {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
};

/** Human wording for the two restart-gated switches. Unknown keys pass through. */
const SWITCH_COPY: Record<string, { label: string; detail: string; needs?: string }> = {
  OWNER_PRIVATE_SESSION_SHARED: {
    label: "桌宠与私聊共用记忆",
    detail: "让桌宠接着你的 QQ 私聊往下记，共用同一份记忆和养成状态。",
  },
  OWNER_PRIVATE_GROUP_MEMORY_MIRROR: {
    label: "私聊记忆带进群",
    detail: "把你们私聊里新发生的事单向写进已开启接收的群，让她在群里也想得起来；不复制工具调用和文件。",
    needs: "OWNER_PRIVATE_SESSION_SHARED",
  },
};

export interface MemorySwitch {
  key: string;
  label: string;
  detail: string;
  on: boolean;
  pendingRestart: boolean;
  /** Key that must also be on for this one to have any effect. */
  needs?: string;
}

export interface MemoryGroup {
  groupId: string;
  name: string;
  label: string;
  enabled: boolean;
  hasMemory: boolean;
}

export interface MemoryContextProfile {
  toolCardInputTokenTrigger: number;
  historyCompactionRatio: number;
  historyCompactionTokenTrigger: number;
  episodicVisibleMax: number;
  episodicCompactTriggerCount: number;
  episodicCompactBatchSize: number;
  semanticVisibleLimit: number;
}

export interface CharacterMemoryContextProfile extends MemoryContextProfile {
  inheritWork: boolean;
}

export interface MemoryContextProfilePair {
  work: MemoryContextProfile;
  character: CharacterMemoryContextProfile;
}

export type MemoryContextProfileField =
  | "toolCardInputTokenTrigger"
  | "historyCompactionRatio"
  | "episodicVisibleMax"
  | "episodicCompactTriggerCount"
  | "episodicCompactBatchSize"
  | "semanticVisibleLimit";

export interface NumericBound {
  min: number;
  max: number;
}

export type MemoryContextProfileBounds = Record<MemoryContextProfileField, NumericBound>;

export type ContextProfilesLoadStatus = "ok" | "missing" | "invalid_config";

export interface MemoryContextProfilesView {
  schemaVersion: number;
  loadStatus: ContextProfilesLoadStatus;
  pendingRestart: boolean;
  current: MemoryContextProfilePair;
  desired: MemoryContextProfilePair;
  defaults: MemoryContextProfilePair;
  bounds: MemoryContextProfileBounds;
}

export interface MemoryContextProfileDraft {
  toolCardInputTokenTrigger: number;
  historyCompactionRatio: number;
  episodicVisibleMax: number;
  episodicCompactTriggerCount: number;
  episodicCompactBatchSize: number;
  semanticVisibleLimit: number;
}

export interface MemoryContextProfilesDraft {
  work: MemoryContextProfileDraft;
  character: MemoryContextProfileDraft & { inheritWork: boolean };
}

export const DEFAULT_PROFILE_BOUNDS: MemoryContextProfileBounds = {
  toolCardInputTokenTrigger: { min: 10_000, max: 2_000_000 },
  historyCompactionRatio: { min: 0.1, max: 0.99 },
  episodicVisibleMax: { min: 1, max: 50 },
  episodicCompactTriggerCount: { min: 2, max: 100 },
  episodicCompactBatchSize: { min: 1, max: 50 },
  semanticVisibleLimit: { min: 1, max: 30 },
};

export interface MemoryView {
  available: boolean;
  message: string;
  tone: Tone;
  summary: string;
  switches: MemorySwitch[];
  contextProfiles: MemoryContextProfilesView | null;
  groups: MemoryGroup[];
  /** Groups that already hold her memory but do not receive private memory. */
  memoryWithoutMirror: number;
  /** True when mirroring is on while its prerequisite switch is off. */
  mirrorNeedsShared: boolean;
  qqAvailable: boolean;
  groupNamesAvailable: boolean;
  privateReady: boolean;
  mirrorRunning: boolean;
}

export function emptyMemoryView(message: string, tone: Tone = "neutral"): MemoryView {
  return {
    available: false,
    message,
    tone,
    summary: "",
    switches: [],
    contextProfiles: null,
    groups: [],
    memoryWithoutMirror: 0,
    mirrorNeedsShared: false,
    qqAvailable: false,
    groupNamesAvailable: false,
    privateReady: false,
    mirrorRunning: false,
  };
}

export function computeHistoryTrigger(toolCardTrigger: number, ratio: number): number {
  if (!Number.isFinite(toolCardTrigger) || !Number.isFinite(ratio)) return 0;
  if (toolCardTrigger <= 0 || ratio <= 0) return 0;
  return Math.max(1, Math.floor(toolCardTrigger * ratio));
}

export function formatTokenCount(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return "—";
  return Math.round(tokens).toLocaleString("en-US");
}

function readSingleProfile(raw: unknown): MemoryContextProfile | null {
  if (!isRecord(raw)) return null;
  const trigger = Math.round(num(raw.toolCardInputTokenTrigger, 0));
  const ratio = Number(num(raw.historyCompactionRatio, 0).toFixed(4));
  const episodicVisibleMax = Math.round(num(raw.episodicVisibleMax, 0));
  const episodicCompactTriggerCount = Math.round(num(raw.episodicCompactTriggerCount, 0));
  const episodicCompactBatchSize = Math.round(num(raw.episodicCompactBatchSize, 0));
  const semanticVisibleLimit = Math.round(num(raw.semanticVisibleLimit, 0));
  if (
    trigger <= 0 ||
    ratio <= 0 ||
    episodicVisibleMax <= 0 ||
    episodicCompactTriggerCount <= 0 ||
    episodicCompactBatchSize <= 0 ||
    semanticVisibleLimit <= 0
  ) {
    return null;
  }
  const historyTrigger = Math.round(
    num(raw.historyCompactionTokenTrigger, computeHistoryTrigger(trigger, ratio)),
  );
  return {
    toolCardInputTokenTrigger: trigger,
    historyCompactionRatio: ratio,
    historyCompactionTokenTrigger: Math.max(1, historyTrigger),
    episodicVisibleMax,
    episodicCompactTriggerCount,
    episodicCompactBatchSize,
    semanticVisibleLimit,
  };
}

function readProfilePair(raw: unknown): MemoryContextProfilePair | null {
  if (!isRecord(raw)) return null;
  const work = readSingleProfile(raw.work);
  const charRaw = raw.character;
  const charBase = readSingleProfile(charRaw);
  if (!work || !charBase || !isRecord(charRaw)) return null;
  return {
    work,
    character: {
      ...charBase,
      inheritWork: charRaw.inheritWork === true,
    },
  };
}

function readBounds(raw: unknown): MemoryContextProfileBounds {
  const result: MemoryContextProfileBounds = {
    toolCardInputTokenTrigger: { ...DEFAULT_PROFILE_BOUNDS.toolCardInputTokenTrigger },
    historyCompactionRatio: { ...DEFAULT_PROFILE_BOUNDS.historyCompactionRatio },
    episodicVisibleMax: { ...DEFAULT_PROFILE_BOUNDS.episodicVisibleMax },
    episodicCompactTriggerCount: { ...DEFAULT_PROFILE_BOUNDS.episodicCompactTriggerCount },
    episodicCompactBatchSize: { ...DEFAULT_PROFILE_BOUNDS.episodicCompactBatchSize },
    semanticVisibleLimit: { ...DEFAULT_PROFILE_BOUNDS.semanticVisibleLimit },
  };
  if (!isRecord(raw)) return result;
  for (const key of Object.keys(result) as MemoryContextProfileField[]) {
    const entry = raw[key];
    if (!isRecord(entry)) continue;
    const min = num(entry.min, result[key].min);
    const max = num(entry.max, result[key].max);
    if (max >= min) {
      result[key] = { min, max };
    }
  }
  return result;
}

export function readContextProfiles(raw: unknown): MemoryContextProfilesView | null {
  if (!isRecord(raw)) return null;
  const current = readProfilePair(raw.current);
  const desired = readProfilePair(raw.desired);
  const defaults = readProfilePair(raw.defaults);
  if (!current || !desired || !defaults) return null;
  const statusRaw = text(raw.loadStatus);
  const loadStatus: ContextProfilesLoadStatus =
    statusRaw === "ok" || statusRaw === "missing" || statusRaw === "invalid_config"
      ? statusRaw
      : "missing";
  return {
    schemaVersion: Math.max(1, Math.round(num(raw.schemaVersion, 1))),
    loadStatus,
    pendingRestart: flag(raw.pendingRestart),
    current,
    desired,
    defaults,
    bounds: readBounds(raw.bounds),
  };
}

export function createContextProfilesDraft(profiles: MemoryContextProfilesView): MemoryContextProfilesDraft {
  const { work, character } = profiles.desired;
  return {
    work: {
      toolCardInputTokenTrigger: work.toolCardInputTokenTrigger,
      historyCompactionRatio: work.historyCompactionRatio,
      episodicVisibleMax: work.episodicVisibleMax,
      episodicCompactTriggerCount: work.episodicCompactTriggerCount,
      episodicCompactBatchSize: work.episodicCompactBatchSize,
      semanticVisibleLimit: work.semanticVisibleLimit,
    },
    character: {
      inheritWork: character.inheritWork,
      toolCardInputTokenTrigger: character.toolCardInputTokenTrigger,
      historyCompactionRatio: character.historyCompactionRatio,
      episodicVisibleMax: character.episodicVisibleMax,
      episodicCompactTriggerCount: character.episodicCompactTriggerCount,
      episodicCompactBatchSize: character.episodicCompactBatchSize,
      semanticVisibleLimit: character.semanticVisibleLimit,
    },
  };
}

function profileFieldsEqual(a: MemoryContextProfileDraft, b: MemoryContextProfile): boolean {
  return (
    Math.round(a.toolCardInputTokenTrigger) === b.toolCardInputTokenTrigger &&
    Math.abs(a.historyCompactionRatio - b.historyCompactionRatio) < 1e-4 &&
    Math.round(a.episodicVisibleMax) === b.episodicVisibleMax &&
    Math.round(a.episodicCompactTriggerCount) === b.episodicCompactTriggerCount &&
    Math.round(a.episodicCompactBatchSize) === b.episodicCompactBatchSize &&
    Math.round(a.semanticVisibleLimit) === b.semanticVisibleLimit
  );
}

export function isContextProfilesDraftDirty(
  draft: MemoryContextProfilesDraft,
  desired: MemoryContextProfilePair,
): boolean {
  if (!profileFieldsEqual(draft.work, desired.work)) return true;
  if (draft.character.inheritWork !== desired.character.inheritWork) return true;
  if (!draft.character.inheritWork && !profileFieldsEqual(draft.character, desired.character)) return true;
  return false;
}

export function profilesDiffer(a: MemoryContextProfile, b: MemoryContextProfile): boolean {
  return !profileFieldsEqual(a, b);
}

function validateOneProfileDraft(
  label: string,
  profile: MemoryContextProfileDraft,
  bounds: MemoryContextProfileBounds,
): string {
  const checkInt = (field: MemoryContextProfileField, name: string, value: number): string => {
    const b = bounds[field];
    if (!Number.isFinite(value) || !Number.isInteger(value)) {
      return `${label}的「${name}」需要填写整数。`;
    }
    if (value < b.min || value > b.max) {
      return `${label}的「${name}」需在 ${b.min.toLocaleString("en-US")} 到 ${b.max.toLocaleString("en-US")} 之间。`;
    }
    return "";
  };

  const errTrigger = checkInt("toolCardInputTokenTrigger", "一级整理触发", profile.toolCardInputTokenTrigger);
  if (errTrigger) return errTrigger;

  const ratioBound = bounds.historyCompactionRatio;
  if (!Number.isFinite(profile.historyCompactionRatio)) {
    return `${label}的「二级历史压缩比例」需要填写有效小数。`;
  }
  if (profile.historyCompactionRatio < ratioBound.min || profile.historyCompactionRatio > ratioBound.max) {
    return `${label}的「二级历史压缩比例」需在 ${ratioBound.min} 到 ${ratioBound.max} 之间。`;
  }

  const errVisible = checkInt("episodicVisibleMax", "展开的近期摘要上限", profile.episodicVisibleMax);
  if (errVisible) return errVisible;

  const errCompactTrigger = checkInt(
    "episodicCompactTriggerCount",
    "长期沉淀触发条数",
    profile.episodicCompactTriggerCount,
  );
  if (errCompactTrigger) return errCompactTrigger;

  const errBatch = checkInt("episodicCompactBatchSize", "单次合并条数", profile.episodicCompactBatchSize);
  if (errBatch) return errBatch;

  if (profile.episodicCompactBatchSize > profile.episodicCompactTriggerCount) {
    return `${label}的「单次合并条数」不能大于「长期沉淀触发条数」。`;
  }

  const errSemantic = checkInt("semanticVisibleLimit", "展开的长期记忆条数", profile.semanticVisibleLimit);
  if (errSemantic) return errSemantic;

  return "";
}

export function validateContextProfilesDraft(
  draft: MemoryContextProfilesDraft,
  bounds: MemoryContextProfileBounds = DEFAULT_PROFILE_BOUNDS,
): string {
  const workErr = validateOneProfileDraft("工作会话", draft.work, bounds);
  if (workErr) return workErr;
  if (!draft.character.inheritWork) {
    const charErr = validateOneProfileDraft("角色会话", draft.character, bounds);
    if (charErr) return charErr;
  }
  return "";
}

const CONTEXT_PROFILE_ERROR_LABELS: Record<string, string> = {
  memcore_profiles_store_unavailable: "当前后端版本暂不支持在线修改记忆上下文配置。",
  memcore_profiles_save_failed: "保存记忆上下文配置失败，请检查磁盘权限后重试。",
  invalid_json: "提交数据格式无效。",
  invalid_payload: "提交参数格式无效。",
  invalid_character_profile: "角色会话配置格式无效。",
  invalid_character_inheritWork: "角色会话继承开关参数无效。",
  invalid_episodic_batch_exceeds_trigger: "单次合并条数不能大于长期沉淀触发条数。",
};

export function describeContextProfilesError(failure: unknown): string {
  if (isRecord(failure)) {
    const reason = text(failure.reason);
    const detail = text(failure.detail);
    if (reason && CONTEXT_PROFILE_ERROR_LABELS[reason]) {
      return CONTEXT_PROFILE_ERROR_LABELS[reason];
    }
    if (reason.includes("batch_exceeds_trigger")) {
      return CONTEXT_PROFILE_ERROR_LABELS.invalid_episodic_batch_exceeds_trigger;
    }
    if (detail) return detail;
    if (reason) return `保存失败：${reason}`;
  }
  if (failure instanceof Error) {
    const msg = failure.message.trim();
    if (msg.includes("404") || msg.includes("Not Found")) {
      return "当前运行的后端版本较旧，尚未启用角色/工作会话独立记忆配置接口；重启升级后端后即可使用。";
    }
    if (msg) return msg;
  }
  return String(failure ?? "保存记忆上下文配置失败。");
}

function readSwitches(raw: unknown): MemorySwitch[] {
  if (!Array.isArray(raw)) return [];
  const rows: MemorySwitch[] = [];
  for (const item of raw) {
    if (!isRecord(item)) continue;
    const key = text(item.key);
    if (!key) continue;
    const copy = SWITCH_COPY[key] ?? { label: key, detail: "" };
    rows.push({
      key,
      label: copy.label,
      detail: copy.detail,
      on: flag(item.desired),
      pendingRestart: flag(item.pendingRestart),
      ...(copy.needs ? { needs: copy.needs } : {}),
    });
  }
  return rows;
}

function readGroups(raw: unknown): MemoryGroup[] {
  if (!Array.isArray(raw)) return [];
  const rows: MemoryGroup[] = [];
  for (const item of raw) {
    if (!isRecord(item)) continue;
    const groupId = text(item.groupId);
    if (!groupId) continue;
    const name = text(item.name);
    rows.push({
      groupId,
      name,
      // A nameless group is a real state: consent persisted, gateway offline.
      label: name || `群 ${groupId}`,
      enabled: flag(item.enabled),
      hasMemory: flag(item.hasCharacterMemory),
    });
  }
  return rows;
}

export function readMemory(raw: unknown): MemoryView {
  if (!isRecord(raw)) return emptyMemoryView("后端返回了无法识别的记忆设置。", "err");
  if (raw.ok === false) {
    return emptyMemoryView(String(text(raw.reason) || "记忆设置读取失败。"), "err");
  }
  const switches = readSwitches(raw.settings);
  const contextProfiles = readContextProfiles(raw.contextProfiles);
  const groups = readGroups(raw.groups);
  const qqAvailable = flag(raw.qqAvailable);
  const privateReady = flag(raw.privateMemoryReady);
  const mirrorRunning = flag(raw.groupMemoryRunning);
  const on = new Set(switches.filter((item) => item.on).map((item) => item.key));
  const mirrorNeedsShared = switches.some((item) => item.on && item.needs && !on.has(item.needs));
  const receiving = groups.filter((group) => group.enabled).length;
  const memoryWithoutMirror = groups.filter((group) => group.hasMemory && !group.enabled).length;

  let summary: string;
  let tone: Tone;
  if (!qqAvailable) {
    summary = "QQ 网关没有连上，群列表和接收状态现在都看不准。";
    tone = "warn";
  } else if (!privateReady) {
    summary = "私人记忆没就绪，私聊里的事现在还带不进群。";
    tone = "warn";
  } else if (!mirrorRunning) {
    summary = "私人记忆就绪，但「私聊记忆带进群」没开，群里她还不知道你们私聊说过什么。";
    tone = "warn";
  } else {
    summary = `私人记忆就绪，私聊记忆正在带进 ${receiving} 个群。`;
    tone = "ok";
  }

  return {
    available: true,
    message: "",
    tone,
    summary,
    switches,
    contextProfiles,
    groups,
    memoryWithoutMirror,
    mirrorNeedsShared,
    qqAvailable,
    groupNamesAvailable: flag(raw.groupNamesAvailable),
    privateReady,
    mirrorRunning,
  };
}

export async function readMemorySettings(
  data: SettingsData,
  identity?: SettingsIdentity,
  options: { fresh?: boolean } = {},
): Promise<MemoryView> {
  const base = profileQuery(identity) ?? {};
  const characterPackId = text(identity?.characterPackId);
  const scoped: Record<string, string> = characterPackId
    ? { ...base, character_pack_id: characterPackId }
    : { ...base };
  // The backend caches the known-group scan for 30s; an explicit refresh has to
  // say so, otherwise the button would answer from that cache and look broken.
  const query = options.fresh ? { ...scoped, fresh: "1" } : scoped;
  const raw = await data.get<unknown>(MEMORY_PATHS.read, query);
  return readMemory(raw);
}

/** Writes one restart-gated switch; the reply reports whether a restart is owed. */
export async function saveMemorySwitch(
  data: SettingsData,
  key: string,
  value: boolean,
): Promise<{ pendingRestart: boolean }> {
  const raw = await data.post<unknown>(MEMORY_PATHS.setting(key), { value });
  const record = isRecord(raw) ? raw : {};
  return { pendingRestart: flag(record.pendingRestart) };
}

/** Writes character & work MemCore context profiles; takes effect after backend restart. */
export async function saveMemoryContextProfiles(
  data: SettingsData,
  draft: MemoryContextProfilesDraft,
): Promise<{ pendingRestart: boolean; contextProfiles: MemoryContextProfilesView | null }> {
  const payload = {
    work: {
      toolCardInputTokenTrigger: Math.round(draft.work.toolCardInputTokenTrigger),
      historyCompactionRatio: Number(draft.work.historyCompactionRatio.toFixed(4)),
      episodicVisibleMax: Math.round(draft.work.episodicVisibleMax),
      episodicCompactTriggerCount: Math.round(draft.work.episodicCompactTriggerCount),
      episodicCompactBatchSize: Math.round(draft.work.episodicCompactBatchSize),
      semanticVisibleLimit: Math.round(draft.work.semanticVisibleLimit),
    },
    character: draft.character.inheritWork
      ? { inheritWork: true }
      : {
          inheritWork: false,
          toolCardInputTokenTrigger: Math.round(draft.character.toolCardInputTokenTrigger),
          historyCompactionRatio: Number(draft.character.historyCompactionRatio.toFixed(4)),
          episodicVisibleMax: Math.round(draft.character.episodicVisibleMax),
          episodicCompactTriggerCount: Math.round(draft.character.episodicCompactTriggerCount),
          episodicCompactBatchSize: Math.round(draft.character.episodicCompactBatchSize),
          semanticVisibleLimit: Math.round(draft.character.semanticVisibleLimit),
        },
  };
  const raw = await data.post<unknown>(MEMORY_PATHS.contextProfiles, payload);
  if (!isRecord(raw) || raw.ok === false) {
    throw new Error(describeContextProfilesError(raw));
  }
  return {
    pendingRestart: flag(raw.pendingRestart),
    contextProfiles: readContextProfiles(raw.contextProfiles),
  };
}

/** Resets MemCore context profiles back to environment / config defaults. */
export async function resetMemoryContextProfiles(
  data: SettingsData,
): Promise<{ pendingRestart: boolean; contextProfiles: MemoryContextProfilesView | null }> {
  const raw = await data.post<unknown>(MEMORY_PATHS.contextProfiles, { reset: true });
  if (!isRecord(raw) || raw.ok === false) {
    throw new Error(describeContextProfilesError(raw));
  }
  return {
    pendingRestart: flag(raw.pendingRestart),
    contextProfiles: readContextProfiles(raw.contextProfiles),
  };
}

/** Writes one group's private-memory consent; the backend re-validates the id. */
export async function saveMemoryGroup(
  data: SettingsData,
  groupId: string,
  enabled: boolean,
  identity?: SettingsIdentity,
): Promise<void> {
  const characterPackId = text(identity?.characterPackId);
  await data.post<unknown>(
    MEMORY_PATHS.group(groupId),
    characterPackId ? { enabled, characterPackId } : { enabled },
  );
}
