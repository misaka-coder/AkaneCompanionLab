<script setup lang="ts">
import { inject, ref } from 'vue';
import type { MessageView } from '../app/models';
import Icon from '../ui/WorkbenchIcon.vue';
import { branchError, forkAfterKey } from './branch-actions';
const props = defineProps<{message:MessageView}>();
const fork = inject(forkAfterKey, undefined), pending = ref(false), error = ref('');
async function create() {
  if (!fork || !props.message.forkAfterId || pending.value) return;
  pending.value = true; error.value = '';
  try { await fork(props.message); }
  catch (e) { error.value = branchError(e); }
  finally { pending.value = false; }
}
</script>
<template>
  <template v-if="fork && message.forkAfterId">
    <button class="text-button fork-action" :disabled="pending" title="保留到这条消息为止的对话；不发送新消息" @click="create"><Icon name="branch" :size="14" />从这里分支</button>
    <span v-if="pending" class="fork-feedback" role="status">正在创建分支…长对话需要复制记忆，完成后会打开，无需重复点击。</span>
    <span v-if="error" class="fork-feedback composer-error" role="alert">{{error}}</span>
  </template>
</template>
