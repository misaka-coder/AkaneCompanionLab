import { effectScope, proxyRefs } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import MiniPlayerPill from "./MiniPlayerPill.vue";
import { useCornerLive, type CornerLivePort } from "./music-state";

vi.mock("vue", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue")>()),
  useSSRContext: () => ({ modules: new Set() }),
}));

const cleanups: Array<() => void> = [];
afterEach(() => {
  cleanups.splice(0).forEach((fn) => fn());
  vi.restoreAllMocks();
});

function createSetup(snapshot?: Record<string, unknown>) {
  let snapshotListener: ((raw: Record<string, unknown>) => void) | null = null;
  const command = vi.fn(async (cmd: string) => ({
    ok: true,
    status: "ok",
    command: cmd,
    reason: "",
    snapshot,
  }));
  const port: CornerLivePort = {
    async subscribeSnapshot(cb) {
      snapshotListener = cb;
      if (snapshot) cb(snapshot);
      return () => {
        snapshotListener = null;
      };
    },
    command,
  };
  const live = useCornerLive({ port, initialSnapshot: snapshot });
  void live.connect();
  const emitted: string[] = [];
  const scope = effectScope();
  const vm = proxyRefs(
    scope.run(() =>
      (MiniPlayerPill as any).setup(
        { live },
        {
          emit: (event: string) => emitted.push(event),
          expose() {},
        },
      ),
    ) as Record<string, any>,
  );
  cleanups.push(() => {
    scope.stop();
    live.dispose();
  });
  return { live, vm, command, emitted, push: (raw: Record<string, unknown>) => snapshotListener?.(raw) };
}

describe("MiniPlayerPill", () => {
  it("stays hidden when no active track exists", () => {
    const { vm } = createSetup({
      state: { characterPackId: "cecilia" },
      music: { track: null, queue: [], playing: false, control: { target: "none" } },
    });
    expect(vm.visible).toBe(false);
    expect(vm.hasProgress).toBe(false);
  });

  it("projects active system track, cover, progress, and playback commands", async () => {
    const now = Date.now();
    const { vm, command } = createSetup({
      state: { characterPackId: "cecilia" },
      music: {
        track: null,
        queue: [],
        playing: false,
        control: { target: "system" },
        systemMedia: {
          ok: true,
          fresh: true,
          controllable: true,
          sourceApp: "QQMusic.exe",
          trackKey: "sys:sakura",
          title: "櫻ノ詩",
          artist: "はな",
          isPlaying: true,
          playbackStatus: "playing",
          hasTimeline: true,
          positionSeconds: 90,
          durationSeconds: 300,
          capturedAt: now,
          timelineUpdatedAt: now,
        },
        systemCover: {
          ok: true,
          status: "ready",
          trackKey: "sys:sakura",
          coverKey: "smtc:sakura",
          mimeType: "image/png",
          dataUrl: "data:image/png;base64,iVBORw0KGgo=",
          revision: 1,
        },
      },
    });

    expect(vm.visible).toBe(true);
    expect(vm.playing).toBe(true);
    expect(vm.canControl).toBe(true);
    expect(vm.coverUrl).toBe("data:image/png;base64,iVBORw0KGgo=");
    expect(vm.hasProgress).toBe(true);
    expect(vm.progressPercent).toBeGreaterThanOrEqual(29);
    expect(vm.progressPercent).toBeLessThanOrEqual(32);
    expect(vm.tooltipText).toContain("櫻ノ詩 · はな");

    await vm.onTogglePlay();
    await vm.onNextTrack();
    expect(command).toHaveBeenCalledWith("toggleActiveMusic", undefined, { timeoutMs: 4500 });
    expect(command).toHaveBeenCalledWith("nextMusic", undefined, { timeoutMs: 4500 });
  });

  it("omits progress bar when timeline is unavailable and hides controls when not controllable", () => {
    const { vm } = createSetup({
      state: { characterPackId: "cecilia" },
      music: {
        track: null,
        queue: [],
        playing: false,
        control: { target: "system" },
        systemMedia: {
          ok: true,
          fresh: true,
          controllable: false,
          sourceApp: "QQMusic.exe",
          trackKey: "sys:kanade",
          title: "奏(かなで)",
          artist: "雨宫天",
          isPlaying: true,
          playbackStatus: "playing",
          hasTimeline: false,
          positionSeconds: null,
          durationSeconds: null,
        },
      },
    });
    expect(vm.visible).toBe(true);
    expect(vm.canControl).toBe(false);
    expect(vm.hasProgress).toBe(false);
    expect(vm.progressPercent).toBe(0);
  });
});
