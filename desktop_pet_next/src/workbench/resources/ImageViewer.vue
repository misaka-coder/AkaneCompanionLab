<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { ResourceView } from "../app/models";
import { previewNotice } from './preview-notice';

// Presentation only: live-state owns the validated artifact URL, cancellation and
// revocation. Never fetch the path/URL here or export the rendered image pixels.
const props = defineProps<{ resource: ResourceView; demo?: boolean; fileError?: string; fileBusy?: boolean; savedPath?: string }>();
const emit = defineEmits<{ close: []; file: [resource: ResourceView, action: string] }>();
const dialog = ref<HTMLDialogElement>(), stage = ref<HTMLElement>(), image = ref<HTMLImageElement>();
const closeButton = ref<HTMLButtonElement>();
const width = ref(0), height = ref(0), scale = ref(1), x = ref(0), y = ref(0);
const mode = ref<'fit' | 'manual'>('fit'), decodeError = ref(''), dragging = ref(false);
const ready = computed(() => width.value > 0 && height.value > 0);
// Very large images may fit below 5%; zooming in must never jump backwards.
function minScale() { return ready.value ? Math.min(.05, fit()) : .05; }
const url = computed(() => {
  const value = props.resource.url || '';
  return props.demo || value.startsWith('blob:') ? value : '';
});
const error = computed(() => previewNotice(props.resource.error) || decodeError.value ||
  (props.resource.url && !url.value ? '图片地址未经工作台验证，无法预览。' : ''));
const selection = computed(() => mode.value === 'fit' ? 'fit' : [1, 2, 4].includes(scale.value) ? String(scale.value) : 'custom');
const imageStyle = computed(() => ({ width: `${width.value * scale.value}px`, height: `${height.value * scale.value}px`,
  transform: `translate(calc(-50% + ${x.value}px), calc(-50% + ${y.value}px))` }));
let origin: HTMLElement | null = null, observer: ResizeObserver | undefined, disposed = false, closing = false;
let drag: { id: number; sx: number; sy: number; x: number; y: number } | undefined;
let suppressClick = false;
function stopDrag() {
  const id = drag?.id; drag = undefined; dragging.value = false;
  if (id !== undefined && stage.value?.hasPointerCapture(id)) stage.value.releasePointerCapture(id);
}
function fit() {
  return Math.max(.001, Math.min(1, ((stage.value?.clientWidth || 40) - 40) / width.value,
    ((stage.value?.clientHeight || 40) - 40) / height.value));
}
function clampPan() {
  if (!stage.value || !ready.value) return;
  const mx = Math.max(0, (width.value * scale.value - stage.value.clientWidth) / 2 + 20);
  const my = Math.max(0, (height.value * scale.value - stage.value.clientHeight) / 2 + 20);
  x.value = Math.max(-mx, Math.min(mx, x.value)); y.value = Math.max(-my, Math.min(my, y.value));
}
function zoom(value: number | 'fit', anchor?: { x: number; y: number }) {
  if (!ready.value) return;
  const previous = scale.value;
  stopDrag(); mode.value = value === 'fit' ? 'fit' : 'manual';
  scale.value = value === 'fit' ? fit() : Math.max(minScale(), Math.min(8, value));
  if (anchor && value !== 'fit') {
    const ratio = scale.value / previous;
    x.value = anchor.x - (anchor.x - x.value) * ratio;
    y.value = anchor.y - (anchor.y - y.value) * ratio;
  } else x.value = y.value = 0;
  clampPan();
}
function wheel(event: WheelEvent) {
  // The dialog listener cancels browser zoom/navigation even over its toolbar or
  // loading state. Only stage input changes the image; never scroll the page.
  if (!ready.value || !stage.value?.contains(event.target as Node)) return;
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.value.clientHeight : 1;
  const dx = event.deltaX * unit, dy = event.deltaY * unit;
  if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
  if (!event.ctrlKey && Math.abs(dx) > Math.abs(dy)) {
    stopDrag(); x.value -= dx; y.value -= dy; clampPan(); return;
  }
  if (!dy) return;
  const rect = stage.value.getBoundingClientRect();
  // Precision touchpad pinch is Ctrl+wheel with small pixel deltas. Preserve the
  // point under the cursor rather than recentering on every wheel tick.
  const amount = Math.max(-.3, Math.min(.3, -dy * (event.ctrlKey ? .01 : .0015)));
  zoom(scale.value * Math.exp(amount), {
    x: event.clientX - rect.left - rect.width / 2,
    y: event.clientY - rect.top - rect.height / 2,
  });
}
function loaded(event: Event) {
  const target = event.target as HTMLImageElement;
  if (disposed || closing || target !== image.value || target.getAttribute('src') !== url.value) return;
  width.value = target.naturalWidth; height.value = target.naturalHeight;
  if (!ready.value) { decodeError.value = '图片无法解码，请打开原文件。'; return; }
  decodeError.value = ''; zoom('fit');
}
function failed(event: Event) {
  if (disposed || closing || event.target !== image.value) return;
  width.value = height.value = 0; decodeError.value = '图片载入失败，请关闭后重试，或打开原文件。';
}
watch(() => [props.resource.id, url.value, props.resource.error], () => {
  stopDrag(); suppressClick = false; width.value = height.value = x.value = y.value = 0;
  scale.value = 1; mode.value = 'fit'; decodeError.value = '';
}, { flush: 'sync' });
function close() {
  if (closing || disposed) return;
  closing = true; stopDrag(); dialog.value?.close(); emit('close');
}
function selectScale(event: Event) {
  const value = (event.target as HTMLSelectElement).value;
  if (value !== 'custom') zoom(value === 'fit' ? 'fit' : Number(value));
}
function pointerDown(event: PointerEvent) {
  if (!ready.value || event.target !== image.value || event.button !== 0) return;
  suppressClick = true; drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY, x: x.value, y: y.value };
  stage.value?.setPointerCapture(event.pointerId); dragging.value = true;
}
function pointerMove(event: PointerEvent) {
  if (!drag || drag.id !== event.pointerId) return;
  x.value = drag.x + event.clientX - drag.sx; y.value = drag.y + event.clientY - drag.sy; clampPan();
}
function cancelDrag() { stopDrag(); suppressClick = false; }
function blankClick(event: MouseEvent) {
  if (suppressClick) { suppressClick = false; return; }
  if (event.target === stage.value) close();
}
function keydown(event: KeyboardEvent) {
  // Keep global workbench shortcuts out of the native modal, including Ctrl+K.
  event.stopPropagation();
  if (event.key === 'Escape') { event.preventDefault(); close(); return; }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') event.preventDefault();
  if (event.key === 'Tab') {
    const controls = Array.from(dialog.value?.querySelectorAll<HTMLElement>('button:not(:disabled),select:not(:disabled)') || []);
    const first = controls[0], last = controls.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    return;
  }
  if (event.target instanceof HTMLSelectElement || !ready.value) return;
  if (['+', '=', '-', '0', '1', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
    event.preventDefault();
    if (event.key === '+' || event.key === '=') zoom(scale.value * 1.25);
    else if (event.key === '-') zoom(scale.value / 1.25);
    else if (event.key === '0') zoom('fit');
    else if (event.key === '1') zoom(1);
    else { x.value += event.key === 'ArrowLeft' ? 40 : event.key === 'ArrowRight' ? -40 : 0;
      y.value += event.key === 'ArrowUp' ? 40 : event.key === 'ArrowDown' ? -40 : 0; clampPan(); }
  }
}
onMounted(() => {
  origin = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  dialog.value?.showModal(); closeButton.value?.focus();
  observer = new ResizeObserver(() => { if (ready.value) { if (mode.value === 'fit') scale.value = fit(); clampPan(); } });
  if (stage.value) observer.observe(stage.value);
});
onBeforeUnmount(() => {
  disposed = true; stopDrag(); observer?.disconnect(); dialog.value?.close();
  // Native close restores focus too; explicit restoration also covers v-if teardown.
  const previous = origin;
  void nextTick(() => { if (previous?.isConnected) previous.focus({ preventScroll: true }); });
});
</script>

<template>
  <dialog ref="dialog" class="image-viewer" aria-label="图片放大预览" @cancel.prevent="close" @close="close" @keydown="keydown" @wheel.prevent.stop="wheel">
    <header class="iv-toolbar">
      <span class="iv-title" :title="resource.name">{{ resource.name }}</span>
      <div class="iv-controls">
        <button type="button" aria-label="缩小图片" :disabled="!ready || scale <= minScale()" @click="zoom(scale / 1.25)">−</button>
        <select aria-label="图片缩放" :value="selection" :disabled="!ready" @change="selectScale">
          <option value="fit">适应窗口</option><option value="1">100%</option><option value="2">200%</option><option value="4">400%</option>
          <option value="custom" hidden>{{ Math.round(scale * 100) }}%</option>
        </select>
        <button type="button" aria-label="放大图片" :disabled="!ready || scale >= 8" @click="zoom(scale * 1.25)">＋</button>
        <button v-if="!demo" type="button" aria-label="打开原文件" title="打开原文件" :disabled="fileBusy" @click="emit('file', resource, 'open')">↗</button>
        <button v-if="!demo" class="iv-save-as" type="button" title="选择文件夹和文件名" :disabled="fileBusy" @click="emit('file', resource, 'save_as')">另存为…</button>
        <button v-if="!demo" type="button" aria-label="保存到桌面" title="保存原文件到桌面" :disabled="fileBusy" @click="emit('file', resource, 'save_desktop')">↓</button>
        <button ref="closeButton" type="button" aria-label="关闭图片预览" title="关闭 · Esc" @click="close">×</button>
      </div>
    </header>
    <div ref="stage" class="iv-stage"
      @dblclick="zoom(mode === 'fit' ? 1 : 'fit')" @pointerdown="pointerDown" @pointermove="pointerMove"
      @pointerup="stopDrag" @pointercancel="cancelDrag" @lostpointercapture="stopDrag" @click="blankClick">
      <img v-if="url && !resource.error" :key="`${resource.id}:${url}`" ref="image" class="iv-image" :class="{ dragging }"
        :src="url" :alt="resource.name" :style="imageStyle" :hidden="!ready" :draggable="false" decoding="async" @load="loaded" @error="failed" />
      <p v-if="error" class="iv-status" role="alert">{{ error }}</p>
      <p v-else-if="!ready" class="iv-status" role="status">正在载入图片…</p>
    </div>
    <footer class="iv-footer"><p v-if="fileError" class="iv-file-error" role="alert">{{ fileError }}</p><p v-if="fileBusy" role="status">正在处理原文件…</p><p v-if="savedPath" role="status" :title="savedPath">已保存 · <button class="text-button" :disabled="fileBusy" @click="emit('file', resource, 'reveal_saved')">打开所在位置</button></p><span v-if="ready">{{ width }} × {{ height }} · {{ Math.round(scale * 100) }}% · </span>滚轮 / 捏合缩放 · 拖动 / 横向滚动平移 · 双击适应 / 原尺寸 · Esc 关闭</footer>
  </dialog>
</template>

<style scoped>
.image-viewer { position: fixed; inset: 0; margin: 0; padding: 0; width: 100vw; max-width: none; height: 100dvh; max-height: none; border: 0; background: transparent; color: var(--text); overflow: hidden; overscroll-behavior: none; }
.image-viewer[open] { display: grid; grid-template-rows: auto minmax(0, 1fr) auto; }
.image-viewer::backdrop { background: color-mix(in srgb, var(--surface) 75%, transparent); backdrop-filter: blur(7px) saturate(.7); }
.iv-toolbar { display: flex; align-items: center; gap: 18px; padding: 16px 22px; z-index: 2; }
.iv-title { font-size: 14px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
.iv-controls { display: flex; align-items: center; gap: 8px; }
.iv-controls button, .iv-controls select { border: 1px solid var(--line); background: var(--surface); color: var(--text); box-shadow: 0 2px 12px var(--shadow); border-radius: 24px; height: 44px; font: inherit; cursor: pointer; }
.iv-controls button { width: 44px; display: grid; place-items: center; font-size: 24px; line-height: 1; }
.iv-controls select { padding: 0 12px; max-width: 140px; font-size: 14px; }
.iv-controls button:hover { background: var(--accent-soft); }
.iv-controls .iv-save-as { width: auto; padding: 0 10px; font-size: 13px; white-space: nowrap; }
.iv-controls { max-width: 100%; flex-wrap: wrap; justify-content: flex-end; }
.iv-controls :focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.iv-controls :disabled { opacity: .45; cursor: default; }
.iv-stage { position: relative; overflow: hidden; min-height: 0; min-width: 0; touch-action: none; overscroll-behavior: none; }
.iv-image { position: absolute; left: 50%; top: 50%; max-width: none; max-height: none; object-fit: contain; user-select: none; -webkit-user-drag: none; cursor: grab; }
.iv-image.dragging { cursor: grabbing; }
.iv-status { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); margin: 0; max-width: min(90%, 600px); overflow-wrap: anywhere; background: var(--surface); border: 1px solid var(--line); padding: 18px 24px; border-radius: 14px; text-align: center; }
.iv-footer { text-align: center; padding: 10px 16px 18px; font-size: 12px; color: var(--muted); }
.iv-file-error { color: var(--danger); background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 8px; margin: 0 auto 8px; max-width: 600px; overflow-wrap: anywhere; }
@media (max-width: 600px) { .iv-toolbar { padding: 12px; gap: 8px; flex-wrap: wrap; } .iv-title { flex-basis: 100%; font-size: 12px; } .iv-controls { margin-left: auto; gap: 6px; } .iv-controls button { width: 36px; height: 38px; } .iv-controls select { height: 38px; max-width: 120px; } .iv-footer { font-size: 11px; padding: 8px; } }
</style>
