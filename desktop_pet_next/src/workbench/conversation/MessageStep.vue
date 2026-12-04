<script setup lang="ts">
import { computed, inject, nextTick, reactive, watch } from 'vue';
import type { MessageView, QuestionView, ResourceView, SessionView, ToolView } from '../app/models';
import UserMessage from './UserMessage.vue';
import ForkAfterButton from './ForkAfterButton.vue';
import ModelFeedback from '../trace/ModelFeedback.vue';
import ToolActivity from '../trace/ToolActivity.vue';
import DiffView from '../resources/DiffView.vue';
import RichText from '../ui/RichText.vue';
import CopyButton from '../ui/CopyButton.vue';
import Icon from '../ui/WorkbenchIcon.vue';
import Thumbnail from '../resources/Thumbnail.vue';
import SessionAvatar from '../sessions/SessionAvatar.vue';
import type { PreviewLease } from '../app/artifact-preview-cache';
import { needsNextPage, pageMarker } from './message-paging';
const props = defineProps<{message: MessageView; resources: ResourceView[]; questions?: QuestionView[]; detailed: boolean; traceOnly?: boolean; bodyOnly?: boolean; suppressLive?: boolean; branchEnabled?: boolean; sessionKind?: SessionView['kind']; characterAvatar?: string; acquireThumbnail?: (id:string,retry?:boolean)=>PreviewLease}>();
const emit = defineEmits<{resource: [id:string]; edit: [message:MessageView,text:string,done:(error?:string)=>void]; prepareEdit: [message:MessageView,done:(error?:string)=>void]; textMore: [message:MessageView]; tool: [tool:ToolView]; toolMore: [tool:ToolView]; process: [tool:ToolView]}>();
const disclosure = inject<Record<string, boolean>>('workbench.disclosure', reactive({}));
const editOpen = computed({ get: () => disclosure[`edit:${props.message.id}`] ?? false, set: value => { disclosure[`edit:${props.message.id}`] = value; } });
const resourceById = computed(() => {
  const map = new Map<string, ResourceView>();
  for (const r of props.resources) map.set(r.id, r);
  return map;
});
const metadataOnly = computed(() => props.detailed && !props.bodyOnly && !props.traceOnly && props.message.phase === 'completed' && !props.message.text && !props.message.reasoning && !props.message.tools?.length && !props.message.resources?.length);
/**
 * The event row only carries a preview of the body, so a long answer or diff
 * arrives as its first page. Reading the rest is the view's job now: as soon as
 * the remaining text is actually being shown, the next page is requested
 * automatically, and the reader just scrolls. A failed page keeps its error and
 * offers an explicit retry instead of looping. The decision itself lives in
 * `message-paging.ts` so it can be tested without a browser.
 */
const wantMoreText = computed(() => needsNextPage(props.message, { traceOnly: props.traceOnly, editOpen: editOpen.value }));
let requestedPage = '';
watch(wantMoreText, wanted => {
  if (!wanted) return;
  const page = pageMarker(props.message);
  if (page === requestedPage) return;
  requestedPage = page;
  void nextTick(() => { if (wantMoreText.value) emit('textMore', props.message); });
}, { immediate: true });
</script>
<template>
  <div :data-message-id="traceOnly ? undefined : message.id" :data-trace-message-id="traceOnly ? message.id : undefined" class="assistant-step" :class="{'tool-only-step':message.tools?.length && !message.text && !message.phase, 'has-request-info':detailed && !bodyOnly && (message.timing || message.usage), 'metadata-only-step':metadataOnly}">
    <div v-if="!traceOnly && message.role === 'assistant' && !message.edit && message.text" class="step-speaker">
      <SessionAvatar class="step-avatar" :name="message.speaker" :kind="sessionKind || 'agent'" :src="characterAvatar" />
      <span>{{ message.speaker }}</span><time v-if="message.time">{{ message.time }}</time>
    </div>
    <ModelFeedback v-if="!bodyOnly && message.phase" :message="message" :detailed="detailed" :suppress-live="suppressLive" />
    <details v-if="!bodyOnly && message.edit" class="inline-file-edit" :open="editOpen">
      <summary class="inline-edit-label" @click.prevent="editOpen = !editOpen"><Icon name="chevron" :size="14" /><span class="inline-edit-kind">{{ message.edit.operation === 'delete' ? '已删除' : '已编辑' }}</span><span class="inline-edit-path">{{ message.edit.path }}</span><span class="inline-edit-hint">{{ editOpen ? '收起 diff' : '展开 diff' }}</span></summary>
      <DiffView v-if="editOpen && message.text" :text="message.text" :truncated="message.edit.truncated || (message.textTotal || 0) > message.text.length" />
      <p v-else-if="editOpen" class="muted">{{ message.edit.previewUnavailable ? '此文件不提供差异预览。' : '文件内容没有文本差异。' }}</p>
      <p v-if="editOpen && message.textError" class="inline-edit-error" role="alert"><span>{{ message.textError }}</span><button class="text-button" :disabled="message.textLoading" @click="emit('textMore',message)">重试读取差异</button></p>
    </details>
    <UserMessage v-else-if="message.role === 'user'" :message="message" :questions="questions" :editable="branchEnabled" @edit="(text,done) => emit('edit',message,text,done)" @prepare-edit="done => emit('prepareEdit',message,done)" @more="emit('textMore',message)" />
    <template v-else-if="!traceOnly && message.text">
      <RichText :text="message.streamText ?? message.text" :streaming="message.streamText !== undefined || message.phase === 'streaming'" :character-narration="sessionKind === 'character' && message.role === 'assistant'" />
      <div class="message-actions"><CopyButton :text="message.text" :label="message.textTotal && message.textTotal > message.text.length ? '复制已加载正文' : '复制正文'" /><ForkAfterButton v-if="branchEnabled" :message="message" /></div>
    </template>
    <p v-if="!traceOnly && !message.edit && message.textError" class="body-read-error" role="alert"><span>{{ message.textError }}</span><button class="text-button" :disabled="message.textLoading" @click="emit('textMore',message)">重试读取正文</button></p>
    <ToolActivity v-if="!bodyOnly && message.tools?.length" :tools="message.tools" :detailed="detailed" @resource="emit('resource',$event)" @tool="emit('tool',$event)" @more="emit('toolMore',$event)" @process="emit('process',$event)" />
    <div v-if="!traceOnly && message.resources?.length" class="message-resources">
      <template v-for="id in message.resources" :key="id">
        <Thumbnail v-if="acquireThumbnail && resourceById.get(id) && resourceById.get(id)!.kind !== 'diff'" :resource="resourceById.get(id)!" :acquire="acquireThumbnail" @open="emit('resource',$event)" />
        <button v-else class="resource-chip" @click="emit('resource',id)"><Icon :name="resourceById.get(id)?.kind==='image' ? 'image' : 'file'" :size="16" />{{ resourceById.get(id)?.name || '资源' }}<Icon name="external" :size="12" /></button>
      </template>
    </div>
  </div>
</template>
<style scoped>
.assistant-step { position: relative; }
.has-request-info { min-height: 24px; }
.metadata-only-step { min-height: 24px; margin: 0; }
.step-speaker { display: flex; align-items: center; gap: 8px; margin: 16px 0 4px; font-size: 12px; color: var(--muted); }
.step-avatar { width: 22px; height: 22px; flex: 0 0 22px; font-size: 11px; }
.step-speaker time { margin-left: auto; color: var(--dim); font-size: 10px; }
.inline-file-edit { border: 0; border-radius: 0; background: transparent; margin: 8px 0; padding: 0; }
.inline-file-edit > .inline-edit-label { display: grid; grid-template-columns: 18px 46px minmax(0, 1fr) auto; align-items: center; gap: 8px; min-height: 40px; padding: 8px 10px; border: 0; border-radius: 8px; background: transparent; font-size: 12px; color: var(--muted); cursor: pointer; }
.inline-edit-label .inline-edit-kind { color: var(--tool-edit, var(--accent)); white-space: nowrap; }
.inline-edit-path { color: var(--text); overflow-wrap: anywhere; }
.inline-edit-hint { font-size: 11px; white-space: nowrap; }
.inline-edit-error { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-left: 36px; margin-bottom: 8px; font-size: 12px; color: var(--err, var(--danger)); }
.body-read-error { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 8px 0; font-size: 12px; color: var(--err, var(--danger)); }
.inline-file-edit > .inline-edit-label:hover { background: var(--accent-soft); }
.inline-file-edit :deep(.diff-view) { margin-top: 0; }
@media (max-width: 680px) {
  .inline-file-edit > .inline-edit-label { grid-template-columns: 14px 32px minmax(0, 1fr) auto; gap: 4px; padding: 8px 4px; }
  .inline-edit-kind { font-size: 10px; }
  .inline-edit-error { margin-left: 22px; }
}
</style>
