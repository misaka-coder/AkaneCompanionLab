<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import type { QuestionView } from '../app/models';
import { questionNeedsAttention } from '../app/models';
const props = defineProps<{question: QuestionView; busy?: boolean}>();
const emit = defineEmits<{answer: [question: QuestionView, selected: string[], custom: string]}>();
const selected = ref<string[]>([]), custom = ref('');
watch([() => props.question.question_id, () => props.question.revision], () => { selected.value = []; custom.value = ''; });
const valid = computed(() => props.question.kind === 'text' ? !!custom.value.trim() :
  (props.question.allow_custom && !!custom.value.trim()) || (props.question.kind === 'single' ? selected.value.length === 1 : selected.value.length > 0));
function choose(id: string) {
  selected.value = props.question.kind === 'single' ? [id] : selected.value.includes(id) ? selected.value.filter(v => v !== id) : [...selected.value, id];
}
const savedLabels = computed(() => props.question.options.filter(option =>
  props.question.answer?.selected.includes(option.option_id)).map(option => option.label).join('、'));
</script>
<template>
  <article v-if="questionNeedsAttention(question)" class="question-card" :data-question-id="question.question_id">
      <div class="question-heading"><strong>{{ question.prompt }}</strong></div>
      <div v-if="question.status === 'answered' && question.answer" class="question-handoff">
        <p role="status">回答已保存，{{ question.answer.delivery_status === 'failed' ? '交接失败' : '交接尚未确认' }}；不代表助手已读。</p>
        <p v-if="savedLabels">{{ savedLabels }}</p>
        <p v-if="question.answer.custom">{{ question.answer.custom }}</p>
        <p v-if="question.answer.delivery_receipt?.reason">原因：{{ question.answer.delivery_receipt.reason }}</p>
        <button class="quiet-button" :disabled="busy" @click="emit('answer', question, question.answer.selected, question.answer.custom)">{{ busy ? '正在交接' : '重试交接已保存回答' }}</button>
      </div>
      <form v-else @submit.prevent="valid && !busy && emit('answer', question, selected, custom.trim())">
        <div v-if="question.kind !== 'text'" class="question-options" :role="question.kind === 'single' ? 'radiogroup' : 'group'" :aria-label="question.prompt">
          <label v-for="option in question.options" :key="option.option_id">
            <input :type="question.kind === 'single' ? 'radio' : 'checkbox'" :name="question.question_id" :checked="selected.includes(option.option_id)" :disabled="busy" @change="choose(option.option_id)">{{ option.label }}
          </label>
        </div>
        <textarea v-if="question.allow_custom || question.kind === 'text'" v-model="custom" :disabled="busy" :aria-label="`回答：${question.prompt}`" placeholder="填写你的回答…" rows="2"></textarea>
        <div class="question-footer"><button class="quiet-button" type="submit" :disabled="!valid || busy">{{ busy ? '正在提交' : '提交回答' }}</button></div>
      </form>
  </article>
</template>
