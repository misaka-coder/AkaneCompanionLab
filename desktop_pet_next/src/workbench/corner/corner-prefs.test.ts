import { describe, expect, it } from "vitest";
import {
  CORNER_PREFS_STORAGE_KEY,
  DEFAULT_CORNER_PREFS,
  loadCornerPreferences,
  normalizeCornerPreferences,
  saveCornerPreferences,
} from "./corner-prefs";

function memoryStorage(initial: Record<string, string> = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => {
      map.set(key, value);
    },
    dump: () => Object.fromEntries(map),
  };
}

describe("corner-prefs", () => {
  it("falls back cleanly to defaults for missing or malformed storage", () => {
    expect(loadCornerPreferences(memoryStorage())).toEqual(DEFAULT_CORNER_PREFS);
    expect(
      loadCornerPreferences(memoryStorage({ [CORNER_PREFS_STORAGE_KEY]: "{bad json" })),
    ).toEqual(DEFAULT_CORNER_PREFS);
    expect(normalizeCornerPreferences(null)).toEqual(DEFAULT_CORNER_PREFS);
  });

  it("validates enum values and strips unexpected fields on save", () => {
    const store = memoryStorage();
    const saved = saveCornerPreferences(
      normalizeCornerPreferences({
        vinylVisible: false,
        lyricsMode: "scroll",
        companionSide: "left",
        companionCollapsed: true,
        scrimEnabled: false,
        autoZen: false,
        injectedSecret: "nope",
      }),
      store,
    );
    expect(saved).toEqual({
      vinylVisible: false,
      lyricsMode: "scroll",
      companionSide: "left",
      companionCollapsed: true,
      scrimEnabled: false,
      autoZen: false,
    });
    const raw = JSON.parse(store.dump()[CORNER_PREFS_STORAGE_KEY]);
    expect(raw).not.toHaveProperty("injectedSecret");
    expect(loadCornerPreferences(store)).toEqual(saved);
  });

  it("ignores invalid enum strings", () => {
    expect(
      normalizeCornerPreferences({
        lyricsMode: "karaoke",
        companionSide: "center",
      }),
    ).toEqual(DEFAULT_CORNER_PREFS);
  });
});
