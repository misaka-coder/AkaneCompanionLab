<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  hasRoomPermission,
  memberRoleLabel,
  memberStatusLabel,
  participantKindLabel,
  type ParticipantItem,
  type RoomCard,
  type RoomMember,
} from "./types";
import Icon from "../ui/WorkbenchIcon.vue";

const props = defineProps<{
  room: RoomCard;
  members: RoomMember[];
  participants: ParticipantItem[];
  busy: boolean;
}>();

const emit = defineEmits<{
  close: [];
  invite: [participantRefs: string[]];
  remove: [membershipId: string];
  updateAnnouncement: [announcement: string];
  archive: [];
  dissolve: [];
  openSession: [participantRef: string];
}>();

const editingAnnouncement = ref(false);
const announcementDraft = ref("");
const inviteOpen = ref(false);
const inviteSelected = ref<string[]>([]);
const confirmingRemoveId = ref("");
const confirmingLifecycle = ref<"" | "archive" | "dissolve">("");

watch(
  () => props.room.room_id,
  () => {
    editingAnnouncement.value = false;
    inviteOpen.value = false;
    inviteSelected.value = [];
    confirmingRemoveId.value = "";
    confirmingLifecycle.value = "";
  },
);

const activeMembers = computed(() => props.members.filter((m) => m.left_seq === null));
const isRoomActive = computed(() => props.room.status === "active");
const canInvite = computed(() => isRoomActive.value && hasRoomPermission(props.room, "invite"));
const canRemove = computed(() => isRoomActive.value && hasRoomPermission(props.room, "remove"));
const canAnnounce = computed(() => isRoomActive.value && hasRoomPermission(props.room, "set_announcement"));
const canArchive = computed(() => isRoomActive.value && hasRoomPermission(props.room, "archive"));
const canDissolve = computed(() => isRoomActive.value && hasRoomPermission(props.room, "dissolve"));

const invitableParticipants = computed(() => {
  const activeSet = new Set(activeMembers.value.map((m) => m.participant_ref));
  return props.participants.filter((p) => p.kind !== "human" && !activeSet.has(p.participant_ref));
});

function startAnnouncementEdit() {
  announcementDraft.value = props.room.announcement || "";
  editingAnnouncement.value = true;
}

function saveAnnouncement() {
  editingAnnouncement.value = false;
  emit("updateAnnouncement", announcementDraft.value.trim());
}

function toggleInvitePick(refId: string) {
  if (inviteSelected.value.includes(refId)) {
    inviteSelected.value = inviteSelected.value.filter((item) => item !== refId);
  } else {
    inviteSelected.value = [...inviteSelected.value, refId];
  }
}

function submitInvite() {
  if (!inviteSelected.value.length || props.busy) return;
  const picks = [...inviteSelected.value];
  inviteSelected.value = [];
  inviteOpen.value = false;
  emit("invite", picks);
}

function confirmRemove(membershipId: string) {
  confirmingRemoveId.value = "";
  emit("remove", membershipId);
}

function confirmLifecycleAction() {
  const action = confirmingLifecycle.value;
  confirmingLifecycle.value = "";
  if (action === "archive") emit("archive");
  else if (action === "dissolve") emit("dissolve");
}
</script>

<template>
  <aside class="members-drawer" aria-label="房间成员与设置">
    <header class="drawer-head">
      <h4>房间信息</h4>
      <button type="button" class="drawer-close" aria-label="收起成员抽屉" @click="emit('close')">
        <Icon name="close" :size="15" />
      </button>
    </header>

    <div class="drawer-scroll">
      <!-- 群公告 -->
      <section class="drawer-section">
        <div class="section-head">
          <span>群公告</span>
          <button
            v-if="canAnnounce && !editingAnnouncement"
            type="button"
            class="link-btn"
            :disabled="busy"
            @click="startAnnouncementEdit"
          >
            编辑
          </button>
        </div>
        <div v-if="editingAnnouncement" class="announcement-editor">
          <textarea
            v-model="announcementDraft"
            rows="3"
            maxlength="2000"
            placeholder="填写群公告或房间规则（留空可清空公告）"
            :disabled="busy"
          />
          <div class="editor-actions">
            <button type="button" class="mini-btn" :disabled="busy" @click="editingAnnouncement = false">取消</button>
            <button type="button" class="mini-btn primary" :disabled="busy" @click="saveAnnouncement">保存公告</button>
          </div>
        </div>
        <p v-else class="announcement-text">
          {{ room.announcement || "暂无公告，点击编辑可设置房间背景或规则。" }}
        </p>
      </section>

      <!-- 成员列表 -->
      <section class="drawer-section">
        <div class="section-head">
          <span>在群成员（{{ activeMembers.length }}）</span>
          <button
            v-if="canInvite"
            type="button"
            class="link-btn"
            :disabled="busy"
            @click="inviteOpen = !inviteOpen"
          >
            {{ inviteOpen ? "收起" : "+ 拉入会话" }}
          </button>
        </div>

        <div v-if="inviteOpen && canInvite" class="invite-box">
          <label
            v-for="item in invitableParticipants"
            :key="item.participant_ref"
            class="invite-option"
          >
            <input
              type="checkbox"
              :checked="inviteSelected.includes(item.participant_ref)"
              :disabled="busy"
              @change="toggleInvitePick(item.participant_ref)"
            />
            <span class="invite-name">{{ item.display_name }}</span>
            <span v-if="item.model" class="model-tag">{{ item.model }}</span>
          </label>
          <p v-if="!invitableParticipants.length" class="empty-sub">全部可选会话都已在群中。</p>
          <div v-else class="editor-actions">
            <button type="button" class="mini-btn" :disabled="busy" @click="inviteOpen = false">取消</button>
            <button
              type="button"
              class="mini-btn primary"
              :disabled="busy || !inviteSelected.length"
              @click="submitInvite"
            >
              拉入（{{ inviteSelected.length }}）
            </button>
          </div>
        </div>

        <ul class="member-list">
          <li v-for="member in activeMembers" :key="member.membership_id" class="member-item">
            <div class="member-top">
              <span class="member-name" :title="member.display_name">{{ member.display_name }}</span>
              <span class="role-pill" :data-role="member.role">{{ memberRoleLabel(member.role) }}</span>
            </div>
            <div class="member-meta">
              <span>{{ participantKindLabel(member.kind) }}</span>
              <span v-if="member.model" class="model-tag">{{ member.model }}</span>
              <span v-if="memberStatusLabel(member.status)" class="status-pill" :data-status="member.status">
                {{ memberStatusLabel(member.status) }}
              </span>
            </div>
            <div v-if="member.kind !== 'human'" class="member-actions">
              <button
                type="button"
                class="mini-link"
                @click="emit('openSession', member.participant_ref)"
              >
                进入会话
              </button>
              <template v-if="canRemove && member.role !== 'owner'">
                <template v-if="confirmingRemoveId === member.membership_id">
                  <button type="button" class="mini-link danger" :disabled="busy" @click="confirmRemove(member.membership_id)">
                    确认移出
                  </button>
                  <button type="button" class="mini-link" :disabled="busy" @click="confirmingRemoveId = ''">
                    取消
                  </button>
                </template>
                <button
                  v-else
                  type="button"
                  class="mini-link"
                  :disabled="busy"
                  @click="confirmingRemoveId = member.membership_id"
                >
                  移出群聊
                </button>
              </template>
            </div>
          </li>
        </ul>
      </section>

      <!-- 房间生命周期操作 -->
      <section v-if="canArchive || canDissolve" class="drawer-section lifecycle-section">
        <div class="section-head">
          <span>房间管理</span>
        </div>
        <div v-if="confirmingLifecycle" class="confirm-box" role="group">
          <p class="confirm-msg">
            {{
              confirmingLifecycle === "archive"
                ? "归档后本群变为只读回忆，成员将停止接收新消息。确认归档？"
                : "解散后本群永久关闭，所有成员将收到解散通知且无法恢复。确认解散？"
            }}
          </p>
          <div class="editor-actions">
            <button type="button" class="mini-btn" :disabled="busy" @click="confirmingLifecycle = ''">取消</button>
            <button
              type="button"
              class="mini-btn"
              :class="confirmingLifecycle === 'dissolve' ? 'danger' : 'primary'"
              :disabled="busy"
              @click="confirmLifecycleAction"
            >
              {{ confirmingLifecycle === "archive" ? "确认归档" : "确认解散" }}
            </button>
          </div>
        </div>
        <div v-else class="lifecycle-buttons">
          <button v-if="canArchive" type="button" class="mini-btn" :disabled="busy" @click="confirmingLifecycle = 'archive'">
            归档为只读
          </button>
          <button v-if="canDissolve" type="button" class="mini-btn danger" :disabled="busy" @click="confirmingLifecycle = 'dissolve'">
            解散群聊
          </button>
        </div>
      </section>
    </div>
  </aside>
</template>

<style scoped>
.members-drawer {
  width: 268px;
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-left: 1px solid var(--line);
  background: color-mix(in srgb, var(--surface) 78%, transparent);
}
.drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-bottom: 1px solid var(--line);
}
.drawer-head h4 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}
.drawer-close {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.drawer-close:hover {
  background: var(--accent-soft);
  color: var(--text);
}
.drawer-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 14px 18px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.drawer-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
}
.link-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.announcement-text {
  margin: 0;
  padding: 9px 10px;
  border-radius: 9px;
  background: color-mix(in srgb, var(--bg) 68%, transparent);
  border: 1px solid var(--line);
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-word;
}
.announcement-editor textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 12px;
  resize: vertical;
}
.editor-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 6px;
}
.invite-box {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 8px;
  border: 1px solid var(--line-strong);
  border-radius: 9px;
  background: color-mix(in srgb, var(--bg) 75%, transparent);
}
.invite-option {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  cursor: pointer;
}
.invite-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.empty-sub {
  margin: 0;
  font-size: 11.5px;
  color: var(--muted);
}
.member-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.member-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: color-mix(in srgb, var(--bg) 55%, transparent);
}
.member-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.member-name {
  font-size: 12.5px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.role-pill {
  flex: none;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  background: var(--accent-soft);
  color: var(--text);
}
.role-pill[data-role="member"] {
  background: transparent;
  border: 1px solid var(--line);
  color: var(--muted);
}
.member-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--muted);
}
.model-tag {
  padding: 0 5px;
  border-radius: 999px;
  border: 1px solid var(--line);
  font-size: 10px;
  color: var(--muted);
}
.status-pill[data-status="running"],
.status-pill[data-status="queued"] {
  color: var(--blue, var(--accent));
}
.member-actions {
  display: flex;
  gap: 10px;
  padding-top: 2px;
}
.mini-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.mini-link:hover {
  color: var(--text);
}
.mini-link.danger {
  color: var(--danger);
}
.lifecycle-section {
  padding-top: 8px;
  border-top: 1px solid var(--line);
}
.lifecycle-buttons {
  display: flex;
  gap: 8px;
}
.confirm-box {
  padding: 9px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 9px;
  background: var(--bg);
}
.confirm-msg {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text);
}
.mini-btn {
  flex: 1;
  padding: 5px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 7px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.mini-btn.primary {
  border-color: color-mix(in srgb, var(--accent) 55%, var(--line-strong));
  background: var(--accent-soft);
}
.mini-btn.danger {
  border-color: color-mix(in srgb, var(--danger) 48%, var(--line-strong));
  color: var(--danger);
}
.mini-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
