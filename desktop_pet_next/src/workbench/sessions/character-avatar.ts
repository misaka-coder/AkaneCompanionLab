import { convertFileSrc, invoke, isTauri } from '@tauri-apps/api/core';
import { getCurrentScope, onScopeDispose, ref, watch, type Ref } from 'vue';

interface EmotionAsset { id: string; name: string; path: string; sizeBytes: number }
interface OutfitAsset { id: string; name: string; emotions: EmotionAsset[] }
export interface CharacterAvatarPort {
  available(): boolean;
  list(packId: string): Promise<OutfitAsset[]>;
  convert(path: string): string;
}
const nativePort: CharacterAvatarPort = {
  available: isTauri,
  list: packId => invoke<OutfitAsset[]>('list_pack_assets', { packId }),
  convert: convertFileSrc,
};

/** packId must come from verified WorkbenchHost.load(), never a message/name/URL.
 * Existing Rust list_pack_assets owns pack/path validation; convertFileSrc uses
 * the existing asset-protocol scope, not arbitrary web/file URLs. No remote fetch,
 * profile fallback, original-prototype portrait or persisted identity is used.
 * This represents the bound pack, not a claim about its current live expression.
 */
export function useCharacterAvatar(packId: Readonly<Ref<string>>, port: CharacterAvatarPort = nativePort) {
  const url = ref(''), loading = ref(false), error = ref('');
  let version = 0, disposed = false;
  async function reload() {
    const ticket = ++version;
    const id = packId.value;
    url.value = ''; error.value = ''; loading.value = false;
    if (disposed || !id || !port.available()) return;
    loading.value = true;
    try {
      const outfits = await port.list(id);
      if (disposed || version !== ticket || packId.value !== id) return;
      // Stable catalog order; no guessed outfit/expression or hard-coded character.
      const asset = outfits.flatMap(outfit => outfit.emotions).find(item =>
        item.path && /\.(png|jpe?g|webp)$/i.test(item.path) && item.sizeBytes > 0 && item.sizeBytes <= 24 * 1024 * 1024);
      if (asset) url.value = port.convert(asset.path);
      else error.value = '此角色包暂无可用头像，显示名称首字。';
    } catch {
      if (!disposed && version === ticket && packId.value === id) {
        // Do not expose native filesystem paths in UI error text.
        error.value = '角色头像暂时无法读取，显示名称首字。';
      }
    } finally {
      if (!disposed && version === ticket && packId.value === id) loading.value = false;
    }
  }
  const stop = watch(packId, () => { void reload(); }, { immediate: true, flush: 'sync' });
  function dispose() { disposed = true; version++; stop(); url.value = ''; loading.value = false; }
  if (getCurrentScope()) onScopeDispose(dispose);
  return { url, loading, error, reload, dispose };
}

interface PortraitPack {
  id: string;
  profile?: { appearance?: { default_outfit?: string; default_emotion?: string } };
}
export interface CharacterPortraitPort extends CharacterAvatarPort {
  registry(): Promise<PortraitPack[]>;
  decode(url: string, signal: AbortSignal): Promise<void>;
}
function decodePortrait(url: string, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const cleanup = () => { clearTimeout(timer); image.onload = null; image.onerror = null; signal.removeEventListener('abort', cancel); };
    const fail = () => { cleanup(); image.src = ''; reject(new Error('portrait unavailable')); };
    const cancel = () => fail();
    const timer = setTimeout(fail, 15_000);
    image.onload = () => { if (!image.naturalWidth || !image.naturalHeight) { fail(); return; } cleanup(); resolve(); };
    image.onerror = fail;
    if (signal.aborted) { cancel(); return; }
    signal.addEventListener('abort', cancel, { once: true });
    image.src = url;
  });
}
const nativePortraitPort: CharacterPortraitPort = {
  ...nativePort,
  registry: () => invoke<PortraitPack[]>('list_character_packs'),
  decode: decodePortrait,
};

/** Only the verified HostState.characterPackId may select a pack. The native
 * registry's manifest defaults select BOTH outfit and emotion from list_pack_assets.
 * No first-image fallback, constructed path, prototype portrait or persisted URL.
 * This is the configured default portrait, NOT the pet's live outfit/expression.
 * Avatar behavior above intentionally remains independent and unchanged.
 */
export function useCharacterPortrait(packId: Readonly<Ref<string>>, port: CharacterPortraitPort = nativePortraitPort) {
  const url = ref(''), loading = ref(false), error = ref('');
  let version = 0, disposed = false, pending: AbortController | undefined;
  async function reload() {
    if (disposed) return;
    const ticket = ++version, id = packId.value;
    pending?.abort(); pending = undefined;
    url.value = ''; error.value = ''; loading.value = false;
    if (!id) { error.value = '当前尚未连接角色，显示纯渐变。'; return; }
    if (!port.available()) { error.value = '立绘需要原生桌面连接，当前显示纯渐变。'; return; }
    const current = () => !disposed && version === ticket && packId.value === id;
    loading.value = true;
    try {
      const [packs, outfits] = await Promise.all([port.registry(), port.list(id)]);
      if (!current()) return;
      const appearance = packs.find(pack => pack.id === id)?.profile?.appearance;
      const outfitId = appearance?.default_outfit, emotionId = appearance?.default_emotion;
      if (typeof outfitId !== 'string' || !outfitId || typeof emotionId !== 'string' || !emotionId) {
        error.value = '当前角色包未配置默认服装和表情立绘，显示纯渐变。'; return;
      }
      const asset = outfits.find(outfit => outfit.id === outfitId)?.emotions.find(emotion => emotion.id === emotionId);
      if (!asset?.path || !/\.(png|jpe?g|webp)$/i.test(asset.path) || !Number.isFinite(asset.sizeBytes) || asset.sizeBytes <= 0 || asset.sizeBytes > 24 * 1024 * 1024) {
        error.value = '当前角色默认立绘缺失或格式、大小不支持，显示纯渐变。'; return;
      }
      const candidate = port.convert(asset.path);
      const controller = new AbortController(); pending = controller;
      await port.decode(candidate, controller.signal);
      if (current()) url.value = candidate;
    } catch {
      // Native exceptions may contain private paths; never surface their text.
      if (current()) error.value = '当前角色默认立绘读取或解码失败，显示纯渐变。';
    } finally {
      if (current()) { loading.value = false; pending = undefined; }
    }
  }
  const stop = watch(packId, () => { void reload(); }, { immediate: true, flush: 'sync' });
  function dispose() {
    if (disposed) return;
    disposed = true; version++; stop(); pending?.abort(); pending = undefined;
    url.value = ''; loading.value = false;
  }
  if (getCurrentScope()) onScopeDispose(dispose);
  return { url, loading, error, reload, dispose };
}
