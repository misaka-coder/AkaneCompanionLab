<!--
  执行节律页：长程任务里的阶段性提醒、触发条件、状态抑制与提示文案。
  默认随工具轮尾部以事件形式追加；不影响工具轮数上限。
-->
<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import type { SettingsData } from "../data";
import {
  INJECTION_MODE_OPTIONS,
  TRIGGER_ORIGIN_LABELS,
  clearExecutionRhythmEvents,
  cloneRhythmConfig,
  describeRhythmReason,
  describeTriggerOrigin,
  readExecutionRhythm,
  restoreExecutionRhythmDefaults,
  rhythmConfigDiffers,
  saveExecutionRhythm,
  type ExecutionRhythmConfig,
  type ExecutionRhythmEvent,
  type ExecutionRhythmRule,
  type ExecutionRhythmRuntimeInfo,
  type TriggerOrigin,
} from "../rhythm";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
}>();

const loading = ref(false);
const saving = ref(false);
const error = ref("");
const notice = ref("");
const revision = ref("");
const savedConfig = ref<ExecutionRhythmConfig | null>(null);
const draft = ref<ExecutionRhythmConfig | null>(null);
const recentEvents = ref<ExecutionRhythmEvent[]>([]);
const runtimeInfo = ref<ExecutionRhythmRuntimeInfo | null>(null);

const ready = computed(() => props.connected && props.data !== null);
const dirty = computed(() => rhythmConfigDiffers(savedConfig.value, draft.value));
const originEntries = Object.entries(TRIGGER_ORIGIN_LABELS) as [TriggerOrigin, string][];

function applyView(view: Awaited<ReturnType<typeof readExecutionRhythm>>, preserveError = false) {
  if (!view.available || !view.config) {
    if (!preserveError) error.value = view.message;
    return;
  }
  revision.value = view.revision;
  savedConfig.value = cloneRhythmConfig(view.config);
  draft.value = cloneRhythmConfig(view.config);
  recentEvents.value = view.recentEvents;
  runtimeInfo.value = view.runtimeInfo;
}

async function load() {
  if (!props.data) return;
  loading.value = true;
  error.value = "";
  try {
    const view = await readExecutionRhythm(props.data);
    applyView(view);
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    loading.value = false;
  }
}

async function save() {
  if (!props.data || !draft.value || saving.value) return;
  saving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const res = await saveExecutionRhythm(props.data, draft.value, revision.value);
    if (res.ok) {
      applyView(res.view);
      notice.value = "执行节律已保存，下一轮工具执行即按新规则评估。";
    } else {
      if (res.conflict && res.view.available) applyView(res.view, true);
      error.value = res.message;
    }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    saving.value = false;
  }
}

async function restoreDefaults(ruleId?: string) {
  if (!props.data || saving.value) return;
  saving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const res = await restoreExecutionRhythmDefaults(props.data, revision.value, ruleId);
    if (res.ok) {
      applyView(res.view);
      notice.value = ruleId ? "已恢复该条规则的默认参数与提示词。" : "已恢复全部默认执行节律配置。";
    } else {
      if (res.conflict && res.view.available) applyView(res.view, true);
      error.value = res.message;
    }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    saving.value = false;
  }
}

async function clearLogs() {
  if (!props.data || saving.value) return;
  saving.value = true;
  error.value = "";
  try {
    const res = await clearExecutionRhythmEvents(props.data);
    if (res.ok) {
      recentEvents.value = res.view.recentEvents;
      notice.value = "已清空最近命中记录。";
    } else {
      error.value = res.message;
    }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    saving.value = false;
  }
}

function toggleScope(rule: ExecutionRhythmRule, origin: TriggerOrigin) {
  const index = rule.scopes.indexOf(origin);
  if (index >= 0) {
    rule.scopes.splice(index, 1);
  } else {
    rule.scopes.push(origin);
  }
}

function formatTime(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function formatEventDetail(event: ExecutionRhythmEvent): string {
  const parts: string[] = [describeTriggerOrigin(event.triggerOrigin)];
  if (event.outcome === "triggered") {
    parts.push(event.deliveryChannel === "append_event" ? "尾部事件追加" : "单轮瞬时尾注");
  } else {
    parts.push(describeRhythmReason(event.reason));
  }
  const pct = event.detail?.pressurePct;
  if (typeof pct === "number") parts.push(`${pct}%`);
  const streak = event.detail?.readStreak ?? event.detail?.errorStreak;
  if (typeof streak === "number") parts.push(`连续 ${streak} 轮`);
  const rounds = event.detail?.toolRounds;
  if (typeof rounds === "number") parts.push(`第 ${rounds} 轮`);
  return parts.join(" · ");
}

function formatPlaceholders(placeholders: string[]): string {
  return placeholders.map((p) => "{" + p + "}").join("  ");
}

onMounted(() => {
  if (ready.value) load();
});
</script>

<template>
  <div class="rhythm-page">
    <p v-if="!ready" class="state-block">未连接后端，执行节律设置不可用。</p>
    <p v-else-if="loading && !draft" class="state-block">正在读取执行节律设置…</p>

    <template v-else-if="draft">
      <section class="summary">
        <div class="summary-head">
          <div>
            <h2>执行节律总控</h2>
            <p class="note">
              仅在满足特定信号且未被当前状态抑制时注入参考提示；不限制模型自主权，也不改动工具轮数上限。
            </p>
          </div>
          <button
            type="button"
            class="toggle"
            role="switch"
            :aria-checked="draft.enabled"
            :data-on="draft.enabled"
            @click="draft.enabled = !draft.enabled"
          >
            {{ draft.enabled ? "已开启" : "已关闭" }}
          </button>
        </div>

        <div class="runtime-row" v-if="runtimeInfo">
          <span class="pill">
            工具轮数上限：{{ runtimeInfo.toolRoundHardLimit <= 0 ? "无上限" : `${runtimeInfo.toolRoundHardLimit} 轮` }}
          </span>
          <span class="pill" v-if="runtimeInfo.toolCardInputTokenTrigger > 0 && runtimeInfo.historyInputTokenTrigger > 0">
            {{ runtimeInfo.characterInheritWork === false ? "工作会话收卡" : "工具收卡" }}：{{ runtimeInfo.toolCardInputTokenTrigger.toLocaleString() }} tokens
          </span>
          <span class="pill" v-if="runtimeInfo.toolCardInputTokenTrigger > 0 && runtimeInfo.historyInputTokenTrigger > 0">
            {{ runtimeInfo.characterInheritWork === false ? "工作会话历史摘要" : "无可收卡时的历史摘要" }}：{{ runtimeInfo.historyInputTokenTrigger.toLocaleString() }} tokens
          </span>
          <span
            class="pill"
            v-if="
              runtimeInfo.characterInheritWork === false &&
              (runtimeInfo.characterToolCardInputTokenTrigger ?? 0) > 0 &&
              (runtimeInfo.characterHistoryInputTokenTrigger ?? 0) > 0
            "
          >
            角色会话收卡 / 摘要：{{ (runtimeInfo.characterToolCardInputTokenTrigger ?? 0).toLocaleString() }} / {{ (runtimeInfo.characterHistoryInputTokenTrigger ?? 0).toLocaleString() }} tokens
          </span>
        </div>

        <div class="action-bar">
          <button
            type="button"
            class="btn primary"
            :disabled="saving || !dirty"
            @click="save"
          >
            {{ saving ? "正在保存…" : dirty ? "保存更改" : "已是最新" }}
          </button>
          <button type="button" class="btn" :disabled="loading || saving" @click="load">
            重新读取
          </button>
          <button type="button" class="btn" :disabled="saving" @click="restoreDefaults()">
            全部恢复默认
          </button>
        </div>

        <p v-if="notice" class="note ok">{{ notice }}</p>
        <p v-if="error" class="note error">{{ error }}</p>
      </section>

      <section v-for="rule in draft.rules" :key="rule.id" class="block" :class="{ dimmed: !draft.enabled || !rule.enabled }">
        <header class="block-head">
          <div class="rule-title-wrap">
            <h2>{{ rule.title }}</h2>
            <span class="mono rule-id">{{ rule.id }}</span>
          </div>
          <div class="rule-actions">
            <button type="button" class="text-button" :disabled="saving" @click="restoreDefaults(rule.id)">
              恢复此条默认
            </button>
            <button
              type="button"
              class="toggle"
              role="switch"
              :aria-checked="rule.enabled"
              :aria-label="`切换 ${rule.title}`"
              :data-on="rule.enabled"
              @click="rule.enabled = !rule.enabled"
            >
              {{ rule.enabled ? "开" : "关" }}
            </button>
          </div>
        </header>

        <p class="note">{{ rule.description }}</p>

        <div class="field-grid">
          <label v-if="rule.id === 'context_pressure'" class="field">
            <span>触发比例（%）</span>
            <input v-model.number="rule.thresholdPct" type="number" min="50" max="99" />
          </label>
          <label v-if="rule.id === 'context_pressure'" class="field">
            <span>压缩回落解锁比例（%）</span>
            <input v-model.number="rule.hysteresisPct" type="number" min="20" max="94" />
          </label>
          <label v-if="rule.id !== 'context_pressure'" class="field">
            <span>连续触发轮数</span>
            <input v-model.number="rule.streakThreshold" type="number" min="2" max="50" />
          </label>
          <label class="field">
            <span>冷却轮数</span>
            <input v-model.number="rule.cooldownRounds" type="number" min="0" max="30" />
          </label>
          <label class="field">
            <span>单回合上限次数（0 为无上限）</span>
            <input v-model.number="rule.maxTriggersPerTurn" type="number" min="0" max="20" />
          </label>
          <label class="field field-wide">
            <span>注入方式</span>
            <select v-model="rule.injectionMode">
              <option v-for="opt in INJECTION_MODE_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </label>
        </div>

        <div class="checks-row">
          <span class="check-group-label">适用场景</span>
          <label v-for="[origin, label] in originEntries" :key="origin" class="check">
            <input
              type="checkbox"
              :checked="rule.scopes.includes(origin)"
              @change="toggleScope(rule, origin)"
            />
            <span>{{ label }}</span>
          </label>
        </div>

        <div class="checks-row">
          <span class="check-group-label">状态抑制</span>
          <label class="check">
            <input v-model="rule.suppressIfActiveGoal" type="checkbox" />
            <span>已有活跃目标时跳过</span>
          </label>
          <label class="check">
            <input v-model="rule.suppressIfRunningSubagent" type="checkbox" />
            <span>已有运行中子代理时跳过</span>
          </label>
        </div>

        <label class="field">
          <span>注入提示词模板</span>
          <textarea v-model="rule.promptTemplate" rows="3" maxlength="1200" />
          <span v-if="rule.placeholders.length" class="placeholder-hint">
            可用变量：{{ formatPlaceholders(rule.placeholders) }}
          </span>
        </label>
      </section>

      <section class="block">
        <header class="block-head">
          <h2>最近命中与抑制记录</h2>
          <div class="rule-actions">
            <button type="button" class="text-button" :disabled="loading" @click="load">刷新</button>
            <button
              v-if="recentEvents.length"
              type="button"
              class="text-button"
              :disabled="saving"
              @click="clearLogs"
            >
              清空记录
            </button>
          </div>
        </header>

        <p v-if="!recentEvents.length" class="note">本进程运行期间还没有触发或抑制记录。</p>
        <ul v-else class="rows">
          <li v-for="(ev, index) in recentEvents" :key="`${ev.timestamp}-${ev.ruleId}-${index}`" class="list-row">
            <span class="list-tag" :data-tone="ev.outcome === 'triggered' ? 'ok' : 'neutral'">
              {{ ev.outcome === "triggered" ? "已注入" : "已抑制" }}
            </span>
            <span class="list-main">{{ ev.ruleTitle }}</span>
            <span class="list-meta">{{ formatEventDetail(ev) }}</span>
            <span class="list-meta mono time">{{ formatTime(ev.timestamp) }}</span>
          </li>
        </ul>
      </section>
    </template>

    <p v-else-if="error" class="state-block error">{{ error }}</p>
  </div>
</template>

<style scoped>
.rhythm-page {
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

.state-block.error {
  color: var(--err);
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

.block.dimmed {
  opacity: 0.78;
}

.summary-head,
.block-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.rule-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.rule-id {
  font-size: 12px;
  color: var(--flow-muted);
}

.rule-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.runtime-row,
.action-bar,
.checks-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.pill {
  padding: 2px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78));
  font-size: 12px;
  color: var(--flow-muted);
}

.btn {
  padding: 5px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.btn.primary {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.55);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.16);
  color: var(--text);
  font-weight: 500;
}

.btn:hover:not(:disabled) {
  border-color: var(--line-strong);
}

.btn.primary:hover:not(:disabled) {
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.24);
  border-color: var(--accent);
}

.btn:disabled,
.text-button:disabled,
.toggle:disabled {
  cursor: default;
  opacity: 0.55;
}

.text-button {
  padding: 0;
  border: 0;
  background: none;
  color: var(--flow-muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  align-items: end;
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  color: var(--flow-muted);
}

.field-wide {
  grid-column: span 2;
}

.field input,
.field select,
.field textarea {
  padding: 6px 9px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.9));
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.field textarea {
  resize: vertical;
  min-height: 68px;
}

.placeholder-hint {
  font-size: 12px;
  font-family: var(--font-mono, "Cascadia Code", monospace);
  color: var(--flow-muted);
}

.check-group-label {
  font-size: 13px;
  color: var(--flow-muted);
  min-width: 60px;
}

.check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  cursor: pointer;
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.ok {
  color: var(--ok);
}

.note.error {
  color: var(--err);
}

.toggle {
  flex: 0 0 auto;
  min-width: 48px;
  padding: 3px 12px;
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
  flex-wrap: wrap;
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

.list-meta.time {
  flex: 0 0 auto;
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
</style>
