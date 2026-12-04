import { afterEach, describe, expect, it, vi } from 'vitest';
import { ref, type Ref } from 'vue';
import {
  APPEARANCE_KEY,
  MAX_BACKGROUND_BYTES,
  MAX_SAVED_WALLPAPERS,
  appearanceDefaults,
  backgroundFocusOptions,
  backgroundImages,
  backgroundLayerPresets,
  createWorkbenchAppearance,
  diffPalettes,
  matchBackgroundLayerPreset,
  normalizeAppearance,
  validateBackground,
  type AppearanceEnvironment,
  type WallpaperStore,
} from './appearance';
import type { StoredWallpaperRecord, WallpaperSlots } from './wallpaper-store';
import type { Theme } from './theme';

const cleanups: (() => void)[] = [];
afterEach(() => cleanups.splice(0).forEach(fn => fn()));
const png = (name = 'private.png') => new File([new Uint8Array([137,80,78,71,13,10,26,10,0,0,0,0])], name, { type: 'image/png' });
const flush = async () => { for (let i = 0; i < 15; i++) await Promise.resolve(); };

interface MemoryStoreOptions {
  items?: StoredWallpaperRecord[];
  slots?: WallpaperSlots;
  failLoad?: boolean;
  failPut?: boolean;
}

function createMemoryWallpaperStore(options: MemoryStoreOptions = {}) {
  const items = new Map<string, StoredWallpaperRecord>((options.items ?? []).map(item => [item.id, item]));
  let slots: WallpaperSlots = { light: options.slots?.light ?? null, dark: options.slots?.dark ?? null };
  let loadFail = Boolean(options.failLoad);
  let putFail = Boolean(options.failPut);
  const store: WallpaperStore & {
    dump: () => { items: StoredWallpaperRecord[]; slots: WallpaperSlots };
    setFailPut: (next: boolean) => void;
    setFailLoad: (next: boolean) => void;
  } = {
    async load() {
      if (loadFail) throw new Error('load failed');
      return {
        items: Array.from(items.values()).sort((a, b) => b.addedAt - a.addedAt),
        slots: { ...slots },
      };
    },
    async put(item, nextSlots, evictedIds = []) {
      if (putFail) throw new Error('quota exceeded');
      items.set(item.id, item);
      for (const id of evictedIds) items.delete(id);
      slots = { ...nextSlots };
    },
    async setSlots(nextSlots) {
      if (putFail) throw new Error('quota exceeded');
      slots = { ...nextSlots };
    },
    async remove(id, nextSlots) {
      if (putFail) throw new Error('quota exceeded');
      items.delete(id);
      slots = { ...nextSlots };
    },
    async clear() {
      items.clear();
      slots = { light: null, dark: null };
    },
    dump() {
      return { items: Array.from(items.values()).sort((a, b) => b.addedAt - a.addedAt), slots: { ...slots } };
    },
    setFailPut(next: boolean) { putFail = next; },
    setFailLoad(next: boolean) { loadFail = next; },
  };
  return store;
}

function harness(
  saved: unknown = null,
  decode: AppearanceEnvironment['decode'] = async () => {},
  portraitURL?: Ref<string>,
  wallpaperStore?: WallpaperStore,
) {
  const values = new Map<string, string>();
  const root = { dataset: {} as Record<string, string>, style: { setProperty: (k: string, v: string) => values.set(k, v), removeProperty: (k: string) => values.delete(k) } } as unknown as HTMLElement;
  const storage = { getItem: vi.fn(() => JSON.stringify(saved)), setItem: vi.fn() };
  let change = () => {};
  const media = { matches: false, addEventListener: vi.fn((_event: string, callback: () => void) => { change = callback; }), removeEventListener: vi.fn() };
  let sequence = 0;
  const env: AppearanceEnvironment = {
    root,
    storage,
    media,
    createURL: vi.fn(() => `blob:local-${++sequence}`),
    revokeURL: vi.fn(),
    decode,
    wallpaperStore,
  };
  const theme = ref<Theme>('system');
  const controller = createWorkbenchAppearance(theme, env, portraitURL);
  cleanups.push(controller.dispose);
  return { ...controller, root, storage, media, env, theme, values, change: () => change() };
}

describe('workbench appearance: sole theme ref, safe session-local and persistent day/night wallpapers', () => {
  it('persists portrait mode, never the portrait URL or path, and falls back to gradient', () => {
    const portrait = ref('asset://localhost/private/selected.png');
    const c = harness({ background: 'portrait', portraitURL: 'https://untrusted/stale.png' }, undefined, portrait);
    expect(c.root.dataset.deskBackground).toBe('portrait');
    expect(c.values.get('--desk-background-image')).toContain(portrait.value);
    c.state.mask = .6;
    expect(JSON.parse(c.storage.setItem.mock.calls.at(-1)![1]).background).toBe('portrait');
    expect(JSON.stringify(c.storage.setItem.mock.calls)).not.toMatch(/asset:|private|https:|selected/);
    portrait.value = '';
    expect(c.values.get('--desk-background-image')).toBe('none');
    expect(c.root.dataset.deskBackground).toBe('portrait');
    portrait.value = 'asset://localhost/new.png';
    expect(c.values.get('--desk-background-image')).toContain('new.png');
    c.selectBackground('solid'); portrait.value = 'asset://localhost/later.png';
    expect(c.values.get('--desk-background-image')).toBe('none');
    c.selectBackground('portrait'); expect(c.values.get('--desk-background-image')).toContain('later.png');
    c.dispose(); portrait.value = 'asset://localhost/disposed.png';
    expect(c.values.has('--desk-background-image')).toBe(false);
  });

  it('restores only portrait preference and ignores stored source without a live identity', () => {
    const c = harness({ background: 'portrait', portraitURL: 'file:///private/old.png' });
    expect(c.state.background).toBe('portrait');
    expect(c.root.dataset.deskBackground).toBe('portrait');
    expect(c.values.get('--desk-background-image')).toBe('none');
  });

  it('releases local blobs on entering portrait in session-only mode and ignores portrait changes in local mode', async () => {
    const portrait = ref('asset://localhost/selected.png'), c = harness(null, undefined, portrait);
    await c.loadLocal(png()); portrait.value = '';
    expect(c.values.get('--desk-background-image')).toContain('blob:local-1');
    c.selectBackground('portrait');
    expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-1');
    expect(c.values.get('--desk-background-image')).toBe('none');
    expect(c.root.dataset.deskBackground).toBe('portrait');
  });

  it('normalizes invalid preferences while preserving local as a valid mode', () => {
    expect(normalizeAppearance({ palette: 'invalid', diffPalette: 'invalid', background: 'local', strength: 99, blur: -5, mask: NaN, focus: 'bogus' })).toEqual({ palette: 'character', diffPalette: 'theme', background: 'local', strength: 1, blur: 0, mask: .78, focus: 'center' });
    expect(normalizeAppearance({ background: 'unknown' }).background).toBe('warm');
    expect(normalizeAppearance(null).background).toBe('warm');
  });

  it('uses V10 defaults only for unset preferences, preserving earlier explicit values', () => {
    expect(normalizeAppearance(null)).toEqual({ palette: 'character', diffPalette: 'theme', background: 'warm', strength: .8, blur: 1, mask: .78, focus: 'center' });
    expect(normalizeAppearance({strength:.38, blur:0, mask:.45})).toMatchObject({strength:.38, blur:0, mask:.45, focus:'center'});
    expect(normalizeAppearance({ focus: 'top' })).toMatchObject({ focus: 'top' });
  });

  it('applies background focus positions via CSS variable without persisting sensitive data', () => {
    const c = harness();
    expect(c.values.get('--desk-background-position')).toBe('50% 50%');
    for (const opt of backgroundFocusOptions) {
      c.state.focus = opt.id;
      expect(c.values.get('--desk-background-position')).toBe(opt.position);
      expect(JSON.parse(c.storage.setItem.mock.calls.at(-1)![1]).focus).toBe(opt.id);
    }
  });

  it('matches background layer presets and keeps defaults aligned with mist', () => {
    expect(matchBackgroundLayerPreset(appearanceDefaults)).toBe('mist');
    for (const preset of backgroundLayerPresets) {
      expect(matchBackgroundLayerPreset(preset)).toBe(preset.id);
    }
    expect(matchBackgroundLayerPreset({ strength: 0.5, blur: 4, mask: 0.5 })).toBeNull();
  });

  it('supports the four palettes while never persisting a second theme', () => {
    const c = harness();
    for (const palette of ['character', 'sage', 'blue', 'rose'] as const) { c.state.palette = palette; expect(c.root.dataset.palette).toBe(palette); }
    c.theme.value = 'dark';
    expect(c.values.get('--desk-background-image')).toContain(backgroundImages.warm.dark);
    for (const [key, data] of c.storage.setItem.mock.calls) {
      expect(key).toBe(APPEARANCE_KEY);
      expect(Object.keys(JSON.parse(data))).toEqual(['palette', 'diffPalette', 'background', 'strength', 'blur', 'mask', 'focus']);
    }
  });

  it('restores known diff choices without resetting earlier desk preferences', () => {
    const c = harness({ palette: 'rose', strength: .4 });
    expect(c.root.dataset.diffPalette).toBe('theme');
    for (const { id } of diffPalettes) {
      c.state.diffPalette = id;
      expect(c.root.dataset.diffPalette).toBe(id);
      const saved = JSON.parse(c.storage.setItem.mock.lastCall![1]);
      expect(normalizeAppearance(saved)).toMatchObject({ palette: 'rose', diffPalette: id, strength: .4 });
    }
  });

  it('switches warm/neutral images with existing theme and OS changes; explicit light ignores OS', () => {
    const c = harness(); c.selectBackground('neutral');
    expect(c.values.get('--desk-background-image')).toContain(backgroundImages.neutral.light);
    c.media.matches = true; c.change();
    expect(c.values.get('--desk-background-image')).toContain(backgroundImages.neutral.dark);
    c.theme.value = 'light';
    expect(c.values.get('--desk-background-image')).toContain(backgroundImages.neutral.light);
    c.selectBackground('solid'); expect(c.values.get('--desk-background-image')).toBe('none');
    expect(c.root.dataset.deskBackground).toBe('solid');
  });

  it('applies bounded background controls and survives blocked storage', () => {
    const c = harness(); c.storage.setItem.mockImplementation(() => { throw new Error('denied'); });
    c.state.strength = 100; c.state.blur = -5; c.state.mask = .7;
    expect(c.values.get('--desk-background-strength')).toBe('1');
    expect(c.values.get('--desk-background-blur')).toBe('0px');
    expect(c.values.get('--desk-background-mask')).toBe('0.7');
  });

  it('rejects oversized, empty, SVG and MIME-mismatched files before creating a URL', async () => {
    const c = harness();
    const huge = { type: 'image/png', size: MAX_BACKGROUND_BYTES + 1 } as File;
    for (const file of [huge, new File([], 'empty.png', { type: 'image/png' }), new File(['<svg/>'], 'x.svg', { type: 'image/svg+xml' }), new File(['not png'], 'x.png', { type: 'image/png' })]) {
      expect(await c.loadLocal(file)).toBe(false); expect(c.state.error).not.toBe('');
    }
    expect(c.env.createURL).not.toHaveBeenCalled(); expect(c.state.background).toBe('warm');
  });

  it('accepts PNG/JPEG/WebP signatures, rejects spoofing', async () => {
    await expect(validateBackground(png())).resolves.toBeUndefined();
    await expect(validateBackground(new File([new Uint8Array([255,216,255,0])], 'a.jpg', { type: 'image/jpeg' }))).resolves.toBeUndefined();
    await expect(validateBackground(new File(['RIFF1234WEBP'], 'a.webp', { type: 'image/webp' }))).resolves.toBeUndefined();
    await expect(validateBackground(new File(['RIFF1234WEBX'], 'a.webp', { type: 'image/webp' }))).rejects.toThrow('不匹配');
  });

  it('never persists local filename/URL in localStorage, revokes replacement and removal in session-only mode', async () => {
    const c = harness();
    expect(await c.loadLocal(png())).toBe(true);
    expect(c.root.dataset.deskBackground).toBe('local');
    expect(c.state.localName).toBe('private.png');
    expect(await c.loadLocal(png('other.png'))).toBe(true);
    expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-1');
    c.clearLocal();
    expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-2');
    expect(c.state.background).toBe('solid'); expect(c.state.localName).toBe('');
    expect(JSON.stringify(c.storage.setItem.mock.calls)).not.toMatch(/blob:|private|other\.png/);
    c.dispose(); expect(c.env.revokeURL).toHaveBeenCalledTimes(2);
  });

  it('retains prior valid background on decode failure and allows same-file retry', async () => {
    let fail = false;
    const c = harness(null, async () => { if (fail) throw new Error('decode failed'); });
    await c.loadLocal(png()); fail = true;
    expect(await c.loadLocal(png('bad.png'))).toBe(false);
    expect(c.state.localName).toBe('private.png'); expect(c.state.error).toBe('decode failed');
    expect(c.values.get('--desk-background-image')).toContain('blob:local-1');
    expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-2');
    fail = false; expect(await c.loadLocal(png('bad.png'))).toBe(true); expect(c.state.error).toBe('');
  });

  it('newer image wins even when old decoder ignores abort and resolves late', async () => {
    const resolvers: (() => void)[] = [];
    const c = harness(null, () => new Promise(resolve => resolvers.push(resolve)));
    const first = c.loadLocal(png('old.png')); await flush();
    const second = c.loadLocal(png('new.png')); await flush();
    resolvers[1](); expect(await second).toBe(true);
    resolvers[0](); expect(await first).toBe(false);
    expect(c.state.localName).toBe('new.png'); expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-1');
    expect(c.values.get('--desk-background-image')).toContain('blob:local-2');
  });

  it('mode switch invalidates pending validation before URL allocation', async () => {
    let finish!: (value: ArrayBuffer) => void;
    const file = { type: 'image/png', size: 12, slice: () => ({ arrayBuffer: () => new Promise<ArrayBuffer>(resolve => { finish = resolve; }) }) } as unknown as File;
    const c = harness(); const load = c.loadLocal(file);
    c.selectBackground('neutral'); finish(new Uint8Array([137,80,78,71,13,10,26,10]).buffer);
    expect(await load).toBe(false); expect(c.env.createURL).not.toHaveBeenCalled(); expect(c.state.background).toBe('neutral');
  });

  it('switching/disposal cancels pending decode, releases URLs, prevents late UI writes', async () => {
    let finish!: () => void;
    const c = harness(null, () => new Promise(resolve => { finish = resolve; }));
    const load = c.loadLocal(png()); await flush();
    c.selectBackground('solid'); c.dispose(); finish();
    expect(await load).toBe(false); expect(c.state.background).toBe('solid');
    expect(c.state.loading).toBe(false); expect(c.state.error).toBe('');
    expect(c.env.revokeURL).toHaveBeenCalledTimes(1); expect(c.media.removeEventListener).toHaveBeenCalled();
    expect(await c.loadLocal(png())).toBe(false);
  });

  it('closing the panel cancels only the in-flight candidate, preserving the active image', async () => {
    let finish!: () => void;
    let slow = false;
    const c = harness(null, () => slow ? new Promise(resolve => { finish = resolve; }) : Promise.resolve());
    await c.loadLocal(png()); slow = true;
    const pending = c.loadLocal(png('candidate.png')); await flush();
    c.cancelLoad(); finish();
    expect(await pending).toBe(false);
    expect(c.state.localName).toBe('private.png');
    expect(c.state.background).toBe('local');
    expect(c.env.revokeURL).toHaveBeenCalledWith('blob:local-2');
    expect(c.env.revokeURL).not.toHaveBeenCalledWith('blob:local-1');
  });

  it('falls back to solid when local preference has no backing store', () => {
    const restored = harness({ background: 'local', localName: 'private.png', localURL: 'blob:stale' });
    expect(restored.state.background).toBe('solid');
    expect(restored.state.localName).toBe('');
  });

  it('persists day/night wallpapers in store, restores after restart, and keeps localStorage free of filenames/URLs', async () => {
    const store = createMemoryWallpaperStore();
    const first = harness(null, undefined, undefined, store);
    await first.ready;

    // Upload light wallpaper first: dark mode follows light automatically until a dedicated dark wallpaper is added.
    expect(await first.loadLocal(png('day-desk.png'), 'light')).toBe(true);
    expect(first.state.background).toBe('local');
    expect(first.state.localName).toBe('day-desk.png');
    first.theme.value = 'dark';
    expect(first.state.localName).toBe('day-desk.png');
    expect(first.values.get('--desk-background-image')).toContain('blob:local-1');

    // Add dedicated dark wallpaper: switching theme/system switches wallpapers seamlessly.
    expect(await first.loadLocal(png('night-desk.png'), 'dark')).toBe(true);
    expect(first.state.localName).toBe('night-desk.png');
    expect(first.values.get('--desk-background-image')).toContain('blob:local-2');
    first.theme.value = 'light';
    expect(first.state.localName).toBe('day-desk.png');
    expect(first.values.get('--desk-background-image')).toContain('blob:local-1');

    // Leaving local mode keeps saved wallpapers so returning restores immediately.
    first.selectBackground('warm');
    expect(first.state.wallpapers).toHaveLength(2);
    first.selectBackground('local');
    expect(first.state.background).toBe('local');
    expect(first.values.get('--desk-background-image')).toContain('blob:local-1');

    const savedPrefs = JSON.parse(first.storage.setItem.mock.calls.at(-1)![1]);
    expect(savedPrefs.background).toBe('local');
    expect(JSON.stringify(first.storage.setItem.mock.calls)).not.toMatch(/blob:|day-desk|night-desk/);
    first.dispose();
    expect(first.env.revokeURL).toHaveBeenCalledTimes(2);

    // Simulate reload/restart with the same WallpaperStore and saved localStorage preferences.
    const second = harness(savedPrefs, undefined, undefined, store);
    await second.ready;
    expect(second.state.background).toBe('local');
    expect(second.state.wallpapers).toHaveLength(2);
    expect(second.state.localName).toBe('day-desk.png');
    expect(second.root.dataset.deskBackground).toBe('local');
    second.theme.value = 'dark';
    expect(second.state.localName).toBe('night-desk.png');
  });

  it('evicts oldest unbound wallpapers beyond capacity and revokes their URLs', async () => {
    const store = createMemoryWallpaperStore();
    const c = harness(null, undefined, undefined, store);
    await c.ready;

    expect(await c.loadLocal(png('pinned-day.png'), 'light')).toBe(true);
    expect(await c.loadLocal(png('pinned-night.png'), 'dark')).toBe(true);
    const pinnedLightId = c.state.slots.light!;
    const pinnedDarkId = c.state.slots.dark!;

    // Import additional wallpapers into light slot, then restore pinnedLightId after filling.
    for (let i = 1; i <= MAX_SAVED_WALLPAPERS; i++) {
      expect(await c.loadLocal(png(`extra-${i}.png`), 'light')).toBe(true);
    }
    expect(c.state.wallpapers).toHaveLength(MAX_SAVED_WALLPAPERS);
    expect(c.state.wallpapers.some(w => w.id === pinnedDarkId)).toBe(true);
    expect(c.state.wallpapers.some(w => w.id === pinnedLightId)).toBe(false);
    expect(c.env.revokeURL).toHaveBeenCalledTimes(2);
    expect(store.dump().items).toHaveLength(MAX_SAVED_WALLPAPERS);
  });

  it('supports reassigning, clearing individual slot fallback, and removing wallpapers', async () => {
    const store = createMemoryWallpaperStore();
    const c = harness(null, undefined, undefined, store);
    await c.ready;

    await c.loadLocal(png('one.png'), 'light');
    await c.loadLocal(png('two.png'), 'dark');
    const [two, one] = c.state.wallpapers;

    c.assignWallpaper(two.id, 'light', true);
    expect(c.state.slots.light).toBe(two.id);
    expect(c.state.localName).toBe('two.png');

    // Clearing light slot falls back to dark slot seamlessly.
    c.clearSlot('light');
    expect(c.state.slots.light).toBeNull();
    expect(c.state.background).toBe('local');
    expect(c.state.localName).toBe('two.png');

    // Removing the only bound wallpaper falls back to solid cleanly.
    c.removeWallpaper(two.id);
    expect(c.env.revokeURL).toHaveBeenCalledWith(two.url);
    expect(c.state.background).toBe('solid');
    expect(c.state.wallpapers.map(w => w.id)).toEqual([one.id]);

    // Clicking local again auto-binds the remaining saved wallpaper.
    c.selectBackground('local');
    expect(c.state.background).toBe('local');
    expect(c.state.localName).toBe('one.png');
  });

  it('degrades gracefully when persistent store fails to save or contains corrupted records', async () => {
    const badRecord: StoredWallpaperRecord = {
      id: 'corrupt',
      name: 'bad.png',
      type: 'image/png',
      size: 7,
      addedAt: 1,
      blob: new Blob(['not-png'], { type: 'image/png' }),
    };
    const goodBlob = png('good.png');
    const goodRecord: StoredWallpaperRecord = {
      id: 'good',
      name: 'good.png',
      type: 'image/png',
      size: goodBlob.size,
      addedAt: 2,
      blob: goodBlob,
    };
    const store = createMemoryWallpaperStore({
      items: [badRecord, goodRecord],
      slots: { light: 'good', dark: 'corrupt' },
    });
    const c = harness({ background: 'local' }, undefined, undefined, store);
    await c.ready;
    expect(c.state.wallpapers.map(w => w.id)).toEqual(['good']);
    expect(c.state.slots).toEqual({ light: 'good', dark: null });
    expect(c.state.background).toBe('local');

    store.setFailPut(true);
    expect(await c.loadLocal(png('session-fallback.png'), 'dark')).toBe(true);
    expect(c.state.storageWarning).toContain('本次窗口会话');
    expect(c.state.wallpapers).toHaveLength(2);
  });

  it('falls back to solid when saved preference is local but store is empty', async () => {
    const store = createMemoryWallpaperStore();
    const c = harness({ background: 'local' }, undefined, undefined, store);
    await c.ready;
    expect(c.state.background).toBe('solid');
    expect(c.root.dataset.deskBackground).toBe('solid');
  });

  it('cancels hydration cleanly on clearLocal or dispose without leaking URLs', async () => {
    let releaseLoad!: (value: { items: StoredWallpaperRecord[]; slots: WallpaperSlots }) => void;
    const blob = png('delayed.png');
    const delayedStore: WallpaperStore = {
      load: () => new Promise(resolve => { releaseLoad = resolve; }),
      put: async () => {},
      setSlots: async () => {},
      remove: async () => {},
      clear: async () => {},
    };
    const c = harness({ background: 'local' }, undefined, undefined, delayedStore);
    c.clearLocal();
    releaseLoad({
      items: [{ id: 'd1', name: 'delayed.png', type: 'image/png', size: blob.size, addedAt: 1, blob }],
      slots: { light: 'd1', dark: null },
    });
    await c.ready;
    expect(c.state.wallpapers).toEqual([]);
    expect(c.env.createURL).not.toHaveBeenCalled();
  });
});
