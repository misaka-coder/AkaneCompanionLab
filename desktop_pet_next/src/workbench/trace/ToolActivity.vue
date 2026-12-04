<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import type { ToolView } from "../app/models";
import { statusLabel } from "../app/models";
import { shownToolStatus as shownStatus, toolStatusLabel } from './tool-outcome';
import Icon from "../ui/WorkbenchIcon.vue";
import CopyButton from "../ui/CopyButton.vue";
import CodeBlock from "../ui/CodeBlock.vue";
import FollowOutput from "../ui/FollowOutput.vue";
import { createTyping, type PacedMessage } from "../app/typing";
import { toolNeedsAttention } from '../conversation/run-disclosure';
const props = defineProps<{ tools: ToolView[]; detailed?: boolean }>();
const emit = defineEmits<{
  resource: [id: string];
  tool: [tool: ToolView];
  more: [tool: ToolView];
  process: [tool: ToolView];
}>();
const visibleCount = ref(100);
const visible = computed(() => props.tools.slice(-visibleCount.value));
const opened = inject<Record<string, boolean>>('workbench.disclosure', reactive({}));
// Trace mode and a newly returned process receipt must not expand long output.
// Only the reader's explicit choice opens a tool and starts its detail polling.
const isOpen = (tool: ToolView) => opened[`tool:${tool.id}`] ?? false;
const outputs = reactive(new Map<string, PacedMessage>());
const typing = createTyping({drain: 0.18, maxRate: 8000});
let timer: ReturnType<typeof setTimeout> | undefined;
let clockTimer: ReturnType<typeof setInterval> | undefined;
const now = ref(Date.now() / 1000);
const pending = (tool: ToolView) => !tool.resultSequence && ['running', 'queued'].includes(tool.status);
const runningProcesses = () => document.visibilityState !== 'hidden' ? visible.value.filter(t =>
  isOpen(t) && t.process && !t.processError && ['running', 'queued'].includes(t.processStatus || t.status)) : [];
function poll() {
  timer = undefined;
  for (const tool of runningProcesses()) emit('process', tool);
  if (runningProcesses().length) timer = setTimeout(poll, 400);
}
function follow() {
  const waiting = document.visibilityState !== 'hidden' && visible.value.some(t => isOpen(t) && pending(t));
  if (waiting && !clockTimer) {
    now.value = Date.now() / 1000;
    clockTimer = setInterval(() => { now.value = Date.now() / 1000; }, 1000);
  } else if (!waiting) { clearInterval(clockTimer); clockTimer = undefined; }
  if (!runningProcesses().length) { clearTimeout(timer); timer = undefined; }
  else if (!timer) timer = setTimeout(poll, 0);
}
watch(() => visible.value.map(t => `${t.id}:${t.inputSequence}:${t.resultSequence}:${isOpen(t)}`).join('|'), () => {
  for (const tool of visible.value) if (isOpen(tool) && !tool.error &&
    ((tool.inputSequence && tool.inputText === undefined) || (tool.resultSequence && !tool.outputLoaded))) emit('tool', tool);
  follow();
}, {immediate: true});
watch(() => visible.value.map(t => [t.id, t.processOutput, t.processStatus, t.processError, isOpen(t)]), () => {
  for (const tool of visible.value) {
    const output = outputs.get(tool.id) || reactive({id: tool.id, text: ''});
    output.text = tool.processOutput || '';
    outputs.set(tool.id, output);
    typing.follow(output, isOpen(tool) && (tool.processStatus || tool.status) === 'running');
  }
  follow();
});
onMounted(() => document.addEventListener('visibilitychange', follow));
onBeforeUnmount(() => { clearTimeout(timer); clearInterval(clockTimer); typing.reset(); document.removeEventListener('visibilitychange', follow); });
function toolCategory(name: string) {
  if (['run_command','read_task_output','exec_run','exec_status','write_command_input'].includes(name)) return '命令';
  if (['workspace_write','write_file'].includes(name)) return '写入';
  if (['workspace_patch','apply_file_patch','apply_patch','workspace_edit','edit_file','edit'].includes(name)) return '编辑';
  if (['read_file','read_text_file','project_inspect','inspect_attachment','browse_memory','open_memory','web_search'].includes(name)) return '读取';
  return '调用';
}
function compactCommandTarget(raw: string): string {
  const text = String(raw || '').trim();
  if (!text) return '';
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (lines.length <= 1) return text;
  const isBoilerplate = (line: string) =>
    /^\$ErrorActionPreference\b/i.test(line)
    || /^set\s+-[a-z]+/i.test(line)
    || /^(?:Set-Location|cd|Push-Location)\b/i.test(line)
    || /^@['"]$/.test(line)
    || /^['"]@\s*\|/.test(line)
    || /^Write-Output\s+["']===.*===["']$/i.test(line)
    || /^\$[A-Za-z_]\w*\s*=\s*@?\($/.test(line)
    || /^\)$/.test(line)
    || /^["'][^"']+["'],?$/.test(line)
    || /^(?:import|from)\s+[A-Za-z0-9_.]/.test(line)
    || /^#\s*$/.test(line);
  const docLine = lines.find(line => /^"""[^"]+"""$/.test(line));
  if (docLine && lines.some(line => /^@['"]$/.test(line))) {
    return docLine.slice(3, -3).trim();
  }
  const meaningful = lines.find(line => !isBoilerplate(line));
  return (meaningful || lines[0]).replace(/\s+`$/, '').trim();
}
function toolSummary(tool: ToolView) {
  const rawTarget = toolKind(tool.name) === 'command' ? compactCommandTarget(tool.target) : tool.target;
  const target = rawTarget || (
    tool.name === 'read_task_output' || tool.name === 'exec_status' ? '读取任务输出'
      : tool.name === 'cancel_task' || tool.name === 'exec_cancel' ? '取消任务'
        : tool.name === 'write_command_input' ? '向命令写入输入'
          : ''
  );
  if (toolCategory(tool.name) !== '调用') return target;
  if (!tool.target || tool.target === tool.name) return tool.name;
  return `${tool.name} · ${tool.target}`;
}
// The projection initializes input to {}; that is not evidence of empty arguments.
function inputState(tool: ToolView) {
  if (tool.inputText !== undefined) return tool.inputText.trim() ? 'loaded' : 'empty';
  if (tool.inputSequence) return tool.error ? 'error' : 'loading';
  return Object.keys(tool.input).length ? 'loaded' : 'unavailable';
}
// Colour is only a reading aid for known operations, never a permission or outcome.
function toolKind(name:string) {
  if (['run_command','read_task_output','exec_run','exec_status','write_command_input'].includes(name)) return 'command';
  if (['workspace_write','workspace_patch','write_file','apply_file_patch','apply_patch','edit_file','edit'].includes(name)) return 'edit';
  if (['read_file','read_text_file','project_inspect','inspect_attachment','browse_memory','open_memory','web_search'].includes(name)) return 'read';
  if (['akane.image-generation.run.v1','akane.document-writer.compose.v1','render_card'].includes(name)) return 'generate';
  return 'other';
}
function toggle(tool: ToolView) {
  opened[`tool:${tool.id}`] = !isOpen(tool);
}
const ms = (value: number) => value < 1000 ? `${value.toFixed(0)} ms` : `${(value / 1000).toFixed(2)} s`;
const seconds = (value: number) => value < 60 ? `${Math.floor(value)} 秒` : `${Math.floor(value / 60)} 分 ${Math.floor(value % 60)} 秒`;
function emptyOutput(tool: ToolView) {
  if (tool.error) return '工具输出读取失败。';
  if (pending(tool)) return ['read_task_output', 'exec_status'].includes(tool.name)
    ? '正在等待进程输出…' : '等待工具返回…';
  if (tool.resultSequence && !tool.outputLoaded) return '正在读取工具回执…';
  return tool.status === 'failed' ? '工具已失败，本次没有文本输出。' : '本次工具回执没有文本输出。';
}
</script>
<template>
  <div class="tool-activity" aria-label="工具执行记录">
    <p v-if="tools.slice(0, -visibleCount).some(toolNeedsAttention)" class="tool-earlier-alert" role="alert">较早工具中有异常或待处理，请展开更早的工具查看。</p>
    <button v-if="tools.length > visibleCount" class="text-button" @click="visibleCount += 100">显示更早的工具（{{ tools.length - visibleCount }}）</button>
    <details
      v-for="tool in visible"
      :key="tool.id"
      :open="isOpen(tool)"
      class="tool-entry"
      :data-status="shownStatus(tool)"
      :data-kind="toolKind(tool.name)"
    >
      <summary @click.prevent="toggle(tool)" :aria-expanded="isOpen(tool)" :title="isOpen(tool) ? '收起调用详情' : '查看调用详情'">
        <span class="tool-status" :class="shownStatus(tool)" :title="toolStatusLabel[shownStatus(tool)] + (tool.error || tool.processError ? ' · 读取失败' : '')"
          ><Icon
            :name="
              shownStatus(tool) === 'failed'
                ? 'alert'
                : shownStatus(tool) === 'stopped'
                  ? 'stop'
                  : shownStatus(tool) === 'completed'
                    ? 'check'
                    : shownStatus(tool) === 'unchanged' || shownStatus(tool) === 'process_exit' ? 'minus' : 'more'
            "
            :size="15" /><span class="sr-only">{{ toolStatusLabel[shownStatus(tool)] }}{{ tool.error || tool.processError ? ' · 读取失败' : '' }}</span></span
        ><span class="tool-name" :title="tool.name">{{ toolCategory(tool.name) }}</span
        ><span class="tool-target" :title="tool.target">{{ toolSummary(tool) }}</span
        ><span class="tool-duration" title="工具总耗时：包含准入、等待和执行，未报告时显示横线，详情可查看阶段计时">{{
          tool.duration || '—'
        }}</span>
      </summary>
      <div class="tool-details">
        <div class="tool-details-heading">
          <span>{{ toolStatusLabel[shownStatus(tool)] }}</span
          ><button
            v-if="tool.resourceId"
            class="text-button"
            @click="emit('resource', tool.resourceId)"
          >
            {{ tool.resourceId === "diff" ? "查看差异" : "打开文件"
            }}<Icon name="external" :size="13" />
          </button>
        </div>
        <p v-if="tool.failureReason" class="tool-failure-reason">调用失败原因：{{ tool.failureReason }}</p>
        <div v-if="tool.duration" class="tool-timing">
          <span>工具总耗时 {{ tool.duration }}</span>
          <span v-if="tool.timing?.admission_ms != null">准入 {{ ms(tool.timing.admission_ms) }}</span>
          <span v-if="tool.timing?.business_execution_ms != null" title="工具业务调用链，包含宿主策略与结果处理，不是纯磁盘读取">业务执行 {{ ms(tool.timing.business_execution_ms) }}</span>
          <span v-if="tool.timing?.foreground_wait_ms != null">前台等待 {{ ms(tool.timing.foreground_wait_ms) }}（包含执行，阶段不相加）</span>
        </div>
        <div class="tool-section-label">参数</div>
        <CodeBlock v-if="inputState(tool) === 'loaded'" :text="tool.inputText ?? JSON.stringify(tool.input, null, 2)" language="json" />
        <p v-else class="tool-input-placeholder" :role="inputState(tool) === 'error' ? 'alert' : 'status'">{{
          inputState(tool) === 'loading' ? '正在读取调用参数…' : inputState(tool) === 'error' ? '调用参数读取失败，请重试。' : inputState(tool) === 'empty' ? '本次参数记录为空。' : '没有可读取的调用参数记录。'
        }}</p>
        <component :is="tool.status === 'unchanged' ? 'details' : 'div'" class="tool-result-body">
        <summary v-if="tool.status === 'unchanged'">查看原始回执</summary>
        <div class="tool-section-label">输出 <CopyButton v-if="tool.output" :text="tool.output" :label="tool.outputTotal && tool.outputTotal > tool.output.length ? '复制已加载工具输出' : '复制工具输出'" /></div>
        <pre
          v-if="tool.output"
          class="tool-output"
          :class="{ 'is-error': tool.status === 'failed' }"
          >{{ tool.output }}</pre>
        <p v-else class="tool-output-placeholder" role="status">
          {{ emptyOutput(tool) }}
          <span v-if="pending(tool) && tool.startedAt">本次调用已等待 {{ seconds(Math.max(0, now - tool.startedAt)) }}</span>
        </p>
        <button
          v-if="
            tool.outputTotal &&
            tool.output.length < tool.outputTotal &&
            tool.outputOffset !== null
          "
          class="text-button"
          @click="emit('more', tool)"
        >
          继续读取输出
        </button>
        </component>
        <p v-if="tool.error" role="alert">{{ tool.error }}</p>
        <button v-if="tool.error" class="text-button" @click="emit('tool', tool)">重试读取调用详情</button>
        <button
          v-if="tool.process"
          class="text-button"
          @click="emit('process', tool)"
        >
          {{ tool.processError ? '重试读取进程' : '刷新进程输出' }}
        </button>
        <p v-if="tool.processError" role="alert">{{ tool.processError }}</p>
        <div v-if="tool.processStatus" class="tool-section-label">进程：{{ statusLabel[tool.processStatus] }} {{ tool.processReason }}</div>
        <div v-if="tool.processProgress" class="tool-timing">
          <span v-if="tool.processProgress.elapsed_seconds != null">进程已运行 {{ seconds(tool.processProgress.elapsed_seconds) }}</span>
          <span v-if="tool.processProgress.output_bytes != null">已捕获输出 {{ tool.processProgress.output_bytes }} 字节</span>
          <span v-if="tool.processProgress.output_idle_seconds != null">无新增输出 {{ seconds(tool.processProgress.output_idle_seconds) }}</span>
        </div>
        <p v-if="tool.processStatus && !tool.processOutput && !tool.processError" class="tool-output-placeholder">
          {{ ['running', 'queued'].includes(tool.processStatus) ? '进程仍在运行，尚未读取到输出。' : ['completed', 'failed', 'stopped'].includes(tool.processStatus) ? '进程已结束，本次没有新增输出。' : '当前没有可显示的进程输出。' }}
        </p>
        <FollowOutput v-if="tool.processOutput" class="tool-output process-output" :text="outputs.get(tool.id)?.streamText ?? tool.processOutput" />
        <CopyButton v-if="tool.processOutput" :text="tool.processOutput" label="复制进程输出" />
        <div v-if="tool.processExitCode !== undefined" class="exit-code">进程退出码 {{ tool.processExitCode }}</div>
        <div v-if="tool.exitCode !== undefined" class="exit-code">
          退出码 {{ tool.exitCode }}
        </div>
      </div>
    </details>
  </div>
</template>
<style scoped>
/* V10: a reading row, not another message card. State and type are separate. */
.tool-activity { margin: 10px 0; }
.tool-entry { border: 0; background: transparent; font-size: 13px; }
.tool-entry > summary { display: grid; grid-template-columns: 18px 46px minmax(0, 1fr) 68px; align-items: center; gap: 8px; min-height: 40px; padding: 8px 10px; margin-left: 0; border-radius: 8px; list-style: none; cursor: pointer; }
.tool-entry > summary::-webkit-details-marker { display: none; }
.tool-entry > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.tool-entry[open] > summary { background: var(--accent-soft); box-shadow: inset 0 0 0 1px var(--line-strong, var(--line)); }
.tool-entry > summary:hover { background: var(--accent-soft); }
.tool-entry .tool-name { max-width: 150px; font: 13px var(--sans, "Segoe UI", sans-serif); }
.tool-entry .tool-target { color: var(--text); }
.tool-entry .tool-duration { margin-left: 0; font-size: 11px; color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; text-align: right; overflow: hidden; text-overflow: ellipsis; }
.tool-input-placeholder { color: var(--muted); font-size: 12px; }
.tool-entry .tool-details { max-height: 220px; overflow: auto; overscroll-behavior: contain; margin: 5px 10px 12px 36px; padding: 10px 12px; border: 1px solid var(--line-strong, var(--line)); border-radius: 8px; background: var(--surface); }
.tool-entry .tool-details :deep(.source-code) { margin: 4px 0 10px; }
.tool-entry[data-kind="read"] .tool-name { color: var(--tool-read, #4e668e); }
.tool-entry[data-kind="edit"] .tool-name { color: var(--tool-edit, #7c528f); }
.tool-entry[data-kind="command"] .tool-name { color: var(--tool-command, #8b5938); }
.tool-entry[data-kind="generate"] .tool-name { color: var(--tool-generate, #326e6b); }
.tool-status.running, .tool-status.queued { color: var(--tool-read, #4e668e); }
.tool-status.stopped, .tool-status.unchanged, .tool-status.process_exit { color: var(--muted); }
.tool-result-body > summary { cursor: pointer; color: var(--muted); }
.tool-earlier-alert { font-size: 12px; color: var(--err, #b45335); }
@media (max-width: 680px) {
  .tool-entry > summary { grid-template-columns: 14px 32px minmax(0, 1fr) 58px; gap: 4px; padding: 8px 4px; font-size: 11px; }
  .tool-entry .tool-name { font-size: 11px; max-width: 80px; }
  .tool-entry .tool-duration { display: block; font-size: 10px; }
  .tool-entry .tool-details { margin-left: 22px; margin-right: 0; }
}
</style>
