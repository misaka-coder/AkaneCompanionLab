<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
const props = defineProps<{text: string}>();
const element = ref<HTMLElement>();
let following = true, frame = 0;
let resize: ResizeObserver | undefined;
function pin() {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    if (following && element.value) element.value.scrollTop = element.value.scrollHeight;
  });
}
function scrolled() {
  const el = element.value!;
  following = el.scrollHeight - el.clientHeight - el.scrollTop < 28;
}
watch(() => props.text, pin, {flush: 'post'});
onMounted(() => { resize = new ResizeObserver(pin); resize.observe(element.value!); pin(); });
onBeforeUnmount(() => { resize?.disconnect(); cancelAnimationFrame(frame); });
</script>
<template><pre ref="element" @scroll="scrolled">{{ text }}</pre></template>
