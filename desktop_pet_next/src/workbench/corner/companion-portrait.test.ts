import { describe, expect, it } from "vitest";
import { nextTick, ref } from "vue";
import { resolveOutfitEmotionPath, useCompanionPortrait } from "./companion-portrait";
import type { CharacterAvatarPort } from "../sessions/character-avatar";

const sampleOutfits = [
  {
    id: "default",
    name: "默认",
    emotions: [
      { id: "calm", name: "平静", path: "C:/packs/cecilia/default/calm.png", sizeBytes: 1024 },
      { id: "listening", name: "听歌", path: "C:/packs/cecilia/default/listening.png", sizeBytes: 2048 },
      { id: "bad", name: "过大", path: "C:/packs/cecilia/default/bad.png", sizeBytes: 50 * 1024 * 1024 },
    ],
  },
  {
    id: "winter",
    name: "冬装",
    emotions: [
      { id: "listening", name: "听歌", path: "C:/packs/cecilia/winter/listening.png", sizeBytes: 2048 },
      { id: "happy", name: "开心", path: "C:/packs/cecilia/winter/happy.png", sizeBytes: 1500 },
    ],
  },
];

describe("companion-portrait", () => {
  it("matches exact outfit+emotion first, then cross-outfit emotion, rejecting oversized files", () => {
    expect(resolveOutfitEmotionPath(sampleOutfits, "winter", "listening")).toBe(
      "C:/packs/cecilia/winter/listening.png",
    );
    expect(resolveOutfitEmotionPath(sampleOutfits, "default", "happy")).toBe(
      "C:/packs/cecilia/winter/happy.png",
    );
    expect(resolveOutfitEmotionPath(sampleOutfits, "default", "bad")).toBe("");
    expect(resolveOutfitEmotionPath(sampleOutfits, "default", "missing")).toBe("");
  });

  it("caches per-pack catalog and swaps emotions synchronously while guarding stale pack reads", async () => {
    let calls = 0;
    let resolveSlow: ((value: typeof sampleOutfits) => void) | undefined;
    const port: CharacterAvatarPort = {
      available: () => true,
      list: (packId) => {
        calls += 1;
        if (packId === "slow-pack") {
          return new Promise((resolve) => {
            resolveSlow = resolve;
          });
        }
        return Promise.resolve(sampleOutfits);
      },
      convert: (path) => `asset://local/${path}`,
    };

    const packId = ref("cecilia");
    const outfitId = ref("default");
    const emotionId = ref("calm");
    const fallbackUrl = ref("asset://fallback/default.png");

    const companion = useCompanionPortrait(packId, outfitId, emotionId, fallbackUrl, port);
    await Promise.resolve();
    await nextTick();
    expect(calls).toBe(1);
    expect(companion.url.value).toBe("asset://local/C:/packs/cecilia/default/calm.png");

    // Switching expression reuses cached catalog without extra native IPC.
    emotionId.value = "listening";
    expect(calls).toBe(1);
    expect(companion.url.value).toBe("asset://local/C:/packs/cecilia/default/listening.png");

    // Unknown emotion falls back cleanly to verified default portrait URL.
    emotionId.value = "nonexistent";
    expect(companion.url.value).toBe("asset://fallback/default.png");

    // Switch to slow pack then quickly back: stale resolve must not overwrite current pack.
    packId.value = "slow-pack";
    packId.value = "cecilia";
    emotionId.value = "listening";
    await Promise.resolve();
    await nextTick();
    resolveSlow?.([
      {
        id: "default",
        name: "Slow",
        emotions: [{ id: "listening", name: "Slow", path: "C:/packs/slow/listening.png", sizeBytes: 512 }],
      },
    ]);
    await Promise.resolve();
    await nextTick();
    expect(companion.url.value).toBe("asset://local/C:/packs/cecilia/default/listening.png");

    companion.dispose();
  });
});
