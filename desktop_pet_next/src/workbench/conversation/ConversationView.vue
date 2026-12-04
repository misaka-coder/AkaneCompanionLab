<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, watch } from "vue";
import type {
  MessageView,
  ResourceView,
  SessionView,
  ToolView,
  QuestionView,
} from "../app/models";
import Icon from "../ui/WorkbenchIcon.vue";
import { questionNeedsAttention } from "../app/models";
import QuestionCard from "./QuestionCard.vue";
import MessageStep from "./MessageStep.vue";
import RunEditsSummary from "./RunEditsSummary.vue";
import { conversationGroups, formatRunDuration, traceIsOpen, type ConversationGroup } from "./run-disclosure";
import { summarizeRunEdits, type RunEditsDigest } from "./run-edits";
import type { PreviewLease } from '../app/artifact-preview-cache';
const props = defineProps<{
  messages: MessageView[];
  session: SessionView;
  characterAvatar?: string;
  resources: ResourceView[];
  detailed: boolean;
  more?: boolean;
  loadingEarlier?: boolean;
  historyError?: string;
  questions?: QuestionView[];
  collaborationBusy?: boolean;
  branchEnabled?: boolean;
  acquireThumbnail?: (id:string,retry?:boolean)=>PreviewLease;
  nowPlaying?: { title: string; artist?: string; playing: boolean } | null;
}>();
const emit = defineEmits<{
  resource: [id: string];
  earlier: [];
  reading: [];
  latest: [];
  textMore: [message: MessageView];
  tool: [tool: ToolView];
  toolMore: [tool: ToolView];
  process: [tool: ToolView];
  answer: [question: QuestionView, selected: string[], custom: string];
  edit: [message:MessageView,text:string,done:(error?:string)=>void];
  prepareEdit: [message:MessageView,done:(error?:string)=>void];
  openCorner: [];
}>();
const scroll = ref<HTMLElement>();
// Reader choices outlive lazy history mounts, but never leak into another session.
const disclosure = reactive<Record<string, boolean>>({});
provide('workbench.disclosure', disclosure);
watch(() => props.session.id, () => {
  for (const key of Object.keys(disclosure)) delete disclosure[key];
  for (const key of Object.keys(workOpened)) delete workOpened[key];
});
const away = ref(false), unseen = ref(false), stuck = ref(true);
let pinning = 0;
let resized: ResizeObserver | undefined;
let anchor: {id: string; offset: number} | undefined;
const reading = ref<HTMLElement>();
const workOpened = reactive<Record<string, boolean>>({});
const pendingQuestions = computed(() => (props.questions || []).filter(questionNeedsAttention));
function earlier(retry = false) {
  const el = scroll.value;
  if (!el || props.loadingEarlier || !props.more || (props.historyError && !retry)) return;
  const top = el.getBoundingClientRect().top;
  const visible = [...el.querySelectorAll<HTMLElement>('[data-message-id]')]
    .find(node => node.getBoundingClientRect().bottom >= top);
  anchor = visible ? {id: visible.dataset.messageId!, offset: visible.getBoundingClientRect().top - top} : undefined;
  if (visible) stuck.value = false;
  emit('earlier');
}
function nearTop() {
  const el = scroll.value;
  if (el && el.scrollTop < 180 && (!stuck.value || el.scrollHeight <= el.clientHeight + 2)) earlier();
}
function scrolled() {
  const el = scroll.value;
  const wasAway = away.value;
  away.value = !!el && el.scrollHeight - el.scrollTop - el.clientHeight >= 90;
  if (away.value && !wasAway) emit('reading');
  if (!props.loadingEarlier && !anchor) stuck.value = !away.value;
  if (!away.value) unseen.value = false;
  nearTop();
}
/** One frame-locked write; the stream grows content every frame while pinned. */
function pin() {
  if (pinning) return;
  pinning = requestAnimationFrame(() => {
    pinning = 0;
    const el = scroll.value;
    if (!el || !stuck.value) return;
    el.scrollTop = el.scrollHeight;
    unseen.value = false;
  });
}
function bottom() {
  anchor = undefined;
  emit('latest');
  stuck.value = true;
  if (scroll.value) scroll.value.scrollTop = scroll.value.scrollHeight;
  away.value = unseen.value = false;
}
const groups = computed(() => conversationGroups(props.messages, props.session));
const groupEditsMap = computed(() => {
  const map = new Map<string, RunEditsDigest>();
  for (const group of groups.value) {
    if (!group.collapsible || !group.ended) continue;
    const digest = summarizeRunEdits(group.items);
    if (digest) map.set(group.id, digest);
  }
  return map;
});
const workOpen = (group: ConversationGroup) => traceIsOpen(group, props.detailed, workOpened, disclosure);
function toggleWork(group: ConversationGroup) { workOpened[group.id] = !workOpen(group); }
const nowSec = ref(Date.now() / 1000);
let runTimer: ReturnType<typeof setInterval> | undefined;
function isCurrentTimedRun(group: ConversationGroup): boolean {
  return group.active && !!group.runId && group.runId === props.session.runId &&
    ['running', 'queued'].includes(props.session.status) && typeof group.startedAt === 'number';
}
const hasTimedActiveGroup = computed(() => groups.value.some(isCurrentTimedRun));
watch(hasTimedActiveGroup, active => {
  if (runTimer) { clearInterval(runTimer); runTimer = undefined; }
  if (!active) return;
  nowSec.value = Date.now() / 1000;
  runTimer = setInterval(() => { nowSec.value = Date.now() / 1000; }, 1000);
}, { immediate: true });
function runDurationLabel(group: ConversationGroup): string {
  if (typeof group.startedAt !== 'number') return '';
  if (isCurrentTimedRun(group)) return formatRunDuration(Math.max(0, nowSec.value - group.startedAt));
  if (group.ended && typeof group.endedAt === 'number' && group.endedAt >= group.startedAt) {
    return `用时 ${formatRunDuration(group.endedAt - group.startedAt)}`;
  }
  return '';
}
const pending=computed(()=>['running','queued'].includes(props.session.status) &&
  !props.messages.some(m=>['waiting','thinking','streaming'].includes(m.phase || '') || m.tools?.some(t=>t.status==='running')));
const emptyProjectLabel = computed(() => {
  const p = props.session.project ?? props.session.projectSummary;
  return p?.name || p?.working_directory || '';
});
const emptyLead = computed(() => {
  if (props.session.branch) return '这是从已有对话分出的会话。此前的对话从分支记录读取，无需先发送消息。';
  if (props.session.archived) {
    return props.session.kind === 'character'
      ? '这是一段已归档的对话，恢复后可以继续交流。'
      : '这是一个已归档的工作会话，恢复后可继续使用。';
  }
  return props.session.kind === 'character'
    ? '书桌已经收拾好了，随时可以从下方开始聊。'
    : '这是一个新的工作会话，可以在下方说明任务或拖入参考文件。';
});
const emptyIdentityChip = computed(() => {
  if (props.session.kind === 'agent') return '工作会话';
  if (props.session.speaker && props.session.speaker !== props.session.name) {
    return `与 ${props.session.speaker} 对话`;
  }
  return '';
});
const emptyGreeting = computed(() => {
  const hour = new Date().getHours();
  if (hour < 6) return '夜深了 · 桌灯还亮着';
  if (hour < 11) return '早安 · 书桌已备好';
  if (hour < 14) return '午安 · 稍作小憩';
  if (hour < 18) return '午后时光';
  if (hour < 22) return '傍晚好 · 慢慢聊';
  return '深夜台灯下';
});
const last = () => props.messages.at(-1);
watch(
  [() => props.session.id, () => props.messages[0]?.id, () => last()?.id,
    () => (last()?.streamText ?? last()?.text ?? "").length,
    () => (last()?.streamReasoning ?? last()?.reasoning ?? "").length,
    () => last()?.tools?.map(t => `${t.id}:${t.processStatus}:${t.processOutput?.length}`).join('|')],
  async (next, previous) => {
    if (!scroll.value) return;
    if (next[0] !== previous?.[0]) {
      // A different conversation: always open at its newest message.
      stuck.value = true;
      unseen.value = false;
      pin();
      return;
    }
    if (next[1] !== previous?.[1] && anchor) {
      const saved = anchor;
      await nextTick();
      const el = scroll.value;
      if (el) {
        const node = [...el.querySelectorAll<HTMLElement>('[data-message-id]')].find(n => n.dataset.messageId === saved.id);
        if (node) el.scrollTop += node.getBoundingClientRect().top - el.getBoundingClientRect().top - saved.offset;
      }
      anchor = undefined;
      return;
    }
    if (stuck.value) pin(); else unseen.value = true;
  },
);
watch(() => props.loadingEarlier, async (busy, wasBusy) => {
  if (busy || !wasBusy) return;
  await nextTick();
  anchor = undefined;
  nearTop();
});
watch(() => props.more, () => { void nextTick(nearTop); });
onMounted(() => {
  pin();
  resized = new ResizeObserver(() => { if (stuck.value) pin(); });
  if (reading.value) resized.observe(reading.value);
  // A conversation may consist solely of pre-workbench history.
  if (!props.messages.length) nearTop();
});
onBeforeUnmount(() => { resized?.disconnect(); cancelAnimationFrame(pinning); if (runTimer) clearInterval(runTimer); });
</script>
<template>
  <div class="conversation-viewport">
  <section
    ref="scroll"
    class="conversation-scroll"
    :aria-label="detailed ? '执行轨迹' : '对话记录'"
    @scroll="scrolled"
  >
    <div ref="reading" class="conversation-reading">
      <div class="history-status" :aria-busy="loadingEarlier">
        <span v-if="loadingEarlier" role="status">正在读取更早记录…</span>
        <button v-else-if="historyError" class="text-button" :title="historyError" @click="earlier(true)">读取历史失败，重试</button>
      </div>
      <div v-if="!messages.length && !pending" class="conversation-empty">
        <div class="desk-welcome-note">
          <span class="empty-greeting">{{ emptyGreeting }}</span>
          <img
            v-if="session.kind === 'character' && characterAvatar"
            class="empty-avatar"
            :src="characterAvatar"
            :alt="session.speaker || session.name"
          />
          <span v-else class="empty-mark">
            <Icon :name="session.kind === 'character' ? 'sparkles' : 'chat'" :size="28" />
          </span>
          <h1>{{ session.name }}</h1>
          <p class="empty-lead">{{ emptyLead }}</p>
          <div v-if="emptyProjectLabel || session.model || emptyIdentityChip" class="empty-meta">
            <span v-if="emptyIdentityChip" class="empty-chip">
              <Icon :name="session.kind === 'character' ? 'user' : 'capabilities'" :size="13" />
              <span>{{ emptyIdentityChip }}</span>
            </span>
            <span v-if="emptyProjectLabel" class="empty-chip" :title="emptyProjectLabel">
              <Icon name="folder" :size="13" />
              <span>{{ emptyProjectLabel }}</span>
            </span>
            <span v-if="session.model" class="empty-chip" :title="session.model">
              <Icon name="cpu" :size="13" />
              <span>{{ session.model }}</span>
            </span>
          </div>
          <p v-if="!session.archived && !session.branch" class="empty-hint">直接输入开始对话，或把参考文件拖到下方输入区</p>
          <button
            v-if="nowPlaying"
            type="button"
            class="empty-music-pill"
            :title="`打开她的角落：${nowPlaying.title}`"
            @click="emit('openCorner')"
          >
            <span class="empty-music-dot" :class="{ 'is-playing': nowPlaying.playing }" aria-hidden="true"></span>
            <Icon name="music" :size="13" />
            <span class="empty-music-label">
              {{ nowPlaying.playing ? '正在共听' : '已暂停' }} · {{ nowPlaying.title }}
              <template v-if="nowPlaying.artist"> — {{ nowPlaying.artist }}</template>
            </span>
            <span class="empty-music-go">她的角落</span>
          </button>
        </div>
      </div>
      <template v-for="group in groups" :key="group.id">
        <div v-if="group.role === 'event'" class="handoff-event">
          <Icon name="handoff" :size="16" /><span>{{ group.speaker }}</span
          ><span>{{ group.items[0].text }}</span>
        </div>
        <article v-else class="conversation-message" :class="group.role">
          <div class="message-body">
            <template v-if="group.collapsible">
              <details v-if="group.trace.length" class="run-work-summary" :data-run-id="group.runId" :open="workOpen(group)">
                <summary @click.prevent="toggleWork(group)"><Icon name="chevron" :size="14" />{{ group.active ? '正在执行' : group.ended && group.outcome === 'failed' ? '执行失败' : group.ended && group.outcome === 'stopped' ? '执行已停止' : '执行过程' }}<span v-if="runDurationLabel(group)" class="trace-duration">{{ runDurationLabel(group) }}</span><span v-if="group.toolCount" class="trace-count">{{ group.toolCount }} 次工具调用</span><strong v-if="group.attention && !group.ended" class="trace-attention" role="status">有异常或待处理</strong></summary>
                <div v-if="workOpen(group)" class="run-work-timeline">
                  <MessageStep v-for="message in group.trace" :key="message.id" :message="message" :trace-only="message.isFinal" :suppress-live="!group.active || (!!session.runId && session.runId !== group.runId)" :session-kind="session.kind" :character-avatar="characterAvatar" :acquire-thumbnail="acquireThumbnail" :resources="resources" :questions="questions" :detailed="detailed" :branch-enabled="branchEnabled" @edit="(m,t,done) => emit('edit',m,t,done)" @prepare-edit="(m,done) => emit('prepareEdit',m,done)" @resource="emit('resource',$event)" @text-more="emit('textMore',$event)" @tool="emit('tool',$event)" @tool-more="emit('toolMore',$event)" @process="emit('process',$event)" />
                </div>
              </details>
              <MessageStep v-for="message in group.final" :key="'final:'+message.id" :message="message" body-only :session-kind="session.kind" :character-avatar="characterAvatar" :acquire-thumbnail="acquireThumbnail" :resources="resources" :questions="questions" :detailed="detailed" :branch-enabled="branchEnabled" @edit="(m,t,done) => emit('edit',m,t,done)" @prepare-edit="(m,done) => emit('prepareEdit',m,done)" @resource="emit('resource',$event)" @text-more="emit('textMore',$event)" @tool="emit('tool',$event)" @tool-more="emit('toolMore',$event)" @process="emit('process',$event)" />
              <RunEditsSummary v-if="groupEditsMap.get(group.id)" :digest="groupEditsMap.get(group.id)!" @text-more="emit('textMore', $event)" />
            </template>
            <MessageStep v-else v-for="message in group.items" :key="message.id" :message="message" :session-kind="session.kind" :character-avatar="characterAvatar" :acquire-thumbnail="acquireThumbnail" :resources="resources" :questions="questions" :detailed="detailed" :branch-enabled="branchEnabled" @edit="(m,t,done) => emit('edit',m,t,done)" @prepare-edit="(m,done) => emit('prepareEdit',m,done)" @resource="emit('resource',$event)" @text-more="emit('textMore',$event)" @tool="emit('tool',$event)" @tool-more="emit('toolMore',$event)" @process="emit('process',$event)" />
          </div>
        </article>
      </template>
      <div v-if="pending" class="pending-run">
        <div v-if="groups.at(-1)?.role !== 'assistant'" class="message-heading">
          <span class="message-avatar">{{ session.speaker.slice(0,1) }}</span><strong>{{ session.speaker }}</strong>
        </div>
        <div class="model-phase" role="status"><span class="activity-dot"></span>{{ session.status === 'queued' ? '等待执行' : '正在处理' }}</div>
      </div>
      <QuestionCard v-for="question in pendingQuestions" :key="question.question_id" :question="question" :busy="collaborationBusy" @answer="(q,s,c) => emit('answer',q,s,c)" />
      <slot v-if="detailed" />
    </div>
  </section>
  <button v-if="away" class="jump-bottom quiet-button" @click="bottom"><Icon name="chevron" :size="15" />{{ unseen ? '有新内容' : '回到底部' }}</button>
  </div>
</template>
<style scoped>
.conversation-message.assistant > .message-body { margin-left: 0; }
</style>
