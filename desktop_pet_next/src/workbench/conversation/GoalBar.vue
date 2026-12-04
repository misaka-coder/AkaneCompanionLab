<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import type { GoalView } from '../app/models';
import Icon from '../ui/WorkbenchIcon.vue';
const props = defineProps<{ goal: GoalView | null; busy?: boolean; execution?: {available:boolean;armed:boolean;status:string;reason?:string} | null }>();
const emit = defineEmits<{action: [action: string, changes: Record<string, unknown>, target: {goal_id:string;expected_revision:number}]}>();
const open = ref(false), editing = ref(false);
const creating = ref(false);
const saving = ref(false);
const target = ref({goal_id:'',expected_revision:0});
const form = reactive({objective:'',completion_criteria:'',progress:'',next_step:'',blocker:''});
// Creation has no blocker in the domain contract; it is editable after creation.
const formKeys = computed(() => (Object.keys(form) as (keyof typeof form)[]).filter(key => !creating.value || key !== 'blocker'));
const checklist = ref<{text:string;done:boolean}[]>([]);
const terminal = computed(() => props.goal && ['complete','cancelled'].includes(props.goal.status));
const replaced = computed(() => editing.value && !creating.value && (props.goal?.goal_id || '') !== target.value.goal_id);
const labels = {active:'进行中',paused:'已暂停',blocked:'有阻碍',complete:'已完成',cancelled:'已取消'};
function edit(create = false) {
  editing.value = true; open.value = true;
  saving.value = false;
  creating.value = create || !props.goal;
  const source = creating.value ? null : props.goal;
  target.value = {goal_id:source?.goal_id || '',expected_revision:source?.revision || 0};
  for (const key of Object.keys(form) as (keyof typeof form)[]) form[key] = source?.[key] || '';
  checklist.value = source?.checklist?.map(item => ({...item})) || [];
}
function action(name: string) {
  if (!props.goal) return;
  emit('action', name, {}, {goal_id:props.goal.goal_id,expected_revision:props.goal.revision});
}
function save() {
  if (props.busy || replaced.value || (!creating.value && terminal.value) || !form.objective.trim() || checklist.value.some(item => !item.text.trim())) return;
  saving.value = true;
  emit('action', target.value.goal_id ? 'update' : 'create', {...Object.fromEntries(formKeys.value.map(key => [key, form[key]])),checklist:checklist.value.length ? checklist.value : null}, target.value);
}
watch([() => props.goal?.goal_id, () => props.goal?.revision], () => {
  if (!saving.value || !editing.value || !props.goal) return;
  // Only close for our saved values; a CAS conflict must preserve the editor.
  if (formKeys.value.every(key => props.goal?.[key] === form[key]) &&
      JSON.stringify(props.goal.checklist || []) === JSON.stringify(checklist.value)) { editing.value = false; open.value = false; saving.value = false; }
});
watch(() => props.goal?.status, (status, previous) => {
  if (status !== previous && ['complete','cancelled'].includes(status || '')) { open.value = false; editing.value = false; }
});
defineExpose({toggle() { if (open.value) open.value = false; else if (!props.goal || terminal.value) edit(true); else open.value = true; }});
</script>
<template>
  <div v-if="(goal && !terminal) || open" class="goal-bar" :class="{'goal-bar-empty':!goal || terminal}">
    <button v-if="goal && !terminal" class="goal-summary" :title="goal.objective" :aria-expanded="open" @click="open = !open">
      <span class="goal-dot" :class="goal.status"></span><strong>{{ goal.objective }}</strong><span class="goal-status" :data-status="goal.status">{{ labels[goal.status] }}</span><Icon name="chevron" :size="13" />
    </button>
    <button v-if="goal && !terminal" class="text-button" :disabled="busy" @click="action(goal.status === 'paused' ? 'resume' : 'pause')">{{ goal.status === 'paused' ? '继续' : '暂停' }}</button>
    <div v-if="open" class="goal-popover" role="region" aria-label="目标详情">
      <header><strong>{{ creating ? '设定目标' : '当前目标' }}</strong><button class="icon-button" aria-label="关闭目标详情" @click="open = false"><Icon name="close" :size="15" /></button></header>
      <template v-if="!editing">
        <p>{{ goal?.objective }}</p>
        <dl v-if="goal"><template v-for="[name,label] in [['completion_criteria','完成标准'],['progress','当前进展'],['next_step','下一步'],['blocker','阻碍']].filter(([name]) => goal?.[name as keyof GoalView])" :key="name"><dt>{{ label }}</dt><dd>{{ goal[name as keyof GoalView] }}</dd></template></dl>
        <ul v-if="goal?.checklist?.length" class="goal-checklist"><li v-for="(item,index) in goal.checklist" :key="index">{{ item.done ? '✓' : '○' }} {{ item.text }}</li></ul>
        <p v-if="execution?.armed" class="muted">自动继续已启用</p>
        <footer><button v-if="!terminal" class="quiet-button" :disabled="busy" @click="edit()">编辑目标</button><button v-if="goal && !terminal" class="text-button" :disabled="busy" @click="action('complete')">标为完成</button><button v-if="goal && !terminal" class="text-button" :disabled="busy" @click="action('cancel')">取消目标</button></footer>
      </template>
      <form v-else @submit.prevent="save">
        <label v-for="[name,label] in [['objective','目标'],['completion_criteria','完成标准']]" :key="name">{{ label }}<textarea v-model="form[name as keyof typeof form]" :required="name === 'objective'" maxlength="4000" rows="2" :aria-label="`目标${label}`" :disabled="busy"></textarea></label>
        <details class="goal-extra"><summary>进度与细节</summary>
        <label v-for="[name,label] in [['progress','当前进展'],['next_step','下一步'],['blocker','阻碍']].filter(([name]) => !creating || name !== 'blocker')" :key="name">{{ label }}<textarea v-model="form[name as keyof typeof form]" maxlength="4000" rows="2" :aria-label="`目标${label}`" :disabled="busy"></textarea></label>
        <label v-for="(item,index) in checklist" :key="index" class="checklist-edit"><input v-model="item.done" type="checkbox" :disabled="busy"><input v-model="item.text" maxlength="1000" :disabled="busy" :aria-label="`清单项 ${index + 1}`"><button type="button" class="text-button" :disabled="busy" @click="checklist.splice(index,1)">移除</button></label>
        <button type="button" class="text-button" :disabled="busy || checklist.length >= 100" @click="checklist.push({text:'',done:false})">添加清单项</button>
        </details>
        <p v-if="replaced" class="composer-error">当前目标已替换，旧草稿不能用于新目标；请取消后重新编辑。</p>
        <p v-else-if="!creating && goal && goal.revision !== target.expected_revision" class="composer-error">目标已更新，请核对后重新编辑。</p>
        <footer><button type="button" class="text-button" :disabled="busy" @click="editing = false; open = false">取消编辑</button><button type="submit" class="quiet-button" :disabled="busy || replaced || (!creating && terminal) || !form.objective.trim() || checklist.some(item => !item.text.trim())">{{ busy ? '正在保存' : '保存目标' }}</button></footer>
      </form>
    </div>
  </div>
</template>
