<script setup lang="ts">
import { computed, ref, watch } from 'vue';
const props = defineProps<{ name: string; kind: 'character' | 'agent'; src?: string; identity?: string }>();
const failed = ref(false);
watch(() => [props.src, props.identity, props.kind], () => { failed.value = false; }, { flush: 'sync' });
const initial = computed(() => Array.from(props.name.trim())[0]?.toLocaleUpperCase() || '·');
// URLs are supplied by the trusted character asset loader, never from chat content.
const image = computed(() => props.kind === 'character' && !failed.value ? props.src : '');
</script>
<template>
  <span class="session-avatar" :class="kind" aria-hidden="true">
    <img v-if="image" :key="image" :src="image" alt="" draggable="false" @error="failed = true" />
    <span v-else>{{ initial }}</span>
  </span>
</template>
<style scoped>
.session-avatar { display: grid; place-items: center; position: relative; width: 32px; height: 32px; flex: 0 0 32px; overflow: hidden; border: 1px solid var(--line); font-size: 14px; line-height: 1; font-weight: 600; }
.session-avatar.character { border-radius: 50%; color: var(--accent); background: var(--accent-soft); border-color: var(--accent-line); }
.session-avatar.agent { border-radius: 9px; color: var(--secondary); background: var(--soft); font-family: var(--font-mono, inherit); }
.session-avatar img { width: 100%; height: 100%; object-fit: cover; object-position: center 22%; }
</style>
