import { describe, expect, it } from "vitest";
import {
  outfitsFromManifest,
  packsFromRegistry,
  petWindowFromManifest,
  readCharacter,
  readCharacterSettings,
  waitForActivePack,
} from "./character";
import type { SettingsData } from "./data";

const staticKey = (outfit: string, emotion: string) => ({
  kind: "static_image",
  handle: `akane_v1/static/${outfit}/${emotion}`,
  url: `/x/${outfit}/${emotion}.png`,
});

function health() {
  return {
    ok: true,
    status: "ready",
    resourceManifest: { endpoint: "/pet/resource-manifest", characterPackId: "akane_v1" },
    characterPacks: [
      { pack_id: "akane_v1", id: "akane_v1", name: "Akane", app_name: "Akane", user_title: "你、主人" },
      { pack_id: "cecilia", id: "cecilia", name: "塞西莉亚", app_name: "塞西莉亚", user_title: "你" },
    ],
    defaultCharacterPackId: "akane_v1",
  };
}

function manifest() {
  return {
    schemaVersion: "pet.resource_manifest.v1",
    staticImages: {
      "akane_v1/static/default/normal": staticKey("default", "normal"),
      "akane_v1/static/default/shy": staticKey("default", "shy"),
      "akane_v1/static/default/smug": staticKey("default", "smug"),
      "akane_v1/static/casual/angry": staticKey("casual", "angry"),
    },
    metadata: {
      characterPackId: "akane_v1",
      defaults: { outfit: "default", emotion: "normal" },
    },
  };
}

/** Shape of the route the pet window itself fetches. */
function runtimeManifest(
  packId: string,
  outfits: { id: string; name: string; count: number; path?: string }[],
) {
  return {
    schema_version: 2,
    character_pack_id: packId,
    characters: {
      outfits: outfits.map((outfit) => ({
        id: outfit.id,
        name: outfit.name,
        emotions: Array.from({ length: outfit.count }, (_, index) => ({
          id: `e${index}`,
          ...(outfit.path ? { path: outfit.path } : {}),
        })),
      })),
    },
  };
}

describe("outfitsFromManifest", () => {
  it("groups emotions by outfit instead of trusting a separate index", () => {
    expect(outfitsFromManifest(manifest())).toEqual([
      { id: "default", emotions: ["normal", "shy", "smug"] },
      { id: "casual", emotions: ["angry"] },
    ]);
  });

  it("ignores keys that are not static image handles", () => {
    const value = {
      staticImages: {
        "akane_v1/live2d/default/normal": staticKey("default", "normal"),
        "akane_v1/static/default": staticKey("default", ""),
        "akane_v1/static/default/normal": staticKey("default", "normal"),
      },
    };
    expect(outfitsFromManifest(value)).toEqual([{ id: "default", emotions: ["normal"] }]);
  });

  it("returns nothing for a missing manifest rather than guessing", () => {
    expect(outfitsFromManifest(null)).toEqual([]);
    expect(outfitsFromManifest({})).toEqual([]);
  });
});

describe("readCharacter", () => {
  it("describes the resolved pack with its real assets", () => {
    const view = readCharacter(health(), manifest());
    expect(view.available).toBe(true);
    expect(view.tone).toBe("ok");
    expect(view.current).toMatchObject({ id: "akane_v1", name: "Akane" });
    expect(view.outfits).toHaveLength(2);
    expect(view.emotionTotal).toBe(4);
    expect(view.defaults).toEqual({ outfit: "default", emotion: "normal" });
    expect(view.inventoryUnreadable).toBe("");
    expect(view.summary).toBe("Akane，2 套服装 4 个表情。");
  });

  it("keeps the other packs listable so the page can say they exist", () => {
    const view = readCharacter(health(), manifest());
    expect(view.packs.map((pack) => pack.id)).toEqual(["akane_v1", "cecilia"]);
    expect(view.notes.join("")).toContain("2 个角色包");
  });

  it("treats health-resolved and manifest-resolved packs apart", () => {
    // The backend falls back in health but not in the manifest.
    const view = readCharacter(health(), { staticImages: {}, metadata: { characterPackId: "" } });
    expect(view.current?.id).toBe("akane_v1");
    expect(view.emotionTotal).toBe(0);
    expect(view.tone).toBe("warn");
    expect(view.inventoryUnreadable).toContain("读不到");
    expect(view.summary).toBe("Akane，但立绘资源没能确认。");
  });

  it("flags a manifest that describes a different pack", () => {
    const value = manifest();
    value.metadata.characterPackId = "cecilia";
    const view = readCharacter(health(), value);
    expect(view.inventoryUnreadable).toContain("cecilia");
    expect(view.tone).toBe("warn");
  });

  it("reports an unresolved pack instead of picking the first one", () => {
    const value = health();
    value.resourceManifest.characterPackId = "";
    value.defaultCharacterPackId = "";
    const view = readCharacter(value, manifest());
    expect(view.current).toBeNull();
    expect(view.tone).toBe("err");
    expect(view.summary).toBe("没有认出当前角色。");
  });

  it("says the backend returned nothing when health is missing", () => {
    const view = readCharacter(null, manifest());
    expect(view.available).toBe(false);
    expect(view.message).toBe("后端没有返回角色信息。");
  });
});

describe("petWindowFromManifest", () => {
  it("counts nested emotion objects per outfit", () => {
    const value = petWindowFromManifest(
      runtimeManifest("", [
        { id: "猫娘", name: "猫娘", count: 17 },
        { id: "常服", name: "", count: 3 },
      ]),
    );
    expect(value.available).toBe(true);
    expect(value.packId).toBe("");
    expect(value.outfits).toEqual([
      { id: "猫娘", name: "猫娘", emotions: 17 },
      { id: "常服", name: "常服", emotions: 3 },
    ]);
    expect(value.emotionTotal).toBe(20);
  });

  it("is unavailable when the route did not answer", () => {
    expect(petWindowFromManifest(null)).toEqual({
      available: false,
      packId: "",
      legacy: false,
      outfits: [],
      emotionTotal: 0,
    });
  });
});

describe("readCharacter with the pet window's own route", () => {
  it("reports the built-in set as a fallback, not as another pack", () => {
    // What the route answers when no pack resolves: built-in art, no pack id.
    const view = readCharacter(
      health(),
      manifest(),
      runtimeManifest("", [{ id: "猫娘", name: "猫娘", count: 17 }]),
    );
    expect(view.disagrees).toBe(false);
    expect(view.petWindowFellBack).toBe(true);
    expect(view.tone).toBe("warn");
    expect(view.summary).toBe("书桌会话用的是 Akane，桌宠窗口没拿到角色包，画的是内置资源 猫娘。");
  });

  it("names the pack it read back from the asset paths", () => {
    const view = readCharacter(health(), manifest(), runtimeManifest("cecilia", [
      { id: "default", name: "默认", count: 27, path: "/api/bots/b/desktop-pet-character-packs/cecilia/assets/characters/default/normal.png" },
    ]));
    expect(view.petWindow.packId).toBe("cecilia");
    expect(view.petWindow.legacy).toBe(false);
    expect(view.disagrees).toBe(true);
    expect(view.tone).toBe("warn");
    expect(view.summary).toBe("书桌会话用的是 Akane，桌宠窗口画的是 cecilia。");
  });

  it("does not invent a pack when the paths disagree with each other", () => {
    const view = readCharacter(health(), manifest(), runtimeManifest("", [
      { id: "a", name: "a", count: 1, path: "/x/desktop-pet-character-packs/one/assets/a.png" },
      { id: "b", name: "b", count: 1, path: "/x/desktop-pet-character-packs/two/assets/b.png" },
    ]));
    expect(view.petWindow.packId).toBe("");
    expect(view.petWindow.legacy).toBe(false);
    expect(view.disagrees).toBe(false);
  });

  it("agrees when both routes name the same pack", () => {
    const view = readCharacter(
      health(),
      manifest(),
      runtimeManifest("akane_v1", [{ id: "default", name: "default", count: 19 }]),
    );
    expect(view.disagrees).toBe(false);
    expect(view.tone).toBe("ok");
    expect(view.summary).toBe("Akane，2 套服装 4 个表情。");
  });

  it("does not invent a disagreement when the window route failed", () => {
    const view = readCharacter(health(), manifest(), null);
    expect(view.disagrees).toBe(false);
    expect(view.tone).toBe("ok");
  });
});

describe("reading the character page", () => {
  // Regression: these three routes are open by backend design, so asking the
  // admin transport for `/pet/` returns "鉴权目标不允许" before the request leaves
  // the client. The page must use the plain channel instead.
  it("reads all three routes over the open channel and never the admin one", async () => {
    const reads: { path: string; query?: Record<string, string | number | boolean> }[] = [];
    let adminReads = 0;
    const data: SettingsData = {
      async get<T>(): Promise<T> {
        adminReads += 1;
        throw new Error("鉴权目标不允许");
      },
      async post<T>(): Promise<T> {
        throw new Error("the character page must not write");
      },
      async read<T>(path: string, query?: Record<string, string | number | boolean>) {
        reads.push({ path, query });
        if (path === "/pet/health") return health() as unknown as T;
        if (path === "/pet/resource-manifest") return manifest() as unknown as T;
        return runtimeManifest("akane_v1", [{ id: "default", name: "default", count: 19 }]) as unknown as T;
      },
    };
    const view = await readCharacterSettings(
      data,
      { characterPackId: "akane_v1" } as unknown as Parameters<typeof readCharacterSettings>[1],
    );
    expect(reads.map((call) => call.path)).toEqual([
      "/pet/health",
      "/pet/resource-manifest",
      "/resource-manifest",
    ]);
    expect(reads[0].query).toEqual({ character_pack_id: "akane_v1" });
    // Regression: the window's route only resolves a pack for a character-pack
    // client. Asking it bare returns the built-in set and made this page claim
    // the window was drawing 猫娘.
    expect(reads[2].query).toEqual({ client: "desktop_pet", character_pack_id: "akane_v1" });
    expect(adminReads).toBe(0);
    expect(view.current?.id).toBe("akane_v1");
    expect(view.disagrees).toBe(false);
  });

  it("shapes the native pack registry from profile.identity.name, not the folder id", () => {
    const packs = packsFromRegistry([
      {
        id: "akane_v1",
        profile: { identity: { name: "茜" } },
        outfits: [{ id: "default" }, { id: "winter" }],
        assetCount: 21,
      },
      { id: "no_profile", outfits: [] },
      { profile: { identity: { name: "缺 ID" } } },
      "not-a-pack",
    ]);
    expect(packs).toEqual([
      { id: "akane_v1", name: "茜", outfitCount: 2, assetCount: 21 },
      { id: "no_profile", name: "no_profile", outfitCount: 0, assetCount: 0 },
    ]);
  });

  it("reports nothing for a registry that is not a list", () => {
    expect(packsFromRegistry(null)).toEqual([]);
    expect(packsFromRegistry({ id: "akane_v1" })).toEqual([]);
  });
});

describe("waiting for the pet window to persist a pack switch", () => {
  /** Fake clock so the polling contract is tested without real sleeping. */
  function clock() {
    let time = 0;
    return {
      now: () => time,
      sleep: async (ms: number) => {
        time += ms;
      },
    };
  }

  it("keeps reading until the pet window reports the pack it was asked for", async () => {
    const { now, sleep } = clock();
    const seen = ["akane_v1", "akane_v1", "reimu"];
    let calls = 0;
    const active = await waitForActivePack(
      async () => seen[Math.min(calls++, seen.length - 1)],
      "reimu",
      { now, sleep },
    );
    expect(active).toBe("reimu");
    expect(calls).toBe(3);
  });

  it("returns the pack that is really there when the deadline runs out", async () => {
    const { now, sleep } = clock();
    let calls = 0;
    const active = await waitForActivePack(
      async () => {
        calls++;
        return "akane_v1";
      },
      "reimu",
      { now, sleep, deadlineMs: 600, intervalMs: 120 },
    );
    expect(active).toBe("akane_v1");
    expect(calls).toBe(6);
  });

  it("does not wait at all when the switch already took effect", async () => {
    const { now, sleep } = clock();
    let calls = 0;
    const active = await waitForActivePack(
      async () => {
        calls++;
        return "reimu";
      },
      "reimu",
      { now, sleep },
    );
    expect(active).toBe("reimu");
    expect(calls).toBe(1);
  });
});
