<!--
  角色会话与工作会话独立 MemCore 上下文长度与记忆窗口配置。
  角色会话覆盖桌宠、书桌对话、主人私聊与 QQ 群聊；工作会话覆盖所有工作助手/子代理。
  保存后按 Bot 原子落盘至 memory_profiles.json，重启后端生效。
-->
<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { SettingsData } from "../data";
import {
  computeHistoryTrigger,
  createContextProfilesDraft,
  describeContextProfilesError,
  formatTokenCount,
  isContextProfilesDraftDirty,
  profilesDiffer,
  resetMemoryContextProfiles,
  saveMemoryContextProfiles,
  validateContextProfilesDraft,
  type MemoryContextProfilesDraft,
  type MemoryContextProfilesView,
} from "../memory";

const props = defineProps<{
  data: SettingsData;
  profiles: MemoryContextProfilesView;
}>();

const emit = defineEmits<{
  updated: [payload: { pendingRestart: boolean; contextProfiles: MemoryContextProfilesView; notice: string }];
}>();

const CHARACTER_PRESETS = [
  { label: "64k", value: 64_000 },
  { label: "100k", value: 100_000 },
  { label: "128k", value: 128_000 },
  { label: "200k", value: 200_000 },
] as const;

const WORK_PRESETS = [
  { label: "100k", value: 100_000 },
  { label: "150k", value: 150_000 },
  { label: "200k", value: 200_000 },
  { label: "300k", value: 300_000 },
] as const;

const draft = ref<MemoryContextProfilesDraft>(createContextProfilesDraft(props.profiles));
const showCharWindow = ref(false);
const showWorkWindow = ref(false);
const busy = ref<"save" | "reset" | "">("");
const localError = ref("");

let opSeq = 0;

const dirty = computed(() => isContextProfilesDraftDirty(draft.value, props.profiles.desired));
const validationError = computed(() => validateContextProfilesDraft(draft.value, props.profiles.bounds));

const workHistoryPreview = computed(() =>
  computeHistoryTrigger(draft.value.work.toolCardInputTokenTrigger, draft.value.work.historyCompactionRatio),
);

const charEffectiveProfile = computed(() =>
  draft.value.character.inheritWork ? draft.value.work : draft.value.character,
);

const charHistoryPreview = computed(() =>
  computeHistoryTrigger(
    charEffectiveProfile.value.toolCardInputTokenTrigger,
    charEffectiveProfile.value.historyCompactionRatio,
  ),
);

const workDiffersFromCurrent = computed(() =>
  profilesDiffer(props.profiles.desired.work, props.profiles.current.work),
);

const charDiffersFromCurrent = computed(() =>
  props.profiles.desired.character.inheritWork !== props.profiles.current.character.inheritWork ||
  profilesDiffer(props.profiles.desired.character, props.profiles.current.character),
);

const isAtDefaults = computed(() => {
  const { desired, defaults } = props.profiles;
  if (profilesDiffer(desired.work, defaults.work)) return false;
  if (desired.character.inheritWork !== defaults.character.inheritWork) return false;
  if (!desired.character.inheritWork && profilesDiffer(desired.character, defaults.character)) return false;
  return true;
});

watch(
  () => props.profiles,
  (next, prev) => {
    if (!prev || !isContextProfilesDraftDirty(draft.value, prev.desired)) {
      draft.value = createContextProfilesDraft(next);
    }
  },
);

function toggleCharacterInherit() {
  const nextInherit = !draft.value.character.inheritWork;
  if (!nextInherit) {
    // Switching from inherit -> custom: seed fields with the current work values so editing starts smoothly.
    draft.value.character = {
      ...draft.value.work,
      inheritWork: false,
    };
  } else {
    draft.value.character.inheritWork = true;
  }
  localError.value = "";
}

function undoChanges() {
  draft.value = createContextProfilesDraft(props.profiles);
  localError.value = "";
}

async function save() {
  if (busy.value || !dirty.value || validationError.value) return;
  const seq = ++opSeq;
  busy.value = "save";
  localError.value = "";
  try {
    const result = await saveMemoryContextProfiles(props.data, draft.value);
    if (seq !== opSeq) return;
    if (result.contextProfiles) {
      draft.value = createContextProfilesDraft(result.contextProfiles);
      emit("updated", {
        pendingRestart: result.pendingRestart,
        contextProfiles: result.contextProfiles,
        notice: result.pendingRestart
          ? "对话长度与记忆窗口已保存，重启后端后生效。"
          : "对话长度与记忆窗口已保存，与当前运行设置一致。",
      });
    }
  } catch (failure) {
    if (seq !== opSeq) return;
    localError.value = describeContextProfilesError(failure);
  } finally {
    if (seq === opSeq) busy.value = "";
  }
}

async function resetToDefaults() {
  if (busy.value) return;
  const seq = ++opSeq;
  busy.value = "reset";
  localError.value = "";
  try {
    const result = await resetMemoryContextProfiles(props.data);
    if (seq !== opSeq) return;
    if (result.contextProfiles) {
      draft.value = createContextProfilesDraft(result.contextProfiles);
      emit("updated", {
        pendingRestart: result.pendingRestart,
        contextProfiles: result.contextProfiles,
        notice: result.pendingRestart
          ? "已恢复默认上下文与记忆窗口，重启后端后生效。"
          : "已恢复默认上下文与记忆窗口，与当前运行设置一致。",
      });
    }
  } catch (failure) {
    if (seq !== opSeq) return;
    localError.value = describeContextProfilesError(failure);
  } finally {
    if (seq === opSeq) busy.value = "";
  }
}
</script>

<template>
  <section class="block profiles-block" aria-labelledby="memcore-profiles-heading">
    <header class="block-head">
      <div class="head-title">
        <h2 id="memcore-profiles-heading">对话长度与记忆窗口</h2>
        <span v-if="props.profiles.pendingRestart" class="list-tag" data-tone="warn">待重启</span>
      </div>
      <span class="block-meta">改动需重启后端</span>
    </header>

    <p class="note">
      角色会话（桌宠、书桌对话、私聊与 QQ 群聊）和工作会话各自独立控制什么时候整理上下文，以及开篇展开多少段回忆。
    </p>

    <p v-if="props.profiles.loadStatus === 'invalid_config'" class="note warn-note" role="alert">
      本地 memory_profiles.json 格式异常，已暂时回退默认配置；重新保存或恢复默认即可覆盖修复。
    </p>

    <div class="profile-grid">
      <!-- 角色会话卡片 -->
      <article class="profile-card" data-profile="character">
        <div class="card-head">
          <div class="card-titles">
            <h3>角色会话</h3>
            <span class="card-sub">桌宠 · 书桌对话 · 私聊 · QQ 群聊</span>
          </div>
          <label class="inherit-control">
            <span class="inherit-label">跟随工作会话</span>
            <button
              type="button"
              class="toggle"
              role="switch"
              :aria-checked="draft.character.inheritWork"
              aria-label="角色会话跟随工作会话"
              :disabled="busy !== ''"
              :data-on="draft.character.inheritWork"
              @click="toggleCharacterInherit"
            >
              {{ draft.character.inheritWork ? "开" : "关" }}
            </button>
          </label>
        </div>

        <p v-if="charDiffersFromCurrent" class="pending-diff">
          运行中：{{ formatTokenCount(props.profiles.current.character.toolCardInputTokenTrigger) }} tokens → 重启后：{{ formatTokenCount(props.profiles.desired.character.toolCardInputTokenTrigger) }} tokens
        </p>

        <div v-if="draft.character.inheritWork" class="inherit-summary">
          <p class="inherit-metrics">
            <span>一级整理 <strong class="mono">{{ formatTokenCount(charEffectiveProfile.toolCardInputTokenTrigger) }}</strong> tokens</span>
            <span class="sep" aria-hidden="true">·</span>
            <span>二级历史约 <strong class="mono">{{ formatTokenCount(charHistoryPreview) }}</strong> tokens</span>
          </p>
          <p class="inherit-window">
            开篇展开 {{ charEffectiveProfile.episodicVisibleMax }} 段近期摘要、{{ charEffectiveProfile.semanticVisibleLimit }} 条长期记忆（满 {{ charEffectiveProfile.episodicCompactTriggerCount }} 段合并 {{ charEffectiveProfile.episodicCompactBatchSize }} 段）。
          </p>
          <p class="note">关闭右上角开关，即可让日常聊天与 QQ 群使用更轻快的独立长度。</p>
        </div>

        <div v-else class="card-fields">
          <div class="field-group">
            <div class="field-label-row">
              <label for="char-trigger-input">一级整理触发（tokens）</label>
              <div class="preset-chips" aria-label="角色会话常用上下文档位">
                <button
                  v-for="preset in CHARACTER_PRESETS"
                  :key="preset.value"
                  type="button"
                  class="preset-chip"
                  :data-active="draft.character.toolCardInputTokenTrigger === preset.value"
                  :disabled="busy !== ''"
                  @click="draft.character.toolCardInputTokenTrigger = preset.value"
                >
                  {{ preset.label }}
                </button>
              </div>
            </div>
            <input
              id="char-trigger-input"
              v-model.number="draft.character.toolCardInputTokenTrigger"
              type="number"
              class="num-input mono"
              :min="props.profiles.bounds.toolCardInputTokenTrigger.min"
              :max="props.profiles.bounds.toolCardInputTokenTrigger.max"
              step="5000"
              :disabled="busy !== ''"
            />
          </div>

          <div class="field-group">
            <div class="field-label-row">
              <label for="char-ratio-input">二级历史压缩比例</label>
              <span class="field-derived">约 <strong class="mono">{{ formatTokenCount(charHistoryPreview) }}</strong> tokens 触发摘要</span>
            </div>
            <input
              id="char-ratio-input"
              v-model.number="draft.character.historyCompactionRatio"
              type="number"
              class="num-input mono"
              :min="props.profiles.bounds.historyCompactionRatio.min"
              :max="props.profiles.bounds.historyCompactionRatio.max"
              step="0.05"
              :disabled="busy !== ''"
            />
          </div>

          <button
            type="button"
            class="window-disclosure"
            :aria-expanded="showCharWindow"
            @click="showCharWindow = !showCharWindow"
          >
            <span>{{ showCharWindow ? "▾" : "▸" }} 记忆窗口细项</span>
            <span class="window-preview">
              {{ draft.character.episodicVisibleMax }} 段摘要 · 满 {{ draft.character.episodicCompactTriggerCount }} 合并 {{ draft.character.episodicCompactBatchSize }} · {{ draft.character.semanticVisibleLimit }} 条长期
            </span>
          </button>

          <div v-if="showCharWindow" class="window-grid">
            <label class="mini-field">
              <span>近期摘要展开上限</span>
              <input
                v-model.number="draft.character.episodicVisibleMax"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicVisibleMax.min"
                :max="props.profiles.bounds.episodicVisibleMax.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>长期记忆展开条数</span>
              <input
                v-model.number="draft.character.semanticVisibleLimit"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.semanticVisibleLimit.min"
                :max="props.profiles.bounds.semanticVisibleLimit.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>长期沉淀触发条数</span>
              <input
                v-model.number="draft.character.episodicCompactTriggerCount"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicCompactTriggerCount.min"
                :max="props.profiles.bounds.episodicCompactTriggerCount.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>单次合并条数</span>
              <input
                v-model.number="draft.character.episodicCompactBatchSize"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicCompactBatchSize.min"
                :max="props.profiles.bounds.episodicCompactBatchSize.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
          </div>
        </div>
      </article>

      <!-- 工作会话卡片 -->
      <article class="profile-card" data-profile="work">
        <div class="card-head">
          <div class="card-titles">
            <h3>工作会话</h3>
            <span class="card-sub">工作助手 · 子代理任务</span>
          </div>
          <span
            class="list-tag"
            :data-tone="workDiffersFromCurrent ? 'warn' : 'neutral'"
          >
            {{ workDiffersFromCurrent ? "待重启" : "主档位" }}
          </span>
        </div>

        <p v-if="workDiffersFromCurrent" class="pending-diff">
          运行中：{{ formatTokenCount(props.profiles.current.work.toolCardInputTokenTrigger) }} tokens → 重启后：{{ formatTokenCount(props.profiles.desired.work.toolCardInputTokenTrigger) }} tokens
        </p>

        <div class="card-fields">
          <div class="field-group">
            <div class="field-label-row">
              <label for="work-trigger-input">一级整理触发（tokens）</label>
              <div class="preset-chips" aria-label="工作会话常用上下文档位">
                <button
                  v-for="preset in WORK_PRESETS"
                  :key="preset.value"
                  type="button"
                  class="preset-chip"
                  :data-active="draft.work.toolCardInputTokenTrigger === preset.value"
                  :disabled="busy !== ''"
                  @click="draft.work.toolCardInputTokenTrigger = preset.value"
                >
                  {{ preset.label }}
                </button>
              </div>
            </div>
            <input
              id="work-trigger-input"
              v-model.number="draft.work.toolCardInputTokenTrigger"
              type="number"
              class="num-input mono"
              :min="props.profiles.bounds.toolCardInputTokenTrigger.min"
              :max="props.profiles.bounds.toolCardInputTokenTrigger.max"
              step="10000"
              :disabled="busy !== ''"
            />
          </div>

          <div class="field-group">
            <div class="field-label-row">
              <label for="work-ratio-input">二级历史压缩比例</label>
              <span class="field-derived">约 <strong class="mono">{{ formatTokenCount(workHistoryPreview) }}</strong> tokens 触发摘要</span>
            </div>
            <input
              id="work-ratio-input"
              v-model.number="draft.work.historyCompactionRatio"
              type="number"
              class="num-input mono"
              :min="props.profiles.bounds.historyCompactionRatio.min"
              :max="props.profiles.bounds.historyCompactionRatio.max"
              step="0.05"
              :disabled="busy !== ''"
            />
          </div>

          <button
            type="button"
            class="window-disclosure"
            :aria-expanded="showWorkWindow"
            @click="showWorkWindow = !showWorkWindow"
          >
            <span>{{ showWorkWindow ? "▾" : "▸" }} 记忆窗口细项</span>
            <span class="window-preview">
              {{ draft.work.episodicVisibleMax }} 段摘要 · 满 {{ draft.work.episodicCompactTriggerCount }} 合并 {{ draft.work.episodicCompactBatchSize }} · {{ draft.work.semanticVisibleLimit }} 条长期
            </span>
          </button>

          <div v-if="showWorkWindow" class="window-grid">
            <label class="mini-field">
              <span>近期摘要展开上限</span>
              <input
                v-model.number="draft.work.episodicVisibleMax"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicVisibleMax.min"
                :max="props.profiles.bounds.episodicVisibleMax.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>长期记忆展开条数</span>
              <input
                v-model.number="draft.work.semanticVisibleLimit"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.semanticVisibleLimit.min"
                :max="props.profiles.bounds.semanticVisibleLimit.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>长期沉淀触发条数</span>
              <input
                v-model.number="draft.work.episodicCompactTriggerCount"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicCompactTriggerCount.min"
                :max="props.profiles.bounds.episodicCompactTriggerCount.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
            <label class="mini-field">
              <span>单次合并条数</span>
              <input
                v-model.number="draft.work.episodicCompactBatchSize"
                type="number"
                class="num-input mono"
                :min="props.profiles.bounds.episodicCompactBatchSize.min"
                :max="props.profiles.bounds.episodicCompactBatchSize.max"
                step="1"
                :disabled="busy !== ''"
              />
            </label>
          </div>
        </div>
      </article>
    </div>

    <div class="profiles-footer">
      <div class="footer-status">
        <p v-if="localError" class="note error" role="alert">{{ localError }}</p>
        <p v-else-if="validationError" class="note error" role="alert">{{ validationError }}</p>
        <p v-else-if="dirty" class="note">有未保存的改动。</p>
        <p v-else-if="props.profiles.pendingRestart" class="note warn-note">
          新配置已保存，重启后端后按新档位运行。
        </p>
        <p v-else class="note">已与当前保存一致。</p>
      </div>
      <div class="footer-actions">
        <button
          v-if="dirty"
          type="button"
          class="action-btn"
          :disabled="busy !== ''"
          @click="undoChanges"
        >
          撤销修改
        </button>
        <button
          type="button"
          class="action-btn"
          :disabled="busy !== '' || (isAtDefaults && !dirty && props.profiles.loadStatus !== 'invalid_config')"
          @click="resetToDefaults"
        >
          {{ busy === "reset" ? "正在恢复…" : "恢复默认" }}
        </button>
        <button
          type="button"
          class="action-btn primary"
          :disabled="busy !== '' || !dirty || !!validationError"
          @click="save"
        >
          {{ busy === "save" ? "正在保存…" : "保存配置" }}
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.block {
  display: flex;
  flex-direction: column;
  gap: 12px;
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

.head-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.block-meta,
.card-sub {
  color: var(--flow-muted);
  font-size: 12.5px;
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
  line-height: 1.55;
}

.note.error {
  color: var(--err);
}

.note.warn-note {
  color: var(--warn);
}

.profile-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 720px) {
  .profile-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.profile-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.card-titles {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.inherit-control {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.inherit-label {
  color: var(--flow-muted);
  font-size: 12px;
  white-space: nowrap;
}

.pending-diff {
  margin: 0;
  padding: 5px 9px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--warn) 10%, var(--desk-field-bg, rgba(var(--panel-rgb), 0.72)));
  color: var(--warn);
  font-size: 12px;
  line-height: 1.5;
}

.inherit-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.45));
}

.inherit-metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  font-size: 13px;
  color: var(--text);
}

.inherit-window {
  margin: 0;
  font-size: 12.5px;
  color: var(--flow-muted);
  line-height: 1.55;
}

.sep {
  color: var(--flow-muted);
}

.card-fields {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-label-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text);
}

.field-derived {
  font-size: 12px;
  color: var(--flow-muted);
}

.preset-chips {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}

.preset-chip {
  padding: 1px 7px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.72));
  color: var(--flow-muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}

.preset-chip[data-active="true"] {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.6);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.16);
  color: var(--text);
  font-weight: 500;
}

.preset-chip:disabled {
  cursor: default;
  opacity: 0.6;
}

.num-input {
  width: 100%;
  box-sizing: border-box;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font-size: 13.5px;
}

.num-input:focus {
  outline: none;
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.72);
}

.num-input:disabled {
  opacity: 0.65;
}

.mono {
  font-family: var(--font-mono, "Cascadia Code", monospace);
}

.window-disclosure {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.45));
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.window-preview {
  font-size: 12px;
  color: var(--flow-muted);
}

.window-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

@media (max-width: 440px) {
  .window-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.mini-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--flow-muted);
}

.profiles-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 4px;
  border-top: 1px solid var(--line);
}

.footer-status {
  flex: 1 1 220px;
  min-width: 0;
}

.footer-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.action-btn {
  padding: 5px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.86));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.action-btn.primary {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.58);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.18);
  font-weight: 500;
}

.action-btn:disabled {
  cursor: default;
  opacity: 0.52;
}

.list-tag {
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78));
  color: var(--flow-muted);
  font-size: 12px;
}

.list-tag[data-tone="warn"] {
  color: var(--warn);
}

.toggle {
  flex: 0 0 auto;
  min-width: 42px;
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
