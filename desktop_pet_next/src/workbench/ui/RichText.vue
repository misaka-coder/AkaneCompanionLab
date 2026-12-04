<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { renderMarkdown } from "./markdown";
import { handleExternalLinkClick } from "./external-links";
const props = defineProps<{ text: string; streaming?: boolean; characterNarration?: boolean }>();
// Markdown parsing is the only per-update cost here, so a live message parses
// on a fixed cadence while the revealed text itself may change every frame.
const parseEvery = 40;
const source = ref(props.text);
let queued: ReturnType<typeof setTimeout> | undefined;
function parse(text: string) {
  source.value = text;
}
watch(
  () => props.text,
  (text) => {
    if (!props.streaming) {
      clearTimeout(queued);
      queued = undefined;
      parse(text);
    } else if (!queued) {
      queued = setTimeout(() => {
        queued = undefined;
        parse(props.text);
      }, parseEvery);
    }
  },
  { immediate: true },
);
watch(
  () => props.streaming,
  (live) => {
    if (live) return;
    clearTimeout(queued);
    queued = undefined;
    parse(props.text);
  },
);
onBeforeUnmount(() => clearTimeout(queued));
const rendered = computed(() => renderMarkdown(source.value, props.characterNarration));
async function handleClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null;
  const button = target?.closest<HTMLButtonElement>('button[data-copy-text]');
  if (button) {
    try { await navigator.clipboard.writeText(button.dataset.copyText || ''); button.textContent = '已复制'; }
    catch { button.textContent = '复制失败，请手动选择'; }
    return;
  }
  await handleExternalLinkClick(event, {
    onError(error, url) {
      console.warn("[workbench] failed to open external link:", url, error);
    },
  });
}
</script>
<template><div class="rich-text" :class="{ streaming }" @click="handleClick" v-html="rendered"></div></template>
