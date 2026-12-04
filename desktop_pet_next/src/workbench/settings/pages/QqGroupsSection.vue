<!--
  QQ 群聊策略区：在「她的书桌 → 设置 → 消息」里直接调节全局默认与每个群的主动搭话、
  识图、表情与本群角色包，无需到对应群里发送指令。
  不读取聊天正文，也不向任何 QQ 群发消息；全部改动实时落盘并立即生效。
-->
<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import type { SettingsData } from "../data";
import {
  QQ_ATTENTION_OPTIONS,
  attentionModeLabel,
  filterQqGroups,
  formatQqGroupsError,
  loadQqGroups,
  normalizeManualGroupId,
  saveQqGroupDefaultAttention,
  saveQqGroupPreference,
  sortQqGroups,
  type QqAttentionChoice,
  type QqAttentionMode,
  type QqGroupFilter,
  type QqGroupItem,
  type QqGroupPatch,
  type QqGroupsView,
} from "../qq-groups";

const props = defineProps<{
  data: SettingsData;
}>();

const emit = defineEmits<{ changed: [] }>();

const state = ref<QqGroupsView | null>(null);
const loading = ref(false);
const unsupported = ref(false);
const loadError = ref("");
const defaultSaving = ref(false);
const defaultNotice = ref("");
const defaultError = ref("");

const searchQuery = ref("");
const activeFilter = ref<QqGroupFilter>("all");

const manualOpen = ref(false);
const manualGroupId = ref("");
const manualAttention = ref<QqAttentionMode>("adaptive");
const manualSaving = ref(false);
const manualError = ref("");

const busyGroups = reactive<Record<string, boolean>>({});
const groupErrors = reactive<Record<string, string>>({});
const groupNotices = reactive<Record<string, string>>({});

let loadSeq = 0;
let defaultSeq = 0;
const groupSeq: Record<string, number> = {};

const defaults = computed(() => state.value?.defaults ?? {
  attentionMode: "engaged" as QqAttentionMode,
  visionEnabled: true,
  emotionEnabled: true,
  characterPackId: "",
});

const activeDefaultOption = computed(
  () => QQ_ATTENTION_OPTIONS.find((item) => item.value === defaults.value.attentionMode) ?? QQ_ATTENTION_OPTIONS[1],
);

const allGroups = computed(() => state.value?.groups ?? []);
const activeAttentionCount = computed(() => allGroups.value.filter((g) => g.attentionMode !== "off").length);
const customCount = computed(() => allGroups.value.filter((g) => g.hasCustomSettings).length);
const visibleGroups = computed(() => filterQqGroups(allGroups.value, searchQuery.value, activeFilter.value));

const defaultCharacterLabel = computed(() => {
  const id = defaults.value.characterPackId;
  if (!id) return "跟随默认";
  const match = state.value?.availableCharacters.find((c) => c.id === id);
  return match ? `跟随默认（${match.name}）` : `跟随默认（${id}）`;
});

const summaryMeta = computed(() => {
  if (loading.value && !state.value) return "读取中…";
  if (!state.value || !state.value.available) return "";
  const total = allGroups.value.length;
  if (total === 0) return "暂无已记录群";
  return `共 ${total} 个群 · ${activeAttentionCount.value} 个可主动搭话`;
});

async function refresh(fresh = false) {
  const seq = ++loadSeq;
  loading.value = true;
  loadError.value = "";
  unsupported.value = false;
  try {
    const view = await loadQqGroups(props.data, { fresh });
    if (seq !== loadSeq) return;
    state.value = view;
    if (!view.available) {
      loadError.value = view.reason || "暂时读不到 QQ 群列表。";
    }
  } catch (failure) {
    if (seq !== loadSeq) return;
    const formatted = formatQqGroupsError(failure);
    unsupported.value = formatted.unsupported;
    loadError.value = formatted.message;
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

async function applyDefaultAttention(mode: QqAttentionMode) {
  if (defaultSaving.value || defaults.value.attentionMode === mode) return;
  const seq = ++defaultSeq;
  defaultSaving.value = true;
  defaultError.value = "";
  defaultNotice.value = "";
  try {
    const nextDefaults = await saveQqGroupDefaultAttention(props.data, mode);
    if (seq !== defaultSeq) return;
    if (state.value) {
      const updatedGroups = state.value.groups.map((group) =>
        group.attentionModeOverride === null
          ? { ...group, attentionMode: nextDefaults.attentionMode }
          : group,
      );
      state.value = { ...state.value, defaults: nextDefaults, groups: updatedGroups };
    }
    defaultNotice.value = `默认主动搭话已切到「${attentionModeLabel(nextDefaults.attentionMode)}」，未单独设置的群立即生效。`;
    emit("changed");
  } catch (failure) {
    if (seq !== defaultSeq) return;
    defaultError.value = formatQqGroupsError(failure).message;
  } finally {
    if (seq === defaultSeq) defaultSaving.value = false;
  }
}

function upsertGroup(nextGroup: QqGroupItem, nextDefaults = defaults.value) {
  if (!state.value) return;
  const others = state.value.groups.filter((g) => g.groupId !== nextGroup.groupId);
  state.value = {
    ...state.value,
    defaults: nextDefaults,
    groups: sortQqGroups([...others, nextGroup]),
  };
}

async function updateGroup(groupId: string, patch: QqGroupPatch, successMessage: string) {
  const seq = (groupSeq[groupId] ?? 0) + 1;
  groupSeq[groupId] = seq;
  busyGroups[groupId] = true;
  groupErrors[groupId] = "";
  groupNotices[groupId] = "";
  try {
    const result = await saveQqGroupPreference(props.data, groupId, patch);
    if (groupSeq[groupId] !== seq) return;
    if (result.group) {
      upsertGroup(result.group, result.defaults);
    }
    groupNotices[groupId] = successMessage;
    emit("changed");
  } catch (failure) {
    if (groupSeq[groupId] !== seq) return;
    groupErrors[groupId] = formatQqGroupsError(failure).message;
  } finally {
    if (groupSeq[groupId] === seq) busyGroups[groupId] = false;
  }
}

function currentAttentionChoice(group: QqGroupItem): QqAttentionChoice {
  return group.attentionModeOverride ?? "default";
}

function chooseGroupAttention(group: QqGroupItem, choice: QqAttentionChoice) {
  if (busyGroups[group.groupId]) return;
  const target: QqAttentionChoice =
    choice === "default" || choice === defaults.value.attentionMode ? "default" : choice;
  if (currentAttentionChoice(group) === target) return;
  const label = target === "default"
    ? `已改为跟随默认（${attentionModeLabel(defaults.value.attentionMode)}）`
    : `本群已设为「${attentionModeLabel(target)}」`;
  void updateGroup(group.groupId, { attentionMode: target }, label);
}

function toggleGroupVision(group: QqGroupItem) {
  if (busyGroups[group.groupId]) return;
  const next = !group.visionEnabled;
  void updateGroup(group.groupId, { visionEnabled: next }, next ? "本群已开启看图识图" : "本群已关闭看图识图");
}

function toggleGroupEmotion(group: QqGroupItem) {
  if (busyGroups[group.groupId]) return;
  const next = !group.emotionEnabled;
  void updateGroup(group.groupId, { emotionEnabled: next }, next ? "本群已开启表情图" : "本群已关闭表情图");
}

function changeGroupCharacter(group: QqGroupItem, event: Event) {
  if (busyGroups[group.groupId]) return;
  const value = (event.target as HTMLSelectElement | null)?.value ?? "default";
  const nextValue = value === "default" ? "default" : value;
  const currentValue = group.characterPackOverride ?? "default";
  if (nextValue === currentValue) return;
  const label = nextValue === "default"
    ? "本群角色已恢复跟随默认"
    : `本群角色已切换为 ${state.value?.availableCharacters.find((c) => c.id === nextValue)?.name || nextValue}`;
  void updateGroup(group.groupId, { characterPackId: nextValue }, label);
}

function resetGroup(group: QqGroupItem) {
  if (busyGroups[group.groupId]) return;
  void updateGroup(group.groupId, { reset: true }, "已恢复本群全部默认策略（不影响私聊记忆设置）");
}

async function addManualGroup() {
  if (manualSaving.value) return;
  const groupId = normalizeManualGroupId(manualGroupId.value);
  if (!groupId) {
    manualError.value = "请输入纯数字 QQ 群号（不含前导 0）。";
    return;
  }
  manualSaving.value = true;
  manualError.value = "";
  try {
    const result = await saveQqGroupPreference(props.data, groupId, {
      attentionMode: manualAttention.value,
      allowManual: true,
    });
    if (result.group) {
      upsertGroup(result.group, result.defaults);
      groupNotices[groupId] = `已按群号保存为「${attentionModeLabel(result.group.attentionMode)}」`;
    }
    manualGroupId.value = "";
    manualOpen.value = false;
    activeFilter.value = "all";
    emit("changed");
  } catch (failure) {
    manualError.value = formatQqGroupsError(failure).message;
  } finally {
    manualSaving.value = false;
  }
}

defineExpose({ refresh });

onMounted(() => {
  void refresh(false);
});
</script>

<template>
  <section class="block qq-groups-block" aria-label="QQ 群聊策略">
    <header class="block-head">
      <div class="head-title-wrap">
        <h2>群聊策略</h2>
        <span v-if="summaryMeta" class="block-meta">{{ summaryMeta }}</span>
      </div>
      <div class="head-actions">
        <button
          v-if="state?.available && state.qqAvailable"
          type="button"
          class="text-button"
          :disabled="loading"
          @click="manualOpen = !manualOpen"
        >
          {{ manualOpen ? "收起添加" : "按群号添加" }}
        </button>
        <button type="button" class="text-button" :disabled="loading" @click="refresh(true)">
          {{ loading ? "读取中…" : "重新读取" }}
        </button>
      </div>
    </header>

    <p v-if="unsupported" class="note" role="status">{{ loadError }}</p>
    <p v-else-if="loadError" class="note error" role="alert">{{ loadError }}</p>
    <p v-else-if="loading && !state" class="note">正在读取群列表与策略…</p>

    <template v-else-if="state?.available">
      <p v-if="!state.qqAvailable" class="note">当前实例尚未配置 QQ 网关，暂无法管理群聊策略。</p>

      <template v-else>
        <!-- Global default attention mode -->
        <div class="defaults-panel settings-card-subtle">
          <div class="defaults-head">
            <span class="defaults-title">未单独设置的群 · 默认主动搭话</span>
            <span class="block-meta">即时生效</span>
          </div>
          <div class="segment-group" role="radiogroup" aria-label="默认主动搭话模式">
            <button
              v-for="opt in QQ_ATTENTION_OPTIONS"
              :key="opt.value"
              type="button"
              role="radio"
              class="segment-btn"
              :aria-checked="defaults.attentionMode === opt.value"
              :data-active="defaults.attentionMode === opt.value"
              :disabled="defaultSaving"
              @click="applyDefaultAttention(opt.value)"
            >
              {{ opt.label }}
            </button>
          </div>
          <p class="note">{{ activeDefaultOption.description }}</p>
          <p v-if="defaultNotice" class="note ok-note" role="status">{{ defaultNotice }}</p>
          <p v-if="defaultError" class="note error" role="alert">{{ defaultError }}</p>
        </div>

        <!-- Optional manual add by group ID -->
        <form v-if="manualOpen" class="manual-form settings-card-subtle" @submit.prevent="addManualGroup">
          <div class="manual-fields">
            <input
              v-model="manualGroupId"
              type="text"
              inputmode="numeric"
              class="field-input mono"
              placeholder="输入 QQ 群号，例如 900010001"
              aria-label="QQ 群号"
              :disabled="manualSaving"
            />
            <select
              v-model="manualAttention"
              class="field-select"
              aria-label="初始主动搭话模式"
              :disabled="manualSaving"
            >
              <option v-for="opt in QQ_ATTENTION_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
            <button type="submit" class="primary-button compact-btn" :disabled="manualSaving">
              {{ manualSaving ? "保存中…" : "保存群策略" }}
            </button>
          </div>
          <p v-if="manualError" class="note error" role="alert">{{ manualError }}</p>
        </form>

        <p v-if="!state.groupNamesAvailable && allGroups.length > 0" class="note">
          当前连不上 OneBot 网关，暂无法刷新群名称，以下显示已记录的群号（仍可正常修改并保存）。
        </p>

        <!-- Search & filter bar -->
        <div v-if="allGroups.length > 0" class="toolbar">
          <input
            v-model="searchQuery"
            type="text"
            class="field-input search-input"
            placeholder="搜群名或群号…"
            aria-label="搜索 QQ 群"
          />
          <div class="filter-chips" role="tablist" aria-label="按群状态筛选">
            <button
              type="button"
              class="chip-button"
              :data-active="activeFilter === 'all'"
              @click="activeFilter = 'all'"
            >
              全部 {{ allGroups.length }}
            </button>
            <button
              type="button"
              class="chip-button"
              :data-active="activeFilter === 'active'"
              @click="activeFilter = 'active'"
            >
              可主动 {{ activeAttentionCount }}
            </button>
            <button
              type="button"
              class="chip-button"
              :data-active="activeFilter === 'custom'"
              @click="activeFilter = 'custom'"
            >
              单独设置 {{ customCount }}
            </button>
          </div>
        </div>

        <!-- Group cards -->
        <p v-if="allGroups.length === 0" class="note">
          还没有发现任何 QQ 群。连上 NapCat 后点「重新读取」，或点右上角「按群号添加」提前配置。
        </p>
        <p v-else-if="visibleGroups.length === 0" class="note">
          当前筛选条件下没有匹配的群。
        </p>

        <ul v-else class="group-list">
          <li
            v-for="group in visibleGroups"
            :key="group.groupId"
            class="group-card"
            :data-custom="group.hasCustomSettings"
            :data-busy="!!busyGroups[group.groupId]"
          >
            <div class="group-head">
              <div class="group-identity">
                <span class="group-name">{{ group.name || `群 ${group.groupId}` }}</span>
                <span class="group-id mono">{{ group.groupId }}</span>
                <span
                  v-if="group.attentionMode !== 'off'"
                  class="list-tag"
                  :data-tone="group.attentionMode === 'adaptive' ? 'ok' : 'warn'"
                >
                  {{ attentionModeLabel(group.attentionMode) }}
                </span>
                <span v-if="group.hasCustomSettings" class="list-tag" data-tone="neutral">单独设置</span>
                <span
                  v-if="group.privateMemoryEnabled"
                  class="list-tag"
                  data-tone="ok"
                  title="私聊记忆同步在「设置 → 记忆」页管理"
                >
                  接收私聊记忆
                </span>
              </div>
              <button
                v-if="group.hasCustomSettings"
                type="button"
                class="text-button reset-btn"
                :disabled="!!busyGroups[group.groupId]"
                @click="resetGroup(group)"
              >
                恢复默认
              </button>
            </div>

            <div class="group-controls">
              <div class="control-cluster">
                <span class="control-label">主动搭话</span>
                <div class="segment-group compact" role="radiogroup" :aria-label="`${group.name || group.groupId} 主动搭话`">
                  <button
                    type="button"
                    role="radio"
                    class="segment-btn"
                    :title="`跟随全局默认（当前：${attentionModeLabel(defaults.attentionMode)}）`"
                    :aria-checked="currentAttentionChoice(group) === 'default'"
                    :data-active="currentAttentionChoice(group) === 'default'"
                    :disabled="!!busyGroups[group.groupId]"
                    @click="chooseGroupAttention(group, 'default')"
                  >
                    默认
                  </button>
                  <button
                    v-for="opt in QQ_ATTENTION_OPTIONS"
                    :key="opt.value"
                    type="button"
                    role="radio"
                    class="segment-btn"
                    :title="opt.description"
                    :aria-checked="currentAttentionChoice(group) === opt.value"
                    :data-active="currentAttentionChoice(group) === opt.value"
                    :disabled="!!busyGroups[group.groupId]"
                    @click="chooseGroupAttention(group, opt.value)"
                  >
                    {{ opt.shortLabel }}
                  </button>
                </div>
                <span class="effective-hint">
                  {{
                    group.attentionModeOverride === null
                      ? `跟随默认·${attentionModeLabel(group.attentionMode)}`
                      : `已固定·${attentionModeLabel(group.attentionMode)}`
                  }}
                </span>
              </div>

              <div class="control-toggles">
                <button
                  type="button"
                  class="toggle-pill"
                  :aria-pressed="group.visionEnabled"
                  :data-on="group.visionEnabled"
                  :disabled="!!busyGroups[group.groupId]"
                  @click="toggleGroupVision(group)"
                >
                  识图 {{ group.visionEnabled ? "开" : "关" }}
                </button>
                <button
                  type="button"
                  class="toggle-pill"
                  :aria-pressed="group.emotionEnabled"
                  :data-on="group.emotionEnabled"
                  :disabled="!!busyGroups[group.groupId]"
                  @click="toggleGroupEmotion(group)"
                >
                  表情 {{ group.emotionEnabled ? "开" : "关" }}
                </button>
                <label v-if="state.availableCharacters.length > 0" class="char-select-wrap">
                  <span class="sr-only">本群角色</span>
                  <select
                    class="field-select compact-select"
                    :value="group.characterPackOverride ?? 'default'"
                    :disabled="!!busyGroups[group.groupId]"
                    :aria-label="`${group.name || group.groupId} 本群角色`"
                    @change="changeGroupCharacter(group, $event)"
                  >
                    <option value="default">{{ defaultCharacterLabel }}</option>
                    <option v-for="pack in state.availableCharacters" :key="pack.id" :value="pack.id">
                      {{ pack.name }}
                    </option>
                  </select>
                </label>
              </div>
            </div>

            <p v-if="groupErrors[group.groupId]" class="note error" role="alert">
              {{ groupErrors[group.groupId] }}
            </p>
            <p v-else-if="groupNotices[group.groupId]" class="note ok-note" role="status">
              {{ groupNotices[group.groupId] }}
            </p>
          </li>
        </ul>

        <p class="note">
          这里的修改与群里发送 <span class="mono">/搭话</span>、<span class="mono">/识图</span>、<span class="mono">/表情</span>、<span class="mono">/角色</span> 共享同一份状态，直接生效且不会向群里发消息。「私聊记忆带进群」请前往「设置 → 记忆」页管理。
        </p>
      </template>
    </template>
  </section>
</template>

<style scoped>
h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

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

.text-button {
  flex: 0 0 auto;
  padding: 2px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.text-button:disabled {
  cursor: default;
  opacity: 0.6;
}

.primary-button {
  flex: 0 0 auto;
  padding: 4px 12px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--line));
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 18%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.92)));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.primary-button:disabled {
  cursor: default;
  opacity: 0.6;
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.error {
  color: var(--err);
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

.list-tag[data-tone="err"] {
  color: var(--err);
}

.head-title-wrap {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px 12px;
  min-width: 0;
}

.head-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.defaults-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
}

.defaults-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.defaults-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.segment-group {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 3px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.56));
  width: fit-content;
  max-width: 100%;
}

.segment-group.compact {
  padding: 2px;
  border-radius: 8px;
}

.segment-btn {
  padding: 4px 11px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--flow-muted);
  font: inherit;
  font-size: 13px;
  line-height: 1.4;
  cursor: pointer;
}

.segment-group.compact .segment-btn {
  padding: 2px 9px;
  font-size: 12.5px;
  border-radius: 6px;
}

.segment-btn:hover:not(:disabled) {
  color: var(--text);
  background: color-mix(in srgb, var(--accent-soft) 45%, transparent);
}

.segment-btn[data-active="true"] {
  border-color: color-mix(in srgb, var(--accent) 42%, var(--line));
  background: color-mix(in srgb, var(--accent) 16%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.92)));
  color: var(--text);
  font-weight: 600;
}

.segment-btn:disabled {
  cursor: default;
  opacity: 0.6;
}

.manual-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
}

.manual-fields {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.field-input,
.field-select {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.manual-fields .field-input {
  flex: 1 1 200px;
  min-width: 160px;
}

.compact-btn {
  padding: 4px 12px;
  font-size: 13px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}

.search-input {
  flex: 1 1 180px;
  max-width: 280px;
}

.filter-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip-button {
  padding: 3px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.64));
  color: var(--flow-muted);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.chip-button[data-active="true"] {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
  background: color-mix(in srgb, var(--accent) 14%, var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78)));
  color: var(--text);
  font-weight: 600;
}

.group-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.group-card {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 11px 13px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.group-card[data-custom="true"] {
  border-color: color-mix(in srgb, var(--accent) 30%, var(--line));
}

.group-card[data-busy="true"] {
  opacity: 0.78;
}

.group-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.group-identity {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px 8px;
  min-width: 0;
}

.group-name {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text);
  overflow-wrap: anywhere;
}

.group-id {
  font-size: 12.5px;
  color: var(--flow-muted);
}

.reset-btn {
  font-size: 12px;
  padding: 1px 9px;
}

.group-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
}

.control-cluster {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}

.control-label {
  font-size: 12.5px;
  color: var(--flow-muted);
}

.effective-hint {
  font-size: 12px;
  color: var(--flow-muted);
}

.control-toggles {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.toggle-pill {
  padding: 3px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.84));
  color: var(--flow-muted);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.toggle-pill[data-on="true"] {
  border-color: color-mix(in srgb, var(--ok, #4f8a63) 38%, var(--line));
  background: color-mix(in srgb, var(--ok, #4f8a63) 12%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.88)));
  color: var(--text);
}

.toggle-pill[data-on="false"] {
  border-color: color-mix(in srgb, var(--warn, #b38429) 38%, var(--line));
  background: color-mix(in srgb, var(--warn, #b38429) 10%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.88)));
  color: var(--text);
}

.toggle-pill:disabled {
  cursor: default;
  opacity: 0.6;
}

.compact-select {
  height: 28px;
  font-size: 12.5px;
  padding: 0 8px;
  max-width: 190px;
}

.ok-note {
  color: var(--ok, var(--text));
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
</style>
