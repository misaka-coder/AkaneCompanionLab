<script setup lang="ts">
import { ref } from "vue";
import Icon from "./WorkbenchIcon.vue";
const props = defineProps<{ text: string; label?: string }>();
const result = ref('');
async function copy() {
  try { await navigator.clipboard.writeText(props.text); result.value = '已复制'; }
  catch { result.value = '复制失败，请手动选择文本'; }
}
</script>
<template>
  <span class="copy-action">
    <button class="icon-button copy-button" :aria-label="label || '复制正文'" :title="label || '复制正文'" @click="copy"><Icon name="copy" :size="14" /></button>
    <span v-if="result" class="copy-result" role="status">{{ result }}</span>
  </span>
</template>
