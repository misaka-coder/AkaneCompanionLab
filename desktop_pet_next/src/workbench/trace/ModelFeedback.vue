<script setup lang="ts">
import { computed, inject, onBeforeUnmount, reactive, ref, watch } from "vue";
import FollowOutput from "../ui/FollowOutput.vue";
import type { MessageView } from "../app/models";
const props=defineProps<{message:MessageView;detailed:boolean;suppressLive?:boolean}>();
const now=ref(Date.now());
const disclosure = inject<Record<string, boolean>>('workbench.disclosure', reactive({}));
// Only explicit summary activation takes ownership; programmatic toggle events
// must not accidentally turn an automatic default into a reader preference.
const thinking = computed(() => !props.suppressLive && props.message.phase === 'thinking');
const open = computed(() => disclosure[`reasoning:${props.message.id}`] ?? (props.detailed || thinking.value));
function toggleReasoning() { disclosure[`reasoning:${props.message.id}`] = !open.value; }
const requestOpen = computed({ get: () => disclosure[`request:${props.message.id}`] ?? false, set: value => { disclosure[`request:${props.message.id}`] = value; } });
const active=computed(()=>!props.suppressLive && ["waiting","thinking","streaming"].includes(props.message.phase || ""));
let timer:ReturnType<typeof setInterval>|undefined;
watch(active,value=>{clearInterval(timer);if(value){now.value=Date.now();timer=setInterval(()=>{now.value=Date.now();},1000);}},{immediate:true});
onBeforeUnmount(()=>clearInterval(timer));
const seconds=computed(()=>{
  const elapsed=props.message.timing?.elapsed_ms ?? (active.value && props.message.startedAt ? Math.max(0,now.value-props.message.startedAt*1000) : null);
  return elapsed == null ? null : (elapsed/1000).toFixed(1);
});
const quietSeconds = computed(() => {
  const at = props.message.lastVisibleDeltaAt;
  if (!active.value || !at) return null;
  const quiet = Math.floor(now.value / 1000 - at);
  return quiet >= 10 ? quiet : null;
});
const label=computed(()=>({waiting:"等待模型",thinking:"思考中",streaming:"正在输出",completed:"已思考",inactive:"",failed:props.message.failureKind === 'read_timeout' ? "请求失败：读取超时" : props.message.failureKind === 'stream_interrupted' ? "请求失败：响应流中断" : "请求失败",stopped:"已停止"})[props.message.phase || "completed"]);
const reasoningPreview = computed(() => {
  const source = props.message.streamReasoning ?? props.message.reasoning ?? '';
  const firstLine = source
    .split(/\r?\n/)
    .map(line => line.replace(/^[#>*\-\s]+/, '').trim())
    .find(Boolean) || '';
  return firstLine.length > 72 ? `${firstLine.slice(0, 72)}…` : firstLine;
});
</script>
<template>
  <div class="model-feedback" v-if="message.phase">
    <details v-if="message.reasoning" class="reasoning-block" :open="open">
      <summary @click.prevent="toggleReasoning"><span v-if="thinking" class="activity-dot"></span><span class="reasoning-label">{{ thinking ? '思考中' : '思考过程' }}</span><span v-if="!open && !thinking && reasoningPreview" class="reasoning-preview">{{ reasoningPreview }}</span><span v-if="thinking && seconds !== null" class="feedback-time" title="本次模型请求已用时间，不是独立思考耗时">{{ seconds }}s</span></summary>
      <FollowOutput class="reasoning-content" :text="message.streamReasoning ?? message.reasoning" />
    </details>
    <div v-if="(active && (!message.reasoning || message.phase === 'streaming')) || message.phase === 'failed' || message.phase === 'stopped'" class="model-phase" role="status">
      <span v-if="active" class="activity-dot"></span>{{ label }}<span v-if="seconds !== null" class="feedback-time">{{ seconds }}s</span>
    </div>
    <p v-if="quietSeconds !== null" class="request-quiet muted" title="按后端最近一次可显示的思考或正文增量计时；不代表请求已经超时。">已 {{ quietSeconds }} 秒无新增可见输出</p>
    <details v-if="detailed && (message.timing || message.usage) && !active" class="request-details" :open="requestOpen">
      <summary aria-label="查看模型请求详情" title="模型请求详情，与单条工具详情分开" @click.prevent="requestOpen = !requestOpen"><span>模型请求</span><span v-if="seconds !== null">{{ seconds }} s</span><span class="request-info-icon" aria-hidden="true">ⓘ</span></summary>
      <div class="request-popover">
      <div>模型 {{ message.model || '—' }}</div>
      <div v-if="seconds !== null">请求耗时 {{ seconds }}s</div>
      <div>输入 {{ message.usage?.input_tokens == null ? '未报告' : message.usage.input_tokens.toLocaleString() }} · 输出 {{ message.usage?.output_tokens == null ? '未报告' : message.usage.output_tokens.toLocaleString() }}</div>
      <div v-if="message.timing">首个响应 {{ message.timing.first_response_ms == null ? '—' : (message.timing.first_response_ms/1000).toFixed(2)+'s' }} · 正文开始 {{ message.timing.first_text_ms == null ? '—' : (message.timing.first_text_ms/1000).toFixed(2)+'s' }}</div>
      <div>缓存命中 {{ message.usage?.cached_tokens == null ? '未报告' : message.usage.cached_tokens.toLocaleString() }} token<span v-if="message.usage?.reasoning_tokens != null"> · 思考 {{ message.usage.reasoning_tokens.toLocaleString() }} token</span></div>
      </div>
    </details>
  </div>
</template>
<style scoped>
/* V10 thinking-demo.css: plain 13px neutral text, bounded local scroll. */
.model-feedback { display: contents; }
.request-quiet { margin: 2px 0 6px; font-size: 12px; }
.reasoning-block { margin: 12px 0; min-width: 0; border: 0; background: transparent; color: var(--muted); }
.reasoning-block > summary { padding: 9px 0; font-size: 13px; line-height: 1.6; }
.reasoning-content { max-height: 260px; overflow: auto; overscroll-behavior: contain; padding: 14px 18px; scrollbar-gutter: stable; font: 13px/1.7 var(--sans, sans-serif); white-space: pre-wrap; overflow-wrap: anywhere; color: var(--muted); background: var(--surface); border-left: 2px solid var(--line-strong, var(--line)); border-radius: 0 6px 6px 0; opacity: 1; }
.request-details { position: relative; width: fit-content; margin: 0 10px 0 auto; padding: 0; border: 0; background: transparent; font-size: 11px; }
.request-details > summary { display: flex; align-items: center; gap: 8px; list-style: none; padding: 3px 0; color: var(--muted); cursor: pointer; font-size: 11px; line-height: 18px; }
.request-info-icon { display: inline-flex; align-items: center; justify-content: center; width: 18px; height: 18px; font-size: 14px; }
.request-details > summary::after { content: none; }
.request-details > summary::-webkit-details-marker { display: none; }
.request-popover { position: absolute; top: 28px; right: 0; z-index: 5; width: min(320px, 70vw); max-height: 220px; overflow: auto; padding: 12px; border: 1px solid var(--line-strong, var(--line)); border-radius: 8px; background: var(--surface); color: var(--text); box-shadow: var(--dialog-shadow); line-height: 1.8; overflow-wrap: anywhere; }
@media(max-width:680px) { .reasoning-content { padding: 12px; } }
</style>
