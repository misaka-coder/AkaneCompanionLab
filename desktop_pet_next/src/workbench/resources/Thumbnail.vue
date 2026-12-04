<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import type { ResourceView } from '../app/models';
import type { PreviewLease } from '../app/artifact-preview-cache';
const props = defineProps<{ resource: ResourceView; acquire?: (id: string, retry?: boolean) => PreviewLease }>();
const emit = defineEmits<{ open: [id: string] }>();
const root = ref<HTMLElement>();
const lease = shallowRef<PreviewLease>();
const decodeError = ref(false);
const name = computed(() => lease.value?.state.metadata?.name || (props.resource.name !== props.resource.id ? props.resource.name : '附件'));
const isImage = computed(() => lease.value?.state.metadata
  ? lease.value.state.metadata.mime_type.startsWith('image/')
  : props.resource.imageCandidate || props.resource.kind === 'image');
const loading = computed(() => !lease.value || ['loading', 'queued'].includes(lease.value.state.status));
let observer: IntersectionObserver | undefined, visible = false;
function release() { lease.value?.release(); lease.value = undefined; decodeError.value = false; }
function acquire(retry = false) {
  release();
  if (visible && props.acquire) lease.value = props.acquire(props.resource.id, retry);
}
watch(() => [props.resource.id, props.acquire], () => acquire());
function failed(event: Event) {
  if ((event.target as HTMLImageElement).getAttribute('src') === lease.value?.state.url) {
    decodeError.value = true;
    lease.value?.invalidate?.();
  }
}
onMounted(() => {
  // No eager fallback: absence of visibility observation keeps a usable file card.
  if (!root.value || typeof IntersectionObserver === 'undefined') return;
  observer = new IntersectionObserver(entries => {
    const entry = entries.find(e => e.target === root.value);
    if (!entry || visible === entry.isIntersecting) return;
    visible = entry.isIntersecting;
    if (visible) acquire(); else release();
  }, { rootMargin: '240px 0px' });
  observer.observe(root.value);
});
onBeforeUnmount(() => { observer?.disconnect(); release(); });
</script>
<template>
  <div ref="root" class="artifact-thumbnail" :class="{'attachment-file': !isImage}" :aria-busy="loading">
    <button type="button" class="thumbnail-open" :aria-label="`${isImage ? '查看图片' : '查看附件'} ${name}`" @click="emit('open', resource.id)">
      <img v-if="lease?.state.status === 'ready' && lease.state.url?.startsWith('blob:') && !decodeError"
        :key="lease.state.url" :src="lease.state.url" :alt="name" @error="failed" />
      <span v-else class="thumbnail-placeholder" aria-hidden="true">{{ isImage ? '▧' : '▤' }}</span>
      <span class="thumbnail-name" :title="name">{{ name }}</span>
    </button>
    <span v-if="loading" class="thumbnail-status" role="status">{{ isImage ? '正在加载缩略图…' : '正在读取附件信息…' }}</span>
    <div v-if="lease?.state.status === 'error' || decodeError" class="thumbnail-status">
      <span role="status">{{ isImage ? '缩略图不可用' : '附件信息不可用' }} · {{ decodeError ? '图片解码失败' : lease?.state.error }}</span>
      <button type="button" :aria-label="`重试${isImage ? '缩略图' : '附件信息'} ${name}`" @click="acquire(true)">重试</button>
    </div>
  </div>
</template>
<style scoped>
.artifact-thumbnail { display:inline-flex; flex-direction:column; width:min(280px,100%); vertical-align:top; margin:6px 10px 6px 0; border:1px solid var(--line); border-radius:14px; overflow:hidden; background:var(--surface); color:var(--text); }
.thumbnail-open { display:flex; flex-direction:column; padding:0; border:0; border-radius:0; color:inherit; background:transparent; text-align:left; width:100%; cursor:zoom-in; }
.thumbnail-open img,.thumbnail-placeholder { width:100%; height:174px; object-fit:contain; display:grid; place-items:center; background:var(--soft); }
.thumbnail-placeholder { font-size:34px; color:var(--muted,#887d73); }
.attachment-file .thumbnail-open { flex-direction:row; align-items:center; cursor:pointer; }
.attachment-file .thumbnail-placeholder { flex:none; width:34px; height:34px; font-size:18px; background:transparent; }
.thumbnail-name { display:block; width:100%; box-sizing:border-box; padding:8px 11px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:12px; }
.thumbnail-status { padding:0 11px 9px; font-size:11px; overflow-wrap:anywhere; color:var(--muted,#887d73); }
.thumbnail-status button { margin:6px 0 0; font:inherit; cursor:pointer; }
.thumbnail-open:focus-visible { outline:3px solid var(--accent,#a8806a); outline-offset:-3px; }
</style>
