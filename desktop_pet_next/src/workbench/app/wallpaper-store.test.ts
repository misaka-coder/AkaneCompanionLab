import { describe, expect, it } from 'vitest';
import {
  MAX_SAVED_WALLPAPERS,
  createIndexedDbWallpaperStore,
  normalizeWallpaperSlots,
  selectEvictedWallpaperIds,
} from './wallpaper-store';

describe('wallpaper store helpers', () => {
  it('normalizes slots and drops references outside valid IDs', () => {
    expect(normalizeWallpaperSlots(null)).toEqual({ light: null, dark: null });
    expect(normalizeWallpaperSlots({ light: 'a', dark: '' })).toEqual({ light: 'a', dark: null });
    expect(normalizeWallpaperSlots({ light: 'a', dark: 'missing' }, new Set(['a']))).toEqual({ light: 'a', dark: null });
  });

  it('evicts oldest unbound items beyond limit while protecting bound light/dark slots', () => {
    const items = [
      { id: 'wp1', addedAt: 1 },
      { id: 'wp2', addedAt: 2 },
      { id: 'wp3', addedAt: 3 },
      { id: 'wp4', addedAt: 4 },
      { id: 'wp5', addedAt: 5 },
      { id: 'wp6', addedAt: 6 },
      { id: 'wp7', addedAt: 7 },
      { id: 'wp8', addedAt: 8 },
    ];
    const evicted = selectEvictedWallpaperIds(items, { light: 'wp1', dark: 'wp2' }, MAX_SAVED_WALLPAPERS);
    expect(evicted).toEqual(['wp3', 'wp4']);
  });

  it('rejects cleanly when indexedDB is unavailable in the runtime', async () => {
    const store = createIndexedDbWallpaperStore(undefined);
    await expect(store.load()).rejects.toThrow('不支持');
  });
});
