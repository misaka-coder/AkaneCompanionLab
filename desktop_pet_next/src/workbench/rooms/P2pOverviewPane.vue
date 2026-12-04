<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  describeCollaborationError,
  formatRoomTime,
  isAbortError,
  p2pStateLabel,
  type CollaborationApi,
  type P2pMessage,
  type P2pThread,
  type ParticipantItem,
} from "./types";
import RichText from "../ui/RichText.vue";

const props = defineProps<{
  api: CollaborationApi;
  participants: ParticipantItem[];
  scopeKey: string;
}>();

const emit = defineEmits<{
  openSession: [participantRef: string];
}>();

const threads = ref<P2pThread[]>([]);
const selectedThreadRef = ref<string>("");
const messages = ref<P2pMessage[]>([]);
const detailByRef = ref<Record<string, P2pMessage>>({});
const expandedRef = ref<string>("");
const loadingThreads = ref(false);
const loadingMessages = ref(false);
const loadingDetailRef = ref<string>("");
const error = ref("");

let threadController: AbortController | null = null;
let msgController: AbortController | null = null;
let detailController: AbortController | null = null;
let threadSeq = 0;
let msgSeq = 0;

const nameByRef = computed(() => {
  const map = new Map<string, string>();
  map.set("human", "我");
  for (const item of props.participants) {
    map.set(item.participant_ref, item.display_name);
  }
  return map;
});

function partyName(refId: string): string {
  return nameByRef.value.get(refId) || (refId === "parent_model" ? "角色会话" : refId);
}

async function loadThreads() {
  threadController?.abort();
  const controller = new AbortController();
  threadController = controller;
  const seq = ++threadSeq;
  loadingThreads.value = true;
  error.value = "";
  try {
    const res = await props.api.p2pThreads({ limit: 50 }, controller.signal);
    if (seq !== threadSeq) return;
    threads.value = res.threads ?? [];
    if (selectedThreadRef.value && !threads.value.some((t) => t.thread_ref === selectedThreadRef.value)) {
      selectedThreadRef.value = "";
    }
  } catch (err) {
    if (isAbortError(err) || seq !== threadSeq) return;
    error.value = describeCollaborationError(err, "无法加载私聊往来线索。");
  } finally {
    if (seq === threadSeq) loadingThreads.value = false;
  }
}

async function loadMessages() {
  msgController?.abort();
  const controller = new AbortController();
  msgController = controller;
  const seq = ++msgSeq;
  loadingMessages.value = true;
  error.value = "";
  try {
    const res = await props.api.p2pMessages(
      {
        ...(selectedThreadRef.value ? { thread_ref: selectedThreadRef.value } : {}),
        limit: 50,
      },
      controller.signal,
    );
    if (seq !== msgSeq) return;
    messages.value = res.messages ?? [];
  } catch (err) {
    if (isAbortError(err) || seq !== msgSeq) return;
    error.value = describeCollaborationError(err, "无法加载私聊消息列表。");
  } finally {
    if (seq === msgSeq) loadingMessages.value = false;
  }
}

async function toggleDetail(msg: P2pMessage) {
  if (expandedRef.value === msg.message_ref) {
    expandedRef.value = "";
    return;
  }
  expandedRef.value = msg.message_ref;
  if (msg.disposition === "memory_only") return;
  detailController?.abort();
  const controller = new AbortController();
  detailController = controller;
  loadingDetailRef.value = msg.message_ref;
  try {
    const res = await props.api.p2pMessage(msg.message_ref, controller.signal);
    if (res.message) {
      detailByRef.value = { ...detailByRef.value, [msg.message_ref]: res.message };
    }
  } catch (err) {
    if (!isAbortError(err)) {
      // Keep indexed snapshot visible even if detail refresh fails.
    }
  } finally {
    if (loadingDetailRef.value === msg.message_ref) loadingDetailRef.value = "";
  }
}

function resolvedMessage(msg: P2pMessage): P2pMessage {
  return detailByRef.value[msg.message_ref] ?? msg;
}

function selectThread(refId: string) {
  selectedThreadRef.value = refId;
  expandedRef.value = "";
  void loadMessages();
}

function refreshAll() {
  void loadThreads();
  void loadMessages();
}

watch(
  () => props.scopeKey,
  () => {
    selectedThreadRef.value = "";
    expandedRef.value = "";
    detailByRef.value = {};
    refreshAll();
  },
);

onMounted(refreshAll);
onBeforeUnmount(() => {
  threadController?.abort();
  msgController?.abort();
  detailController?.abort();
});
</script>

<template>
  <section class="p2p-pane" aria-label="点对点私聊往来总览">
    <header class="p2p-header">
      <div class="p2p-titles">
        <h3>私聊往来总览（P2P）</h3>
        <span class="p2p-sub">只读聚合当前作用域内 Agent 之间的 `agent_message` 派单、回复与静默备忘。</span>
      </div>
      <button type="button" class="refresh-btn" :disabled="loadingThreads || loadingMessages" @click="refreshAll">
        刷新
      </button>
    </header>

    <div class="p2p-filters" role="tablist" aria-label="按双方对话筛选">
      <button
        type="button"
        class="thread-chip"
        :class="{ active: !selectedThreadRef }"
        @click="selectThread('')"
      >
        全部往来
      </button>
      <button
        v-for="thread in threads"
        :key="thread.thread_ref"
        type="button"
        class="thread-chip"
        :class="{ active: selectedThreadRef === thread.thread_ref }"
        @click="selectThread(thread.thread_ref)"
      >
        <span>{{ partyName(thread.lo_party) }} ↔ {{ partyName(thread.hi_party) }}</span>
        <small>{{ thread.message_count }}</small>
      </button>
    </div>

    <p v-if="error" class="p2p-error" role="alert">{{ error }}</p>

    <div class="p2p-stream">
      <p v-if="loadingMessages && !messages.length" class="p2p-empty">正在读取私聊往来…</p>
      <p v-else-if="!messages.length" class="p2p-empty">
        当前还没有记录到 Agent 间的点对点私聊消息。
      </p>

      <article
        v-for="raw in messages"
        :key="raw.message_ref"
        class="p2p-card"
        :class="{ expanded: expandedRef === raw.message_ref }"
      >
        <header class="card-head">
          <div class="card-route">
            <button type="button" class="party-link" @click="emit('openSession', raw.sender_key)">
              {{ raw.sender_label_at_send || partyName(raw.sender_key) }}
            </button>
            <span class="arrow" aria-hidden="true">{{ raw.reply_to ? "↩" : "→" }}</span>
            <button type="button" class="party-link" @click="emit('openSession', raw.recipient_key)">
              {{ raw.recipient_label_at_send || partyName(raw.recipient_key) }}
            </button>
          </div>
          <div class="card-badges">
            <span class="state-badge" :data-disposition="raw.disposition">
              {{ p2pStateLabel(resolvedMessage(raw).state, raw.disposition) }}
            </span>
            <span v-if="raw.accepted_at" class="time-text">{{ formatRoomTime(raw.accepted_at) }}</span>
            <button type="button" class="detail-btn" @click="toggleDetail(raw)">
              {{ expandedRef === raw.message_ref ? "收起" : "详情" }}
            </button>
          </div>
        </header>

        <div class="card-body">
          <RichText :text="resolvedMessage(raw).body || '(空消息)'" />
        </div>

        <footer v-if="expandedRef === raw.message_ref" class="card-detail">
          <span v-if="loadingDetailRef === raw.message_ref">正在核对最新运行状态…</span>
          <template v-else>
            <span>消息 ID：<code>{{ raw.message_ref }}</code></span>
            <span v-if="raw.reply_to">回复：<code>{{ raw.reply_to }}</code></span>
            <span v-if="resolvedMessage(raw).job_status">运行态：{{ resolvedMessage(raw).job_status }}</span>
            <span v-if="resolvedMessage(raw).in_history === true">已写入对方历史</span>
            <span v-else-if="resolvedMessage(raw).state_source === 'indexed'">索引快照</span>
          </template>
        </footer>
      </article>
    </div>
  </section>
</template>

<style scoped>
.p2p-pane {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.p2p-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 20px 10px;
  border-bottom: 1px solid var(--line);
}
.p2p-titles h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}
.p2p-sub {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  color: var(--muted);
}
.refresh-btn {
  padding: 5px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.refresh-btn:hover {
  background: var(--accent-soft);
}
.p2p-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 20px;
  border-bottom: 1px solid var(--line);
}
.thread-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.thread-chip:hover,
.thread-chip.active {
  border-color: color-mix(in srgb, var(--accent) 55%, var(--line));
  background: var(--accent-soft);
  color: var(--text);
}
.thread-chip small {
  font-size: 10.5px;
  opacity: 0.8;
}
.p2p-error {
  margin: 10px 20px 0;
  font-size: 12.5px;
  color: var(--danger);
}
.p2p-stream {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.p2p-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}
.p2p-card {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: color-mix(in srgb, var(--surface) 76%, transparent);
}
.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.card-route {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 550;
}
.party-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.party-link:hover {
  color: var(--accent);
  text-decoration: underline;
}
.arrow {
  color: var(--muted);
}
.card-badges {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--muted);
}
.state-badge {
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--line);
  font-size: 11px;
}
.state-badge[data-disposition="memory_only"] {
  background: var(--accent-soft);
  color: var(--text);
}
.detail-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.card-body {
  font-size: 13px;
  line-height: 1.6;
}
.card-detail {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 11px;
  color: var(--muted);
}
.card-detail code {
  font-family: var(--font-mono, monospace);
}
</style>
