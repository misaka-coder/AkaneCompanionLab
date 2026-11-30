import type { PetCommandReceipt, PetDockState } from "../transport/api";
import type { CornerLivePort, MusicPlayMode } from "./music-state";

interface DemoTrack {
  sourceId: string;
  title: string;
  artist: string;
  album: string;
  durationSeconds: number;
  segments: Array<{ timeSeconds: number; endSeconds: number; text: string }>;
}

const DEMO_TRACKS: DemoTrack[] = [
  {
    sourceId: "demo-sakura-no-uta",
    title: "櫻ノ詩",
    artist: "はな",
    album: "サクラノ詩 Original Soundtrack",
    durationSeconds: 294,
    segments: [
      { timeSeconds: 0, endSeconds: 18, text: "夢を見た 桜舞い散る 丘の上" },
      { timeSeconds: 0, endSeconds: 18, text: "曾做过一场梦 在樱花纷飞飘落的小丘之上" },
      { timeSeconds: 18, endSeconds: 36, text: "風が運ぶ 淡い光と 君の声" },
      { timeSeconds: 18, endSeconds: 36, text: "清风轻拂捎来 浅淡微光与你的声音" },
      { timeSeconds: 36, endSeconds: 56, text: "描いた空の色は まだ乾かずに揺れている" },
      { timeSeconds: 36, endSeconds: 56, text: "画布上绘出的天空色彩 尚未干透仍在微风里摇曳" },
      { timeSeconds: 56, endSeconds: 78, text: "花びらが指先へ そっと触れた午後" },
      { timeSeconds: 56, endSeconds: 78, text: "花瓣轻轻掠过指尖的那个午后" },
      { timeSeconds: 78, endSeconds: 102, text: "何度季節が巡っても この詩だけは忘れない" },
      { timeSeconds: 78, endSeconds: 102, text: "无论四季轮回多少次 唯有这首樱之诗永不会忘怀" },
      { timeSeconds: 102, endSeconds: 128, text: "静かな窓辺で 君と聴く春の記憶" },
      { timeSeconds: 102, endSeconds: 128, text: "在宁静窗边 与你一同聆听的春日记忆" },
    ],
  },
  {
    sourceId: "demo-moonlight",
    title: "一样的月光",
    artist: "徐佳莹",
    album: "寻人启事",
    durationSeconds: 240,
    segments: [
      { timeSeconds: 0, endSeconds: 22, text: "我们仰望着同一片天空" },
      { timeSeconds: 22, endSeconds: 45, text: "却看着不同的地方" },
      { timeSeconds: 45, endSeconds: 70, text: "一样的月光 照着不一样的窗" },
      { timeSeconds: 70, endSeconds: 98, text: "如果风吹过书桌 替我向你问一声晚安" },
    ],
  },
];

/**
 * Isolated dev/demo-only CornerLivePort so `?demo=1&corner=1` offers a full
 * interactive preview without mixing mock data into production paths.
 */
export function createDemoCornerPort(): CornerLivePort {
  let queueIndex = 0;
  let playing = true;
  let progressSeconds = 22.5;
  let playMode: MusicPlayMode = "列表循环";
  let musicVolume = 0.72;
  let docked = true;
  let revision = 1;

  const snapshotListeners = new Set<(snapshot: Record<string, unknown>) => void>();
  const progressListeners = new Set<(pulse: Record<string, unknown>) => void>();
  const dockListeners = new Set<(state: PetDockState) => void>();

  function currentTrack(): DemoTrack {
    return DEMO_TRACKS[queueIndex] || DEMO_TRACKS[0];
  }

  function buildSnapshot(): Record<string, unknown> {
    const track = currentTrack();
    const now = Date.now();
    const trackKey = `local:${track.sourceId}`;
    return {
      state: {
        characterPackId: "demo",
        outfit: "default",
        currentEmotion: playing ? "听歌中" : "正常",
        musicPlayMode: playMode,
        musicVolume,
      },
      active: {
        sending: false,
        speaking: false,
        musicPlaying: playing,
      },
      visual: {
        motion: "idle",
        idleAnimation: { music: playing, blink: "ready" },
      },
      currentExpression: {
        id: playing ? "听歌中" : "正常",
        name: playing ? "听歌中" : "正常",
        outfitId: "default",
        characterPackId: "demo",
      },
      music: {
        track: {
          sourceId: track.sourceId,
          displayName: `${track.artist} - ${track.title}`,
          title: track.title,
          artist: track.artist,
          album: track.album,
          durationSeconds: track.durationSeconds,
          hasLyrics: true,
        },
        queue: DEMO_TRACKS.map((t) => ({
          sourceId: t.sourceId,
          displayName: `${t.artist} - ${t.title}`,
          title: t.title,
          artist: t.artist,
          durationSeconds: t.durationSeconds,
          hasLyrics: true,
        })),
        queueIndex,
        playMode,
        musicVolume,
        progressSeconds,
        durationSeconds: track.durationSeconds,
        capturedAt: now,
        playing,
        paused: !playing,
        loading: false,
        displayName: `${track.artist} - ${track.title}`,
        localLyrics: {
          ok: true,
          status: "ready",
          source: "demo",
          confidence: "high",
          trackKey,
          revision,
          segments: track.segments,
        },
        systemMedia: {
          ok: false,
          fresh: false,
          controllable: false,
          isPlaying: false,
          playbackStatus: "stopped",
        },
        systemLyrics: {
          ok: false,
          status: "empty",
          revision: 0,
          segments: [],
        },
        systemCover: {
          ok: false,
          status: "empty",
          revision: 0,
        },
        control: { target: "local" },
      },
    };
  }

  function emitSnapshot() {
    const snap = buildSnapshot();
    for (const cb of snapshotListeners) cb(snap);
  }

  function emitProgress() {
    const track = currentTrack();
    const pulse: Record<string, unknown> = {
      target: "local",
      trackKey: `local:${track.sourceId}`,
      playing,
      paused: !playing,
      hasTimeline: true,
      positionSeconds: progressSeconds,
      durationSeconds: track.durationSeconds,
      capturedAt: Date.now(),
      localLyricsRevision: revision,
    };
    for (const cb of progressListeners) cb(pulse);
  }

  function emitDock(reason: string) {
    const state: PetDockState = {
      docked,
      mainVisible: !docked,
      reason,
    };
    for (const cb of dockListeners) cb(state);
  }

  return {
    async subscribeSnapshot(callback) {
      snapshotListeners.add(callback);
      queueMicrotask(() => callback(buildSnapshot()));
      return () => {
        snapshotListeners.delete(callback);
      };
    },
    async subscribeProgress(callback) {
      progressListeners.add(callback);
      return () => {
        progressListeners.delete(callback);
      };
    },
    async getDockState() {
      return { docked, mainVisible: !docked, reason: "demo_initial" };
    },
    async setDocked(nextDocked: boolean) {
      docked = Boolean(nextDocked);
      emitDock(docked ? "docked_in_workbench" : "released_to_desktop");
      return {
        docked,
        mainVisible: !docked,
        reason: docked ? "docked_in_workbench" : "released_to_desktop",
      };
    },
    async subscribeDockState(callback) {
      dockListeners.add(callback);
      return () => {
        dockListeners.delete(callback);
      };
    },
    async command(command: string, value?: unknown): Promise<PetCommandReceipt> {
      const track = currentTrack();
      if (command === "requestSnapshot") {
        emitSnapshot();
      } else if (command === "toggleMusic" || command === "playMusic" || command === "pauseMusic") {
        playing = command === "playMusic" ? true : command === "pauseMusic" ? false : !playing;
        emitSnapshot();
      } else if (command === "nextMusic") {
        queueIndex = (queueIndex + 1) % DEMO_TRACKS.length;
        progressSeconds = 0;
        playing = true;
        revision++;
        emitSnapshot();
      } else if (command === "previousMusic") {
        queueIndex = (queueIndex - 1 + DEMO_TRACKS.length) % DEMO_TRACKS.length;
        progressSeconds = 0;
        playing = true;
        revision++;
        emitSnapshot();
      } else if (command === "playMusicTrack") {
        const sourceId = String(value || "");
        const idx = DEMO_TRACKS.findIndex((t) => t.sourceId === sourceId);
        if (idx >= 0) {
          queueIndex = idx;
          progressSeconds = 0;
          playing = true;
          revision++;
          emitSnapshot();
        }
      } else if (command === "seekMusic") {
        const nextPos = Number(value);
        if (Number.isFinite(nextPos)) {
          progressSeconds = Math.max(0, Math.min(track.durationSeconds, nextPos));
          emitProgress();
        }
      } else if (command === "setMusicPlayMode") {
        const nextMode = String(value || "") as MusicPlayMode;
        if (["顺序播放", "列表循环", "单曲循环", "随机播放"].includes(nextMode)) {
          playMode = nextMode;
          emitSnapshot();
        }
      } else if (command === "setMusicVolume") {
        const vol = Number(value);
        if (Number.isFinite(vol)) {
          musicVolume = Math.max(0, Math.min(1, vol));
          emitSnapshot();
        }
      } else if (command === "refreshLocalLyrics" || command === "refreshSystemLyrics") {
        revision++;
        emitSnapshot();
      }
      return {
        command,
        ok: true,
        status: "ok",
        reason: "",
      };
    },
  };
}
