<!--
  记忆页：私聊里的事能不能带进群，以及哪些群在接收。
  方向是单向的私聊 → 群；桌宠与私聊共用记忆是另一件事，也是镜像的前置条件。
  两个需要重启的开关放在最前，因为它们决定下面列表的意义。
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import type { SettingsData } from "../data";
import type { SettingsIdentity } from "../capabilities";
import {
  readMemorySettings,
  saveMemoryGroup,
  saveMemorySwitch,
  describeBackendRestartFailure,
  isBackendRestartAvailable,
  type BackendRestartPort,
  type MemoryContextProfilesView,
  type MemoryGroup,
  type MemoryView,
} from "../memory";
import MemoryContextProfilesSection from "./MemoryContextProfilesSection.vue";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  identity?: SettingsIdentity;
  /** Optional native managed-launcher restart; absent keeps restart manual. */
  restartPort?: BackendRestartPort;
}>();

const view = ref<MemoryView | null>(null);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const busyKey = ref("");
const restartAvailable = ref<boolean | null>(null);
const restartReason = ref("");
const restarting = ref(false);
const showOff = ref(false);

const ready = computed(() => props.connected && props.data !== null);
const live = computed(() => (view.value?.available ? view.value : null));
const receiving = computed(() => (live.value?.groups ?? []).filter((group) => group.enabled));
const notReceiving = computed(() => (live.value?.groups ?? []).filter((group) => !group.enabled));
const switchPendingRestart = computed(() => (live.value?.switches ?? []).some((item) => item.pendingRestart));
const profilePendingRestart = computed(() => Boolean(live.value?.contextProfiles?.pendingRestart));
const pendingRestart = computed(() => switchPendingRestart.value || profilePendingRestart.value);

let loadSeq = 0;

async function load(fresh = false) {
  if (!props.data) return;
  const seq = ++loadSeq;
  loading.value = true;
  error.value = "";
  try {
    const nextView = await readMemorySettings(props.data, props.identity, { fresh });
    if (seq !== loadSeq) return;
    view.value = nextView;
    if (!nextView.available) error.value = nextView.message;
    await detectRestart();
  } catch (failure) {
    if (seq !== loadSeq) return;
    view.value = null;
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

async function detectRestart() {
  if (!props.restartPort) {
    restartAvailable.value = null;
    restartReason.value = "";
    return;
  }
  try {
    const reply = await props.restartPort.run("detect");
    restartAvailable.value = isBackendRestartAvailable(reply);
    restartReason.value = restartAvailable.value ? "" : describeBackendRestartFailure(reply);
  } catch (failure) {
    restartAvailable.value = false;
    restartReason.value = failure instanceof Error ? failure.message : String(failure ?? "");
  }
}

async function restartBackend() {
  if (!props.restartPort || restarting.value) return;
  restarting.value = true;
  error.value = "";
  notice.value = "正在等待当前对话与后台任务安全收尾并重启后端…";
  try {
    const reply = await props.restartPort.run("restart");
    if (reply && reply.ok === true && reply.status === "completed") {
      notice.value = "后端已重启并确认在线，记忆范围新设置已生效。";
      await load(true);
    } else {
      error.value = describeBackendRestartFailure(reply);
      notice.value = "";
    }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
    notice.value = "";
  } finally {
    restarting.value = false;
  }
}

async function toggleSwitch(key: string, next: boolean) {
  if (!props.data) return;
  busyKey.value = key;
  error.value = "";
  notice.value = "";
  try {
    const result = await saveMemorySwitch(props.data, key, next);
    notice.value = result.pendingRestart
      ? "已保存，需要重启后端才会生效。"
      : "已保存并立即生效。";
    await load();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    busyKey.value = "";
  }
}

async function toggleGroup(group: MemoryGroup) {
  if (!props.data) return;
  busyKey.value = group.groupId;
  error.value = "";
  notice.value = "";
  try {
    await saveMemoryGroup(props.data, group.groupId, !group.enabled, props.identity);
    notice.value = group.enabled
      ? `「${group.label}」不再接收私聊记忆。`
      : `「${group.label}」开始接收私聊记忆。`;
    await load();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    busyKey.value = "";
  }
}

function handleProfilesUpdated(payload: {
  pendingRestart: boolean;
  contextProfiles: MemoryContextProfilesView;
  notice: string;
}) {
  if (view.value) {
    view.value = {
      ...view.value,
      contextProfiles: payload.contextProfiles,
    };
  }
  error.value = "";
  notice.value = payload.notice;
  if (payload.pendingRestart) {
    void detectRestart();
  }
}

watch(
  () => [props.data, props.connected, props.identity?.characterPackId ?? ""] as const,
  ([nextData, nextConnected], [prevData, prevConnected, prevPack]) => {
    if (!nextData || !nextConnected) return;
    if (nextData !== prevData || !prevConnected || (props.identity?.characterPackId ?? "") !== prevPack) {
      void load();
    }
  },
);

onMounted(load);
</script>

<template>
  <div class="memory-page">
    <p v-if="!ready" class="state-block">未连接后端，记忆设置不可用。</p>

    <template v-else>
      <div class="summary" :data-tone="live?.tone ?? 'neutral'">
        <div class="summary-head">
          <h2>她记得住吗</h2>
          <button type="button" class="text-button" :disabled="loading" @click="load(true)">
            {{ loading ? "读取中…" : "重新读取" }}
          </button>
        </div>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="live?.tone ?? 'neutral'" aria-hidden="true"></span>
          <strong>{{ loading && !live ? "正在读取…" : live?.summary ?? "未知" }}</strong>
        </p>
        <p v-if="error" class="note error" role="alert">{{ error }}</p>
        <p v-else-if="notice" class="note">{{ notice }}</p>
        <div v-if="pendingRestart || restarting" class="restart-banner">
          <p class="note">
            有记忆设置已保存但还没生效——现在运行的是旧设置，重启后端后才会按新的来。
          </p>
          <div class="restart-bar">
            <button
              v-if="props.restartPort"
              type="button"
              class="text-button primary-action"
              :disabled="restarting || restartAvailable === false"
              @click="restartBackend"
            >
              {{ restarting ? "正在重启后端…" : "重启后端并应用" }}
            </button>
            <span v-if="!props.restartPort" class="note">当前宿主未接入一键重启，请通过本地启动入口重启后端。</span>
            <span v-else-if="restartAvailable === false && restartReason" class="note">{{ restartReason }}</span>
          </div>
        </div>
      </div>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>记忆范围</h2>
          <span class="block-meta">改动需重启后端</span>
        </header>
        <ul class="rows">
          <li v-for="item in live.switches" :key="item.key" class="list-row">
            <span class="list-main">{{ item.label }}</span>
            <span class="list-meta">{{ item.detail }}</span>
            <span v-if="item.pendingRestart" class="list-tag" data-tone="warn">待重启</span>
            <button
              type="button"
              class="toggle"
              role="switch"
              :aria-checked="item.on"
              :aria-label="item.label"
              :disabled="busyKey === item.key"
              :data-on="item.on"
              @click="toggleSwitch(item.key, !item.on)"
            >
              {{ item.on ? "开" : "关" }}
            </button>
          </li>
        </ul>
        <p v-if="live.mirrorNeedsShared" class="note" data-tone="warn">
          「私聊记忆带进群」还依赖「桌宠与私聊共用记忆」；后者关着的时候，前者即使打开也不会真的写进群。
        </p>
      </section>

      <MemoryContextProfilesSection
        v-if="live && live.contextProfiles && props.data"
        :data="props.data"
        :profiles="live.contextProfiles"
        @updated="handleProfilesUpdated"
      />

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>把私聊里的事带进群</h2>
          <span class="block-meta">{{ receiving.length }} 个群在接收</span>
        </header>
        <p class="note">
          方向是单向的：开启接收的群，她会把你们私聊里新发生的事记进去；没开的群，私聊的话不会流过去。
        </p>
        <ul v-if="receiving.length" class="rows">
          <li v-for="group in receiving" :key="group.groupId" class="list-row">
            <span class="list-main">{{ group.label }}</span>
            <span class="list-meta mono">{{ group.groupId }}</span>
            <span class="list-tag" data-tone="neutral">
              {{ group.hasMemory ? "群里已有记忆" : "群里还没有记忆" }}
            </span>
            <button
              type="button"
              class="toggle"
              role="switch"
              aria-checked="true"
              :aria-label="`让 ${group.label} 接收私聊记忆`"
              :disabled="busyKey === group.groupId"
              data-on
              @click="toggleGroup(group)"
            >
              开
            </button>
          </li>
        </ul>
        <p v-else class="service-line">还没有群在接收私聊记忆。</p>

        <button
          v-if="notReceiving.length"
          type="button"
          class="disclosure"
          :aria-expanded="showOff"
          @click="showOff = !showOff"
        >
          <span>{{ showOff ? "▾" : "▸" }} 未接收的 {{ notReceiving.length }} 个群</span>
          <span class="block-meta">私聊的话不会带进去</span>
        </button>
        <ul v-if="showOff" class="rows">
          <li v-for="group in notReceiving" :key="group.groupId" class="list-row">
            <span class="list-main">{{ group.label }}</span>
            <span class="list-meta mono">{{ group.groupId }}</span>
            <span class="list-tag" data-tone="neutral">
              {{ group.hasMemory ? "群里已有记忆" : "群里还没有记忆" }}
            </span>
            <button
              type="button"
              class="toggle"
              role="switch"
              aria-checked="false"
              :aria-label="`让 ${group.label} 接收私聊记忆`"
              :disabled="busyKey === group.groupId"
              @click="toggleGroup(group)"
            >
              关
            </button>
          </li>
        </ul>
          <p v-if="live.memoryWithoutMirror" class="note">
            有 {{ live.memoryWithoutMirror }} 个群她本来就有记忆，但没开接收——这些群知道群里的事，不知道你私聊里说过什么。
          </p>
          <p v-if="!live.groupNamesAvailable" class="note">
            群名暂时取不到（QQ 网关没应答），只显示群号；接收状态不受影响。
        </p>
      </section>
    </template>
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette keep showing through. */
.memory-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

.state-block {
  margin: 0;
  padding: 18px 20px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
  color: var(--flow-muted);
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.summary,
.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.summary-head,
.block-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}

.block-meta {
  color: var(--flow-muted);
  font-size: 13px;
}

.text-button,
.disclosure {
  padding: 0;
  border: 0;
  background: none;
  color: var(--flow-muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.disclosure {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  font-size: 14px;
  color: var(--text);
  text-align: left;
}

.text-button:disabled {
  cursor: default;
  opacity: 0.6;
}

.restart-banner {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--warn) 38%, var(--line));
  border-radius: 10px;
  background: color-mix(in srgb, var(--warn) 8%, var(--desk-row-bg, rgba(var(--panel-rgb), 0.58)));
}

.restart-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.text-button.primary-action {
  padding: 4px 12px;
  border: 1px solid rgba(var(--accent-rgb, 168, 132, 79), 0.55);
  border-radius: 8px;
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.16);
  color: var(--text);
  font-weight: 500;
}

.verdict {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 18px;
}

.verdict-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--flow-muted);
}

.verdict-dot[data-tone="ok"] {
  background: var(--ok);
}

.verdict-dot[data-tone="warn"] {
  background: var(--warn);
}

.verdict-dot[data-tone="err"] {
  background: var(--err);
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.error {
  color: var(--err);
}

.service-line {
  margin: 0;
  font-size: 14px;
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.list-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.list-main {
  flex: 0 0 auto;
  font-weight: 500;
}

.list-meta {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.mono {
  font-family: var(--font-mono, "Cascadia Code", monospace);
}

.list-tag {
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78));
  color: var(--flow-muted);
  font-size: 12px;
}

.list-tag[data-tone="ok"] {
  color: var(--ok);
}

.list-tag[data-tone="warn"] {
  color: var(--warn);
}

.toggle {
  flex: 0 0 auto;
  min-width: 44px;
  padding: 2px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--flow-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.toggle[data-on="true"] {
  border-color: color-mix(in srgb, var(--ok) 55%, var(--line));
  background: color-mix(in srgb, var(--ok) 12%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.88)));
  color: var(--ok);
}

.toggle:disabled {
  cursor: default;
  opacity: 0.6;
}
</style>
