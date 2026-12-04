<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref } from 'vue';
import type { ResourceView } from '../app/models';

const props = defineProps<{resource: ResourceView}>();
const media = ref<HTMLMediaElement>();
const mediaFailed = ref(false);
const PdfPreview = defineAsyncComponent(() => import('./PdfPreview.vue'));
const columnCount = computed(() => Math.max(0, ...(props.resource.tableRows ?? []).map(row => row.length)));

// A detached media element can keep playing if another object retains it.
// Explicitly release the decoder; the live controller owns and revokes the URL.
onBeforeUnmount(() => {
  const el = media.value;
  if (el) { el.pause(); el.removeAttribute('src'); el.load(); }
});
</script>

<template>
  <section class="attachment-preview" :aria-label="`${resource.name} 文件预览`">
    <p v-if="resource.error" class="preview-hint">无法预览此文件，可用系统应用打开原文件。</p>
    <p v-else-if="resource.kind === 'unknown'" class="preview-hint">没有适用于此格式或编码的内嵌预览。请用系统应用打开原文件。</p>
    <p v-else-if="!resource.loaded" role="status" class="preview-hint">正在读取预览…</p>
    <template v-else-if="resource.kind === 'csv'">
      <p class="table-caption">表格预览 · {{ resource.tableRows?.length }} 行 · {{ columnCount }} 列</p>
      <div v-if="resource.tableRows?.length" class="table-scroll" tabindex="0" aria-label="表格数据">
        <table><tbody><tr v-for="(row, ri) in resource.tableRows" :key="ri"><th scope="row">{{ ri + 1 }}</th>
          <td v-for="ci in columnCount" :key="ci">{{ row[ci - 1] }}</td>
        </tr></tbody></table>
      </div>
      <p v-else class="preview-hint">表格为空。</p>
    </template>
    <PdfPreview v-else-if="resource.kind === 'pdf' && resource.pdfBlob" :blob="resource.pdfBlob" :name="resource.name" />
    <template v-else>
      <video v-if="resource.kind === 'video'" ref="media" :src="resource.url" controls playsinline preload="metadata" :aria-label="resource.name" @error="mediaFailed = true" />
      <audio v-else ref="media" :src="resource.url" controls preload="metadata" :aria-label="resource.name" @error="mediaFailed = true" />
      <p v-if="mediaFailed" role="alert" class="preview-hint">当前窗口无法解码此媒体，请用系统播放器打开原文件。</p>
    </template>
  </section>
</template>

<style scoped>
.attachment-preview { padding: 12px; min-width: 0; }
audio,video { width: 100%; display: block; }
video { max-height: 62vh; background: #15151a; }
.preview-hint,.table-caption { line-height: 1.6; font-size: .9em; }
.table-scroll { overflow: auto; max-height: 65vh; }
table { border-collapse: collapse; width: max-content; min-width: 100%; }
td,th { padding: 5px 8px; border: 1px solid var(--line, #8885); max-width: 32ch; white-space: pre-wrap; overflow-wrap: anywhere; text-align: start; vertical-align: top; }
</style>
