<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';
import {
  MAX_SAVED_WALLPAPERS,
  palettes,
  diffPalettes,
  appearanceDefaults,
  backgroundFocusOptions,
  backgroundLayerPresets,
  matchBackgroundLayerPreset,
  type BackgroundLayerPreset,
  type WallpaperSlot,
  type WorkbenchAppearance,
  type Background,
} from '../app/appearance';
import type { Theme } from '../app/theme';
const props = defineProps<{ appearance: WorkbenchAppearance; theme: Theme; portraitLoading?: boolean; portraitError?: string }>();
const emit = defineEmits<{ close: []; 'update:theme': [value: Theme] }>();
const dialog = ref<HTMLDialogElement>();
const picker = ref<HTMLInputElement>();
const pendingPickSlot = ref<WallpaperSlot | undefined>(undefined);
const activeLayerPreset = computed(() => matchBackgroundLayerPreset(props.appearance.state));
const activeFocusHint = computed(() => {
  if (props.appearance.state.background === 'portrait') return '立绘渐变固定靠右下展示。';
  return backgroundFocusOptions.find(opt => opt.id === props.appearance.state.focus)?.hint ?? '';
});
const activeFocusPosition = computed(
  () => backgroundFocusOptions.find(opt => opt.id === props.appearance.state.focus)?.position ?? '50% 50%',
);
const lightWallpaper = computed(() => {
  const id = props.appearance.state.slots.light;
  return id ? props.appearance.state.wallpapers.find(item => item.id === id) ?? null : null;
});
const darkWallpaper = computed(() => {
  const id = props.appearance.state.slots.dark;
  return id ? props.appearance.state.wallpapers.find(item => item.id === id) ?? null : null;
});
const showLocalManager = computed(
  () => props.appearance.state.background === 'local' || props.appearance.state.wallpapers.length > 0,
);
const localButtonHint = computed(() => {
  if (props.appearance.state.loading) return '读取中，可重新选择';
  if (props.appearance.state.hydrating) return '正在恢复已存壁纸…';
  const count = props.appearance.state.wallpapers.length;
  if (count > 0) return `已存 ${count} 张 · 支持日夜双图`;
  return 'PNG / JPEG / WebP';
});
const backgrounds: { id: Background; name: string; hint: string }[] = [
  { id: 'warm', name: '暖咖书桌', hint: '随日夜切换' },
  { id: 'neutral', name: '中性书桌', hint: '随日夜切换' },
  { id: 'portrait', name: '立绘渐变', hint: '当前角色默认立绘' },
  { id: 'solid', name: '纯色', hint: '清爽阅读' },
];
let previous: HTMLElement | null = null;
let closing = false;
const close = () => { if (!closing) { closing = true; emit('close'); } };
const focusable = () => Array.from(dialog.value?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]') ?? []).filter(el => el.getClientRects().length > 0);
function keys(event: KeyboardEvent) {
  if (event.key === 'Escape') { event.preventDefault(); close(); return; }
  if (event.key !== 'Tab') return;
  const items = focusable(), first = items[0], last = items.at(-1);
  if (!first) { event.preventDefault(); dialog.value?.focus(); return; }
  if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog.value)) { event.preventDefault(); last?.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
}
function themeChanged(event: Event) { emit('update:theme', (event.target as HTMLSelectElement).value as Theme); }
function applyLayerPreset(preset: BackgroundLayerPreset) {
  Object.assign(props.appearance.state, { strength: preset.strength, blur: preset.blur, mask: preset.mask });
}
function resetLayers() {
  Object.assign(props.appearance.state, {
    strength: appearanceDefaults.strength,
    blur: appearanceDefaults.blur,
    mask: appearanceDefaults.mask,
    focus: appearanceDefaults.focus,
  });
}
function openPicker(slot?: WallpaperSlot) {
  pendingPickSlot.value = slot;
  picker.value?.click();
}
function selectLocalCard() {
  if (props.appearance.state.wallpapers.length > 0 && props.appearance.state.background !== 'local') {
    props.appearance.selectBackground('local');
    return;
  }
  openPicker();
}
function badgeForWallpaper(id: string): string {
  const isLight = props.appearance.state.slots.light === id;
  const isDark = props.appearance.state.slots.dark === id;
  if (isLight && isDark) return '日·夜';
  if (isLight) return '日';
  if (isDark) return '夜';
  return '';
}
async function picked(event: Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0];
  const slot = pendingPickSlot.value;
  pendingPickSlot.value = undefined;
  input.value = ''; // Reselecting the same file must retry after failure.
  if (file) await props.appearance.loadLocal(file, slot);
}
onMounted(async () => {
  previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  await nextTick();
  if (!dialog.value) return;
  dialog.value.showModal();
  focusable()[0]?.focus();
});
onBeforeUnmount(() => {
  props.appearance.cancelLoad(); // Closing the modal abandons only in-flight reads, not the active background.
  dialog.value?.close();
  if (previous?.isConnected) previous.focus();
});
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="appearance-panel" aria-labelledby="appearance-title" aria-describedby="appearance-description" tabindex="-1" @cancel.prevent="close" @keydown="keys" @dragover.stop.prevent @drop.stop.prevent>
      <header class="appearance-heading">
        <div><h2 id="appearance-title">书桌外观</h2><p id="appearance-description">只改变这个工作台的显示，不影响角色与对话。</p></div>
        <button class="icon-button" type="button" aria-label="关闭外观设置" @click="close">×</button>
      </header>
      <label class="appearance-theme">日夜模式
        <select :value="theme" @change="themeChanged"><option value="system">跟随系统</option><option value="light">浅色</option><option value="dark">深夜</option></select>
      </label>
      <fieldset><legend>配色</legend><div class="appearance-choices">
        <button v-for="palette in palettes" :key="palette.id" type="button" class="appearance-choice" :data-swatch="palette.id" :aria-pressed="appearance.state.palette === palette.id" @click="appearance.state.palette = palette.id"><span class="appearance-swatch" aria-hidden="true"></span>{{ palette.name }}</button>
      </div></fieldset>
      <label class="appearance-theme">差异配色
        <select v-model="appearance.state.diffPalette">
          <option v-for="choice in diffPalettes" :key="choice.id" :value="choice.id">{{ choice.name }}</option>
        </select>
      </label>
      <div class="diff-preview" role="group" aria-label="差异配色预览">
        <span class="diff-preview-add">+ 新增行</span><span class="diff-preview-del">− 删除行</span>
      </div>
      <fieldset><legend>贯穿背景</legend><div class="appearance-choices">
        <button v-for="bg in backgrounds" :key="bg.id" type="button" class="appearance-choice" :aria-pressed="appearance.state.background === bg.id" @click="appearance.selectBackground(bg.id)">{{ bg.name }}<small>{{ bg.hint }}</small></button>
        <button type="button" class="appearance-choice" :aria-pressed="appearance.state.background === 'local'" @click="selectLocalCard">本机图片<small>{{ localButtonHint }}</small></button>
      </div>
      <input ref="picker" class="sr-only" type="file" accept="image/png,image/jpeg,image/webp" aria-label="选择本机背景图片" tabindex="-1" @change="picked" />
      <p class="appearance-help">本机图片上限 20 MiB，仅保存在本机浏览器存储中（最多 {{ MAX_SAVED_WALLPAPERS }} 张），不上传；可为浅色与深夜分别指定壁纸，重启后自动记住。</p>
      <p v-if="appearance.state.background === 'portrait'" class="appearance-help">使用当前角色包配置的默认立绘，不跟随实时表情；未配置、断连或图片不可用时保留纯渐变。</p>
      <p v-if="appearance.state.background === 'portrait' && portraitLoading" role="status" class="appearance-help">正在读取当前角色默认立绘，暂时显示纯渐变……</p>
      <p v-else-if="appearance.state.background === 'portrait' && portraitError" role="status" class="appearance-help">{{ portraitError }}</p>

      <div v-if="showLocalManager" class="appearance-local-panel">
        <div class="appearance-slot-grid">
          <div class="appearance-slot-card" data-slot="light" :class="{ 'is-active': appearance.state.background === 'local' && appearance.state.resolvedMode === 'light' }">
            <div class="appearance-slot-head">
              <strong>浅色壁纸</strong>
              <span v-if="appearance.state.background === 'local' && appearance.state.resolvedMode === 'light'" class="appearance-slot-live">当前生效</span>
            </div>
            <div class="appearance-slot-body">
              <div class="appearance-slot-thumb" :class="{ 'is-fallback': !lightWallpaper && Boolean(darkWallpaper) }">
                <img v-if="lightWallpaper" :src="lightWallpaper.url" :alt="lightWallpaper.name" :style="{ objectPosition: activeFocusPosition }" />
                <img v-else-if="darkWallpaper" :src="darkWallpaper.url" :alt="darkWallpaper.name" :style="{ objectPosition: activeFocusPosition }" />
                <span v-else class="appearance-slot-empty">日</span>
              </div>
              <div class="appearance-slot-info">
                <span class="appearance-slot-name" :title="lightWallpaper?.name || (darkWallpaper ? `跟随深夜：${darkWallpaper.name}` : '未设置')">
                  {{ lightWallpaper ? lightWallpaper.name : (darkWallpaper ? '跟随深夜壁纸' : '未设置') }}
                </span>
                <div class="appearance-slot-actions">
                  <button type="button" class="text-button" aria-label="选择浅色模式壁纸" @click="openPicker('light')">{{ lightWallpaper ? '换图' : (darkWallpaper ? '单独选图' : '选图') }}</button>
                  <button v-if="lightWallpaper" type="button" class="text-button" aria-label="清除浅色模式壁纸" @click="appearance.clearSlot('light')">{{ darkWallpaper ? '改为跟随' : '清除' }}</button>
                </div>
              </div>
            </div>
          </div>

          <div class="appearance-slot-card" data-slot="dark" :class="{ 'is-active': appearance.state.background === 'local' && appearance.state.resolvedMode === 'dark' }">
            <div class="appearance-slot-head">
              <strong>深夜壁纸</strong>
              <span v-if="appearance.state.background === 'local' && appearance.state.resolvedMode === 'dark'" class="appearance-slot-live">当前生效</span>
            </div>
            <div class="appearance-slot-body">
              <div class="appearance-slot-thumb" :class="{ 'is-fallback': !darkWallpaper && Boolean(lightWallpaper) }">
                <img v-if="darkWallpaper" :src="darkWallpaper.url" :alt="darkWallpaper.name" :style="{ objectPosition: activeFocusPosition }" />
                <img v-else-if="lightWallpaper" :src="lightWallpaper.url" :alt="lightWallpaper.name" :style="{ objectPosition: activeFocusPosition }" />
                <span v-else class="appearance-slot-empty">夜</span>
              </div>
              <div class="appearance-slot-info">
                <span class="appearance-slot-name" :title="darkWallpaper?.name || (lightWallpaper ? `跟随浅色：${lightWallpaper.name}` : '未设置')">
                  {{ darkWallpaper ? darkWallpaper.name : (lightWallpaper ? '跟随浅色壁纸' : '未设置') }}
                </span>
                <div class="appearance-slot-actions">
                  <button type="button" class="text-button" aria-label="选择深夜模式壁纸" @click="openPicker('dark')">{{ darkWallpaper ? '换图' : (lightWallpaper ? '单独选图' : '选图') }}</button>
                  <button v-if="darkWallpaper" type="button" class="text-button" aria-label="清除深夜模式壁纸" @click="appearance.clearSlot('dark')">{{ lightWallpaper ? '改为跟随' : '清除' }}</button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div v-if="appearance.state.wallpapers.length > 0" class="appearance-library">
          <div class="appearance-library-head">
            <span>常用壁纸（{{ appearance.state.wallpapers.length }}/{{ MAX_SAVED_WALLPAPERS }}）</span>
            <div class="appearance-local-actions">
              <button type="button" class="text-button" @click="openPicker()">+ 添加图片</button>
              <button type="button" class="text-button" @click="appearance.clearLocal()">清空本机壁纸</button>
            </div>
          </div>
          <div class="appearance-library-grid">
            <div v-for="item in appearance.state.wallpapers" :key="item.id" class="appearance-thumb-card">
              <button
                type="button"
                class="appearance-thumb-preview"
                :title="`应用到当前模式：${item.name}`"
                @click="appearance.assignWallpaper(item.id, appearance.state.resolvedMode, true)"
              >
                <img :src="item.url" :alt="item.name" :style="{ objectPosition: activeFocusPosition }" loading="lazy" />
                <span v-if="badgeForWallpaper(item.id)" class="appearance-thumb-badge">{{ badgeForWallpaper(item.id) }}</span>
              </button>
              <div class="appearance-thumb-footer">
                <span class="appearance-thumb-name" :title="item.name">{{ item.name }}</span>
                <div class="appearance-thumb-controls">
                  <button
                    type="button"
                    class="appearance-mini-pill"
                    :aria-pressed="appearance.state.slots.light === item.id"
                    :aria-label="`将 ${item.name} 设为浅色壁纸`"
                    @click="appearance.assignWallpaper(item.id, 'light', true)"
                  >日</button>
                  <button
                    type="button"
                    class="appearance-mini-pill"
                    :aria-pressed="appearance.state.slots.dark === item.id"
                    :aria-label="`将 ${item.name} 设为深夜壁纸`"
                    @click="appearance.assignWallpaper(item.id, 'dark', true)"
                  >夜</button>
                  <button
                    type="button"
                    class="appearance-mini-pill is-danger"
                    :aria-label="`删除壁纸 ${item.name}`"
                    @click="appearance.removeWallpaper(item.id)"
                  >×</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <p v-if="appearance.state.hydrating" role="status" class="appearance-help">正在恢复已保存的本机壁纸……</p>
      <p v-if="appearance.state.loading" role="status" class="appearance-help">正在验证图片，当前背景保持不变……</p>
      <p v-if="appearance.state.storageWarning" role="status" class="appearance-help">{{ appearance.state.storageWarning }}</p>
      <p v-if="appearance.state.error" role="alert" class="appearance-error">{{ appearance.state.error }}</p>
      </fieldset>
      <fieldset :disabled="appearance.state.background === 'solid'"><legend>背景细节</legend>
        <div class="appearance-presets" role="group" aria-label="阅读氛围档位">
          <button
            v-for="preset in backgroundLayerPresets"
            :key="preset.id"
            type="button"
            class="appearance-preset"
            :aria-pressed="activeLayerPreset === preset.id"
            @click="applyLayerPreset(preset)"
          >
            {{ preset.name }}<small>{{ preset.hint }}</small>
          </button>
        </div>
        <div class="appearance-focus">
          <div class="appearance-focus-head">
            <span>构图焦点</span>
            <small>{{ activeFocusHint }}</small>
          </div>
          <div class="appearance-focus-grid" role="group" aria-label="背景构图焦点">
            <button
              v-for="opt in backgroundFocusOptions"
              :key="opt.id"
              type="button"
              class="appearance-focus-btn"
              :disabled="appearance.state.background === 'portrait'"
              :aria-pressed="appearance.state.focus === opt.id"
              @click="appearance.state.focus = opt.id"
            >
              {{ opt.name }}
            </button>
          </div>
        </div>
        <label class="appearance-slider">图像强度 <output>{{ Math.round(appearance.state.strength * 100) }}%</output><input v-model.number="appearance.state.strength" type="range" min="0" max="1" step="0.01" aria-label="图像强度" /></label>
        <label class="appearance-slider">背景模糊 <output>{{ appearance.state.blur }} px</output><input v-model.number="appearance.state.blur" type="range" min="0" max="24" step="1" aria-label="背景模糊" /></label>
        <label class="appearance-slider">阅读遮罩 <output>{{ Math.round(appearance.state.mask * 100) }}%</output><input v-model.number="appearance.state.mask" type="range" min="0" max="1" step="0.01" aria-label="阅读遮罩" /></label>
        <button type="button" class="text-button" @click="resetLayers">恢复 V10 背景层次</button>
        <p class="appearance-help">只恢复构图、强度、模糊和遮罩，不改变配色或已选图片。</p>
      </fieldset>
      <footer><span class="appearance-help">设置即时生效</span><button class="primary-button" type="button" @click="close">完成</button></footer>
    </dialog>
  </Teleport>
</template>
