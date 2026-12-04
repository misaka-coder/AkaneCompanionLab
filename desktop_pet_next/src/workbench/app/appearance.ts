import { getCurrentScope, onScopeDispose, reactive, watch, type Ref } from 'vue';
import type { Theme } from './theme';
import {
  MAX_SAVED_WALLPAPERS,
  createIndexedDbWallpaperStore,
  selectEvictedWallpaperIds,
  type StoredWallpaperRecord,
  type WallpaperSlot,
  type WallpaperSlots,
  type WallpaperStore,
} from './wallpaper-store';

export {
  MAX_SAVED_WALLPAPERS,
  type WallpaperSlot,
  type WallpaperSlots,
  type WallpaperStore,
} from './wallpaper-store';

export const palettes = [
  { id: 'character', name: '暖米金' }, { id: 'sage', name: '雾白鼠尾草' },
  { id: 'blue', name: '月白雾蓝' }, { id: 'rose', name: '浅砂灰玫瑰' },
] as const;
export type Palette = typeof palettes[number]['id'];
export const diffPalettes = [
  { id: 'theme', name: '跟随主题' },
  { id: 'coast', name: '海蓝 / 琥珀' },
  { id: 'orchid', name: '青碧 / 兰紫' },
  { id: 'berry', name: '嫩叶 / 莓红' },
  { id: 'graphite', name: '石墨双色' },
] as const;
export type DiffPalette = typeof diffPalettes[number]['id'];
export type Background = 'warm' | 'neutral' | 'portrait' | 'solid' | 'local';
export type BackgroundFocus = 'center' | 'top' | 'bottom' | 'right';
export interface BackgroundFocusOption {
  id: BackgroundFocus;
  name: string;
  hint: string;
  position: string;
}
export const backgroundFocusOptions: readonly BackgroundFocusOption[] = [
  { id: 'center', name: '居中', hint: '标准居中构图', position: '50% 50%' },
  { id: 'top', name: '偏上', hint: '优先保留插画上部与人物脸部', position: '50% 18%' },
  { id: 'bottom', name: '偏下', hint: '优先保留画面下方前景', position: '50% 82%' },
  { id: 'right', name: '靠右', hint: '主体偏右，正文阅读区更清爽', position: '82% 50%' },
];
export const APPEARANCE_KEY = 'akane.workbench.appearance'; // Deliberately contains no theme, image bytes, path, name or URL.
export const MAX_BACKGROUND_BYTES = 20 * 1024 * 1024;
export const backgroundImages = {
  warm: { light: new URL('../assets/bg_day.png', import.meta.url).href, dark: new URL('../assets/bg_night.png', import.meta.url).href },
  neutral: { light: new URL('../assets/bg_day_neutral.png', import.meta.url).href, dark: new URL('../assets/bg_night_neutral.png', import.meta.url).href },
};
export interface AppearancePreferences { palette: Palette; diffPalette: DiffPalette; background: Background; strength: number; blur: number; mask: number; focus: BackgroundFocus }
export interface WallpaperViewItem {
  id: string;
  name: string;
  url: string;
  addedAt: number;
}
export interface AppearanceState extends AppearancePreferences {
  loading: boolean;
  hydrating: boolean;
  error: string;
  storageWarning: string;
  localName: string;
  resolvedMode: WallpaperSlot;
  slots: WallpaperSlots;
  wallpapers: WallpaperViewItem[];
}
// V10 flowing surface defaults. Existing explicit preferences are never migrated away.
export const appearanceDefaults: AppearancePreferences = { palette: 'character', diffPalette: 'theme', background: 'warm', strength: 0.8, blur: 1, mask: 0.78, focus: 'center' };
export interface BackgroundLayerPreset {
  id: 'clear' | 'mist' | 'focus';
  name: string;
  hint: string;
  strength: number;
  blur: number;
  mask: number;
}
// One-click presets write the existing (strength, blur, mask) keys without expanding storage.
export const backgroundLayerPresets: readonly BackgroundLayerPreset[] = [
  { id: 'clear', name: '清透', hint: '背景更鲜明', strength: 0.92, blur: 0, mask: 0.58 },
  { id: 'mist', name: '柔雾', hint: '默认平衡', strength: 0.8, blur: 1, mask: 0.78 },
  { id: 'focus', name: '专注', hint: '长文更护眼', strength: 0.42, blur: 8, mask: 0.94 },
];
export function matchBackgroundLayerPreset(layers: Pick<AppearancePreferences, 'strength' | 'blur' | 'mask'>): BackgroundLayerPreset['id'] | null {
  const match = backgroundLayerPresets.find(preset =>
    Math.abs(layers.strength - preset.strength) < 0.015 &&
    Math.abs(layers.blur - preset.blur) < 0.5 &&
    Math.abs(layers.mask - preset.mask) < 0.015,
  );
  return match?.id ?? null;
}
const defaults = appearanceDefaults;
const bounded = (value: unknown, fallback: number, max: number) => typeof value === 'number' && Number.isFinite(value) ? Math.min(max, Math.max(0, value)) : fallback;
export function normalizeAppearance(value: unknown): AppearancePreferences {
  const v = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return {
    palette: palettes.some(p => p.id === v.palette) ? v.palette as Palette : defaults.palette,
    diffPalette: diffPalettes.find(p => p.id === v.diffPalette)?.id ?? defaults.diffPalette,
    background: ['warm', 'neutral', 'portrait', 'solid', 'local'].includes(String(v.background)) ? v.background as Background : defaults.background,
    strength: bounded(v.strength, defaults.strength, 1), blur: bounded(v.blur, defaults.blur, 24), mask: bounded(v.mask, defaults.mask, 1),
    focus: backgroundFocusOptions.some(o => o.id === v.focus) ? v.focus as BackgroundFocus : defaults.focus,
  };
}

// MIME and magic must agree. No SVG, remote URL, path, upload, or FileReader/data URL path exists.
export async function validateBackground(file: Blob): Promise<void> {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) throw new Error('请选择 PNG、JPEG 或 WebP 图片。');
  if (!file.size || file.size > MAX_BACKGROUND_BYTES) throw new Error('背景图片必须大于 0 且不超过 20 MiB。');
  const b = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  const ascii = (start: number, end: number) => String.fromCharCode(...b.slice(start, end));
  const valid = file.type === 'image/png' ? [137,80,78,71,13,10,26,10].every((n, i) => b[i] === n)
    : file.type === 'image/jpeg' ? b[0] === 255 && b[1] === 216 && b[2] === 255
    : ascii(0,4) === 'RIFF' && ascii(8,12) === 'WEBP';
  if (!valid) throw new Error('图片内容与格式不匹配，请选择有效的 PNG、JPEG 或 WebP。');
}

export interface AppearanceEnvironment {
  root: HTMLElement;
  storage: Pick<Storage, 'getItem' | 'setItem'>;
  media: Pick<MediaQueryList, 'matches' | 'addEventListener' | 'removeEventListener'>;
  createURL: (file: Blob) => string;
  revokeURL: (url: string) => void;
  decode: (url: string, signal: AbortSignal) => Promise<void>;
  wallpaperStore?: WallpaperStore;
}
function decodeImage(url: string, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const cleanup = () => { image.onload = null; image.onerror = null; signal.removeEventListener('abort', cancel); };
    const cancel = () => { cleanup(); image.src = ''; reject(new Error('图片读取已取消。')); };
    image.onload = () => { cleanup(); image.naturalWidth && image.naturalHeight ? resolve() : reject(new Error('图片为空。')); };
    image.onerror = () => { cleanup(); reject(new Error('无法解码图片，原背景已保留。')); };
    if (signal.aborted) { cancel(); return; }
    signal.addEventListener('abort', cancel, { once: true });
    image.src = url;
  });
}

let wallpaperIdSeq = 0;
function nextWallpaperId(): string {
  return `wp_${Date.now().toString(36)}_${(++wallpaperIdSeq).toString(36)}`;
}

// portraitURL is session-only output of useCharacterPortrait, never a stored URL or user input.
export function createWorkbenchAppearance(theme: Ref<Theme>, env: AppearanceEnvironment, portraitURL?: Readonly<Ref<string>>) {
  let saved: unknown;
  try { saved = JSON.parse(env.storage.getItem(APPEARANCE_KEY) || 'null'); } catch { /* Invalid/unavailable preferences use defaults. */ }
  const initial = normalizeAppearance(saved);
  // Without a persistent wallpaper store, an unbacked 'local' preference cannot be restored.
  if (initial.background === 'local' && !env.wallpaperStore) initial.background = 'solid';

  const resolveMode = (): WallpaperSlot => (theme.value === 'system' ? (env.media.matches ? 'dark' : 'light') : theme.value);
  const state = reactive<AppearanceState>({
    ...initial,
    loading: false,
    hydrating: Boolean(env.wallpaperStore),
    error: '',
    storageWarning: '',
    localName: '',
    resolvedMode: resolveMode(),
    slots: { light: null, dark: null },
    wallpapers: [],
  });

  const managedURLs = new Map<string, string>();
  let pendingURL = '', generation = 0, disposed = false, userCleared = false;
  let pending: AbortController | undefined;
  let hydrateController: AbortController | undefined;
  let persistChain: Promise<void> = Promise.resolve();

  const enqueuePersist = (task: () => Promise<void>): Promise<void> => {
    const run = persistChain.then(task, task);
    persistChain = run.catch(() => {});
    return run;
  };

  const revokeManaged = (id: string) => {
    const url = managedURLs.get(id);
    if (!url) return;
    managedURLs.delete(id);
    env.revokeURL(url);
  };

  const releasePending = () => {
    generation++; pending?.abort(); pending = undefined;
    if (pendingURL) { env.revokeURL(pendingURL); pendingURL = ''; }
    state.loading = false;
  };

  const findWallpaper = (id: string | null): WallpaperViewItem | null =>
    id ? state.wallpapers.find(item => item.id === id) ?? null : null;

  const resolveActiveLocal = (mode: WallpaperSlot): WallpaperViewItem | null => {
    const primary = findWallpaper(state.slots[mode]);
    if (primary) return primary;
    const fallback = findWallpaper(state.slots[mode === 'light' ? 'dark' : 'light']);
    return fallback;
  };

  const render = () => {
    if (disposed) return;
    const mode = resolveMode();
    state.resolvedMode = mode;
    const activeLocal = resolveActiveLocal(mode);
    state.localName = activeLocal?.name ?? '';
    const image = state.background === 'local'
      ? activeLocal?.url || ''
      : state.background === 'portrait'
        ? portraitURL?.value || ''
        : state.background === 'solid'
          ? ''
          : backgroundImages[state.background][mode];
    env.root.dataset.palette = state.palette;
    env.root.dataset.diffPalette = state.diffPalette;
    // Keep the gradient mode even when this pack has no configured/decodable portrait.
    env.root.dataset.deskBackground = state.background === 'portrait' ? 'portrait' : image ? state.background : 'solid';
    const focusPos = backgroundFocusOptions.find(o => o.id === state.focus)?.position ?? '50% 50%';
    env.root.style.setProperty('--desk-background-image', image ? `url(${JSON.stringify(image)})` : 'none');
    env.root.style.setProperty('--desk-background-strength', String(bounded(state.strength, defaults.strength, 1)));
    env.root.style.setProperty('--desk-background-blur', `${bounded(state.blur, defaults.blur, 24)}px`);
    env.root.style.setProperty('--desk-background-mask', String(bounded(state.mask, defaults.mask, 1)));
    env.root.style.setProperty('--desk-background-position', focusPos);
  };

  const save = () => {
    try {
      const { palette, diffPalette, background, strength, blur, mask, focus } = state;
      const persistedBackground = background === 'local' && !env.wallpaperStore ? 'solid' : background;
      env.storage.setItem(APPEARANCE_KEY, JSON.stringify({ palette, diffPalette, background: persistedBackground, strength, blur, mask, focus }));
    } catch { /* Private/storage-full windows still support appearance for this session. */ }
  };

  const stop = watch(() => [theme.value, state.palette, state.diffPalette, state.background, state.strength, state.blur, state.mask, state.focus], () => { render(); save(); }, { immediate: true, flush: 'sync' });
  const stopPortrait = portraitURL ? watch(portraitURL, render, { flush: 'sync' }) : () => {};
  env.media.addEventListener('change', render);

  const persistSlots = (slots: WallpaperSlots) => {
    if (!env.wallpaperStore) return;
    const snapshot = { light: slots.light, dark: slots.dark };
    void enqueuePersist(async () => {
      try {
        await env.wallpaperStore!.setSlots(snapshot);
        if (!disposed) state.storageWarning = '';
      } catch {
        if (!disposed) state.storageWarning = '本地壁纸存储不可用，当前切换仅在本次窗口会话生效。';
      }
    });
  };

  async function hydrate(): Promise<void> {
    if (!env.wallpaperStore) return;
    hydrateController = new AbortController();
    const signal = hydrateController.signal;
    const createdDuringHydrate: { id: string; url: string }[] = [];
    const revokeBatch = (batch: { id: string; url: string }[]) => {
      for (const entry of batch) env.revokeURL(entry.url);
    };
    try {
      const snapshot = await env.wallpaperStore.load();
      if (disposed || signal.aborted || userCleared) {
        if (!disposed && state.background === 'local' && !resolveActiveLocal(resolveMode())) {
          state.background = 'solid';
        }
        return;
      }
      const restoredItems: WallpaperViewItem[] = [];
      for (const record of snapshot.items) {
        if (disposed || signal.aborted || userCleared) {
          revokeBatch(createdDuringHydrate);
          return;
        }
        if (managedURLs.has(record.id)) continue;
        let url = '';
        try {
          await validateBackground(record.blob);
          if (disposed || signal.aborted || userCleared) {
            revokeBatch(createdDuringHydrate);
            return;
          }
          url = env.createURL(record.blob);
          await env.decode(url, signal);
          if (disposed || signal.aborted || userCleared) {
            env.revokeURL(url);
            revokeBatch(createdDuringHydrate);
            return;
          }
          createdDuringHydrate.push({ id: record.id, url });
          restoredItems.push({ id: record.id, name: record.name, url, addedAt: record.addedAt });
        } catch {
          if (url) env.revokeURL(url);
        }
      }
      if (disposed || signal.aborted || userCleared) {
        revokeBatch(createdDuringHydrate);
        return;
      }
      for (const entry of createdDuringHydrate) managedURLs.set(entry.id, entry.url);
      // Keep any items imported by the user while hydration was in flight ahead of restored records.
      const merged = [...state.wallpapers, ...restoredItems];
      const validIds = new Set(merged.map(item => item.id));
      const mergedSlots: WallpaperSlots = {
        light: state.slots.light ?? (snapshot.slots.light && validIds.has(snapshot.slots.light) ? snapshot.slots.light : null),
        dark: state.slots.dark ?? (snapshot.slots.dark && validIds.has(snapshot.slots.dark) ? snapshot.slots.dark : null),
      };
      const evicted = new Set(selectEvictedWallpaperIds(merged, mergedSlots, MAX_SAVED_WALLPAPERS));
      for (const evictedId of evicted) revokeManaged(evictedId);
      state.wallpapers = merged.filter(item => !evicted.has(item.id));
      state.slots = mergedSlots;
      if (mergedSlots.light !== snapshot.slots.light || mergedSlots.dark !== snapshot.slots.dark) {
        persistSlots(mergedSlots);
      }
      if (state.background === 'local' && !resolveActiveLocal(resolveMode())) {
        state.background = 'solid';
      }
      render();
    } catch {
      revokeBatch(createdDuringHydrate);
      if (!disposed) {
        state.storageWarning = '无法读取已保存的本机壁纸，已使用当前默认背景。';
        if (state.background === 'local' && !resolveActiveLocal(resolveMode())) {
          state.background = 'solid';
        }
        render();
      }
    } finally {
      hydrateController = undefined;
      if (!disposed) state.hydrating = false;
    }
  }

  const ready: Promise<void> = env.wallpaperStore ? hydrate() : Promise.resolve();

  function clearLocal() {
    releasePending();
    userCleared = true;
    hydrateController?.abort();
    const ids = Array.from(managedURLs.keys());
    for (const id of ids) revokeManaged(id);
    state.wallpapers = [];
    state.slots = { light: null, dark: null };
    if (state.background === 'local') state.background = 'solid';
    state.localName = '';
    state.error = '';
    state.storageWarning = '';
    render();
    if (env.wallpaperStore) {
      void enqueuePersist(async () => {
        try { await env.wallpaperStore!.clear(); } catch { /* Best-effort clear. */ }
      });
    }
  }

  function clearSlot(slot: WallpaperSlot) {
    if (disposed) return;
    state.error = '';
    state.slots = { ...state.slots, [slot]: null };
    if (state.background === 'local' && !resolveActiveLocal(resolveMode())) {
      state.background = 'solid';
    }
    render();
    persistSlots(state.slots);
  }

  function assignWallpaper(id: string, slot: WallpaperSlot, activate = true) {
    if (disposed) return;
    if (!findWallpaper(id)) return;
    state.error = '';
    state.slots = { ...state.slots, [slot]: id };
    if (activate) state.background = 'local';
    render();
    persistSlots(state.slots);
  }

  function removeWallpaper(id: string) {
    if (disposed) return;
    if (!findWallpaper(id)) return;
    state.error = '';
    state.wallpapers = state.wallpapers.filter(item => item.id !== id);
    revokeManaged(id);
    const nextSlots: WallpaperSlots = {
      light: state.slots.light === id ? null : state.slots.light,
      dark: state.slots.dark === id ? null : state.slots.dark,
    };
    state.slots = nextSlots;
    if (state.background === 'local' && !resolveActiveLocal(resolveMode())) {
      state.background = 'solid';
    }
    render();
    if (env.wallpaperStore) {
      const snapshot = { light: nextSlots.light, dark: nextSlots.dark };
      void enqueuePersist(async () => {
        try {
          await env.wallpaperStore!.remove(id, snapshot);
          if (!disposed) state.storageWarning = '';
        } catch {
          if (!disposed) state.storageWarning = '本地壁纸存储不可用，删除结果仅在本次窗口会话生效。';
        }
      });
    }
  }

  function selectBackground(id: Background) {
    if (!['warm', 'neutral', 'portrait', 'solid', 'local'].includes(id)) return;
    releasePending(); state.error = '';
    if (id === 'local') {
      if (!resolveActiveLocal(resolveMode())) {
        if (state.wallpapers.length > 0) {
          const fallback = state.wallpapers[0];
          const mode = resolveMode();
          state.slots = { ...state.slots, [mode]: fallback.id };
          persistSlots(state.slots);
        } else {
          state.error = '请先选择一张本机图片。';
          return;
        }
      }
      state.background = 'local';
      render();
      return;
    }
    // Without a persistent store, leaving local mode keeps legacy session-only release semantics.
    if (!env.wallpaperStore) clearLocal();
    state.background = id;
    render();
  }

  async function loadLocal(file: File, targetSlot?: WallpaperSlot) {
    if (disposed) return false;
    releasePending(); const ticket = generation;
    state.error = ''; state.loading = true;
    let candidate = '';
    try {
      await validateBackground(file);
      if (disposed || ticket !== generation) return false;
      candidate = env.createURL(file); pendingURL = candidate;
      pending = new AbortController();
      await env.decode(candidate, pending.signal);
      if (disposed || ticket !== generation) return false;

      const slot: WallpaperSlot = targetSlot ?? resolveMode();
      const id = nextWallpaperId();
      const addedAt = Date.now();
      const viewItem: WallpaperViewItem = { id, name: file.name, url: candidate, addedAt };

      if (!env.wallpaperStore) {
        // Session-only environment: keep single-active slot replacement semantics.
        const prevSlotId = state.slots[slot];
        const nextSlots: WallpaperSlots = { ...state.slots, [slot]: id };
        const nextList = [viewItem, ...state.wallpapers];
        const evictedIds = prevSlotId && prevSlotId !== nextSlots.light && prevSlotId !== nextSlots.dark
          ? [prevSlotId]
          : selectEvictedWallpaperIds(nextList, nextSlots, MAX_SAVED_WALLPAPERS);
        const evictedSet = new Set(evictedIds);
        managedURLs.set(id, candidate);
        pendingURL = ''; pending = undefined;
        for (const oldId of evictedSet) revokeManaged(oldId);
        state.wallpapers = nextList.filter(item => !evictedSet.has(item.id));
        state.slots = nextSlots;
        state.background = 'local';
        render();
        return true;
      }

      const record: StoredWallpaperRecord = {
        id,
        name: file.name,
        type: file.type,
        size: file.size,
        addedAt,
        blob: file,
      };
      let warning = '';
      await enqueuePersist(async () => {
        if (disposed || ticket !== generation) return;
        const persistSlotsSnapshot: WallpaperSlots = { ...state.slots, [slot]: id };
        const persistList = [viewItem, ...state.wallpapers.filter(item => item.id !== id)];
        const persistEvicted = selectEvictedWallpaperIds(persistList, persistSlotsSnapshot, MAX_SAVED_WALLPAPERS);
        try {
          await env.wallpaperStore!.put(record, persistSlotsSnapshot, persistEvicted);
        } catch {
          warning = '本地壁纸存储不可用，当前图片仅在本次窗口会话生效。';
        }
      });
      if (disposed || ticket !== generation) return false;

      // Recompute against current state in case hydration completed while persisting.
      const finalSlots: WallpaperSlots = { ...state.slots, [slot]: id };
      const finalList = [viewItem, ...state.wallpapers.filter(item => item.id !== id)];
      const finalEvicted = new Set(selectEvictedWallpaperIds(finalList, finalSlots, MAX_SAVED_WALLPAPERS));
      managedURLs.set(id, candidate);
      pendingURL = ''; pending = undefined;
      for (const oldId of finalEvicted) revokeManaged(oldId);
      state.wallpapers = finalList.filter(item => !finalEvicted.has(item.id));
      state.slots = finalSlots;
      state.storageWarning = warning;
      state.background = 'local';
      render();
      return true;
    } catch (error) {
      if (!disposed && ticket === generation) state.error = error instanceof Error ? error.message : '读取背景失败，原背景已保留。';
      return false;
    } finally {
      if (ticket === generation) {
        if (candidate && candidate === pendingURL) { env.revokeURL(candidate); pendingURL = ''; }
        pending = undefined; state.loading = false;
      }
    }
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    stop();
    stopPortrait();
    env.media.removeEventListener('change', render);
    hydrateController?.abort();
    releasePending();
    for (const id of Array.from(managedURLs.keys())) revokeManaged(id);
    env.root.style.removeProperty('--desk-background-image');
    env.root.dataset.deskBackground = 'solid';
  }

  return {
    state,
    ready,
    selectBackground,
    loadLocal,
    assignWallpaper,
    clearSlot,
    removeWallpaper,
    clearLocal,
    cancelLoad: releasePending,
    dispose,
  };
}
export type WorkbenchAppearance = ReturnType<typeof createWorkbenchAppearance>;
export function useWorkbenchAppearance(theme: Ref<Theme>, portraitURL?: Readonly<Ref<string>>): WorkbenchAppearance {
  const controller = createWorkbenchAppearance(theme, {
    root: document.documentElement,
    storage: { getItem: key => localStorage.getItem(key), setItem: (key, value) => localStorage.setItem(key, value) },
    media: matchMedia('(prefers-color-scheme: dark)'),
    createURL: file => URL.createObjectURL(file),
    revokeURL: url => URL.revokeObjectURL(url),
    decode: decodeImage,
    wallpaperStore: typeof indexedDB !== 'undefined' ? createIndexedDbWallpaperStore() : undefined,
  }, portraitURL);
  if (getCurrentScope()) onScopeDispose(controller.dispose);
  return controller;
}
