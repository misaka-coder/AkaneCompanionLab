/**
 * Live companion portrait resolver for Her Corner ("她的角落").
 *
 * Mirrors the pet window's live `(outfitId, emotionId)` safely inside the
 * workbench window using the same native `list_pack_assets` + `convertFileSrc`
 * trust boundary as `sessions/character-avatar.ts`.
 *
 * Never constructs raw filesystem paths or trusts arbitrary URLs from messages.
 * Caches the verified asset list per trusted `characterPackId` so expression
 * changes swap instantly without repeated IPC, and guards against stale async
 * reads when switching packs (including A -> B -> A).
 */

import { convertFileSrc, invoke, isTauri } from "@tauri-apps/api/core";
import { getCurrentScope, onScopeDispose, ref, watch, type Ref } from "vue";
import type { CharacterAvatarPort } from "../sessions/character-avatar";

interface EmotionAsset {
  id: string;
  name: string;
  path: string;
  sizeBytes: number;
}

interface OutfitAsset {
  id: string;
  name: string;
  emotions: EmotionAsset[];
}

const MAX_PORTRAIT_BYTES = 24 * 1024 * 1024;
const VALID_IMAGE_RE = /\.(png|jpe?g|webp)$/i;

const nativePort: CharacterAvatarPort = {
  available: isTauri,
  list: (packId) => invoke<OutfitAsset[]>("list_pack_assets", { packId }),
  convert: convertFileSrc,
};

function isValidAsset(item: EmotionAsset | undefined): item is EmotionAsset {
  return Boolean(
    item &&
      item.path &&
      VALID_IMAGE_RE.test(item.path) &&
      Number.isFinite(item.sizeBytes) &&
      item.sizeBytes > 0 &&
      item.sizeBytes <= MAX_PORTRAIT_BYTES,
  );
}

export function resolveOutfitEmotionPath(
  outfits: readonly OutfitAsset[],
  outfitId: string,
  emotionId: string,
): string {
  const targetOutfit = outfitId.trim().toLowerCase();
  const targetEmotion = emotionId.trim().toLowerCase();
  if (!outfits.length || !targetEmotion) return "";

  const matchedOutfit = targetOutfit
    ? outfits.find((o) => o.id.trim().toLowerCase() === targetOutfit)
    : undefined;

  if (matchedOutfit) {
    const exact = matchedOutfit.emotions.find(
      (e) => isValidAsset(e) && e.id.trim().toLowerCase() === targetEmotion,
    );
    if (exact) return exact.path;
  }

  for (const outfit of outfits) {
    const fallback = outfit.emotions.find(
      (e) => isValidAsset(e) && e.id.trim().toLowerCase() === targetEmotion,
    );
    if (fallback) return fallback.path;
  }

  return "";
}

export function useCompanionPortrait(
  packId: Readonly<Ref<string>>,
  outfitId: Readonly<Ref<string>>,
  emotionId: Readonly<Ref<string>>,
  fallbackUrl: Readonly<Ref<string>>,
  port: CharacterAvatarPort = nativePort,
) {
  const url = ref("");
  const loading = ref(false);
  let catalogVersion = 0;
  let disposed = false;
  let cachedPackId = "";
  let cachedOutfits: OutfitAsset[] = [];

  function resolveFromCache() {
    if (disposed) return;
    const id = packId.value.trim();
    if (!id) {
      url.value = fallbackUrl.value || "";
      return;
    }
    if (cachedPackId === id && cachedOutfits.length > 0) {
      const assetPath = resolveOutfitEmotionPath(cachedOutfits, outfitId.value, emotionId.value);
      if (assetPath) {
        url.value = port.convert(assetPath);
        return;
      }
    }
    url.value = fallbackUrl.value || "";
  }

  async function loadCatalog() {
    if (disposed) return;
    const ticket = ++catalogVersion;
    const id = packId.value.trim();
    cachedPackId = "";
    cachedOutfits = [];
    loading.value = false;
    if (!id || !port.available()) {
      resolveFromCache();
      return;
    }
    loading.value = true;
    try {
      const outfits = await port.list(id);
      if (disposed || ticket !== catalogVersion || packId.value.trim() !== id) return;
      cachedPackId = id;
      cachedOutfits = Array.isArray(outfits) ? outfits : [];
      resolveFromCache();
    } catch {
      if (!disposed && ticket === catalogVersion && packId.value.trim() === id) {
        cachedPackId = "";
        cachedOutfits = [];
        resolveFromCache();
      }
    } finally {
      if (!disposed && ticket === catalogVersion && packId.value.trim() === id) {
        loading.value = false;
      }
    }
  }

  const stopPack = watch(packId, () => {
    void loadCatalog();
  }, { immediate: true, flush: "sync" });

  const stopExpr = watch([outfitId, emotionId, fallbackUrl], () => {
    resolveFromCache();
  }, { immediate: true, flush: "sync" });

  function dispose() {
    if (disposed) return;
    disposed = true;
    catalogVersion++;
    stopPack();
    stopExpr();
    cachedPackId = "";
    cachedOutfits = [];
    url.value = "";
    loading.value = false;
  }

  if (getCurrentScope()) onScopeDispose(dispose);

  return { url, loading, reload: loadCatalog, dispose };
}
