export type WallpaperSlot = 'light' | 'dark';

export interface WallpaperSlots {
  light: string | null;
  dark: string | null;
}

export interface StoredWallpaperRecord {
  id: string;
  name: string;
  type: string;
  size: number;
  addedAt: number;
  blob: Blob;
}

export interface WallpaperLibrarySnapshot {
  items: StoredWallpaperRecord[];
  slots: WallpaperSlots;
}

export interface WallpaperStore {
  load(): Promise<WallpaperLibrarySnapshot>;
  put(item: StoredWallpaperRecord, slots: WallpaperSlots, evictedIds?: readonly string[]): Promise<void>;
  setSlots(slots: WallpaperSlots): Promise<void>;
  remove(id: string, slots: WallpaperSlots): Promise<void>;
  clear(): Promise<void>;
}

export const WALLPAPER_DB_NAME = 'akane.workbench.wallpapers';
export const WALLPAPER_DB_VERSION = 1;
export const MAX_SAVED_WALLPAPERS = 6;

const ITEMS_STORE = 'items';
const META_STORE = 'meta';
const SLOTS_KEY = 'slots';

export function normalizeWallpaperSlots(value: unknown, validIds?: ReadonlySet<string>): WallpaperSlots {
  const raw = value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
  const normalizeId = (input: unknown): string | null => {
    if (typeof input !== 'string' || !input.trim()) return null;
    if (validIds && !validIds.has(input)) return null;
    return input;
  };
  return {
    light: normalizeId(raw.light),
    dark: normalizeId(raw.dark),
  };
}

/**
 * Returns oldest wallpaper IDs to evict when the library exceeds `limit`.
 * Wallpapers currently bound to the light or dark slot are always protected.
 */
export function selectEvictedWallpaperIds(
  items: readonly Pick<StoredWallpaperRecord, 'id' | 'addedAt'>[],
  slots: WallpaperSlots,
  limit = MAX_SAVED_WALLPAPERS,
): string[] {
  const maxCount = Math.max(2, Math.floor(limit));
  if (items.length <= maxCount) return [];
  const protectedIds = new Set<string>();
  if (slots.light) protectedIds.add(slots.light);
  if (slots.dark) protectedIds.add(slots.dark);
  const candidates = items
    .filter(item => !protectedIds.has(item.id))
    .sort((a, b) => a.addedAt - b.addedAt || a.id.localeCompare(b.id));
  const excess = items.length - maxCount;
  return candidates.slice(0, excess).map(item => item.id);
}

function requestToPromise<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('IndexedDB request failed'));
  });
}

function transactionDone(tx: IDBTransaction): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('IndexedDB transaction failed'));
    tx.onabort = () => reject(tx.error ?? new Error('IndexedDB transaction aborted'));
  });
}

export function createIndexedDbWallpaperStore(
  factory: IDBFactory | undefined = typeof indexedDB !== 'undefined' ? indexedDB : undefined,
  dbName = WALLPAPER_DB_NAME,
): WallpaperStore {
  let dbPromise: Promise<IDBDatabase> | null = null;

  const openDb = (): Promise<IDBDatabase> => {
    if (!factory) return Promise.reject(new Error('当前环境不支持本地图片持久存储。'));
    if (dbPromise) return dbPromise;
    dbPromise = new Promise<IDBDatabase>((resolve, reject) => {
      let request: IDBOpenDBRequest;
      try {
        request = factory.open(dbName, WALLPAPER_DB_VERSION);
      } catch (error) {
        dbPromise = null;
        reject(error instanceof Error ? error : new Error('无法打开本地图片数据库。'));
        return;
      }
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains(ITEMS_STORE)) {
          db.createObjectStore(ITEMS_STORE, { keyPath: 'id' });
        }
        if (!db.objectStoreNames.contains(META_STORE)) {
          db.createObjectStore(META_STORE, { keyPath: 'key' });
        }
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => {
          db.close();
          dbPromise = null;
        };
        db.onclose = () => {
          dbPromise = null;
        };
        resolve(db);
      };
      request.onerror = () => {
        dbPromise = null;
        reject(request.error ?? new Error('无法打开本地图片数据库。'));
      };
      request.onblocked = () => {
        dbPromise = null;
        reject(new Error('本地图片存储被其他窗口占用。'));
      };
    });
    return dbPromise;
  };

  return {
    async load(): Promise<WallpaperLibrarySnapshot> {
      const db = await openDb();
      const tx = db.transaction([ITEMS_STORE, META_STORE], 'readonly');
      const itemsReq = tx.objectStore(ITEMS_STORE).getAll();
      const slotsReq = tx.objectStore(META_STORE).get(SLOTS_KEY);
      const [rawItems, rawSlots] = await Promise.all([
        requestToPromise(itemsReq),
        requestToPromise(slotsReq),
        transactionDone(tx),
      ]);
      const items = (Array.isArray(rawItems) ? rawItems : [])
        .filter(
          (entry): entry is StoredWallpaperRecord =>
            Boolean(entry) &&
            typeof entry === 'object' &&
            typeof (entry as StoredWallpaperRecord).id === 'string' &&
            typeof (entry as StoredWallpaperRecord).name === 'string' &&
            (entry as StoredWallpaperRecord).blob instanceof Blob,
        )
        .sort((a, b) => (b.addedAt || 0) - (a.addedAt || 0));
      const validIds = new Set(items.map(item => item.id));
      const slots = normalizeWallpaperSlots(rawSlots, validIds);
      return { items, slots };
    },

    async put(
      item: StoredWallpaperRecord,
      slots: WallpaperSlots,
      evictedIds: readonly string[] = [],
    ): Promise<void> {
      const db = await openDb();
      const tx = db.transaction([ITEMS_STORE, META_STORE], 'readwrite');
      const itemsStore = tx.objectStore(ITEMS_STORE);
      const metaStore = tx.objectStore(META_STORE);
      itemsStore.put(item);
      for (const id of evictedIds) {
        if (id && id !== item.id) itemsStore.delete(id);
      }
      metaStore.put({ key: SLOTS_KEY, light: slots.light, dark: slots.dark });
      await transactionDone(tx);
    },

    async setSlots(slots: WallpaperSlots): Promise<void> {
      const db = await openDb();
      const tx = db.transaction([META_STORE], 'readwrite');
      tx.objectStore(META_STORE).put({ key: SLOTS_KEY, light: slots.light, dark: slots.dark });
      await transactionDone(tx);
    },

    async remove(id: string, slots: WallpaperSlots): Promise<void> {
      const db = await openDb();
      const tx = db.transaction([ITEMS_STORE, META_STORE], 'readwrite');
      tx.objectStore(ITEMS_STORE).delete(id);
      tx.objectStore(META_STORE).put({ key: SLOTS_KEY, light: slots.light, dark: slots.dark });
      await transactionDone(tx);
    },

    async clear(): Promise<void> {
      const db = await openDb();
      const tx = db.transaction([ITEMS_STORE, META_STORE], 'readwrite');
      tx.objectStore(ITEMS_STORE).clear();
      tx.objectStore(META_STORE).put({ key: SLOTS_KEY, light: null, dark: null });
      await transactionDone(tx);
    },
  };
}
