/**
 * Types, pure helpers, mention parsing, and error formatting for the
 * multi-agent collaboration rooms & P2P overview panel in 「她的书桌」.
 */

export type ParticipantKind = "human" | "parent_model" | "subagent";
export type RoomStatus = "active" | "archived" | "dissolved";
export type MemberRole = "owner" | "moderator" | "member";
export type RoomEventKind =
  | "room_created"
  | "message"
  | "announcement_changed"
  | "member_joined"
  | "member_left"
  | "archived"
  | "dissolved"
  | "speak_requested";

export interface ParticipantItem {
  participant_ref: string;
  kind: ParticipantKind;
  display_name: string;
  status: string;
  model: string;
  archived: boolean;
}

export interface RoomCard {
  room_id: string;
  owner_ref: string;
  title: string;
  announcement: string;
  status: RoomStatus;
  revision: number;
  last_seq: number;
  close_seq: number | null;
  member_count: number;
  created_at: number;
  updated_at: number;
  my_membership_id: string | null;
  permissions: string[];
}

export interface RoomMember extends ParticipantItem {
  membership_id: string;
  role: MemberRole;
  joined_seq: number;
  left_seq: number | null;
}

export interface RoomArtifactGrant {
  grant_ref?: string;
  ref?: string;
  name: string;
  kind?: string;
  size_bytes?: number;
}

export interface RoomEvent {
  seq: number;
  event_id: string;
  kind: RoomEventKind;
  created_at: number;
  sender_ref: string;
  sender_label: string;
  subject_membership_id: string | null;
  body: string;
  mentions: string[];
  reply_to_seq: number | null;
  data: Record<string, unknown>;
  artifacts?: RoomArtifactGrant[];
}

export interface WakeReceipt {
  wake_id?: string;
  membership_id: string;
  status: string;
  reason?: string;
}

export interface RoomWakeItem {
  wake_id: string;
  event_seq: number;
  membership_id: string;
  participant_ref?: string;
  display_name?: string;
  state: string;
  depends_on_wake_id?: string | null;
  reason?: string | null;
  updated_at?: number;
}

export interface RoomWriteReceipt {
  ok: true;
  status: "committed";
  room_id: string;
  event_id: string;
  seq: number;
  revision: number;
  duplicate: boolean;
  wakes: WakeReceipt[];
}

export interface P2pThread {
  thread_ref: string;
  lo_party: string;
  hi_party: string;
  last_id: number;
  message_count: number;
  snippet: string;
}

export interface P2pMessage {
  id: number;
  message_ref: string;
  thread_ref: string;
  sender_key: string;
  recipient_key: string;
  sender_label_at_send: string;
  recipient_label_at_send: string;
  body: string;
  disposition: "dialogue" | "memory_only" | string;
  reply_to: string | null;
  accepted_at: number | null;
  queue_status_at_admission: string | null;
  state: string;
  state_revision: number;
  state_source: "indexed" | "job" | string;
  job_status: string | null;
  in_history: boolean | null;
}

export type RoomWakePolicy = "all" | "sync";

export type RoomPostBody = {
  request_id: string;
  body: string;
  wake_policy?: RoomWakePolicy;
  mentions?: string[];
  reply_to_seq?: number;
  artifact_handles?: string[];
};

export interface CollaborationApi {
  participants(
    query?: { include_archived?: boolean; cursor?: string; limit?: number },
    signal?: AbortSignal,
  ): Promise<{ ok: true; participants: ParticipantItem[]; next_cursor: string | null }>;
  rooms(
    query?: { include_archived?: boolean; cursor?: string; limit?: number },
    signal?: AbortSignal,
  ): Promise<{ ok: true; rooms: RoomCard[]; next_cursor: string | null }>;
  createRoom(
    body: { request_id: string; title: string; announcement?: string; participants?: string[] },
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  room(roomId: string, signal?: AbortSignal): Promise<{ ok: true; room: RoomCard; members: RoomMember[] }>;
  roomAction(
    roomId: string,
    body: {
      request_id: string;
      expected_revision: number;
      action: "set_announcement" | "archive" | "dissolve";
      announcement?: string;
    },
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  inviteMembers(
    roomId: string,
    body: { request_id: string; expected_revision: number; participants: string[] },
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  removeMember(
    roomId: string,
    membershipId: string,
    body: { request_id: string; expected_revision: number },
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  messages(
    roomId: string,
    query?: { after_seq?: number; cursor?: string; limit?: number },
    signal?: AbortSignal,
  ): Promise<{
    ok: true;
    room_id: string;
    events: RoomEvent[];
    next_after_seq: number;
    high_water_seq: number;
    has_more: boolean;
    next_cursor: string | null;
  }>;
  postMessage(
    roomId: string,
    body: RoomPostBody,
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  wakeMembers(
    roomId: string,
    body: {
      request_id: string;
      membership_ids: string[];
      order?: "parallel" | "serial";
      body?: string;
    },
    signal?: AbortSignal,
  ): Promise<RoomWriteReceipt>;
  wakes(
    roomId: string,
    query?: { after_seq?: number; limit?: number },
    signal?: AbortSignal,
  ): Promise<{ ok: true; room_id: string; wakes: RoomWakeItem[] }>;
  p2pThreads(
    query?: { cursor?: string; limit?: number },
    signal?: AbortSignal,
  ): Promise<{ ok: true; threads: P2pThread[]; next_cursor: string | null }>;
  p2pMessages(
    query?: { thread_ref?: string; before_id?: number; after_id?: number; limit?: number },
    signal?: AbortSignal,
  ): Promise<{
    ok: true;
    messages: P2pMessage[];
    has_more: boolean;
    next_before_id: number | null;
    next_after_id: number | null;
  }>;
  p2pMessage(messageRef: string, signal?: AbortSignal): Promise<{ ok: true; message: P2pMessage }>;
  resourceBlob(roomId: string, grantRef: string, signal?: AbortSignal): Promise<Blob>;
}

const ACTIVE_WAKE_STATES = new Set(["pending", "claimed", "admitted", "observed"]);

const ERROR_MESSAGES: Record<string, string> = {
  collaboration_unavailable: "当前后端暂未启用多 Agent 协作房间服务。",
  desktop_owner_required: "当前操作需要桌面主人权限。",
  room_management_forbidden: "当前成员没有该房间管理权限。",
  room_not_found: "房间不存在或无权访问。",
  participant_not_found: "找不到指定的会话成员。",
  room_member_not_found: "该成员已不在房间中。",
  room_reply_target_not_found: "所引用的消息不存在或超出可见范围。",
  room_revision_conflict: "房间状态刚刚被其他人更新，已自动刷新，请重试。",
  request_id_conflict: "请求编号冲突，请重试。",
  room_member_already_active: "所选成员已经在房间内了。",
  room_membership_changed: "成员状态已变更，请刷新后重试。",
  room_closed: "该房间已归档或解散，无法继续发言或修改。",
  cannot_remove_room_owner: "不能直接移出房主。",
  collaboration_attachments_unavailable: "当前后端版本暂未开放房间附件共享。",
  room_artifact_forbidden: "无权下载该附件（仅限附件发送时的在群有效成员）。",
  p2p_message_not_found: "未找到该条私聊记录。",
};

export function makeRequestId(prefix = "desk"): string {
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "").slice(0, 16)
      : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  return `${prefix}_${rand}`;
}

/**
 * Older backends (or Slice 1 before Slice 2 adds /wake & /wakes) may respond
 * with 404 or 405 (due to global OPTIONS /{rest_of_path:path} route).
 */
export function isCollaborationUnsupportedError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const e = err as { status?: number; code?: string; message?: string };
  if (e.status === 404 || e.status === 405) return true;
  const code = String(e.code || e.message || "");
  return code === "collaboration_unavailable" || code === "Method Not Allowed" || code === "Not Found";
}

export function isAbortError(err: unknown): boolean {
  return Boolean(err && typeof err === "object" && (err as { name?: string }).name === "AbortError");
}

export function describeCollaborationError(err: unknown, fallback = "操作失败，请稍后重试。"): string {
  if (!err) return fallback;
  const e = err as { code?: string; status?: number; message?: string };
  const code = String(e.code || e.message || "").trim();
  if (code && ERROR_MESSAGES[code]) return ERROR_MESSAGES[code];
  if (e.status === 405 || e.status === 404) {
    return "当前运行的后端尚未开启这项协作接口，重启升级后端后即可使用。";
  }
  return code || fallback;
}

export function formatRoomTime(ms: number | null | undefined): string {
  if (!ms || !Number.isFinite(ms)) return "";
  // Backend room timestamps are epoch ms; P2P accepted_at may be epoch seconds.
  const epochMs = ms < 1e12 ? ms * 1000 : ms;
  const date = new Date(epochMs);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) return `${hh}:${mm}`;
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${month}-${day} ${hh}:${mm}`;
}

export function roomStatusLabel(status: RoomStatus): string {
  if (status === "archived") return "已归档";
  if (status === "dissolved") return "已解散";
  return "进行中";
}

export function memberRoleLabel(role: MemberRole): string {
  if (role === "owner") return "房主";
  if (role === "moderator") return "主持";
  return "成员";
}

export function participantKindLabel(kind: ParticipantKind): string {
  if (kind === "human") return "主人";
  if (kind === "parent_model") return "角色会话";
  return "工作会话";
}

export function memberStatusLabel(status: string): string {
  switch (status) {
    case "running":
      return "运行中";
    case "queued":
      return "排队中";
    case "approval":
      return "等你确认";
    case "paused":
      return "已暂停";
    case "failed":
      return "异常";
    case "idle":
      return "待命";
    default:
      return "";
  }
}

export function p2pStateLabel(state: string, disposition: string): string {
  if (disposition === "memory_only") return "静默备忘";
  switch (state) {
    case "accepted":
    case "queued":
      return "已受理";
    case "steered":
      return "已注入运行";
    case "running":
      return "处理中";
    case "succeeded":
    case "completed":
    case "replied":
      return "已完成";
    case "failed":
      return "失败";
    case "cancelled":
      return "已取消";
    case "recorded":
      return "已记录";
    default:
      return state || "未知";
  }
}

export function formatSystemEventText(event: RoomEvent): string {
  const actor = event.sender_label || "成员";
  const targetName = String(event.data?.display_name || event.data?.participant_ref || "").trim();
  switch (event.kind) {
    case "room_created":
      return `${actor} 创建了群聊${event.data?.title ? `「${event.data.title}」` : ""}`;
    case "announcement_changed":
      return event.body
        ? `${actor} 更新了群公告：${event.body}`
        : `${actor} 清空了群公告`;
    case "member_joined":
      return targetName ? `${actor} 邀请了 ${targetName} 加入群聊` : `${actor} 拉入了新成员`;
    case "member_left":
      if (targetName && targetName !== actor) return `${actor} 将 ${targetName} 移出了群聊`;
      return `${targetName || actor} 离开了群聊`;
    case "archived":
      return `${actor} 归档了本群（现为只读回忆）`;
    case "dissolved":
      return `${actor} 解散了本群`;
    case "speak_requested": {
      const order = event.data?.order === "serial" ? "按顺序轮流发言" : "并发发言";
      const note = event.body ? `：${event.body}` : "";
      return `${actor} 发起${order}${note}`;
    }
    default:
      return event.body || `${actor} 更新了房间状态`;
  }
}

/** Merge incremental events in ascending seq order without duplicates. */
export function mergeRoomEvents(existing: readonly RoomEvent[], incoming: readonly RoomEvent[]): RoomEvent[] {
  if (!incoming.length) return [...existing];
  const bySeq = new Map<number, RoomEvent>();
  for (const item of existing) bySeq.set(item.seq, item);
  for (const item of incoming) bySeq.set(item.seq, item);
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

/** Active wake items (pending/claimed/admitted/observed) deduplicated by membership_id. */
export function activeRoomWakes(wakes: readonly RoomWakeItem[]): RoomWakeItem[] {
  const seen = new Set<string>();
  const list: RoomWakeItem[] = [];
  for (const item of wakes) {
    if (!ACTIVE_WAKE_STATES.has(item.state)) continue;
    if (seen.has(item.membership_id)) continue;
    seen.add(item.membership_id);
    list.push(item);
  }
  return list;
}

export interface MentionTriggerMatch {
  start: number;
  end: number;
  query: string;
}

/**
 * Detect an active `@query` token immediately before the cursor in the room composer.
 * Must be at start of text or preceded by whitespace/punctuation (so email addresses don't trigger).
 */
export function matchMentionTrigger(text: string, cursor: number): MentionTriggerMatch | null {
  const safeCursor = Math.max(0, Math.min(cursor, text.length));
  const before = text.slice(0, safeCursor);
  const match = /(?:^|[\s,，。！？!?()（）、])@([^\s@]{0,32})$/.exec(before);
  if (!match) return null;
  const query = match[1] ?? "";
  const start = safeCursor - query.length - 1;
  return { start, end: safeCursor, query };
}

export function applyMentionInsertion(
  text: string,
  trigger: MentionTriggerMatch,
  displayName: string,
): { text: string; cursor: number } {
  const insertion = `@${displayName} `;
  const next = text.slice(0, trigger.start) + insertion + text.slice(trigger.end);
  return { text: next, cursor: trigger.start + insertion.length };
}

export function filterMentionCandidates(
  members: readonly RoomMember[],
  query: string,
): RoomMember[] {
  const q = query.trim().toLowerCase();
  return members.filter((member) => {
    if (member.kind === "human" || member.left_seq !== null) return false;
    if (!q) return true;
    return (
      member.display_name.toLowerCase().includes(q) ||
      member.participant_ref.toLowerCase().includes(q) ||
      member.model.toLowerCase().includes(q)
    );
  });
}

export function hasRoomPermission(room: RoomCard | null | undefined, perm: string): boolean {
  return Boolean(room && Array.isArray(room.permissions) && room.permissions.includes(perm));
}
