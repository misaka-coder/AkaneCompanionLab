<!--
  系统页：
  1. 本机设备控制（电脑操作输入、个人 Chrome）：不依赖后端队列或模型连接，有桌面端即可读写；
  2. 后端运行状态（一句结论、要处理的事、服务一行、技术详情）。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import Icon from "../../ui/WorkbenchIcon.vue";
import type { SettingsData } from "../data";
import type { SettingsIdentity } from "../capabilities";
import type { DeviceControlPort } from "../../transport/api";
import { readSystem, type SystemHealth } from "../system";
import {
  createDeviceControlController,
  describeChromeError,
  describeChromeStatus,
  describeComputerUseError,
  describeComputerUseStatus,
  describePreferenceError,
  describeWorkflow,
  type ComputerUseTarget,
  type DeviceAction,
  type DeviceControlController,
  type DeviceControlState,
} from "../device-control";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  identity?: SettingsIdentity;
  devicePort?: DeviceControlPort;
}>();

const health = ref<SystemHealth | null>(null);
const loading = ref(false);
const error = ref("");
const showDetails = ref(false);

const controller: DeviceControlController = createDeviceControlController({
  port: props.devicePort,
  onChange(next) {
    const previousTarget = device.value.target_id;
    device.value = next;
    if (!targetDirty.value || next.target_id !== previousTarget) {
      selectedTargetId.value = next.target_id;
      targetDirty.value = false;
    }
  },
});
const device = ref<DeviceControlState>(controller.snapshot());
const selectedTargetId = ref(device.value.target_id);
const targetDirty = ref(false);

const ready = computed(() => props.connected && props.data !== null);
const view = computed(() => (health.value?.available ? health.value : null));
const healthyLine = computed(() =>
  (view.value?.services ?? [])
    .filter((service) => service.ready)
    .map((service) => service.label)
    .join(" · "),
);

const computerStatus = computed(() => describeComputerUseStatus(device.value));
const chromeStatus = computed(() => describeChromeStatus(device.value));
const workflowText = computed(() => describeWorkflow(device.value.workflow));
const preferenceErrorText = computed(() => describePreferenceError(device.value.preference_error));
const computerErrorText = computed(() => describeComputerUseError(device.value.error));
const chromeErrorText = computed(() => describeChromeError(device.value.chrome_error));
const targetOptions = computed<ComputerUseTarget[]>(() => {
  const list = [...device.value.targets];
  if (device.value.target_id && !list.some((item) => item.id === device.value.target_id)) {
    list.unshift({ id: device.value.target_id, title: device.value.target_title });
  }
  return list;
});
const inputChipText = computed(() => {
  if (!device.value.available) return "需要桌面应用";
  if (device.value.status === "unavailable" || device.value.status === "connecting" || device.value.input_enabled === null) {
    return "本机 · 输入状态未知";
  }
  return device.value.input_enabled ? "本机 · 输入已开启" : "本机 · 输入已关闭";
});

function onTargetSelect(event: Event) {
  selectedTargetId.value = (event.target as HTMLSelectElement).value;
  targetDirty.value = true;
}

async function runDevice(action: DeviceAction) {
  if (action === "set_target") {
    const result = await controller.run("set_target", { targetId: selectedTargetId.value });
    if (result.ok) targetDirty.value = false;
    return;
  }
  await controller.run(action);
}

async function load() {
  if (!props.data) return;
  loading.value = true;
  error.value = "";
  try {
    health.value = await readSystem(props.data, props.identity);
    if (!health.value.available) error.value = health.value.reason;
  } catch (failure) {
    health.value = null;
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  controller.start();
  void load();
});

onBeforeUnmount(() => {
  controller.stop();
});
</script>

<template>
  <div class="system-page">
    <section class="block">
      <header class="block-head">
        <h2>电脑操作与个人 Chrome</h2>
        <span class="head-actions">
          <span class="list-tag" :data-tone="computerStatus.tone">{{ inputChipText }}</span>
          <button
            v-if="device.available"
            type="button"
            class="text-button"
            :disabled="device.busy"
            @click="runDevice('refresh')"
          >
            刷新状态
          </button>
        </span>
      </header>

      <p v-if="!device.available" class="note">
        需要桌面原生窗口才能读写本机电脑操作与个人 Chrome。
      </p>

      <template v-else>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="computerStatus.tone" aria-hidden="true"></span>
          <strong>{{ computerStatus.label }}</strong>
          <span v-if="device.window_title" class="verdict-detail">{{ device.window_title }}</span>
        </p>

        <p v-if="preferenceErrorText" class="note error" role="alert">{{ preferenceErrorText }}</p>
        <p v-if="workflowText" class="note" role="status">{{ workflowText }}</p>

        <div class="action-row">
          <button
            type="button"
            class="primary-button"
            :disabled="device.busy"
            @click="runDevice(device.input_enabled ? 'disable' : 'enable')"
          >
            {{ device.input_enabled ? "关闭电脑输入" : "允许电脑输入" }}
          </button>
          <button type="button" class="soft-button" :disabled="device.busy" @click="runDevice('resume')">
            解除停止
          </button>
          <button type="button" class="danger-button" @click="runDevice('stop')">
            立即停止
          </button>
        </div>

        <p v-if="computerErrorText" class="note error" role="alert">操作未完成：{{ computerErrorText }}</p>

        <p class="note">
          移动鼠标或敲键会自动暂停；点击「立即停止」会保持停止，直到解除。
        </p>

        <details class="policy-details">
          <summary>权限、暂停与感知边界说明</summary>
          <p class="note">
            开启后，Akane 可按你的任务选择窗口并操作。移动鼠标或敲键会暂停当前输入；输入停下后，Akane
            可重新观察并继续，无需点击恢复。窗口读取与屏幕共享分别在「感知」页控制。
          </p>
          <p class="note">
            首次启动默认开启，之后记住你的选择。是否需要逐次确认由「能力」页的权限模式决定；完全访问仍尊重这里的关闭和「立即停止」。重启不会恢复旧任务或重复输入。
          </p>
        </details>

        <div class="target-block">
          <div class="target-row">
            <label class="target-field">
              <span>桌面窗口范围</span>
              <select
                class="field-select"
                :value="selectedTargetId"
                :disabled="device.busy"
                @change="onTargetSelect"
              >
                <option value="">按任务选择窗口</option>
                <option v-for="target in targetOptions" :key="target.id" :value="target.id">
                  {{ target.title || target.application || "未命名窗口" }}
                </option>
              </select>
            </label>
            <div class="action-row target-actions">
              <button type="button" class="soft-button" :disabled="device.busy" @click="runDevice('refresh_targets')">
                读取窗口列表
              </button>
              <button type="button" class="soft-button" :disabled="device.busy" @click="runDevice('set_target')">
                应用窗口范围
              </button>
            </div>
          </div>
          <p class="note">
            当前：{{ device.target_title || "按任务选择窗口" }}（限定后仅允许该窗口及其弹窗，更改后会先停止操作）。
          </p>
        </div>

        <div class="chrome-divider">
          <header class="block-head">
            <h3>个人 Chrome</h3>
            <span class="list-tag" :data-tone="chromeStatus.tone">{{ chromeStatus.label }}</span>
          </header>
          <p v-if="chromeErrorText" class="note error" role="alert">{{ chromeErrorText }}</p>
          <p class="note">
            先允许使用，再点「连接 / 检查连接」，需在 Chrome 打开 <code>chrome://inspect/#remote-debugging</code> 开启远程调试。
          </p>
          <div class="action-row">
            <button
              type="button"
              class="soft-button"
              :disabled="device.chrome_busy && !device.chrome_enabled"
              @click="runDevice(device.chrome_enabled ? 'chrome_disable' : 'chrome_enable')"
            >
              {{ device.chrome_enabled ? "停用个人 Chrome" : "允许使用个人 Chrome" }}
            </button>
            <button
              type="button"
              class="primary-button"
              :disabled="device.chrome_busy || !device.chrome_enabled || device.chrome_checking"
              @click="runDevice('chrome_connect')"
            >
              连接 / 检查连接
            </button>
            <button type="button" class="soft-button" @click="runDevice('chrome_disconnect')">
              断开连接
            </button>
          </div>
          <details class="policy-details">
            <summary>连接等待与隐私说明</summary>
            <p class="note">
              Chrome 弹窗许可可能超过 10 秒；等待后再点检查会继续同一次连接，不需反复开关。这里仅检查状态与标签数量，不读取网页正文或展示标签地址。
            </p>
            <p class="note">
              断开不会关闭浏览器或标签页；停用会记住你的选择。网页输入仍需开启上方电脑输入并遵守任务权限。允许使用不等于已连接。
            </p>
          </details>
        </div>
      </template>
    </section>

    <p v-if="!ready" class="state-block">未连接后端，运行状态不可用。</p>

    <template v-else>
      <div class="summary" :data-tone="view?.tone ?? 'neutral'">
        <div class="summary-head">
          <h2>她还好吗</h2>
          <button type="button" class="text-button" :disabled="loading" @click="load">
            {{ loading ? "检查中…" : "重新检查" }}
          </button>
        </div>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="view?.tone ?? 'neutral'" aria-hidden="true"></span>
          <strong>{{ loading && !view ? "正在读取…" : view?.label ?? "未知" }}</strong>
          <span class="verdict-detail">{{ view?.detail }}</span>
        </p>
        <p v-if="error" class="note error" role="alert">{{ error }}</p>
        <p v-else-if="view?.observedAt" class="note">最近读取 {{ view.observedAt }}</p>
      </div>

      <section v-if="view && view.issues.length" class="block">
        <header class="block-head">
          <h2>需要处理</h2>
          <span class="block-meta">{{ view.issues.length }} 项</span>
        </header>
        <ul class="rows">
          <li v-for="issue in view.issues" :key="issue.title" class="list-row" :data-tone="issue.tone">
            <span class="list-main">{{ issue.title }}</span>
            <span class="list-meta">{{ issue.detail }}</span>
          </li>
        </ul>
      </section>

      <section v-if="view" class="block">
        <header class="block-head">
          <h2>服务</h2>
          <span class="block-meta">
            {{ view.services.filter((service) => service.ready).length }}/{{ view.services.length }} 就绪
          </span>
        </header>
        <p v-if="!view.failing.length" class="service-line">{{ healthyLine || "没有可读取的服务状态" }}</p>
        <ul v-else class="rows">
          <li
            v-for="service in view.services"
            :key="service.id"
            class="list-row"
            :data-tone="service.ready ? 'ok' : service.optional ? 'warn' : 'err'"
          >
            <span class="list-main">{{ service.label }}</span>
            <span class="list-meta">{{ service.optional ? "可选" : "必需" }}</span>
            <span class="list-tag" :data-tone="service.ready ? 'ok' : service.optional ? 'warn' : 'err'">
              {{ service.ready ? "可用" : service.status || "未就绪" }}
            </span>
            <span v-if="!service.ready" class="list-meta">{{ service.detail }}</span>
          </li>
        </ul>
      </section>

      <section v-if="view" class="block">
        <button type="button" class="disclosure" :aria-expanded="showDetails" @click="showDetails = !showDetails">
          <span class="disclosure-label">
            <Icon name="chevron" :size="14" class="disclosure-chevron" :class="{ open: showDetails }" />
            技术详情
          </span>
          <span class="block-meta">报问题时抄这些</span>
        </button>
        <ul v-if="showDetails" class="rows detail-rows">
          <li v-for="row in view.details" :key="row.label" class="list-row">
            <span class="list-main">{{ row.label }}</span>
            <span class="list-meta mono">{{ row.value }}</span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette keep showing through. */
.system-page {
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

h2,
h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

h3 {
  font-size: 14px;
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
.disclosure,
.primary-button,
.soft-button,
.danger-button {
  font: inherit;
  cursor: pointer;
}

.text-button,
.disclosure {
  padding: 0;
  border: 0;
  background: none;
  color: var(--flow-muted);
  font-size: 13px;
}

.primary-button,
.soft-button,
.danger-button {
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 13px;
  border: 1px solid var(--line);
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
}

.primary-button {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.55);
  background: var(--accent-soft, rgba(var(--accent-rgb, 168, 132, 79), 0.16));
  font-weight: 500;
}

.danger-button {
  border-color: color-mix(in srgb, var(--err) 52%, var(--line));
  color: var(--err);
}

.action-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.target-block,
.chrome-divider {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}

.target-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  color: var(--flow-muted);
}

.head-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.disclosure-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.disclosure-chevron {
  color: var(--muted);
  transform: rotate(-90deg);
  transition: transform 0.15s ease;
}

.disclosure-chevron.open {
  transform: rotate(0deg);
}

.policy-details {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.policy-details summary {
  width: fit-content;
  font-size: 12.5px;
  color: var(--flow-muted);
  cursor: pointer;
}

.policy-details summary:hover {
  color: var(--text);
}

.policy-details[open] {
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.52));
}

.target-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.target-row .target-field {
  flex: 1 1 260px;
  min-width: 0;
}

.target-row .field-select {
  max-width: none;
}

.target-actions {
  flex: none;
}

.field-select {
  width: 100%;
  max-width: 460px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.9));
  color: var(--text);
  font: inherit;
  font-size: 13.5px;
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

.text-button:disabled,
.primary-button:disabled,
.soft-button:disabled,
.danger-button:disabled,
.field-select:disabled {
  cursor: default;
  opacity: 0.55;
}

.verdict {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 20px;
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

.verdict-detail {
  color: var(--flow-muted);
  font-size: 13px;
  font-weight: 400;
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note code {
  font-family: var(--font-mono, "Cascadia Code", monospace);
  font-size: 12px;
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

.list-row[data-tone="err"] {
  border-color: color-mix(in srgb, var(--err) 45%, var(--line));
}

.list-row[data-tone="warn"] {
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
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

.list-tag[data-tone="err"] {
  color: var(--err);
}
</style>
