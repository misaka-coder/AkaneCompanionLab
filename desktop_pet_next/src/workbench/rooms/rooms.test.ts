import { describe, expect, it } from "vitest";
import { newRoomDraft, prepareRoomPost } from "./message-draft";
import {
  activeRoomWakes,
  applyMentionInsertion,
  describeCollaborationError,
  filterMentionCandidates,
  formatRoomTime,
  formatSystemEventText,
  hasRoomPermission,
  isCollaborationUnsupportedError,
  matchMentionTrigger,
  mergeRoomEvents,
  p2pStateLabel,
  type RoomCard,
  type RoomEvent,
  type RoomMember,
  type RoomWakeItem,
} from "./types";
import { isDesktopConversationRequest } from "../../desktop-conversation-transport.js";

const BASE = "http://127.0.0.1:12001";

describe("one-message wake intent", () => {
  it("retries the same effective request, but a changed mode or quote is a new intent", () => {
    const draft = newRoomDraft();
    draft.text = "  讨论  ";
    const all = prepareRoomPost(draft);
    expect(all).toEqual({ request_id: expect.any(String), body: "讨论", wake_policy: "all" });
    expect(prepareRoomPost(draft)).toEqual(all);
    draft.policy = "sync";
    const sync = prepareRoomPost(draft);
    expect(sync.request_id).not.toBe(all.request_id);
    expect(sync.wake_policy).toBe("sync");
    draft.replyTo = 7;
    expect(prepareRoomPost(draft)).toMatchObject({ request_id: expect.not.stringMatching(sync.request_id), reply_to_seq: 7 });
  });
  it("routes only explicit membership IDs, never deriving an audience from text or silently dropping stale IDs", () => {
    const draft = newRoomDraft();
    draft.text = "@名字 只是文字";
    draft.policy = "sync";
    expect(prepareRoomPost(draft)).not.toHaveProperty("mentions");
    draft.mentions = ["departed", "m", "m"];
    const named = prepareRoomPost(draft);
    expect(named.mentions).toEqual(["departed", "m"]);
    expect(named).not.toHaveProperty("wake_policy");
    draft.policy = "all";
    expect(prepareRoomPost(draft)).toEqual(named);
  });
});

const MEMBERS: RoomMember[] = [
  {
    membership_id: "rm_human",
    participant_ref: "human",
    kind: "human",
    display_name: "我",
    status: "idle",
    model: "",
    archived: false,
    role: "owner",
    joined_seq: 1,
    left_seq: null,
  },
  {
    membership_id: "rm_char",
    participant_ref: "parent_model",
    kind: "parent_model",
    display_name: "塞西莉亚",
    status: "idle",
    model: "deepseek-flash",
    archived: false,
    role: "member",
    joined_seq: 2,
    left_seq: null,
  },
  {
    membership_id: "rm_work",
    participant_ref: "subagent_abc123",
    kind: "subagent",
    display_name: "后端助手",
    status: "running",
    model: "gpt-6.2-sol",
    archived: false,
    role: "member",
    joined_seq: 3,
    left_seq: null,
  },
  {
    membership_id: "rm_left",
    participant_ref: "subagent_old",
    kind: "subagent",
    display_name: "已离开助手",
    status: "idle",
    model: "gpt-6.2-sol",
    archived: false,
    role: "member",
    joined_seq: 2,
    left_seq: 5,
  },
];

describe("desktop-conversation-transport collaboration short-token whitelist", () => {
  const allowedGets = [
    "/workbench/collaboration/participants?user_id=desktop&character_pack_id=cecilia",
    "/workbench/collaboration/rooms?user_id=desktop&character_pack_id=cecilia",
    "/workbench/collaboration/rooms/room_1?user_id=desktop&character_pack_id=cecilia",
    "/workbench/collaboration/rooms/room_1/messages?after_seq=0",
    "/workbench/collaboration/rooms/room_1/wakes?limit=50",
    "/workbench/collaboration/rooms/room_1/resources/grant_1/content",
    "/workbench/collaboration/p2p/threads?limit=50",
    "/workbench/collaboration/p2p/messages?limit=50",
    "/workbench/collaboration/p2p/messages/msg_123",
    "/api/bots/local-qq-test/workbench/collaboration/rooms/room_1/messages",
  ];
  const allowedPosts = [
    "/workbench/collaboration/rooms",
    "/workbench/collaboration/rooms/room_1/action",
    "/workbench/collaboration/rooms/room_1/members",
    "/workbench/collaboration/rooms/room_1/members/rm_1/remove",
    "/workbench/collaboration/rooms/room_1/messages",
    "/workbench/collaboration/rooms/room_1/wake",
    "/api/bots/local-qq-test/workbench/collaboration/rooms/room_1/wake",
  ];

  it("authorizes every exact collaboration GET/POST route with or without bot prefix", () => {
    for (const path of allowedGets) {
      expect(isDesktopConversationRequest(`${BASE}${path}`, { method: "GET" })).toBe(true);
    }
    for (const path of allowedPosts) {
      expect(isDesktopConversationRequest(`${BASE}${path}`, { method: "POST" })).toBe(true);
    }
  });

  it("rejects mismatched methods and arbitrary collaboration paths", () => {
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/participants`, { method: "POST" })).toBe(false);
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/p2p/threads`, { method: "POST" })).toBe(false);
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/rooms/room_1/action`, { method: "GET" })).toBe(false);
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/rooms/room_1/wake`, { method: "GET" })).toBe(false);
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/rooms/room_1/unknown`, { method: "POST" })).toBe(false);
    expect(isDesktopConversationRequest(`${BASE}/workbench/collaboration/rooms/room_1/resources/g1/other`, { method: "GET" })).toBe(false);
  });
});

describe("collaboration room helpers", () => {
  it("detects both 404 and 405 (OPTIONS wildcard) as unsupported backend", () => {
    expect(isCollaborationUnsupportedError({ status: 404, code: "Not Found" })).toBe(true);
    expect(isCollaborationUnsupportedError({ status: 405, code: "Method Not Allowed" })).toBe(true);
    expect(isCollaborationUnsupportedError({ status: 503, code: "collaboration_unavailable" })).toBe(true);
    expect(isCollaborationUnsupportedError({ status: 409, code: "room_revision_conflict" })).toBe(false);
  });

  it("parses and applies @mention triggers while ignoring emails", () => {
    expect(matchMentionTrigger("test@example.com", 16)).toBeNull();
    const trigger = matchMentionTrigger("大家看下 @塞西", 8);
    expect(trigger).toEqual({ start: 5, end: 8, query: "塞西" });

    const candidates = filterMentionCandidates(MEMBERS, trigger!.query);
    expect(candidates.map((m) => m.membership_id)).toEqual(["rm_char"]);

    const allCandidates = filterMentionCandidates(MEMBERS, "");
    expect(allCandidates.map((m) => m.membership_id)).toEqual(["rm_char", "rm_work"]);

    const applied = applyMentionInsertion("大家看下 @塞西 后面的字", trigger!, "塞西莉亚");
    expect(applied.text).toBe("大家看下 @塞西莉亚  后面的字");
    expect(applied.cursor).toBe(11);
  });

  it("merges incremental events by seq in ascending order without duplicates", () => {
    const base: RoomEvent[] = [
      {
        seq: 1,
        event_id: "e1",
        kind: "room_created",
        created_at: 1000,
        sender_ref: "human",
        sender_label: "我",
        subject_membership_id: "rm_human",
        body: "",
        mentions: [],
        reply_to_seq: null,
        data: { title: "狼人杀" },
      },
      {
        seq: 2,
        event_id: "e2",
        kind: "message",
        created_at: 2000,
        sender_ref: "human",
        sender_label: "我",
        subject_membership_id: null,
        body: "开始",
        mentions: [],
        reply_to_seq: null,
        data: {},
      },
    ];
    const incoming: RoomEvent[] = [
      { ...base[1], body: "开始" },
      { ...base[1], seq: 3, event_id: "e3", body: "收到" },
    ];
    const merged = mergeRoomEvents(base, incoming);
    expect(merged.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(formatSystemEventText(base[0])).toContain("狼人杀");
  });

  it("filters active wakes, permissions, localized errors, and timestamps", () => {
    const wakes: RoomWakeItem[] = [
      { wake_id: "w1", event_seq: 3, membership_id: "rm_char", state: "admitted" },
      { wake_id: "w2", event_seq: 4, membership_id: "rm_char", state: "pending" },
      { wake_id: "w3", event_seq: 3, membership_id: "rm_work", state: "settled" },
    ];
    expect(activeRoomWakes(wakes).map((w) => w.membership_id)).toEqual(["rm_char"]);

    const room: RoomCard = {
      room_id: "room_1",
      owner_ref: "human",
      title: "讨论",
      announcement: "",
      status: "active",
      revision: 1,
      last_seq: 1,
      close_seq: null,
      member_count: 2,
      created_at: 1795865000000,
      updated_at: 1795865000000,
      my_membership_id: "rm_human",
      permissions: ["read", "post", "invite"],
    };
    expect(hasRoomPermission(room, "invite")).toBe(true);
    expect(hasRoomPermission(room, "dissolve")).toBe(false);
    expect(describeCollaborationError({ code: "room_revision_conflict" })).toContain("刷新");
    expect(p2pStateLabel("recorded", "memory_only")).toBe("静默备忘");
    expect(formatRoomTime(1795865000)).toMatch(/\d{2}:\d{2}/);
  });
});
