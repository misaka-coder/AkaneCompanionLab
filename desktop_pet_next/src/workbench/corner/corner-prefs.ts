/**
 * Local UI preferences for Her Corner ("她的角落").
 *
 * Strictly scalar view options stored under a single localStorage key;
 * never persists identity, tokens, media paths or lyric content.
 */

export type CornerLyricsMode = "subtitle" | "scroll";
export type CornerCompanionSide = "right" | "left" | "hidden";

export interface CornerPreferences {
  vinylVisible: boolean;
  lyricsMode: CornerLyricsMode;
  companionSide: CornerCompanionSide;
  companionCollapsed: boolean;
  scrimEnabled: boolean;
  autoZen: boolean;
}

export const CORNER_PREFS_STORAGE_KEY = "akane.workbench.corner";

export const DEFAULT_CORNER_PREFS: Readonly<CornerPreferences> = Object.freeze({
  vinylVisible: true,
  lyricsMode: "subtitle",
  companionSide: "right",
  companionCollapsed: false,
  scrimEnabled: true,
  autoZen: true,
});

const LYRICS_MODES: ReadonlySet<CornerLyricsMode> = new Set(["subtitle", "scroll"]);
const COMPANION_SIDES: ReadonlySet<CornerCompanionSide> = new Set(["right", "left", "hidden"]);

export function normalizeCornerPreferences(raw: unknown): CornerPreferences {
  const input =
    typeof raw === "object" && raw !== null && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {};
  const lyricsMode =
    typeof input.lyricsMode === "string" && LYRICS_MODES.has(input.lyricsMode as CornerLyricsMode)
      ? (input.lyricsMode as CornerLyricsMode)
      : DEFAULT_CORNER_PREFS.lyricsMode;
  const companionSide =
    typeof input.companionSide === "string" &&
    COMPANION_SIDES.has(input.companionSide as CornerCompanionSide)
      ? (input.companionSide as CornerCompanionSide)
      : DEFAULT_CORNER_PREFS.companionSide;
  return {
    vinylVisible:
      typeof input.vinylVisible === "boolean"
        ? input.vinylVisible
        : DEFAULT_CORNER_PREFS.vinylVisible,
    lyricsMode,
    companionSide,
    companionCollapsed:
      typeof input.companionCollapsed === "boolean"
        ? input.companionCollapsed
        : DEFAULT_CORNER_PREFS.companionCollapsed,
    scrimEnabled:
      typeof input.scrimEnabled === "boolean"
        ? input.scrimEnabled
        : DEFAULT_CORNER_PREFS.scrimEnabled,
    autoZen:
      typeof input.autoZen === "boolean"
        ? input.autoZen
        : DEFAULT_CORNER_PREFS.autoZen,
  };
}

export function loadCornerPreferences(
  storage: Pick<Storage, "getItem"> | null | undefined = safeStorage(),
): CornerPreferences {
  if (!storage) return { ...DEFAULT_CORNER_PREFS };
  try {
    const raw = storage.getItem(CORNER_PREFS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_CORNER_PREFS };
    return normalizeCornerPreferences(JSON.parse(raw));
  } catch {
    return { ...DEFAULT_CORNER_PREFS };
  }
}

export function saveCornerPreferences(
  prefs: CornerPreferences,
  storage: Pick<Storage, "setItem"> | null | undefined = safeStorage(),
): CornerPreferences {
  const normalized = normalizeCornerPreferences(prefs);
  if (!storage) return normalized;
  try {
    storage.setItem(CORNER_PREFS_STORAGE_KEY, JSON.stringify(normalized));
  } catch {
    // Ignore storage quota / privacy mode failures; in-memory state stays intact.
  }
  return normalized;
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}
