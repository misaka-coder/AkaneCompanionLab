<script setup lang="ts">
import { computed } from "vue";
import { highlightCode } from "./highlight";
import "./code-reading.css";
const props = defineProps<{ text: string; language?: string; path?: string; numbered?: boolean }>();
const html = computed(() => highlightCode(props.text, props.language || props.path));
const numbers = computed(() => Array.from({length: Math.max(1, props.text.replace(/\n$/, "").split("\n").length)}, (_, i) => i + 1).join("\n"));
</script>
<template>
  <div class="source-code">
    <pre v-if="numbered" class="code-line-numbers" aria-hidden="true">{{ numbers }}</pre>
    <pre class="source-content"><code v-html="html"></code></pre>
  </div>
</template>
