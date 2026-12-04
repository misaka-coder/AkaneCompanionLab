<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { getDocument, GlobalWorkerOptions, type PDFDocumentLoadingTask, type PDFDocumentProxy, type RenderTask } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

const props = defineProps<{blob: Blob; name: string}>();
const canvas = ref<HTMLCanvasElement>(), busy = ref(true), error = ref(''), pageNo = ref(1), pages = ref(0);
let doc: PDFDocumentProxy | undefined, loading: PDFDocumentLoadingTask | undefined, rendering: RenderTask | undefined;
let disposed = false;
GlobalWorkerOptions.workerSrc = workerUrl;

async function draw(n: number) {
  if (!doc || disposed || n < 1 || n > pages.value) return;
  busy.value = true;
  try {
    const page = await doc.getPage(n);
    if (disposed || !canvas.value) return;
    const size = page.getViewport({scale:1});
    const scale = Math.min(1.7, 1280 / size.width, 1800 / size.height);
    if (!Number.isFinite(scale) || scale <= 0 || size.width < 1 || size.height < 1) throw Error('invalid page size');
    const viewport = page.getViewport({scale});
    canvas.value.width = Math.max(1,Math.ceil(viewport.width)); canvas.value.height = Math.max(1,Math.ceil(viewport.height));
    rendering = page.render({canvas:canvas.value, viewport, annotationMode:0});
    await rendering.promise;
    if (!disposed) { pageNo.value = n; page.cleanup(); }
  } catch { if (!disposed) error.value = '此页无法渲染，请打开原文件。'; }
  finally { if (!disposed) busy.value = false; }
}
onMounted(async () => {
  try {
    const bytes = new Uint8Array(await props.blob.arrayBuffer());
    if (disposed) return;
    // No document URL, external data packages, PDF scripting manager, annotations, links or form DOM.
    loading = getDocument({data:bytes, useWorkerFetch:false, useWasm:false, enableXfa:false, stopAtErrors:true,
      maxImageSize:8_000_000, canvasMaxAreaInBytes:32*1024*1024, disableRange:true, disableAutoFetch:true, disableStream:true});
    doc = await loading.promise;
    if (disposed) return;
    pages.value = doc.numPages;
    if (!pages.value || pages.value > 500) { await loading.destroy(); error.value = '页数超出预览范围（1–500 页），请打开原文件。'; return; }
    await draw(1);
  } catch { if (!disposed) error.value = '无法读取此 PDF，文件可能已加密或损坏。请打开原文件。'; }
  finally { if (!disposed) busy.value = false; }
});
onBeforeUnmount(() => { disposed = true; rendering?.cancel(); void loading?.destroy().catch(() => {}); });
</script>

<template>
  <section class="pdf-preview" aria-label="PDF 阅读器">
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-else>
      <div class="pdf-controls"><button :disabled="busy || pageNo <= 1" @click="draw(pageNo-1)">上一页</button>
        <span role="status">{{ busy ? '正在渲染页面…' : `第 ${pageNo} / ${pages} 页` }}</span>
        <button :disabled="busy || pageNo >= pages" @click="draw(pageNo+1)">下一页</button>
      </div>
      <canvas ref="canvas" :aria-label="`${name} 第 ${pageNo} 页`"></canvas>
    </template>
  </section>
</template>

<style scoped>
.pdf-controls { display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px; }
canvas { display:block; max-width:100%; height:auto; margin:auto; }
</style>
