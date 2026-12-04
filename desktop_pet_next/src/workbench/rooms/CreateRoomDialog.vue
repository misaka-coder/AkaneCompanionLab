<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import {
  describeCollaborationError,
  memberStatusLabel,
  participantKindLabel,
  type ParticipantItem,
} from "./types";
import Icon from "../ui/WorkbenchIcon.vue";

const props = defineProps<{
  open: boolean;
  participants: ParticipantItem[];
  busy: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: { title: string; announcement: string; participants: string[] }];
}>();

const title = ref("");
const announcement = ref("");
const search = ref("");
const selectedRefs = ref<string[]>([]);
const titleInput = ref<HTMLInputElement | null>(null);

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return;
    title.value = "";
    announcement.value = "";
    search.value = "";
    selectedRefs.value = [];
    await nextTick();
    titleInput.value?.focus();
  },
);

const filteredParticipants = computed(() => {
  const q = search.value.trim().toLowerCase();
  return props.participants.filter((item) => {
    if (item.kind === "human") return false;
    if (!q) return true;
    return (
      item.display_name.toLowerCase().includes(q) ||
      item.model.toLowerCase().includes(q) ||
      item.participant_ref.toLowerCase().includes(q)
    );
  });
});

function toggleParticipant(refId: string) {
  if (selectedRefs.value.includes(refId)) {
    selectedRefs.value = selectedRefs.value.filter((item) => item !== refId);
  } else {
    selectedRefs.value = [...selectedRefs.value, refId];
  }
}

function handleSubmit() {
  const trimmedTitle = title.value.trim();
  if (!trimmedTitle || props.busy) return;
  emit("submit", {
    title: trimmedTitle,
    announcement: announcement.value.trim(),
    participants: [...selectedRefs.value],
  });
}
</script>

<template>
  <div v-if="open" class="modal-backdrop" role="presentation" @click.self="emit('close')">
    <section class="modal-card" role="dialog" aria-modal="true" aria-labelledby="create-room-title">
      <header class="modal-head">
        <div>
          <h3 id="create-room-title">新建协作群聊</h3>
          <p class="modal-sub">拉入角色或工作会话一起讨论、分工，或开一局多人游戏。</p>
        </div>
        <button type="button" class="icon-close" aria-label="关闭" @click="emit('close')">
          <Icon name="close" :size="16" />
        </button>
      </header>

      <form class="modal-body" @submit.prevent="handleSubmit">
        <label class="field">
          <span>群聊名称</span>
          <input
            ref="titleInput"
            v-model="title"
            type="text"
            maxlength="80"
            placeholder="例如：架构讨论群 / 6人狼人杀大厅"
            :disabled="busy"
            required
          />
        </label>

        <label class="field">
          <span>群公告 / 房间规则（可选）</span>
          <textarea
            v-model="announcement"
            rows="2"
            maxlength="2000"
            placeholder="例如：公共进度发这里，细节排查走私聊；或写明本局跑团/狼人杀规则"
            :disabled="busy"
          />
        </label>

        <div class="field">
          <div class="field-head">
            <span>选择成员（已选 {{ selectedRefs.length }}）</span>
            <input
              v-model="search"
              type="search"
              class="member-search"
              placeholder="筛选名称或模型…"
              :disabled="busy"
            />
          </div>
          <div class="member-checklist">
            <label
              v-for="item in filteredParticipants"
              :key="item.participant_ref"
              class="member-option"
              :class="{ checked: selectedRefs.includes(item.participant_ref) }"
            >
              <input
                type="checkbox"
                :checked="selectedRefs.includes(item.participant_ref)"
                :disabled="busy"
                @change="toggleParticipant(item.participant_ref)"
              />
              <span class="option-main">
                <span class="option-name">{{ item.display_name }}</span>
                <span class="option-meta">
                  <span>{{ participantKindLabel(item.kind) }}</span>
                  <span v-if="item.model" class="model-pill">{{ item.model }}</span>
                  <span v-if="memberStatusLabel(item.status)" class="status-text">{{ memberStatusLabel(item.status) }}</span>
                </span>
              </span>
            </label>
            <p v-if="!filteredParticipants.length" class="empty-tip">
              {{ participants.length ? "没有匹配的会话成员。" : "当前暂无可拉入的会话，也可以先建空群稍后再拉人。" }}
            </p>
          </div>
        </div>

        <p v-if="error" class="form-error" role="alert">{{ describeCollaborationError(error) }}</p>

        <footer class="modal-actions">
          <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
          <button type="submit" class="btn primary" :disabled="busy || !title.trim()">
            {{ busy ? "正在创建…" : "创建群聊" }}
          </button>
        </footer>
      </form>
    </section>
  </div>
</template>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  padding: 18px;
  background: color-mix(in srgb, #000 32%, transparent);
  backdrop-filter: blur(4px);
}
.modal-card {
  width: min(500px, 94vw);
  max-height: min(680px, 90vh);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line-strong);
  border-radius: 14px;
  background: var(--surface);
  color: var(--text);
  box-shadow: 0 18px 48px var(--shadow);
  overflow: hidden;
}
.modal-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--line);
}
.modal-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}
.modal-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}
.icon-close {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.icon-close:hover {
  background: var(--accent-soft);
  color: var(--text);
}
.modal-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 18px 16px;
  overflow: auto;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text);
}
.field > span {
  font-weight: 500;
}
.field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-weight: 500;
}
input[type="text"],
input[type="search"],
textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 9px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 13px;
}
textarea {
  resize: vertical;
  min-height: 54px;
}
input:focus,
textarea:focus {
  outline: none;
  border-color: var(--accent);
}
.member-search {
  width: 170px !important;
  padding: 4px 8px !important;
  font-size: 12px !important;
}
.member-checklist {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 210px;
  overflow: auto;
  padding: 6px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--bg) 65%, transparent);
}
.member-option {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 9px;
  border-radius: 8px;
  cursor: pointer;
}
.member-option:hover,
.member-option.checked {
  background: var(--accent-soft);
}
.option-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}
.option-name {
  font-size: 13px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.option-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--muted);
}
.model-pill {
  padding: 0 6px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--surface);
  font-size: 10.5px;
}
.status-text {
  color: var(--accent);
}
.empty-tip {
  margin: 0;
  padding: 14px 8px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}
.form-error {
  margin: 0;
  font-size: 12px;
  color: var(--danger);
}
.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--line);
}
.btn {
  padding: 6px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.btn.primary {
  border-color: color-mix(in srgb, var(--accent) 55%, var(--line-strong));
  background: var(--accent-soft);
  font-weight: 550;
}
.btn:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
