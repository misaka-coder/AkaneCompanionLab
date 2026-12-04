<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from "vue";
import { newRoomDraft, prepareRoomPost } from "./message-draft";
import {
  activeRoomWakes,
  applyMentionInsertion,
  describeCollaborationError,
  filterMentionCandidates,
  formatRoomTime,
  formatSystemEventText,
  hasRoomPermission,
  isAbortError,
  isCollaborationUnsupportedError,
  makeRequestId,
  matchMentionTrigger,
  mergeRoomEvents,
  roomStatusLabel,
  type CollaborationApi,
  type MentionTriggerMatch,
  type ParticipantItem,
  type RoomCard,
  type RoomEvent,
  type RoomMember,
  type RoomWakeItem,
} from "./types";
import CreateRoomDialog from "./CreateRoomDialog.vue";
import RoomMembersDrawer from "./RoomMembersDrawer.vue";
import P2pOverviewPane from "./P2pOverviewPane.vue";
import Icon from "../ui/WorkbenchIcon.vue";
import RichText from "../ui/RichText.vue";

const props = defineProps<{
  api?: CollaborationApi;
  connected: boolean;
  demo?: boolean;
  scopeKey: string;
}>();

const emit = defineEmits<{
  openSession: [participantRef: string];
  backToChat: [];
}>();

const mode = ref<"room" | "p2p">("room");
const includeArchived = ref(false);
const rooms = ref<RoomCard[]>([]);
const participants = ref<ParticipantItem[]>([]);
const selectedRoomId = ref("");
const activeRoom = ref<RoomCard | null>(null);
const members = ref<RoomMember[]>([]);
const events = ref<RoomEvent[]>([]);
const highWaterSeq = ref(0);
const wakes = ref<RoomWakeItem[]>([]);
const wakesSupported = ref(true);

const loadingRooms = ref(false);
const loadingRoom = ref(false);
const unsupported = ref(false);
const error = ref("");
const actionNotice = ref("");

const createOpen = ref(false);
const createBusy = ref(false);
const createError = ref("");
const drawerOpen = ref(true);
const roomActionBusy = ref(false);
const drafts = shallowRef(new Map<string, ReturnType<typeof newRoomDraft>>());
const composer = computed(() => {
  const roomId = selectedRoomId.value;
  let entry = drafts.value.get(roomId);
  if (!entry) {
    entry = reactive(newRoomDraft());
    drafts.value.set(roomId, entry);
  }
  return entry;
});
const mentionTrigger = ref<MentionTriggerMatch | null>(null);
const mentionIndex = ref(0);
const composerRef = ref<HTMLTextAreaElement | null>(null);
const streamRef = ref<HTMLElement | null>(null);

// Explicit serial/parallel wake popover
const wakePopoverOpen = ref(false);
const wakeOrder = ref<"serial" | "parallel">("serial");
const wakeMemberIds = ref<string[]>([]);
const wakePrompt = ref("");
const wakeBusy = ref(false);

let listController: AbortController | null = null;
let roomController: AbortController | null = null;
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let listSeq = 0;
let roomSeq = 0;
let disposed = false;

const activeMembers = computed(() => members.value.filter((m) => m.left_seq === null));
const nonHumanActiveMembers = computed(() => activeMembers.value.filter((m) => m.kind !== "human"));

const memberById = computed(() => {
  const map = new Map<string, RoomMember>();
  for (const m of members.value) map.set(m.membership_id, m);
  return map;
});

const modelByRef = computed(() => {
  const map = new Map<string, string>();
  for (const p of participants.value) {
    if (p.model) map.set(p.participant_ref, p.model);
  }
  for (const m of members.value) {
    if (m.model) map.set(m.participant_ref, m.model);
  }
  return map;
});

const eventBySeq = computed(() => {
  const map = new Map<number, RoomEvent>();
  for (const e of events.value) map.set(e.seq, e);
  return map;
});

const replyTargetEvent = computed(() =>
  composer.value.replyTo != null ? eventBySeq.value.get(composer.value.replyTo) ?? null : null,
);

const mentionCandidates = computed(() =>
  mentionTrigger.value ? filterMentionCandidates(activeMembers.value, mentionTrigger.value.query) : [],
);

const liveWakes = computed(() => activeRoomWakes(wakes.value));
const canPost = computed(() =>
  Boolean(activeRoom.value && activeRoom.value.status === "active" && hasRoomPermission(activeRoom.value, "post")),
);
const canWake = computed(() =>
  Boolean(
    activeRoom.value &&
      activeRoom.value.status === "active" &&
      nonHumanActiveMembers.value.length > 0 &&
      (hasRoomPermission(activeRoom.value, "wake") || hasRoomPermission(activeRoom.value, "post")),
  ),
);

function scrollToBottom() {
  void nextTick(() => {
    const el = streamRef.value;
    if (el) el.scrollTop = el.scrollHeight;
  });
}

function nearLatestMessage() {
  const el = streamRef.value;
  return !el || el.scrollHeight - el.clientHeight - el.scrollTop <= 32;
}

function replyToMessage(seq: number) {
  composer.value.replyTo = seq;
  void nextTick(() => composerRef.value?.focus({ preventScroll: true }));
}

function clearPollTimer() {
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function schedulePoll() {
  clearPollTimer();
  if (disposed || !props.api || !props.connected || unsupported.value) return;
  const hidden = typeof document !== "undefined" && document.visibilityState === "hidden";
  const hasLiveWakes = liveWakes.value.length > 0;
  const delay = hidden ? 12_000 : hasLiveWakes ? 1_200 : 2_800;
  pollTimer = setTimeout(() => {
    void pollTick();
  }, delay);
}

async function loadParticipants(signal?: AbortSignal) {
  if (!props.api) return;
  try {
    const res = await props.api.participants({ include_archived: false, limit: 100 }, signal);
    participants.value = res.participants ?? [];
  } catch (err) {
    if (isAbortError(err)) return;
    if (isCollaborationUnsupportedError(err)) {
      unsupported.value = true;
    }
  }
}

async function loadRooms(options: { silent?: boolean; keepCurrent?: boolean } = {}) {
  if (!props.api || !props.connected) return;
  listController?.abort();
  const controller = new AbortController();
  listController = controller;
  const seq = ++listSeq;
  if (!options.silent) {
    loadingRooms.value = true;
    error.value = "";
  }
  try {
    const [roomsRes] = await Promise.all([
      props.api.rooms({ include_archived: includeArchived.value, limit: 100 }, controller.signal),
      loadParticipants(controller.signal),
    ]);
    if (seq !== listSeq) return;
    unsupported.value = false;
    rooms.value = roomsRes.rooms ?? [];
    if (mode.value === "room") {
      if (!options.keepCurrent && selectedRoomId.value && !rooms.value.some((r) => r.room_id === selectedRoomId.value)) {
        selectedRoomId.value = rooms.value[0]?.room_id ?? "";
        if (selectedRoomId.value) {
          void loadSelectedRoom(selectedRoomId.value, { reset: true });
        } else {
          activeRoom.value = null;
          members.value = [];
          events.value = [];
          wakes.value = [];
        }
      } else if (!selectedRoomId.value && rooms.value.length) {
        selectedRoomId.value = rooms.value[0].room_id;
        void loadSelectedRoom(selectedRoomId.value, { reset: true });
      }
    }
  } catch (err) {
    if (isAbortError(err) || seq !== listSeq) return;
    if (isCollaborationUnsupportedError(err)) {
      unsupported.value = true;
      rooms.value = [];
      activeRoom.value = null;
      return;
    }
    if (!options.silent) error.value = describeCollaborationError(err, "加载协作房间列表失败。");
  } finally {
    if (seq === listSeq) loadingRooms.value = false;
  }
}

async function loadSelectedRoom(roomId: string, options: { reset?: boolean; silent?: boolean } = {}) {
  if (!props.api || !props.connected || !roomId) return;
  roomController?.abort();
  const controller = new AbortController();
  roomController = controller;
  const seq = ++roomSeq;

  if (options.reset) {
    activeRoom.value = null;
    events.value = [];
    highWaterSeq.value = 0;
    wakes.value = [];
    mentionTrigger.value = null;
    wakePopoverOpen.value = false;
    actionNotice.value = "";
  }
  if (!options.silent) {
    loadingRoom.value = true;
    error.value = "";
  }

  try {
    const afterSeq = options.reset ? 0 : highWaterSeq.value;
    const [detailRes, msgRes] = await Promise.all([
      props.api.room(roomId, controller.signal),
      props.api.messages(roomId, { after_seq: afterSeq, limit: 100 }, controller.signal),
    ]);
    if (seq !== roomSeq || selectedRoomId.value !== roomId) return;
    activeRoom.value = detailRes.room;
    members.value = detailRes.members ?? [];
    const incoming = msgRes.events ?? [];
    const prevCount = events.value.length;
    const followLatest = nearLatestMessage();
    events.value = options.reset ? [...incoming] : mergeRoomEvents(events.value, incoming);
    // The room watermark can lie beyond the last event returned on this page.
    highWaterSeq.value = Math.max(highWaterSeq.value, msgRes.next_after_seq);
    // Keep room card metadata synced in left list
    rooms.value = rooms.value.map((r) => (r.room_id === detailRes.room.room_id ? detailRes.room : r));

    if (options.reset || (followLatest && events.value.length > prevCount)) {
      scrollToBottom();
    }

    if (wakesSupported.value && detailRes.room.status === "active") {
      try {
        const wakeRes = await props.api.wakes(roomId, { limit: 50 }, controller.signal);
        if (seq === roomSeq && selectedRoomId.value === roomId) {
          wakes.value = wakeRes.wakes ?? [];
        }
      } catch (wakeErr) {
        if (!isAbortError(wakeErr) && isCollaborationUnsupportedError(wakeErr)) {
          wakesSupported.value = false;
          wakes.value = [];
        }
      }
    } else if (detailRes.room.status !== "active") {
      wakes.value = [];
    }
  } catch (err) {
    if (isAbortError(err) || seq !== roomSeq) return;
    if (!options.silent) error.value = describeCollaborationError(err, "加载房间内容失败。");
  } finally {
    if (seq === roomSeq) loadingRoom.value = false;
  }
}

async function pollTick() {
  if (disposed || !props.api || !props.connected || unsupported.value) return;
  try {
    await loadRooms({ silent: true, keepCurrent: true });
    if (mode.value === "room" && selectedRoomId.value) {
      await loadSelectedRoom(selectedRoomId.value, { reset: false, silent: true });
    }
  } finally {
    schedulePoll();
  }
}

function selectRoom(roomId: string) {
  mode.value = "room";
  if (selectedRoomId.value === roomId && activeRoom.value?.room_id === roomId) return;
  selectedRoomId.value = roomId;
  void loadSelectedRoom(roomId, { reset: true });
}

function openP2pView() {
  mode.value = "p2p";
  error.value = "";
}

async function handleCreateRoom(payload: { title: string; announcement: string; participants: string[] }) {
  if (!props.api || createBusy.value) return;
  createBusy.value = true;
  createError.value = "";
  try {
    const res = await props.api.createRoom({
      request_id: makeRequestId("create"),
      title: payload.title,
      announcement: payload.announcement,
      participants: payload.participants,
    });
    createOpen.value = false;
    mode.value = "room";
    selectedRoomId.value = res.room_id;
    await loadRooms({ silent: true });
    await loadSelectedRoom(res.room_id, { reset: true });
    actionNotice.value = "已创建群聊。";
  } catch (err) {
    createError.value = describeCollaborationError(err, "创建群聊失败。");
  } finally {
    createBusy.value = false;
  }
}

async function runRoomMutation(fn: () => Promise<unknown>, successNote: string) {
  if (!activeRoom.value || roomActionBusy.value) return;
  roomActionBusy.value = true;
  error.value = "";
  actionNotice.value = "";
  const roomId = activeRoom.value.room_id;
  try {
    await fn();
    await loadRooms({ silent: true, keepCurrent: true });
    await loadSelectedRoom(roomId, { reset: false, silent: true });
    actionNotice.value = successNote;
  } catch (err) {
    error.value = describeCollaborationError(err);
    if ((err as { code?: string })?.code === "room_revision_conflict") {
      await loadSelectedRoom(roomId, { reset: false, silent: true });
    }
  } finally {
    roomActionBusy.value = false;
  }
}

function handleInviteMembers(participantRefs: string[]) {
  if (!props.api || !activeRoom.value) return;
  const room = activeRoom.value;
  void runRoomMutation(
    () =>
      props.api!.inviteMembers(room.room_id, {
        request_id: makeRequestId("invite"),
        expected_revision: room.revision,
        participants: participantRefs,
      }),
    `已拉入 ${participantRefs.length} 位成员。`,
  );
}

function handleRemoveMember(membershipId: string) {
  if (!props.api || !activeRoom.value) return;
  const room = activeRoom.value;
  void runRoomMutation(
    () =>
      props.api!.removeMember(room.room_id, membershipId, {
        request_id: makeRequestId("remove"),
        expected_revision: room.revision,
      }),
    "已将成员移出群聊。",
  );
}

function handleUpdateAnnouncement(announcement: string) {
  if (!props.api || !activeRoom.value) return;
  const room = activeRoom.value;
  void runRoomMutation(
    () =>
      props.api!.roomAction(room.room_id, {
        request_id: makeRequestId("ann"),
        expected_revision: room.revision,
        action: "set_announcement",
        announcement,
      }),
    "群公告已更新。",
  );
}

function handleArchiveRoom() {
  if (!props.api || !activeRoom.value) return;
  const room = activeRoom.value;
  void runRoomMutation(
    () =>
      props.api!.roomAction(room.room_id, {
        request_id: makeRequestId("archive"),
        expected_revision: room.revision,
        action: "archive",
      }),
    "群聊已归档为只读。",
  );
}

function handleDissolveRoom() {
  if (!props.api || !activeRoom.value) return;
  const room = activeRoom.value;
  void runRoomMutation(
    () =>
      props.api!.roomAction(room.room_id, {
        request_id: makeRequestId("dissolve"),
        expected_revision: room.revision,
        action: "dissolve",
      }),
    "群聊已解散。",
  );
}

// Mention handling
function syncMentionTrigger() {
  const el = composerRef.value;
  const cursor = el?.selectionStart ?? composer.value.text.length;
  mentionTrigger.value = matchMentionTrigger(composer.value.text, cursor);
  mentionIndex.value = 0;
}

function pickMention(member: RoomMember) {
  if (!composer.value.mentions.includes(member.membership_id)) {
    composer.value.mentions.push(member.membership_id);
  }
  if (mentionTrigger.value) {
    const result = applyMentionInsertion(composer.value.text, mentionTrigger.value, member.display_name);
    composer.value.text = result.text;
    mentionTrigger.value = null;
    void nextTick(() => {
      const el = composerRef.value;
      if (el) {
        el.focus({ preventScroll: true });
        el.setSelectionRange(result.cursor, result.cursor);
      }
    });
  }
}

function toggleQuickMention(membershipId: string) {
  if (composer.value.mentions.includes(membershipId)) {
    composer.value.mentions = composer.value.mentions.filter((id) => id !== membershipId);
  } else {
    composer.value.mentions.push(membershipId);
  }
}

function handleComposerKeydown(event: KeyboardEvent) {
  if (mentionTrigger.value && mentionCandidates.value.length) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      mentionIndex.value = (mentionIndex.value + 1) % mentionCandidates.value.length;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      mentionIndex.value =
        (mentionIndex.value - 1 + mentionCandidates.value.length) % mentionCandidates.value.length;
      return;
    }
    if (event.key === "Enter" || event.key === "Tab") {
      event.preventDefault();
      const target = mentionCandidates.value[mentionIndex.value];
      if (target) pickMention(target);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      mentionTrigger.value = null;
      return;
    }
  }
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    void submitMessage();
  }
}

async function submitMessage() {
  const draft = composer.value;
  if (!props.api || !activeRoom.value || activeRoom.value.room_id !== selectedRoomId.value || !canPost.value || draft.posting || !draft.text.trim()) return;
  draft.posting = true;
  draft.error = "";
  error.value = "";
  actionNotice.value = "";
  const roomId = activeRoom.value.room_id;
  const stillHere = () => !disposed && composer.value === draft && mode.value === "room";
  try {
    const res = await props.api.postMessage(roomId, prepareRoomPost(draft));
    if (res?.status !== "committed" || res.room_id !== roomId) throw Error("未收到本条群消息的提交回执。");
    Object.assign(draft, newRoomDraft(), { posting: true });
    if (!stillHere()) return;
    mentionTrigger.value = null;
    const deferredCount = (res.wakes ?? []).filter((w) => w.status === "deferred").length;
    if (deferredCount > 0) {
      actionNotice.value = `消息已发送，${deferredCount} 项唤醒已暂缓。`;
    }
    await loadSelectedRoom(roomId, { reset: false, silent: true });
    if (stillHere()) { scrollToBottom(); schedulePoll(); }
  } catch (err) {
    draft.error = `${describeCollaborationError(err, "发送未确认。")} 草稿已保留，可重试。`;
  } finally {
    draft.posting = false;
  }
}

function openWakePopover() {
  wakePopoverOpen.value = !wakePopoverOpen.value;
  if (wakePopoverOpen.value) {
    wakeMemberIds.value = nonHumanActiveMembers.value.map((m) => m.membership_id);
    wakeOrder.value = "serial";
    wakePrompt.value = "";
  }
}

function toggleWakeMember(membershipId: string) {
  if (wakeMemberIds.value.includes(membershipId)) {
    wakeMemberIds.value = wakeMemberIds.value.filter((id) => id !== membershipId);
  } else {
    wakeMemberIds.value = [...wakeMemberIds.value, membershipId];
  }
}

function moveWakeMember(index: number, delta: -1 | 1) {
  const nextIndex = index + delta;
  if (nextIndex < 0 || nextIndex >= wakeMemberIds.value.length) return;
  const arr = [...wakeMemberIds.value];
  const [item] = arr.splice(index, 1);
  arr.splice(nextIndex, 0, item);
  wakeMemberIds.value = arr;
}

async function submitWake() {
  if (!props.api || !activeRoom.value || wakeBusy.value || !wakeMemberIds.value.length) return;
  wakeBusy.value = true;
  error.value = "";
  actionNotice.value = "";
  const roomId = activeRoom.value.room_id;
  try {
    await props.api.wakeMembers(roomId, {
      request_id: makeRequestId("wake"),
      membership_ids: [...wakeMemberIds.value],
      order: wakeOrder.value,
      ...(wakePrompt.value.trim() ? { body: wakePrompt.value.trim() } : {}),
    });
    wakePopoverOpen.value = false;
    actionNotice.value =
      wakeOrder.value === "serial"
        ? `已发起按顺序轮流发言（共 ${wakeMemberIds.value.length} 位成员）。`
        : `已同时唤醒 ${wakeMemberIds.value.length} 位成员发言。`;
    await loadSelectedRoom(roomId, { reset: false, silent: true });
    schedulePoll();
  } catch (err) {
    if (isCollaborationUnsupportedError(err)) {
      actionNotice.value = "当前运行的后端尚未启用轮流唤醒接口（需升级并重启至协作切片 2）。";
    } else {
      error.value = describeCollaborationError(err, "发起轮流发言失败。");
    }
  } finally {
    wakeBusy.value = false;
  }
}

function mentionLabel(membershipId: string): string {
  return memberById.value.get(membershipId)?.display_name || membershipId;
}

function extraMentions(item: RoomEvent) {
  return item.mentions.filter((mid) => !item.body.includes(`@${mentionLabel(mid)}`));
}

function wakeLabel(item: RoomWakeItem): string {
  return item.display_name || memberById.value.get(item.membership_id)?.display_name || item.participant_ref || "成员";
}

async function downloadArtifact(grantRef: string, fileName: string) {
  if (!props.api || !activeRoom.value || !grantRef) return;
  error.value = "";
  try {
    const blob = await props.api.resourceBlob(activeRoom.value.room_id, grantRef);
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = fileName || "attachment";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
  } catch (err) {
    error.value = describeCollaborationError(err, "下载房间附件失败。");
  }
}

function onVisibilityChange() {
  if (typeof document !== "undefined" && document.visibilityState === "visible") {
    void pollTick();
  }
}

watch(includeArchived, () => {
  void loadRooms();
});

watch(
  () => [props.scopeKey, props.connected, props.api] as const,
  () => {
    drafts.value = new Map();
    unsupported.value = false;
    wakesSupported.value = true;
    selectedRoomId.value = "";
    activeRoom.value = null;
    members.value = [];
    events.value = [];
    wakes.value = [];
    if (props.connected && props.api) {
      void loadRooms().then(() => schedulePoll());
    }
  },
);

onMounted(() => {
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  if (typeof window !== "undefined" && window.innerWidth < 960) {
    drawerOpen.value = false;
  }
  if (props.connected && props.api) {
    void loadRooms().then(() => schedulePoll());
  }
});

onBeforeUnmount(() => {
  disposed = true;
  clearPollTimer();
  listController?.abort();
  roomController?.abort();
  if (typeof document !== "undefined") {
    document.removeEventListener("visibilitychange", onVisibilityChange);
  }
});
</script>

<template>
  <section class="rooms-shell" aria-label="多 Agent 协作群聊与私聊">
    <!-- 左栏：房间列表与 P2P 总览切换 -->
    <aside class="rooms-sidebar" aria-label="协作房间列表">
      <header class="sidebar-head">
        <h3>协作</h3>
        <div class="head-actions">
          <button
            type="button"
            class="icon-btn"
            aria-label="刷新房间列表"
            title="刷新"
            :disabled="!connected || loadingRooms"
            @click="loadRooms()"
          >
            <Icon name="refresh" :size="15" />
          </button>
          <button
            type="button"
            class="icon-btn primary"
            aria-label="新建群聊"
            title="新建协作群聊"
            :disabled="!connected || unsupported || demo"
            @click="createError = ''; createOpen = true"
          >
            <Icon name="plus" :size="17" />
          </button>
        </div>
      </header>

      <div class="room-list">
        <div class="list-section-label">
          <span>{{ includeArchived ? "全部群聊（含归档）" : "群聊房间" }}</span>
        </div>

        <p v-if="!connected" class="list-empty">工作台未连接，连接后即可查看和管理协作群聊。</p>
        <p v-else-if="demo" class="list-empty">示例预览模式不连接真实协作房间。</p>
        <p v-else-if="unsupported" class="list-empty">
          当前运行的后端尚未开启多 Agent 协作接口，重启升级后端后即可使用。
        </p>
        <p v-else-if="loadingRooms && !rooms.length" class="list-empty">正在加载群聊列表…</p>
        <p v-else-if="!rooms.length" class="list-empty">
          还没有群聊，点右上角「+」拉几个会话一起讨论或开一局多人游戏吧。
        </p>

        <button
          v-for="room in rooms"
          :key="room.room_id"
          type="button"
          class="room-row"
          :aria-current="mode === 'room' && selectedRoomId === room.room_id ? 'true' : undefined"
          :class="{ selected: mode === 'room' && selectedRoomId === room.room_id, closed: room.status !== 'active' }"
          @click="selectRoom(room.room_id)"
        >
          <span class="room-row-top">
            <span class="room-row-title">{{ room.title }}</span>
            <span v-if="room.status !== 'active'" class="room-state-tag">{{ roomStatusLabel(room.status) }}</span>
            <span v-else class="room-count">{{ room.member_count }}人</span>
          </span>
          <span class="room-row-sub">
            {{ room.announcement || `最新 #${room.last_seq} · ${formatRoomTime(room.updated_at)}` }}
          </span>
        </button>
      </div>

      <footer class="sidebar-foot">
        <button
          type="button"
          class="foot-btn"
          :class="{ active: mode === 'p2p' }"
          :disabled="!connected || unsupported || demo"
          @click="openP2pView"
        >
          <Icon name="handoff" :size="15" />
          <span>私聊往来总览（P2P）</span>
        </button>
        <button
          type="button"
          class="foot-btn"
          :class="{ active: includeArchived }"
          :disabled="!connected || unsupported || demo"
          @click="includeArchived = !includeArchived"
        >
          <Icon name="archive" :size="15" />
          <span>{{ includeArchived ? "仅看进行中群聊" : "查看已归档 / 解散" }}</span>
        </button>
      </footer>
    </aside>

    <!-- 中栏：P2P 总览 或 群聊主区 -->
    <main class="rooms-main">
      <div v-if="!connected || demo || unsupported" class="empty-canvas">
        <div class="empty-card">
          <Icon name="rooms" :size="28" />
          <h3>{{ unsupported ? "后端尚未启用协作房间" : "多 Agent 协作空间" }}</h3>
          <p v-if="unsupported">
            当前连接的后端版本还不包含 <code>/workbench/collaboration</code> 接口；升级并重启后端后即可在此建群、拉入角色与工作会话并查看 P2P 往来。
          </p>
          <p v-else-if="demo">当前为离线示例模式，连接真实后端后即可使用协作群聊与 P2P 总览。</p>
          <p v-else>等待连接后端后自动加载协作群聊。</p>
          <button type="button" class="pill-btn" @click="emit('backToChat')">返回对话</button>
        </div>
      </div>

      <P2pOverviewPane
        v-else-if="mode === 'p2p' && api"
        :api="api"
        :participants="participants"
        :scope-key="scopeKey"
        @open-session="emit('openSession', $event)"
      />

      <div v-else-if="!activeRoom" class="empty-canvas">
        <div class="empty-card">
          <Icon name="rooms" :size="28" />
          <h3>{{ loadingRoom ? "正在打开群聊…" : "选一个群聊，或拉个新群" }}</h3>
          <p>在这里可以同时拉进塞西莉亚和任意工作助手，群聊同步大事、私聊处理细活，也能直接开跑团或狼人杀。</p>
          <div class="empty-actions">
            <button type="button" class="pill-btn primary" @click="createError = ''; createOpen = true">
              + 新建群聊
            </button>
            <button type="button" class="pill-btn" @click="openP2pView">
              查看 P2P 私聊往来
            </button>
          </div>
        </div>
      </div>

      <div v-else class="room-stage">
        <header class="room-header">
          <div class="room-head-main">
            <span class="room-seal" aria-hidden="true"><Icon name="rooms" :size="20" /></span>
            <h2>{{ activeRoom.title }}</h2>
            <span class="head-pill">{{ activeMembers.length }} 位成员</span>
            <span v-if="activeRoom.status !== 'active'" class="head-pill warn">
              {{ roomStatusLabel(activeRoom.status) }}
            </span>
          </div>
          <div class="room-head-actions">
            <button
              type="button"
              class="head-btn"
              :aria-pressed="drawerOpen"
              @click="drawerOpen = !drawerOpen"
            >
              <Icon name="panel" :size="15" />
              <span>{{ drawerOpen ? "收起成员" : "成员与公告" }}</span>
            </button>
          </div>
        </header>

        <div v-if="activeRoom.announcement" class="announcement-bar">
          <span class="ann-label">公告</span>
          <span class="ann-text">{{ activeRoom.announcement }}</span>
        </div>

        <p v-if="composer.error || error" class="stage-banner error" role="alert">{{ composer.error || error }}</p>
        <p v-else-if="actionNotice" class="stage-banner">{{ actionNotice }}</p>

        <div ref="streamRef" class="message-stream">
          <p v-if="!events.length" class="stream-empty">群聊已经建好，发第一条消息开始协作吧～</p>

          <template v-for="item in events" :key="item.event_id">
            <div v-if="item.kind !== 'message'" class="system-event">
              <span>{{ formatSystemEventText(item) }}</span>
              <time>{{ formatRoomTime(item.created_at) }}</time>
            </div>

            <article
              v-else
              class="msg-bubble"
              :class="{ mine: item.sender_ref === 'human', character: item.sender_ref === 'parent_model' }"
            >
              <header class="msg-head">
                <span class="msg-sender" :title="modelByRef.get(item.sender_ref)">{{ item.sender_label }}</span>
                <time class="msg-time" :title="`消息 #${item.seq}`">{{ formatRoomTime(item.created_at) }}</time>
                <button
                  v-if="canPost"
                  type="button"
                  class="msg-reply-btn"
                  :disabled="composer.posting"
                  @click="replyToMessage(item.seq)"
                >
                  回复
                </button>
              </header>

              <div v-if="item.reply_to_seq != null" class="reply-quote">
                <span>回复 #{{ item.reply_to_seq }}</span>
                <span v-if="eventBySeq.get(item.reply_to_seq)">
                  {{ eventBySeq.get(item.reply_to_seq)!.sender_label }}：{{ eventBySeq.get(item.reply_to_seq)!.body.slice(0, 72) }}
                </span>
              </div>

              <div class="msg-body">
                <RichText :text="item.body" />
              </div>

              <div v-if="extraMentions(item).length" class="msg-mentions">
                <span v-for="mid in extraMentions(item)" :key="mid" class="mention-tag">
                  @{{ mentionLabel(mid) }}
                </span>
              </div>

              <div v-if="item.artifacts?.length" class="msg-artifacts">
                <button
                  v-for="art in item.artifacts"
                  :key="art.grant_ref || art.ref || art.name"
                  type="button"
                  class="artifact-pill"
                  @click="downloadArtifact(art.grant_ref || art.ref || '', art.name)"
                >
                  <Icon name="attachment" :size="12" />
                  <span>{{ art.name }}</span>
                </button>
              </div>
            </article>
          </template>
        </div>

        <!-- 活跃唤醒状态条 -->
        <div v-if="liveWakes.length" class="wake-status-bar" aria-live="polite">
          <i class="wake-dot" aria-hidden="true"></i>
          <span>
            {{ liveWakes.map(wakeLabel).join("、") }} 正在准备发言…
          </span>
        </div>

        <!-- 输入区 -->
        <div v-if="canPost" class="room-composer">
          <!-- 轮流/并发唤醒浮层 -->
          <div v-if="wakePopoverOpen" class="wake-popover" role="dialog" aria-label="发起成员轮流发言">
            <header class="wake-pop-head">
              <strong>让成员发言</strong>
              <div class="order-tabs">
                <button
                  type="button"
                  class="order-tab"
                  :class="{ active: wakeOrder === 'serial' }"
                  @click="wakeOrder = 'serial'"
                >
                  按顺序轮流
                </button>
                <button
                  type="button"
                  class="order-tab"
                  :class="{ active: wakeOrder === 'parallel' }"
                  @click="wakeOrder = 'parallel'"
                >
                  同时唤醒
                </button>
              </div>
            </header>
            <div class="wake-member-list">
              <div
                v-for="(mid, idx) in wakeMemberIds"
                :key="mid"
                class="wake-order-row"
              >
                <span class="order-num">{{ idx + 1 }}.</span>
                <span class="order-name">{{ mentionLabel(mid) }}</span>
                <button type="button" class="order-move" :disabled="idx === 0" @click="moveWakeMember(idx, -1)">↑</button>
                <button
                  type="button"
                  class="order-move"
                  :disabled="idx === wakeMemberIds.length - 1"
                  @click="moveWakeMember(idx, 1)"
                >
                  ↓
                </button>
                <button type="button" class="order-move" @click="toggleWakeMember(mid)">×</button>
              </div>
              <div class="wake-unpicked">
                <button
                  v-for="m in nonHumanActiveMembers.filter((x) => !wakeMemberIds.includes(x.membership_id))"
                  :key="m.membership_id"
                  type="button"
                  class="quick-chip"
                  @click="toggleWakeMember(m.membership_id)"
                >
                  + {{ m.display_name }}
                </button>
              </div>
            </div>
            <input
              v-model="wakePrompt"
              type="text"
              class="wake-note-input"
              placeholder="可选提示，例如：请按 1→2→3 依次发表白天看法"
              :disabled="wakeBusy"
            />
            <div class="wake-pop-actions">
              <button type="button" class="pill-btn" :disabled="wakeBusy" @click="wakePopoverOpen = false">取消</button>
              <button
                type="button"
                class="pill-btn primary"
                :disabled="wakeBusy || !wakeMemberIds.length"
                @click="submitWake"
              >
                {{ wakeBusy ? "正在发起…" : wakeOrder === "serial" ? "开始轮流发言" : "立即唤醒" }}
              </button>
            </div>
          </div>

          <!-- @ 自动补全浮层 -->
          <div v-if="mentionTrigger && mentionCandidates.length" class="mention-popover" role="listbox">
            <button
              v-for="(candidate, idx) in mentionCandidates"
              :key="candidate.membership_id"
              type="button"
              class="mention-option"
              :class="{ active: idx === mentionIndex }"
              role="option"
              :aria-selected="idx === mentionIndex"
              @mousedown.prevent="pickMention(candidate)"
            >
              <span class="mention-name">@{{ candidate.display_name }}</span>
              <span v-if="candidate.model" class="mention-model">{{ candidate.model }}</span>
            </button>
          </div>

          <!-- 回复条与已选 @ 胶囊 -->
          <div v-if="replyTargetEvent || composer.mentions.length" class="composer-chips">
            <span v-if="replyTargetEvent" class="chip">
              回复 #{{ replyTargetEvent.seq }} {{ replyTargetEvent.sender_label }}
              <button type="button" aria-label="取消回复" :disabled="composer.posting" @click="composer.replyTo = null">×</button>
            </span>
            <span v-for="mid in composer.mentions" :key="mid" class="chip accent">
              @{{ mentionLabel(mid) }}
              <button type="button" :aria-label="`取消点名 ${mentionLabel(mid)}`" :disabled="composer.posting" @click="toggleQuickMention(mid)">×</button>
            </span>
          </div>

          <textarea
            ref="composerRef"
            v-model="composer.text"
            rows="2"
            placeholder="发群消息，输入 @ 点名成员…"
            :disabled="composer.posting"
            @input="syncMentionTrigger"
            @click="syncMentionTrigger"
            @keydown="handleComposerKeydown"
          />

          <div class="composer-toolbar">
            <div class="quick-mentions">
              <button
                v-for="m in nonHumanActiveMembers"
                :key="m.membership_id"
                type="button"
                class="quick-chip"
                :class="{ active: composer.mentions.includes(m.membership_id) }"
                :aria-pressed="composer.mentions.includes(m.membership_id)"
                :disabled="composer.posting"
                @click="toggleQuickMention(m.membership_id)"
              >
                @{{ m.display_name }}
              </button>
            </div>
            <div class="toolbar-right">
              <button
                v-if="canWake"
                type="button"
                class="tool-btn"
                :class="{ active: wakePopoverOpen }"
                @click="openWakePopover"
              >
                轮流发言
              </button>
              <button
                type="button" class="tool-btn wake-policy"
                :disabled="composer.posting || !!composer.mentions.length"
                :aria-label="composer.mentions.length ? '仅唤醒 @ 点名成员' : '本条只同步（关闭时唤醒全员）'"
                :aria-pressed="composer.mentions.length ? undefined : composer.policy === 'sync'"
                :title="composer.mentions.length ? '点名优先，只唤醒所选成员' : composer.policy === 'sync' ? '本条只同步；点击改为唤醒全员' : '本条唤醒全员；点击改为只同步'"
                @click="composer.policy = composer.policy === 'all' ? 'sync' : 'all'"
              >{{ composer.mentions.length ? '仅唤醒 @' : composer.policy === 'sync' ? '只同步' : '唤醒全员' }}</button>
              <button
                type="button"
                class="send-btn"
                :disabled="composer.posting || !composer.text.trim()"
                @click="submitMessage"
              >
                {{ composer.posting ? "发送中…" : "发送" }}
              </button>
            </div>
          </div>
        </div>
        <div v-else class="closed-bar">
          本群已{{ roomStatusLabel(activeRoom.status) }}，当前为只读模式。
        </div>
      </div>
    </main>

    <!-- 右栏：可折叠成员与房间设置抽屉 -->
    <RoomMembersDrawer
      v-if="mode === 'room' && activeRoom && drawerOpen && connected && !demo && !unsupported"
      :room="activeRoom"
      :members="members"
      :participants="participants"
      :busy="roomActionBusy"
      @close="drawerOpen = false"
      @invite="handleInviteMembers"
      @remove="handleRemoveMember"
      @update-announcement="handleUpdateAnnouncement"
      @archive="handleArchiveRoom"
      @dissolve="handleDissolveRoom"
      @open-session="emit('openSession', $event)"
    />

    <CreateRoomDialog
      :open="createOpen"
      :participants="participants"
      :busy="createBusy"
      :error="createError"
      @close="createOpen = false"
      @submit="handleCreateRoom"
    />
  </section>
</template>

<style scoped>
.rooms-shell {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  overflow: hidden;
  color: var(--text);
}
.rooms-sidebar {
  width: var(--desk-session-width, 244px);
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--line);
  background: transparent;
}
.sidebar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 12px 6px;
}
.sidebar-head h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  letter-spacing: 0.8px;
}
.head-actions {
  display: flex;
  gap: 2px;
}
.icon-btn {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.icon-btn:hover:not(:disabled) {
  background: var(--accent-soft);
  color: var(--text);
}
.icon-btn.primary {
  color: var(--accent);
}
.icon-btn:disabled {
  opacity: 0.45;
  cursor: default;
}
.room-list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 4px 8px 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.list-section-label {
  padding: 4px 6px 2px;
  font-size: 11px;
  color: var(--muted);
}
.list-empty {
  margin: 0;
  padding: 16px 8px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
}
.room-row {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 9px 12px 9px 16px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.room-row:hover,
.room-row.selected {
  background: var(--accent-soft);
}
.room-row.selected {
  background: linear-gradient(100deg, var(--accent-soft), color-mix(in srgb, var(--accent-soft) 32%, transparent));
}
.room-row.selected::before {
  content: "";
  position: absolute;
  inset: 0 auto auto 5px;
  width: 5px;
  height: 14px;
  background: var(--accent);
  clip-path: polygon(0 0, 100% 0, 100% 100%, 50% 77%, 0 100%);
}
.room-row.closed {
  opacity: 0.78;
}
.room-row-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.room-row-title {
  font-size: 13px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.room-count,
.room-state-tag {
  flex: none;
  font-size: 10.5px;
  color: var(--muted);
}
.room-state-tag {
  padding: 0 5px;
  border: 1px solid var(--line);
  border-radius: 999px;
}
.room-row-sub {
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sidebar-foot {
  display: grid;
  gap: 2px;
  margin: 0 10px 10px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}
.foot-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.foot-btn:hover:not(:disabled),
.foot-btn.active {
  background: var(--accent-soft);
  color: var(--text);
}
.foot-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.rooms-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.empty-canvas {
  flex: 1;
  display: grid;
  place-items: center;
  padding: 24px;
}
.empty-card {
  max-width: 400px;
  text-align: center;
  padding: 24px 26px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: color-mix(in srgb, var(--surface) 76%, transparent);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.empty-card h3 {
  margin: 0;
  font-size: 16px;
}
.empty-card p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--muted);
}
.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 4px;
}
.pill-btn {
  padding: 6px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 9px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.pill-btn.primary {
  border-color: color-mix(in srgb, var(--accent) 55%, var(--line-strong));
  background: var(--accent-soft);
  font-weight: 550;
}
.pill-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.room-stage {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.room-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px clamp(12px, 2vw, 28px);
  border-bottom: 1px solid var(--line);
}
.room-head-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.room-head-main h2 {
  margin: 0;
  font-family: var(--desk-serif);
  font-size: 18px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.room-seal {
  flex: none;
  display: grid;
  place-items: center;
  width: 30px;
  height: 32px;
  border-radius: 6px 6px 10px 4px;
  color: var(--accent);
  background: color-mix(in srgb, var(--accent-soft) 80%, transparent);
}
.head-pill {
  flex: none;
  padding: 1px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
  color: var(--muted);
}
.head-pill.warn {
  color: var(--warning);
}
.head-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.head-btn:hover {
  background: var(--accent-soft);
  color: var(--text);
}
.announcement-bar {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 7px 18px;
  border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, var(--accent-soft) 50%, transparent);
  font-size: 12px;
}
.ann-label {
  flex: none;
  font-weight: 600;
  color: var(--accent);
}
.ann-text {
  color: var(--text);
  line-height: 1.5;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.stage-banner {
  margin: 0;
  padding: 6px 18px;
  font-size: 12px;
  color: var(--muted);
  border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, var(--surface) 78%, transparent);
}
.stage-banner.error {
  color: var(--danger);
}

.message-stream {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 12px clamp(12px, 2vw, 28px);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.stream-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}
.system-event {
  align-self: center;
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 64%, transparent);
  font-size: 11.5px;
  color: var(--muted);
}
.system-event time {
  font-size: 10.5px;
  opacity: 0.8;
}
.msg-bubble {
  align-self: flex-start;
  flex: none;
  width: fit-content;
  min-width: 0;
  max-width: min(38rem, 88%);
  padding: 6px 11px;
  border: 1px solid color-mix(in srgb, var(--line) 65%, transparent);
  border-radius: 4px 12px 12px;
  background: color-mix(in srgb, var(--surface) 78%, transparent);
  box-shadow: 0 1px 3px color-mix(in srgb, var(--shadow) 36%, transparent);
}
.msg-bubble.mine {
  align-self: flex-end;
  border-radius: 12px 4px 12px 12px;
  border-color: color-mix(in srgb, var(--accent) 34%, var(--line));
  background: color-mix(in srgb, var(--accent-soft) 72%, var(--surface));
}
.msg-bubble.character {
  border-color: color-mix(in srgb, var(--accent) 24%, var(--line));
}
.msg-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 2px;
  font-size: 12px;
}
.msg-sender {
  font-weight: 600;
}
.character .msg-sender { color: color-mix(in srgb, var(--accent) 67%, var(--text)); }
.msg-time {
  font-size: 11px;
  color: var(--muted);
}
.msg-reply-btn {
  margin-left: auto;
  border: 0;
  padding: 0 4px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.msg-reply-btn:hover {
  color: var(--accent);
}
.reply-quote {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 3px;
  padding: 1px 6px;
  border-left: 2px solid var(--accent);
  border-radius: 4px;
  background: color-mix(in srgb, var(--bg) 55%, transparent);
  font-size: 11.5px;
  color: var(--muted);
}
.msg-body {
  font-size: 13.5px;
  line-height: 1.65;
}
.reply-quote > :first-child { flex: none; }
.reply-quote > :nth-child(2) { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.msg-body :deep(.rich-text p) { line-height: 1.6; }
.msg-mentions {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 6px;
}
.mention-tag {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
}
.msg-artifacts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 7px;
}
.artifact-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.artifact-pill:hover {
  background: var(--accent-soft);
}

.wake-status-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 18px;
  border-top: 1px solid var(--line);
  font-size: 12px;
  color: var(--muted);
  background: color-mix(in srgb, var(--surface) 68%, transparent);
}
.wake-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
  animation: wake-pulse 1.8s ease-in-out infinite;
}
@keyframes wake-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}

.room-composer {
  position: relative;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 4px clamp(8px, 1.5vw, 20px) 10px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: color-mix(in srgb, var(--surface) 90%, transparent);
  box-shadow: 0 2px 8px var(--shadow);
}
.room-composer:focus-within { border-color: var(--accent-line); }
.composer-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--text);
}
.chip.accent {
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
}
.chip button {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.room-composer textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 3px 4px;
  border: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 13.5px;
  resize: none;
  min-height: 38px;
}
.room-composer textarea:focus {
  outline: none;
  border-color: var(--accent);
}
.composer-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.quick-mentions {
  display: flex;
  flex: 1 1 7rem;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: thin;
  gap: 5px;
}
.quick-chip {
  white-space: nowrap;
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.quick-chip:hover,
.quick-chip.active {
  border-color: color-mix(in srgb, var(--accent) 50%, var(--line));
  background: var(--accent-soft);
  color: var(--text);
}
.toolbar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.tool-btn {
  padding: 5px 11px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.tool-btn:hover,
.tool-btn.active,
.wake-policy[aria-pressed="true"] {
  background: var(--accent-soft);
}
.send-btn {
  padding: 5px 14px;
  border: 1px solid color-mix(in srgb, var(--accent) 55%, var(--line-strong));
  border-radius: 8px;
  background: var(--accent);
  color: var(--on-accent);
  font: inherit;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
}
.send-btn:disabled {
  opacity: 0.45;
  cursor: default;
}
.closed-bar {
  padding: 12px 18px;
  border-top: 1px solid var(--line);
  text-align: center;
  font-size: 12.5px;
  color: var(--muted);
}

.mention-popover {
  position: absolute;
  left: 18px;
  bottom: calc(100% + 6px);
  z-index: 30;
  min-width: 220px;
  max-width: 320px;
  max-height: 200px;
  overflow: auto;
  padding: 5px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: var(--surface);
  box-shadow: 0 8px 26px var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.mention-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.mention-option:hover,
.mention-option.active {
  background: var(--accent-soft);
}
.mention-model {
  font-size: 10.5px;
  color: var(--muted);
}

.wake-popover {
  position: absolute;
  right: 18px;
  bottom: calc(100% + 6px);
  z-index: 32;
  width: min(340px, 88vw);
  padding: 12px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 12px;
  background: var(--surface);
  box-shadow: 0 10px 30px var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.wake-pop-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}
.order-tabs {
  display: inline-flex;
  gap: 4px;
}
.order-tab {
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.order-tab.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--text);
}
.wake-member-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 150px;
  overflow: auto;
}
.wake-order-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 7px;
  border-radius: 7px;
  background: color-mix(in srgb, var(--bg) 68%, transparent);
  font-size: 12px;
}
.order-num {
  width: 18px;
  color: var(--muted);
}
.order-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.order-move {
  border: 1px solid var(--line);
  border-radius: 5px;
  padding: 0 5px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.wake-unpicked {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}
.wake-note-input {
  width: 100%;
  box-sizing: border-box;
  padding: 6px 9px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 12px;
}
.wake-pop-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}

@media (max-width: 760px) {
  .rooms-shell > .members-drawer {
    position: absolute;
    inset: 0 0 0 auto;
    z-index: 2;
    max-width: 90%;
    background: var(--surface);
  }
  .rooms-shell {
    flex-direction: column;
  }
  .rooms-sidebar {
    width: 100%;
    max-height: 190px;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
}
</style>
