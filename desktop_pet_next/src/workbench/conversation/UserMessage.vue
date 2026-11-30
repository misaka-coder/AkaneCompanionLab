<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { MessageView, QuestionView } from '../app/models';
import { formatMemoryChipLabel, memoryRefKey } from '../memory/composer-memories';
import CopyButton from '../ui/CopyButton.vue';
import Icon from '../ui/WorkbenchIcon.vue';
const props = defineProps<{message: MessageView; questions?: QuestionView[]; editable?: boolean}>();
const emit = defineEmits<{edit: [text:string, done:(error?:string)=>void]; prepareEdit: [done:(error?:string)=>void]; more: []}>();
const body = ref<HTMLElement>(), expanded = ref(false), overflowing = ref(false);
const editing = ref(false), draft = ref(''), pending = ref(false), editError = ref('');
const question = computed(() => props.questions?.find(q => q.question_id === props.message.questionId));
const answer = computed(() => {
  if (props.message.inputKind !== 'question_answer') return props.message.text;
  // Older events used a model-facing protocol as display text. Only this
  // attested input kind is adapted; ordinary pasted text remains untouched.
  if (!props.message.text.startsWith('人类对已登记问题的回答（')) return props.message.text;
  const saved = question.value;
  if (saved?.answer) return [...(saved.answer.selected || []).map(id => saved.options.find(o => o.option_id === id)?.label || '已提交选择'), saved.answer.custom || ''].filter(Boolean).join('\n');
  return props.message.text.split('\n自定义回答：')[1]?.trim() || '已提交回答';
});
const prompt = computed(() => props.message.questionPrompt || question.value?.prompt || '');
const hasMore = computed(() => !!props.message.textTotal && props.message.textTotal > props.message.text.length);
let observer: ResizeObserver | undefined;
function measure() { if (body.value) overflowing.value = body.value.scrollHeight > 212; }
watch(answer, () => { void nextTick(measure); });
onMounted(() => { observer = new ResizeObserver(measure); if(body.value) observer.observe(body.value); measure(); });
watch(body, element => { observer?.disconnect(); if (element) { observer?.observe(element); measure(); } });
onBeforeUnmount(() => observer?.disconnect());
function toggle() {
  expanded.value = !expanded.value;
  if (expanded.value && hasMore.value) emit('more');
}
function beginEdit() {
  editing.value = true; draft.value = answer.value; editError.value = '';
  if (!hasMore.value) return;
  pending.value = true;
  emit('prepareEdit', error => { pending.value = false; editError.value = error || ''; if (!error) draft.value = answer.value; });
}
function save() {
  if (pending.value || !draft.value.trim()) return;
  pending.value = true; editError.value = '';
  emit('edit', draft.value, error => { pending.value = false; editError.value = error || ''; if (!error) editing.value = false; });
}
</script>
<template>
  <div class="user-message-shell">
    <form v-if="editing" class="message-editor" @submit.prevent="save">
      <textarea v-model="draft" aria-label="编辑消息内容" rows="5" :disabled="pending" @keydown.esc="!pending && (editing = false)"></textarea>
      <p v-if="editError" class="composer-error" role="status">{{ editError }}</p>
      <footer><button type="button" class="text-button" :disabled="pending" @click="editing = false">取消</button><button type="submit" class="quiet-button" :disabled="pending || !draft.trim()">{{ pending ? '正在处理' : '保存并发送' }}</button></footer>
    </form>
    <div v-else class="user-message-bubble">
      <div v-if="prompt" class="answer-context" :title="prompt">{{ prompt }}</div>
      <div v-if="message.requestedSkills?.length" class="user-skill-tags" aria-label="随消息选择的技能">
        <span v-for="name in message.requestedSkills" :key="name" class="user-skill-tag">
          <Icon name="sparkles" :size="12" /><span>{{ name }}</span>
        </span>
      </div>
      <div v-if="message.requestedMemories?.length" class="user-memory-tags" aria-label="随消息引用的回忆">
        <span
          v-for="item in message.requestedMemories"
          :key="memoryRefKey(item)"
          class="user-memory-tag"
          :title="item.title || item.memory_id"
        >
          <Icon name="book" :size="12" /><span>{{ formatMemoryChipLabel(item) }}</span>
        </span>
      </div>
      <div ref="body" class="user-plain-text" :class="{'user-text-collapsed':!expanded}">{{ answer }}</div>
      <button v-if="overflowing || hasMore || expanded" class="text-button message-expand" :aria-expanded="expanded" @click="toggle">{{ expanded ? '收起' : '展开全文' }}<Icon name="chevron" :size="13" /></button>
    </div>
    <div v-if="!editing" class="message-actions user-message-actions">
      <time>{{ message.time }}</time>
      <CopyButton :text="answer" :label="hasMore ? '复制已加载正文' : '复制正文'" />
      <button v-if="editable && message.branchable" class="icon-button" aria-label="编辑消息" title="编辑并重新发送" @click="beginEdit"><Icon name="edit" :size="15" /></button>
    </div>
    <button v-if="expanded && hasMore" class="text-button" @click="emit('more')">继续读取全文</button>
  </div>
</template>
