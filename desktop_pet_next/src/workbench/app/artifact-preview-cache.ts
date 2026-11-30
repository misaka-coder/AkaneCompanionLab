import { shallowReactive } from 'vue';

export interface PreviewMetadata { name: string; size: number; mime_type: string; [key: string]: unknown }
export interface PreviewState {
  status: 'queued' | 'loading' | 'ready' | 'error' | 'released';
  url?: string;
  error?: string;
  metadata?: PreviewMetadata;
}
export interface PreviewLease { state: PreviewState; ready: Promise<void>; release(): void; invalidate?(): void }
export interface PreviewSource {
  metadata(handle: string, signal: AbortSignal): Promise<PreviewMetadata>;
  /** Only the existing, integrity-verifying artifact reader may implement this. */
  image(handle: string, metadata: PreviewMetadata, signal: AbortSignal): Promise<string>;
}
export const PREVIEW_LIMITS = { concurrent: 2, entries: 32, bytes: 64 * 1024 * 1024, singleBytes: 24 * 1024 * 1024 } as const;

/** One scope, one URL owner. Retired requests keep their slot and reservation until
 * they actually finish, even if the transport ignores AbortSignal. */
export function createArtifactPreviewCache(source: PreviewSource, limits: { concurrent: number; entries: number; bytes: number; singleBytes: number } = PREVIEW_LIMITS) {
  type Entry = { key: string; state: PreviewState; controller: AbortController; pins: number; retained: boolean;
    touched: number; reserved: number; running: boolean; ready: Promise<void>; settle(): void; epoch: number; initialMetadata?: PreviewMetadata };
  const entries = new Map<string, Entry>(), running = new Set<Entry>();
  let epoch = 0, clock = 0, pumping = false;
  const live = (entry: Entry) => entry.epoch === epoch && entries.get(entry.key) === entry && !entry.controller.signal.aborted;
  const usedBytes = () => [...new Set([...entries.values(), ...running])].reduce((n,e) => n + e.reserved, 0);
  const count = () => new Set([...entries.values(), ...running]).size;
  function remove(entry: Entry) {
    if (entries.get(entry.key) === entry) entries.delete(entry.key);
    entry.controller.abort();
    if (entry.state.url) URL.revokeObjectURL(entry.state.url);
    Object.assign(entry.state, { status: 'released', url: undefined, error: undefined });
    if (!entry.running) entry.reserved = 0;
    entry.settle();
  }
  function evict() {
    const oldest = [...entries.values()].filter(e => !e.pins && !e.running).sort((a,b) => a.touched-b.touched)[0];
    if (!oldest) return false;
    remove(oldest); return true;
  }
  async function load(entry: Entry) {
    try {
      const metadata = entry.initialMetadata ?? await source.metadata(entry.key, entry.controller.signal);
      if (!live(entry)) return;
      // Metadata is useful even for an opaque handle or a non-image attachment.
      // Publish it before fetching image bytes so slow/failed previews retain the real name.
      entry.state.metadata = metadata;
      if (!metadata.mime_type?.startsWith('image/')) {
        Object.assign(entry.state, { status: 'ready', url: undefined, error: undefined });
        entry.reserved = 0;
        return;
      }
      if (!Number.isSafeInteger(metadata.size) || metadata.size <= 0) throw Error('preview_size_mismatch');
      if (metadata.size > limits.singleBytes) throw Error('preview_too_large');
      entry.reserved = metadata.size;
      const url = await source.image(entry.key, metadata, entry.controller.signal);
      if (!live(entry)) { URL.revokeObjectURL(url); return; }
      if (!url.startsWith('blob:')) { URL.revokeObjectURL(url); throw Error('preview_unverified_url'); }
      Object.assign(entry.state, { status: 'ready', url, metadata, error: undefined });
    } catch (error) {
      if (live(entry)) Object.assign(entry.state, { status: 'error', error: error instanceof Error ? error.message : String(error) });
    } finally {
      entry.running = false; running.delete(entry);
      if (entry.state.status !== 'ready') entry.reserved = 0;
      entry.settle(); pump();
    }
  }
  function pump() {
    if (pumping) return;
    pumping = true;
    try {
      for (const entry of entries.values()) {
        if (running.size >= limits.concurrent) break;
        if (entry.state.status !== 'queued' || !entry.pins) continue;
        while (usedBytes() + limits.singleBytes > limits.bytes && evict()) { /* bounded LRU */ }
        if (usedBytes() + limits.singleBytes > limits.bytes) {
          // No producer can shrink a reservation: all remaining bytes are pinned.
          // A settled capacity error is retryable, unlike an endless queued viewer.
          if (!running.size) {
            Object.assign(entry.state, {status:'error', error:'preview_cache_capacity'});
            entry.settle(); continue;
          }
          break;
        }
        entry.running = true; entry.reserved = limits.singleBytes; running.add(entry);
        entry.state.status = 'loading'; void load(entry);
      }
    } finally { pumping = false; }
  }
  function denied(): PreviewLease {
    return { state: shallowReactive({ status: 'error', error: 'preview_cache_capacity' }), ready: Promise.resolve(), release() {} };
  }
  return {
    acquire(key: string, options: { retain?: boolean; retry?: boolean; metadata?: PreviewMetadata } = {}): PreviewLease {
      let entry = entries.get(key);
      if (entry?.state.status === 'error' && options.retry) {
        entry.ready = new Promise<void>(resolve => { entry!.settle = resolve; });
        Object.assign(entry.state, { status: 'queued', error: undefined });
      }
      if (!entry) {
        while (count() >= limits.entries && evict()) { /* never evict a pinned lease */ }
        if (count() >= limits.entries) return denied();
        let settle!: () => void;
        const ready = new Promise<void>(resolve => { settle = resolve; });
        entry = { key, state: shallowReactive({ status: 'queued' }), pins: 0, retained: false, touched: ++clock,
          controller: new AbortController(), reserved: 0, running: false, ready, settle, epoch, initialMetadata: options.metadata };
        entries.set(key, entry);
      }
      entry.pins++; entry.retained ||= !!options.retain; entry.touched = ++clock;
      const owned = entry; let released = false;
      pump();
      return { state: owned.state, ready: owned.ready, invalidate() {
        // A browser decode failure must not retry the same unusable cached URL.
        if (released || !live(owned) || owned.state.status !== 'ready' || !owned.state.url) return;
        URL.revokeObjectURL(owned.state.url); owned.reserved = 0;
        Object.assign(owned.state, {status:'error', url:undefined, error:'preview_decode_failed'});
        pump();
      }, release() {
        if (released) return; released = true; owned.pins--; owned.touched = ++clock;
        if (!owned.pins && (!owned.retained || !['ready','error'].includes(owned.state.status))) remove(owned);
        pump();
      } };
    },
    clear() { epoch++; for (const entry of entries.values()) remove(entry); },
    stats() { return { entries: count(), running: running.size, bytes: usedBytes() }; },
  };
}
