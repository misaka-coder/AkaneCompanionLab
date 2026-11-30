/**
 * Read-only shaping for the 角色 settings page.
 *
 * Two real sources describe the same character when both are asked correctly:
 *
 *  - The petdesk bridge (`/pet/health` + `/pet/resource-manifest`) knows the
 *    packs installed on this machine and describes whichever pack the request
 *    resolved — for the desk that is the bound conversation pack.
 *  - The pet window fetches `/resource-manifest` itself (`src/pet/backend.js`)
 *    with `client=desktop_pet` and its own `character_pack_id`.
 *
 * That second route serves a character pack only for a character-pack client:
 * without `client=desktop_pet` it ignores `character_pack_id` and answers with
 * the built-in legacy outfit set (`猫娘`, 17 expressions), which is what made
 * this page report 猫娘 while the window was drawing the bound pack. It never
 * emits a `character_pack_id` field either; the pack only shows up in the asset
 * paths (`/desktop-pet-character-packs/<pack>/assets/...`), so the id is read
 * back from there instead of assumed from the request.
 *
 * So the page asks both sources the same question and reports a difference only
 * when there is one: a different pack, or the built-in set standing in for a
 * pack that did not resolve. "0 expressions" and "cannot read" also stay
 * distinct: the bridge's health falls back to a resolvable pack while its
 * manifest does not, and a disagreement there is reported as unreadable.
 *
 * Switching is not a backend route: the pet window performs it (it reloads its
 * own art, expressions and assets) and the control center only asks it to.
 * The desk sends the same `setCharacterPack` command, so `packsFromRegistry`
 * shapes what that native command returns.
 */
import type { SettingsData } from "./data";
import type { SettingsIdentity } from "./capabilities";

export const CHARACTER_PATHS = {
  health: "/pet/health",
  manifest: "/pet/resource-manifest",
  /** What the pet window itself fetches; a different route from the bridge. */
  runtimeManifest: "/resource-manifest",
} as const;

/** The client mode that makes `/resource-manifest` resolve a character pack. */
export const PET_WINDOW_CLIENT_MODE = "desktop_pet";

/** Asset URLs name the pack the route resolved: `.../character-packs/<id>/...`. */
const PACK_IN_ASSET_PATH = /\/desktop-pet-character-packs\/([^/?#]+)\//;

export type CharacterTone = "ok" | "warn" | "err" | "neutral";

type UnknownRecord = Record<string, unknown>;

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");

export interface CharacterPack {
  id: string;
  name: string;
  appName: string;
  userTitle: string;
}

export interface CharacterOutfit {
  id: string;
  /** Expression ids as the pack declares them; asset ids, not display names. */
  emotions: string[];
}

/** The pet window's own resource route: ids only, no pack binding required. */
export interface PetWindowOutfits {
  available: boolean;
  /** The pack those assets belong to, read back from their paths. */
  packId: string;
  /** True when the route served the built-in set instead of a character pack. */
  legacy: boolean;
  outfits: { id: string; name: string; emotions: number }[];
  emotionTotal: number;
}

export interface CharacterView {
  available: boolean;
  message: string;
  tone: CharacterTone;
  summary: string;
  /** The pack the backend resolved for this request; null when it resolved none. */
  current: CharacterPack | null;
  packs: CharacterPack[];
  outfits: CharacterOutfit[];
  emotionTotal: number;
  defaults: { outfit: string; emotion: string };
  /** Set when the bridge manifest could not describe the bound pack. */
  inventoryUnreadable: string;
  petWindow: PetWindowOutfits;
  /** The desk-bound pack and the pet window's source are not the same. */
  disagrees: boolean;
  /** The pet window's route fell back to the built-in set instead of a pack. */
  petWindowFellBack: boolean;
  notes: string[];
}

/**
 * One switchable pack from the native registry (`list_character_packs`):
 * id, the profile's display name, and how much art it actually carries.
 */
export interface SwitchablePack {
  id: string;
  name: string;
  outfitCount: number;
  assetCount: number;
}

export interface WaitForPackOptions {
  /** How long the pet window gets before its silence counts as an answer. */
  deadlineMs?: number;
  intervalMs?: number;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
}

/**
 * Switching is owned by the pet window, and it only persists the new pack after
 * it re-scans the registry and stops voice recording — so a single read taken
 * right after the command still reports the old pack. Reading once and calling
 * that a failure is what made the button need two or three clicks. Wait for the
 * persisted value instead, and report whatever is actually there at the deadline.
 */
export async function waitForActivePack(
  readActive: () => Promise<string>,
  packId: string,
  options: WaitForPackOptions = {},
): Promise<string> {
  const deadlineMs = options.deadlineMs ?? 6000;
  const intervalMs = options.intervalMs ?? 120;
  const now = options.now ?? Date.now;
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  const deadline = now() + deadlineMs;
  let active = await readActive();
  while (active !== packId && now() < deadline) {
    await sleep(intervalMs);
    active = await readActive();
  }
  return active;
}
/** `profile.identity.name` is where the pack stores its display name. */
export function packsFromRegistry(registry: unknown): SwitchablePack[] {
  if (!Array.isArray(registry)) return [];
  const packs: SwitchablePack[] = [];
  for (const item of registry) {
    if (!isRecord(item)) continue;
    const id = text(item.id);
    if (!id) continue;
    const profile = isRecord(item.profile) ? item.profile : {};
    const identity = isRecord(profile.identity) ? profile.identity : {};
    packs.push({
      id,
      name: text(identity.name) || id,
      outfitCount: Array.isArray(item.outfits) ? item.outfits.length : 0,
      assetCount: typeof item.assetCount === "number" ? item.assetCount : 0,
    });
  }
  return packs;
}

function packOf(raw: unknown): CharacterPack | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.pack_id) || text(raw.id);
  if (!id) return null;
  return {
    id,
    name: text(raw.name) || id,
    appName: text(raw.app_name),
    userTitle: text(raw.user_title),
  };
}

/** Bridge keys are `<pack>/static/<outfit>/<emotion>`; other shapes are ignored. */
export function outfitsFromManifest(manifest: unknown): CharacterOutfit[] {
  if (!isRecord(manifest) || !isRecord(manifest.staticImages)) return [];
  const byOutfit = new Map<string, Set<string>>();
  for (const key of Object.keys(manifest.staticImages)) {
    const parts = key.split("/");
    if (parts.length < 4) continue;
    const [, kind, outfit, emotion] = parts;
    if (kind !== "static" || !outfit || !emotion) continue;
    const bucket = byOutfit.get(outfit) ?? new Set<string>();
    bucket.add(emotion);
    byOutfit.set(outfit, bucket);
  }
  return [...byOutfit.entries()].map(([id, emotions]) => ({
    id,
    emotions: [...emotions].sort(),
  }));
}

/**
 * Reads the pet window's own manifest; its outfits nest emotion objects.
 *
 * The pack id is not a field on this route. Asset paths carry it, so a single
 * consistent segment is the answer; several different ones mean the response
 * mixes sources and the id stays unknown rather than invented.
 */
export function petWindowFromManifest(manifest: unknown): PetWindowOutfits {
  if (!isRecord(manifest)) {
    return { available: false, packId: "", legacy: false, outfits: [], emotionTotal: 0 };
  }
  const characters = isRecord(manifest.characters) ? manifest.characters : {};
  const rawOutfits = Array.isArray(characters.outfits) ? characters.outfits : [];
  const outfits = rawOutfits
    .filter(isRecord)
    .map((outfit) => {
      const id = text(outfit.id);
      const emotions = Array.isArray(outfit.emotions) ? outfit.emotions.length : 0;
      return { id, name: text(outfit.name) || id, emotions };
    })
    .filter((outfit) => outfit.id);
  const pathPacks = new Set<string>();
  for (const raw of rawOutfits) {
    if (!isRecord(raw)) continue;
    const emotions = Array.isArray(raw.emotions) ? raw.emotions : [];
    for (const emotion of emotions) {
      if (!isRecord(emotion)) continue;
      const match = PACK_IN_ASSET_PATH.exec(text(emotion.path));
      if (match) pathPacks.add(match[1]);
    }
  }
  const declared = text(manifest.character_pack_id);
  const packId = declared || (pathPacks.size === 1 ? [...pathPacks][0] : "");
  return {
    available: true,
    packId,
    legacy: !packId && pathPacks.size === 0,
    outfits,
    emotionTotal: outfits.reduce((sum, outfit) => sum + outfit.emotions, 0),
  };
}

function emptyView(petWindow: PetWindowOutfits): CharacterView {
  return {
    available: false,
    message: "后端没有返回角色信息。",
    tone: "err",
    summary: "",
    current: null,
    packs: [],
    outfits: [],
    emotionTotal: 0,
    defaults: { outfit: "", emotion: "" },
    inventoryUnreadable: "",
    petWindow,
    disagrees: false,
    petWindowFellBack: false,
    notes: [],
  };
}

export function readCharacter(
  health: unknown,
  manifest: unknown,
  runtimeManifest: unknown = null,
): CharacterView {
  const petWindow = petWindowFromManifest(runtimeManifest);
  if (!isRecord(health)) return emptyView(petWindow);

  const packs = (Array.isArray(health.characterPacks) ? health.characterPacks : [])
    .map(packOf)
    .filter((pack): pack is CharacterPack => pack !== null);

  const manifestRoot = isRecord(health.resourceManifest) ? health.resourceManifest : {};
  const resolvedId = text(manifestRoot.characterPackId) || text(health.defaultCharacterPackId);
  const current = packs.find((pack) => pack.id === resolvedId) ?? null;

  const outfits = outfitsFromManifest(manifest);
  const emotionTotal = outfits.reduce((sum, outfit) => sum + outfit.emotions.length, 0);

  const meta = isRecord(manifest) && isRecord(manifest.metadata) ? manifest.metadata : {};
  const manifestPackId = text(meta.characterPackId);
  const rawDefaults = isRecord(meta.defaults) ? meta.defaults : {};
  const defaults = { outfit: text(rawDefaults.outfit), emotion: text(rawDefaults.emotion) };

  // The bridge resolves a fallback in health; its manifest does not.
  let inventoryUnreadable = "";
  if (!current) inventoryUnreadable = "后端没有认出当前角色包。";
  else if (manifestPackId && manifestPackId !== current.id) {
    inventoryUnreadable = `资源里记的是 ${manifestPackId}，和当前角色 ${current.id} 不一致。`;
  } else if (!emotionTotal) {
    inventoryUnreadable = "这个角色包的立绘资源读不到，或里面确实没有可用图片。";
  }

  // Both routes are now asked the same question, so a different pack id means
  // the window really is drawing something else. An unreadable id is not a
  // difference: it is reported below as a fallback instead of a mismatch.
  const disagrees =
    petWindow.available && Boolean(current) && Boolean(petWindow.packId) && petWindow.packId !== current!.id;
  const petWindowFellBack = petWindow.available && petWindow.legacy && petWindow.emotionTotal > 0;

  const notes: string[] = [];
  if (current && !current.appName) notes.push("角色包没有单独的窗口名，统一用显示名。");
  if (packs.length > 1) {
    notes.push(
      `这台机器上共有 ${packs.length} 个角色包，这一页描述书桌会话当前绑定的那个；带换包入口时可直接切换。`,
    );
  }

  const tone: CharacterTone =
    !current ? "err" : inventoryUnreadable || disagrees || petWindowFellBack ? "warn" : "ok";

  let summary: string;
  if (!current) summary = "没有认出当前角色。";
  else if (disagrees) {
    summary = `书桌会话用的是 ${current.name}，桌宠窗口画的是 ${petWindow.packId}。`;
  } else if (petWindowFellBack) {
    const drawn = petWindow.outfits.map((outfit) => outfit.name).join("、") || "未命名资源";
    summary = `书桌会话用的是 ${current.name}，桌宠窗口没拿到角色包，画的是内置资源 ${drawn}。`;
  } else if (!emotionTotal) summary = `${current.name}，但立绘资源没能确认。`;
  else summary = `${current.name}，${outfits.length} 套服装 ${emotionTotal} 个表情。`;

  return {
    available: true,
    message: "",
    tone,
    summary,
    current,
    packs,
    outfits,
    emotionTotal,
    defaults,
    inventoryUnreadable,
    petWindow,
    disagrees,
    petWindowFellBack,
    notes,
  };
}

export interface CharacterReadResult extends CharacterView {}

/**
 * One real read; the pack id comes from verified identity, never from the page.
 * All three routes are open by backend design, so they use the plain channel —
 * asking the admin transport for `/pet/` would only return "鉴权目标不允许".
 */
export async function readCharacterSettings(
  data: SettingsData,
  identity?: SettingsIdentity,
): Promise<CharacterReadResult> {
  const packId = text(identity?.characterPackId);
  const query: Record<string, string> = packId ? { character_pack_id: packId } : {};
  // Ask the window's route the way the window asks it. Without the client mode
  // it answers from the built-in set no matter which pack is bound, which made
  // this page disagree with the window over a question it never really asked.
  const runtimeQuery: Record<string, string> = packId
    ? { client: PET_WINDOW_CLIENT_MODE, character_pack_id: packId }
    : { client: PET_WINDOW_CLIENT_MODE };
  const [health, manifest, runtime] = await Promise.allSettled([
    data.read<unknown>(CHARACTER_PATHS.health, query),
    data.read<unknown>(CHARACTER_PATHS.manifest, query),
    data.read<unknown>(CHARACTER_PATHS.runtimeManifest, runtimeQuery),
  ]);
  if (health.status === "rejected" && manifest.status === "rejected" && runtime.status === "rejected") {
    throw new Error(health.reason instanceof Error ? health.reason.message : String(health.reason ?? ""));
  }
  return readCharacter(
    health.status === "fulfilled" ? health.value : null,
    manifest.status === "fulfilled" ? manifest.value : null,
    runtime.status === "fulfilled" ? runtime.value : null,
  );
}
