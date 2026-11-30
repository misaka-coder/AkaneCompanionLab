/**
 * Read-model and helpers for per-group QQ strategy settings in「她的书桌 → 设置 → 消息」.
 *
 * Talks to `/control-center/qq-groups` (owner-authenticated, no dialogue reads,
 * no outbound QQ messages). All updates apply live on the backend without a restart.
 */

import type { SettingsData } from "./data";

export type QqAttentionMode = "off" | "engaged" | "adaptive";
export type QqAttentionChoice = "default" | QqAttentionMode;
export type QqGroupFilter = "all" | "active" | "custom";

export interface QqGroupDefaults {
  attentionMode: QqAttentionMode;
  visionEnabled: boolean;
  emotionEnabled: boolean;
  characterPackId: string;
}

export interface QqCharacterOption {
  id: string;
  name: string;
}

export interface QqGroupItem {
  groupId: string;
  name: string;
  attentionMode: QqAttentionMode;
  attentionModeOverride: QqAttentionMode | null;
  visionEnabled: boolean;
  emotionEnabled: boolean;
  characterPackId: string;
  characterPackOverride: string | null;
  privateMemoryEnabled: boolean;
  hasCustomSettings: boolean;
}

export interface QqGroupsView {
  available: boolean;
  qqAvailable: boolean;
  qqEnabled: boolean;
  groupNamesAvailable: boolean;
  defaults: QqGroupDefaults;
  availableCharacters: QqCharacterOption[];
  groups: QqGroupItem[];
  reason: string;
}

export interface QqAttentionOption {
  value: QqAttentionMode;
  label: string;
  shortLabel: string;
  description: string;
}

export interface QqGroupPatch {
  attentionMode?: QqAttentionChoice | null;
  visionEnabled?: boolean;
  emotionEnabled?: boolean;
  characterPackId?: string | null;
  reset?: boolean;
  allowManual?: boolean;
}

export const QQ_GROUPS_ENDPOINTS = {
  read: "/control-center/qq-groups",
  defaults: "/control-center/qq-groups/defaults",
  group: (groupId: string) => `/control-center/qq-groups/${encodeURIComponent(groupId)}`,
} as const;

export const QQ_ATTENTION_OPTIONS: readonly QqAttentionOption[] = [
  {
    value: "off",
    label: "仅 @/引用",
    shortLabel: "关闭",
    description: "平时安静旁观，只有真实 @ 她或引用她的消息才会回复。",
  },
  {
    value: "engaged",
    label: "聊完跟进",
    shortLabel: "跟进",
    description: "刚参与过对话的短时间内会顺着聊，冷却后恢复安静。",
  },
  {
    value: "adaptive",
    label: "主动观察",
    shortLabel: "主动",
    description: "平时也会按低频节奏留意群聊，觉得合适时自然搭一句。",
  },
] as const;

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asAttentionMode(value: unknown, fallback: QqAttentionMode = "engaged"): QqAttentionMode {
  const token = asString(value).toLowerCase();
  if (token === "off" || token === "engaged" || token === "adaptive") return token;
  return fallback;
}

function asAttentionOverride(value: unknown): QqAttentionMode | null {
  const token = asString(value).toLowerCase();
  if (token === "off" || token === "engaged" || token === "adaptive") return token;
  return null;
}

export function attentionModeLabel(mode: QqAttentionMode): string {
  return QQ_ATTENTION_OPTIONS.find((item) => item.value === mode)?.label ?? mode;
}

export function attentionModeShortLabel(mode: QqAttentionMode): string {
  return QQ_ATTENTION_OPTIONS.find((item) => item.value === mode)?.shortLabel ?? mode;
}

export function readQqGroupDefaults(raw: unknown): QqGroupDefaults {
  const rec = asRecord(raw);
  return {
    attentionMode: asAttentionMode(rec?.attentionMode, "engaged"),
    visionEnabled: rec?.visionEnabled !== false,
    emotionEnabled: rec?.emotionEnabled !== false,
    characterPackId: asString(rec?.characterPackId),
  };
}

export function readQqGroupItem(raw: unknown, defaultMode: QqAttentionMode = "engaged"): QqGroupItem | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  const groupId = asString(rec.groupId);
  if (!/^[1-9][0-9]{0,19}$/.test(groupId)) return null;
  const attentionModeOverride = asAttentionOverride(rec.attentionModeOverride);
  const attentionMode = asAttentionMode(rec.attentionMode, attentionModeOverride ?? defaultMode);
  const visionEnabled = rec.visionEnabled !== false;
  const emotionEnabled = rec.emotionEnabled !== false;
  const characterPackOverride = asString(rec.characterPackOverride) || null;
  const characterPackId = asString(rec.characterPackId) || characterPackOverride || "";
  const privateMemoryEnabled = rec.privateMemoryEnabled === true;
  const hasCustomSettings =
    typeof rec.hasCustomSettings === "boolean"
      ? rec.hasCustomSettings
      : attentionModeOverride !== null || !visionEnabled || !emotionEnabled || characterPackOverride !== null;
  return {
    groupId,
    name: asString(rec.name),
    attentionMode,
    attentionModeOverride,
    visionEnabled,
    emotionEnabled,
    characterPackId,
    characterPackOverride,
    privateMemoryEnabled,
    hasCustomSettings,
  };
}

export function readQqGroups(raw: unknown): QqGroupsView {
  const emptyDefaults: QqGroupDefaults = {
    attentionMode: "engaged",
    visionEnabled: true,
    emotionEnabled: true,
    characterPackId: "",
  };
  const rec = asRecord(raw);
  if (!rec || rec.ok !== true) {
    return {
      available: false,
      qqAvailable: false,
      qqEnabled: false,
      groupNamesAvailable: false,
      defaults: emptyDefaults,
      availableCharacters: [],
      groups: [],
      reason: asString(rec?.reason) || "unavailable",
    };
  }
  const defaults = readQqGroupDefaults(rec.defaults);
  const rawChars = Array.isArray(rec.availableCharacters) ? rec.availableCharacters : [];
  const availableCharacters: QqCharacterOption[] = [];
  const seenChars = new Set<string>();
  for (const item of rawChars) {
    const c = asRecord(item);
    const id = asString(c?.id);
    if (!id || seenChars.has(id)) continue;
    seenChars.add(id);
    availableCharacters.push({ id, name: asString(c?.name) || id });
  }
  const rawGroups = Array.isArray(rec.groups) ? rec.groups : [];
  const groups: QqGroupItem[] = [];
  for (const item of rawGroups) {
    const parsed = readQqGroupItem(item, defaults.attentionMode);
    if (parsed) groups.push(parsed);
  }
  return {
    available: true,
    qqAvailable: rec.qqAvailable !== false,
    qqEnabled: rec.qqEnabled === true,
    groupNamesAvailable: rec.groupNamesAvailable === true,
    defaults,
    availableCharacters,
    groups,
    reason: "",
  };
}

export function sortQqGroups(groups: readonly QqGroupItem[]): QqGroupItem[] {
  return [...groups].sort((a, b) => {
    if (a.hasCustomSettings !== b.hasCustomSettings) {
      return a.hasCustomSettings ? -1 : 1;
    }
    const lenDiff = a.groupId.length - b.groupId.length;
    if (lenDiff !== 0) return lenDiff;
    return a.groupId.localeCompare(b.groupId);
  });
}

export function filterQqGroups(
  groups: readonly QqGroupItem[],
  query: string,
  filter: QqGroupFilter = "all",
): QqGroupItem[] {
  const q = query.trim().toLowerCase();
  return groups.filter((group) => {
    if (filter === "active" && group.attentionMode === "off") return false;
    if (filter === "custom" && !group.hasCustomSettings) return false;
    if (!q) return true;
    return group.groupId.includes(q) || group.name.toLowerCase().includes(q);
  });
}

export function normalizeManualGroupId(raw: string): string {
  const trimmed = raw.trim();
  return /^[1-9][0-9]{0,19}$/.test(trimmed) ? trimmed : "";
}

export function formatQqGroupsError(error: unknown): { unsupported: boolean; message: string } {
  const text = error instanceof Error ? error.message : String(error ?? "");
  const lowered = text.toLowerCase();
  if (/http\s*404\b/i.test(text) || lowered.includes("not found")) {
    return {
      unsupported: true,
      message: "当前运行的后端还没有载入逐群设置接口，重启后端后即可直接在这里调节各群策略。",
    };
  }
  if (lowered.includes("401") || lowered.includes("403") || lowered.includes("forbidden")) {
    return {
      unsupported: false,
      message: "主人权限校验未通过，无法修改 QQ 群策略。",
    };
  }
  if (lowered.includes("qq_not_configured")) {
    return {
      unsupported: false,
      message: "这个实例还没有启用 QQ 通道。",
    };
  }
  if (lowered.includes("unknown_character_pack")) {
    return {
      unsupported: false,
      message: "所选角色包不存在或尚未安装。",
    };
  }
  if (lowered.includes("unknown_qq_group")) {
    return {
      unsupported: false,
      message: "未在当前已知群列表中找到这个群，可尝试先「重新读取」或通过「按群号添加」保存。",
    };
  }
  return {
    unsupported: false,
    message: text.trim() || "读取或保存群策略失败，原设置未改变。",
  };
}

export async function loadQqGroups(data: SettingsData, options: { fresh?: boolean } = {}): Promise<QqGroupsView> {
  const raw = await data.get(QQ_GROUPS_ENDPOINTS.read, options.fresh ? { fresh: 1 } : {});
  return readQqGroups(raw);
}

export async function saveQqGroupDefaultAttention(
  data: SettingsData,
  attentionMode: QqAttentionMode,
): Promise<QqGroupDefaults> {
  const raw = await data.post(QQ_GROUPS_ENDPOINTS.defaults, { attentionMode });
  return readQqGroupDefaults(asRecord(raw)?.defaults ?? { attentionMode });
}

export async function saveQqGroupPreference(
  data: SettingsData,
  groupId: string,
  patch: QqGroupPatch,
): Promise<{ group: QqGroupItem | null; defaults: QqGroupDefaults }> {
  const body: Record<string, unknown> = {};
  if (patch.reset === true) {
    body.reset = true;
  } else {
    if (patch.attentionMode !== undefined) body.attentionMode = patch.attentionMode;
    if (patch.visionEnabled !== undefined) body.visionEnabled = patch.visionEnabled;
    if (patch.emotionEnabled !== undefined) body.emotionEnabled = patch.emotionEnabled;
    if (patch.characterPackId !== undefined) body.characterPackId = patch.characterPackId;
  }
  if (patch.allowManual === true) body.allowManual = true;
  const raw = await data.post(QQ_GROUPS_ENDPOINTS.group(groupId), body);
  const rec = asRecord(raw);
  const defaults = readQqGroupDefaults(rec?.defaults);
  const group = readQqGroupItem(rec?.group, defaults.attentionMode);
  return { group, defaults };
}
