import { effectScope, nextTick, proxyRefs, shallowReactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CharacterAvatarPort } from "../sessions/character-avatar";
import type { PetCommandReceipt, PetDockState } from "../transport/api";
import HerCornerView from "./HerCornerView.vue";
import { CORNER_PREFS_STORAGE_KEY } from "./corner-prefs";
import { useCornerLive, type CornerLivePort } from "./music-state";

// Vitest's node build compiles SFCs for SSR. Exercise the actual setup state;
// the Headless Edge browser smoke exercises the template, CSS, and live interactions.
vi.mock("vue", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue")>()),
  useSSRContext: () => ({ modules: new Set() }),
}));

const cleanups: Array<() => void> = [];

function createTestCornerPort() {
  const sentCommands: Array<{ command: string; value?: unknown }> = [];
  const dockCalls: boolean[] = [];
  let docked = true;
  let snapCb: ((payload: Record<string, unknown>) => void) | null = null;

  const port: CornerLivePort = {
    async subscribeSnapshot(cb) {
      snapCb = cb;
      return () => {
        snapCb = null;
      };
    },
    async subscribeProgress() {
      return () => {};
    },
    async getDockState() {
      return { docked, mainVisible: !docked, reason: "initial" };
    },
    async setDocked(next: boolean): Promise<PetDockState> {
      dockCalls.push(next);
      docked = next;
      return {
        docked,
        mainVisible: !docked,
        reason: next ? "docked_in_workbench" : "released_to_desktop",
      };
    },
    async subscribeDockState() {
      return () => {};
    },
    async command(command: string, value?: unknown): Promise<PetCommandReceipt> {
      sentCommands.push({ command, value });
      return { command, ok: true, status: "ok", reason: "" };
    },
  };

  const portraitPort: CharacterAvatarPort = {
    available: () => true,
    list: async () => [
      {
        id: "default",
        name: "默认",
        emotions: [
          {
            id: "listening",
            name: "听歌中",
            path: "C:/packs/cecilia/default/listening.png",
            sizeBytes: 12000,
          },
        ],
      },
    ],
    convert: (p) => `asset://local/${encodeURIComponent(p)}`,
  };

  return {
    port,
    portraitPort,
    sentCommands,
    dockCalls,
    pushSnapshot(payload: Record<string, unknown>) {
      snapCb?.(payload);
    },
  };
}

function mountCornerSetup(propsInit: Record<string, unknown>) {
  const props = shallowReactive(propsInit);
  const events: unknown[][] = [];
  const scope = effectScope();
  const vm = proxyRefs(
    scope.run(() =>
      (HerCornerView as unknown as { setup: Function }).setup(props, {
        emit: (...args: unknown[]) => events.push(args),
        expose() {},
      }),
    ) as Record<string, unknown>,
  ) as Record<string, any>;
  cleanups.push(() => scope.stop());
  return { props, events, vm };
}

describe("HerCornerView setup contract", () => {
  let storage: Map<string, string>;

  beforeEach(() => {
    storage = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
      removeItem: (key: string) => storage.delete(key),
    });
  });

  afterEach(() => {
    cleanups.splice(0).forEach((fn) => fn());
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("projects Sakura-style music metadata, bilingual subtitles, live portrait, and persists view preferences", async () => {
    const { port, portraitPort, sentCommands, dockCalls, pushSnapshot } =
      createTestCornerPort();
    const live = useCornerLive({ port, initialDocked: true });
    cleanups.push(() => live.dispose());
    await live.connect();

    pushSnapshot({
      state: {
        characterPackId: "cecilia",
        outfit: "default",
        currentEmotion: "listening",
        musicPlayMode: "列表循环",
        musicVolume: 0.7,
      },
      active: { musicPlaying: true, sending: false, speaking: false },
      visual: { motion: "idle", idleAnimation: { music: true } },
      currentExpression: {
        id: "listening",
        name: "听歌中",
        outfitId: "default",
        characterPackId: "cecilia",
      },
      music: {
        track: {
          sourceId: "t1",
          displayName: "はな - 櫻ノ詩",
          title: "櫻ノ詩",
          artist: "はな",
          album: "OST",
          durationSeconds: 294,
          hasLyrics: true,
        },
        queue: [
          {
            sourceId: "t1",
            displayName: "はな - 櫻ノ詩",
            title: "櫻ノ詩",
            artist: "はな",
            durationSeconds: 294,
            hasLyrics: true,
          },
          {
            sourceId: "t2",
            displayName: "徐佳莹 - 一样的月光",
            title: "一样的月光",
            artist: "徐佳莹",
            durationSeconds: 240,
            hasLyrics: true,
          },
        ],
        queueIndex: 0,
        playMode: "列表循环",
        musicVolume: 0.7,
        progressSeconds: 20,
        durationSeconds: 294,
        capturedAt: Date.now(),
        playing: true,
        paused: false,
        loading: false,
        localLyrics: {
          ok: true,
          status: "ready",
          source: "netease",
          confidence: "high",
          trackKey: "local:t1",
          revision: 1,
          segments: [
            { timeSeconds: 0, endSeconds: 15, text: "夢を見た" },
            { timeSeconds: 15, endSeconds: 35, text: "風が運ぶ 淡い光" },
            { timeSeconds: 15, endSeconds: 35, text: "清风轻拂捎来 浅淡微光" },
            { timeSeconds: 35, endSeconds: 60, text: "花びらが指先へ" },
          ],
        },
        systemMedia: { ok: false, fresh: false, isPlaying: false },
        control: { target: "local" },
      },
    });

    const { vm, events } = mountCornerSetup({
      live,
      portraitPort,
      characterName: "塞西莉亚",
      characterPackId: "cecilia",
      lastReplyText: "这首歌很好听呀。",
    });
    await nextTick();
    await nextTick();

    expect(vm.artistBadgeText).toBe("はな");
    expect(vm.music.title).toBe("櫻ノ詩");
    expect(vm.activeLine?.text).toBe("風が運ぶ 淡い光");
    expect(vm.activeLine?.translation).toBe("清风轻拂捎来 浅淡微光");
    expect(vm.nextLine?.text).toBe("花びらが指先へ");
    expect(vm.lyricLines).toHaveLength(3);
    expect(vm.portrait.url.value).toContain("listening.png");
    // Main stage stays clean when lyrics are syncing normally; source detail moves to drawer
    expect(vm.lyricStatusCaption).toBe("");
    expect(vm.lyricSourceSummary).toBe("netease · 3 句");

    // Toggle vinyl off -> persists cleanly in scalar prefs
    expect(vm.prefs.vinylVisible).toBe(true);
    vm.toggleVinyl();
    expect(vm.prefs.vinylVisible).toBe(false);
    expect(JSON.parse(storage.get(CORNER_PREFS_STORAGE_KEY) || "{}").vinylVisible).toBe(false);

    // Scheme A whisper capsule collapses/expands and persists
    expect(vm.companionCollapsed).toBe(false);
    vm.toggleCompanionCollapsed();
    expect(vm.companionCollapsed).toBe(true);
    expect(JSON.parse(storage.get(CORNER_PREFS_STORAGE_KEY) || "{}").companionCollapsed).toBe(true);
    vm.toggleCompanionCollapsed();
    expect(vm.companionCollapsed).toBe(false);

    // Switch to depth-of-field scroll mode
    vm.toggleLyricsMode();
    expect(vm.prefs.lyricsMode).toBe("scroll");

    // Cycle companion side right -> left -> hidden -> right
    expect(vm.alignRight).toBe(false);
    vm.swapCompanionSide();
    expect(vm.prefs.companionSide).toBe("left");
    expect(vm.alignRight).toBe(true);
    vm.swapCompanionSide();
    expect(vm.companionHidden).toBe(true);

    // Volume slider sends independent setMusicVolume
    await vm.onVolumeInput({ target: { value: "45" } });
    expect(
      sentCommands.some((c) => c.command === "setMusicVolume" && c.value === 0.45),
    ).toBe(true);

    // Clicking a lyric line seeks local track
    await vm.onLyricRowClick(2);
    expect(
      sentCommands.some((c) => c.command === "seekMusic" && c.value === 35),
    ).toBe(true);

    // Quick chat emits send-chat and clears draft
    vm.chatDraft = "这首歌真不错";
    vm.submitQuickChat();
    expect(events).toEqual([["send-chat", "这首歌真不错"]]);
    expect(vm.chatDraft).toBe("");

    // Release docked companion back to desktop
    await live.toggleDock();
    expect(dockCalls).toEqual([false]);
  });

  it("honestly degrades when external SMTC player provides no timeline and refreshes system lyrics", async () => {
    const { port, portraitPort, sentCommands, pushSnapshot } = createTestCornerPort();
    const live = useCornerLive({ port, initialDocked: true });
    cleanups.push(() => live.dispose());
    await live.connect();

    pushSnapshot({
      state: {
        characterPackId: "cecilia",
        outfit: "default",
        currentEmotion: "listening",
        musicVolume: 0.75,
      },
      music: {
        track: null,
        queue: [],
        playing: false,
        systemMedia: {
          ok: true,
          fresh: true,
          controllable: true,
          sourceApp: "QQMusic.exe",
          title: "晴天",
          artist: "周杰伦",
          isPlaying: true,
          playbackStatus: "playing",
          hasTimeline: false,
          positionSeconds: null,
          durationSeconds: null,
          trackKey: "smtc:qingtian",
        },
        systemLyrics: {
          ok: true,
          status: "ready",
          source: "lrclib",
          trackKey: "smtc:qingtian",
          revision: 1,
          segments: [
            { timeSeconds: 10, endSeconds: 18, text: "故事的小黄花" },
            { timeSeconds: 18, endSeconds: 26, text: "从出生那年就飘着" },
          ],
        },
        control: { target: "system" },
      },
    });

    const { vm } = mountCornerSetup({
      live,
      portraitPort,
      characterName: "塞西莉亚",
    });
    await nextTick();

    expect(vm.hasTimeline).toBe(false);
    expect(vm.canSeek).toBe(false);
    expect(vm.progressPercent).toBe(0);
    expect(vm.lyricStatusCaption).toContain("无时间轴");
    expect(vm.activeLine?.text).toBe("故事的小黄花");

    await live.refreshLyrics();
    expect(
      sentCommands.some(
        (c) =>
          c.command === "refreshSystemLyrics" &&
          typeof c.value === "object" &&
          (c.value as { forceRefresh?: boolean }).forceRefresh === true,
      ),
    ).toBe(true);
  });

  it("treats pending and searching lyric statuses as loading instead of not-found", async () => {
    const { port, portraitPort } = createTestCornerPort();
    const live = useCornerLive({
      port,
      initialSnapshot: {
        state: { characterPackId: "cecilia", outfit: "default" },
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            trackKey: "smtc:daodai",
            title: "倒带 (Live)",
            artist: "周杰伦",
            sourceApp: "QQMusic.exe",
            playbackStatus: "playing",
            isPlaying: true,
            hasTimeline: true,
            positionSeconds: 12,
            durationSeconds: 276,
            capturedAt: Date.now(),
          },
          systemLyrics: {
            ok: false,
            status: "pending",
            reason: "lyrics_lookup_pending",
            trackKey: "smtc:daodai",
            revision: 1,
            segments: [],
          },
          control: { target: "system" },
        },
      },
    });
    cleanups.push(() => live.dispose());
    const { vm } = mountCornerSetup({
      live,
      portraitPort,
      characterName: "塞西莉亚",
    });
    await nextTick();
    expect(vm.isLyricsLoading).toBe(true);
    expect(vm.lyricStatusCaption).toBe("正在寻词…");
  });

  it("handles Space / ArrowLeft / ArrowRight playback shortcuts and ignores inputs", async () => {
    const { port, portraitPort, sentCommands } = createTestCornerPort();
    const live = useCornerLive({
      port,
      initialSnapshot: {
        state: { characterPackId: "cecilia", outfit: "default" },
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            controllable: true,
            trackKey: "smtc:sakura",
            title: "櫻ノ詩",
            artist: "はな",
            sourceApp: "QQMusic.exe",
            playbackStatus: "playing",
            isPlaying: true,
            hasTimeline: true,
            positionSeconds: 42,
            durationSeconds: 294,
            capturedAt: Date.now(),
          },
          control: { target: "system" },
        },
      },
    });
    cleanups.push(() => live.dispose());
    const { vm } = mountCornerSetup({
      live,
      portraitPort,
      characterName: "塞西莉亚",
    });
    await nextTick();

    const makeEvent = (overrides: Partial<KeyboardEvent> & { tagName?: string }) => {
      let prevented = false;
      return {
        key: "",
        code: "",
        defaultPrevented: false,
        ctrlKey: false,
        metaKey: false,
        altKey: false,
        target: overrides.tagName ? { tagName: overrides.tagName, isContentEditable: false } : null,
        preventDefault() {
          prevented = true;
        },
        get prevented() {
          return prevented;
        },
        ...overrides,
      } as unknown as KeyboardEvent & { prevented: boolean };
    };

    const spaceInInput = makeEvent({ key: " ", code: "Space", tagName: "INPUT" });
    vm.onCornerKeydown(spaceInInput);
    expect(spaceInInput.prevented).toBe(false);
    expect(sentCommands.length).toBe(0);

    const space = makeEvent({ key: " ", code: "Space" });
    vm.onCornerKeydown(space);
    expect(space.prevented).toBe(true);
    await nextTick();

    const left = makeEvent({ key: "ArrowLeft", code: "ArrowLeft" });
    vm.onCornerKeydown(left);
    expect(left.prevented).toBe(true);
    await nextTick();

    const right = makeEvent({ key: "ArrowRight", code: "ArrowRight" });
    vm.onCornerKeydown(right);
    expect(right.prevented).toBe(true);
    await nextTick();

    const names = sentCommands.map((c) => c.command);
    expect(names).toContain("toggleActiveMusic");
    expect(names).toContain("previousMusic");
    expect(names).toContain("nextMusic");
  });

  it("supports co-listen context toggle and inline thread echo inside whisper capsule", async () => {
    const { port, portraitPort } = createTestCornerPort();
    const live = useCornerLive({
      port,
      initialSnapshot: {
        state: { characterPackId: "cecilia", outfit: "default" },
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            controllable: true,
            trackKey: "smtc:sakura",
            title: "櫻ノ詩",
            artist: "はな",
            sourceApp: "QQMusic.exe",
            playbackStatus: "playing",
            isPlaying: true,
            hasTimeline: true,
            positionSeconds: 18,
            durationSeconds: 294,
            capturedAt: Date.now(),
          },
          systemLyrics: {
            ok: true,
            status: "ready",
            source: "online:syncedlyrics",
            trackKey: "smtc:sakura",
            segments: [
              { timeSeconds: 10, endSeconds: 25, text: "花びらが舞い落ちる坂道で" },
            ],
          },
          control: { target: "system" },
        },
      },
    });
    cleanups.push(() => live.dispose());
    const { vm, events } = mountCornerSetup({
      live,
      portraitPort,
      characterName: "塞西莉亚",
      lastReplyText: "这一段弦乐真温柔呀。",
    });
    await nextTick();

    expect(vm.attachCoListenContext).toBe(false);
    expect(vm.showInlineThread).toBe(false);

    vm.toggleCoListenContext();
    expect(vm.attachCoListenContext).toBe(true);
    expect(vm.coListenChipLabel).toContain("花びらが舞い落ちる坂道で");

    vm.chatDraft = "这句歌词好戳我";
    vm.submitQuickChat();
    await nextTick();

    expect(events).toEqual([
      ["send-chat", "（正在一起听《櫻ノ詩》 - はな，唱到「花びらが舞い落ちる坂道で」）\n这句歌词好戳我"],
    ]);
    expect(vm.showInlineThread).toBe(true);
    expect(vm.visibleThreadTurns.at(-1)?.text).toBe("这句歌词好戳我");
  });
});
