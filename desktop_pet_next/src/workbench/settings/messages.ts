/**
 * Read-only shaping for the 消息 settings page.
 *
 * Source: `/qq/napcat/status` (what the QQ channel is configured with) and,
 * on demand, `/qq/self-check` (one real probe of the OneBot bridge). Both sit
 * behind the `qq/` admin prefix the desk is already allowed to call.
 *
 * What this page deliberately does not do: browse chat content. The settings
 * page reports the channel's wiring and health; pulling group history into it
 * would move private conversation into a config screen for no operational gain.
 *
 * The master account number is masked. Anyone who can see the bot can already
 * see the bot's own number, but the owner's private account is not something to
 * print in full on a page that gets screenshotted.
 */
import type { SettingsData } from "./data";

export const MESSAGES_PATHS = {
  status: "/qq/napcat/status",
  selfCheck: "/qq/self-check",
} as const;

export type MessagesTone = "ok" | "warn" | "err" | "neutral";

type UnknownRecord = Record<string, unknown>;

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const flag = (value: unknown) => value === true;
const count = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? value : 0);

/** Keeps the leading 3 and trailing 2 digits; enough to recognise, not to reuse. */
export function maskAccount(value: string): string {
  const digits = value.replace(/\D/g, "");
  if (digits.length <= 5) return digits ? "*".repeat(digits.length) : "";
  return `${digits.slice(0, 3)}${"*".repeat(digits.length - 5)}${digits.slice(-2)}`;
}

export interface QqChannel {
  enabled: boolean;
  onebotUrl: string;
  botAccount: string;
  masterAccount: string;
  replyMode: string;
  plaintextInGroups: boolean;
  statePersistence: boolean;
  stateError: string;
  eventMaxAgeSeconds: number;
  allowStaleEvents: boolean;
  characterPackId: string;
}

/** Counts of per-group/per-session overrides; each is a real edited thing. */
export interface QqOverrides {
  label: string;
  value: number;
}

export interface SelfCheckOutcome {
  ok: boolean;
  status: string;
  reason: string;
  nickname: string;
  botAccount: string;
  wakeWordMode: string;
  checks: { label: string; ok: boolean | null; detail: string }[];
}

export interface MessagesView {
  available: boolean;
  message: string;
  tone: MessagesTone;
  summary: string;
  channel: QqChannel | null;
  overrides: QqOverrides[];
  notes: string[];
}

const CHECK_LABELS: Record<string, string> = {
  bridge_enabled: "通道开启",
  url_reachable: "地址可达",
  login_info: "能读到登录信息",
  account_online: "账号在线",
  send_test: "发送测试",
};

export function readSelfCheck(raw: unknown, expectedBot = ''): SelfCheckOutcome | null {
  if (!isRecord(raw)) return null;
  const data = isRecord(raw.data) ? raw.data : raw;
  const checksRoot = isRecord(data.checks) ? data.checks : {};
  const checks = Object.keys(CHECK_LABELS).map((key) => {
    const value = checksRoot[key];
    if (key === "send_test") {
      return { label: CHECK_LABELS[key], ok: null, detail: value === "not_tested" ? "没测发送" : text(value) };
    }
    return { label: CHECK_LABELS[key], ok: typeof value === 'boolean' ? value : null, detail: value === false ? '未通过' : '' };
  });
  const mismatch = flag(data.ok) && !!expectedBot && text(data.bot_qq) !== expectedBot;
  return {
    ok: flag(data.ok) && !mismatch,
    status: text(data.status),
    reason: mismatch ? 'OneBot 登录账号与当前配置的机器人 QQ 不一致，请核对扫码账号和端口。' : text(data.reason),
    nickname: text(data.nickname),
    botAccount: text(data.bot_qq),
    wakeWordMode: text(data.wake_word_mode),
    checks,
  };
}

export function readMessages(raw: unknown): MessagesView {
  const root = isRecord(raw) && isRecord(raw.data) ? raw.data : null;
  if (!root) {
    return {
      available: false,
      message: "后端没有返回 QQ 通道状态。",
      tone: "err",
      summary: "",
      channel: null,
      overrides: [],
      notes: [],
    };
  }

  const channel: QqChannel = {
    enabled: flag(root.enabled),
    onebotUrl: text(root.onebot_http_url),
    botAccount: text(root.bot_qq),
    masterAccount: text(root.master_qq),
    replyMode: text(root.reply_mode) || text(root.default_reply_mode),
    plaintextInGroups: flag(root.group_plaintext_enabled),
    statePersistence: flag(root.state_persistence_enabled),
    stateError: text(root.state_error),
    eventMaxAgeSeconds: count(root.event_max_age_seconds),
    allowStaleEvents: flag(root.allow_stale_events),
    characterPackId: text(root.character_pack_id) || text(root.default_character_pack_id),
  };

  const overrides: QqOverrides[] = [
    { label: "单独改过角色包的群", value: count(root.active_character_override_count) },
    { label: "单独改过服装的会话", value: count(root.active_outfit_override_count) },
    { label: "单独改过模型的会话", value: count(root.active_chat_model_override_count) },
    { label: "单独改过回复方式的会话", value: count(root.active_reply_mode_override_count) },
    { label: "单独改过唤醒方式的群", value: count(root.group_attention_mode_override_count) },
    { label: "接收私聊记忆的群", value: count(root.private_memory_receiver_count) },
  ].filter((item) => item.value > 0);

  const notes: string[] = [];
  if (!channel.enabled) notes.push("QQ 通道现在是关闭的，群和私聊都不会有反应。");
  if (!channel.statePersistence) notes.push("状态持久化没开：重启后这些覆盖设置可能回到默认。");
  if (channel.stateError) notes.push(`状态持久化报错：${channel.stateError}`);
  if (channel.allowStaleEvents) {
    notes.push(`允许处理过期事件（窗口 ${channel.eventMaxAgeSeconds} 秒），慢的时候会补回更早的消息。`);
  }
  if (!channel.plaintextInGroups) notes.push("群聊里不使用明文模式，@ 与引用照常。");
  if (channel.characterPackId) notes.push(`QQ 侧用的是角色包 ${channel.characterPackId}，书桌会话那个不一定相同。`);
  notes.push("这一页只看通道接线和健康状态；群聊与私聊的内容不搬进设置页。");

  let summary: string;
  let tone: MessagesTone;
  if (!channel.enabled) {
    summary = "QQ 通道关着。";
    tone = "warn";
  } else if (!channel.onebotUrl) {
    summary = "通道开着，但没填 OneBot 地址。";
    tone = "err";
  } else {
    summary = '已启用 QQ 通道并填写 OneBot 地址，在线状态请看通道自检。';
    tone = channel.stateError ? "warn" : "neutral";
  }

  return { available: true, message: "", tone, summary, channel, overrides, notes };
}

export interface MessagesReadResult extends MessagesView {}

export async function readMessagesSettings(data: SettingsData): Promise<MessagesReadResult> {
  const raw = await data.get<unknown>(MESSAGES_PATHS.status, {});
  return readMessages(raw);
}

/** One real probe. Never cached, never retried on its own. */
export async function runSelfCheck(data: SettingsData, expectedBot = ''): Promise<SelfCheckOutcome> {
  const raw = await data.post<unknown>(MESSAGES_PATHS.selfCheck, {});
  const outcome = readSelfCheck(raw, expectedBot);
  if (!outcome) throw new Error("后端没有返回自检结果。");
  return outcome;
}
