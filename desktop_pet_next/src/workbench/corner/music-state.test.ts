import { describe, expect, it, vi } from "vitest";
import {
  estimateDisplayPosition,
  findActiveLyricIndex,
  formatCornerActionError,
  formatMediaSourceLabel,
  formatTimeSeconds,
  groupLyricLines,
  mergeMusicProgressPulse,
  nextPlayMode,
  readCornerLiveSnapshot,
  useCornerLive,
  type CornerLivePort,
} from "./music-state";
import type { PetDockState } from "../transport/api";

function makeSystemSnapshot(overrides: Record<string, unknown> = {}) {
  const baseMusic = {
    track: null,
    queue: [],
    queueIndex: -1,
    playMode: "顺序播放",
    musicVolume: 0.72,
    progressSeconds: 0,
    durationSeconds: 0,
    capturedAt: 10000,
    playing: false,
    paused: false,
    loading: false,
    displayName: "",
    localLyrics: { ok: false, status: "empty", revision: 0, segments: [] },
    systemMedia: {
      ok: true,
      fresh: true,
      controllable: true,
      trackKey: "qq::sakura",
      title: "櫻ノ詩",
      artist: "はな",
      album: "サクラノ詩",
      sourceApp: "QQMusic.exe",
      playbackStatus: "playing",
      isPlaying: true,
      positionSeconds: 42.0,
      durationSeconds: 260.0,
      timelineUpdatedAt: 10000,
      capturedAt: 10000,
      playbackRate: 1,
      hasTimeline: true,
      hasCover: true,
      coverKey: "smtc:cover1",
    },
    systemLyrics: {
      ok: true,
      status: "ready",
      source: "netease",
      confidence: "high",
      trackKey: "qq::sakura",
      revision: 3,
      segments: [
        { timeSeconds: 10.0, endSeconds: 15.0, text: "桜の花びらが舞い落ちる" },
        { timeSeconds: 10.0, endSeconds: 15.0, text: "樱花的花瓣翩然飘落" },
        { timeSeconds: 40.0, endSeconds: 48.0, text: "夢の続きを描こう" },
        { timeSeconds: 40.02, endSeconds: 48.0, text: "描绘梦境的延续吧" },
        { timeSeconds: 80.0, endSeconds: 90.0, text: "空の彼方へ" },
      ],
    },
    systemCover: {
      ok: true,
      status: "ready",
      trackKey: "qq::sakura",
      coverKey: "smtc:cover1",
      mimeType: "image/jpeg",
      dataUrl: "data:image/jpeg;base64,/9j/4AAQ",
      revision: 2,
    },
    control: { target: "system" },
    ...(overrides.music as Record<string, unknown> | undefined),
  };

  return {
    state: {
      characterPackId: "cecilia",
      outfit: "default",
      currentEmotion: "listening",
      musicPlayMode: "顺序播放",
      musicVolume: 0.72,
      ...(overrides.state as Record<string, unknown> | undefined),
    },
    active: {
      sending: false,
      speaking: false,
      musicPlaying: false,
      ...(overrides.active as Record<string, unknown> | undefined),
    },
    visual: {
      motion: "idle",
      idleAnimation: { music: true, blink: "ready" },
      ...(overrides.visual as Record<string, unknown> | undefined),
    },
    currentExpression: {
      id: "listening",
      name: "戴耳机听歌",
      outfitId: "default",
      characterPackId: "cecilia",
      ...(overrides.currentExpression as Record<string, unknown> | undefined),
    },
    music: baseMusic,
  };
}

describe("music-state pure helpers", () => {
  it("groups same-timestamp bilingual lyric segments cleanly", () => {
    const lines = groupLyricLines([
      { timeSeconds: 10, endSeconds: 14, text: "原词一" },
      { timeSeconds: 10.05, endSeconds: 14, text: "译文一" },
      { timeSeconds: 20, endSeconds: 25, text: "单语二" },
      { timeSeconds: 30, endSeconds: null, text: "原词三" },
    ]);
    expect(lines).toHaveLength(3);
    expect(lines[0]).toMatchObject({ text: "原词一", translation: "译文一", timeSeconds: 10 });
    expect(lines[1]).toMatchObject({ text: "单语二", translation: "", timeSeconds: 20 });
    expect(lines[2]).toMatchObject({ text: "原词三", translation: "", timeSeconds: 30 });
  });

  it("finds active lyric index honestly and stays -1 without timeline", () => {
    const lines = groupLyricLines([
      { timeSeconds: 10, endSeconds: 20, text: "Line 1" },
      { timeSeconds: 25, endSeconds: 35, text: "Line 2" },
    ]);
    expect(findActiveLyricIndex(lines, null)).toBe(-1);
    expect(findActiveLyricIndex(lines, 5)).toBe(-1);
    expect(findActiveLyricIndex(lines, 10)).toBe(0);
    expect(findActiveLyricIndex(lines, 24.95)).toBe(1);
    expect(findActiveLyricIndex(lines, 40)).toBe(1);
  });

  it("projects system media, bilingual lyrics, cover, and companion live expression", () => {
    const snap = readCornerLiveSnapshot(makeSystemSnapshot(), 12000);
    expect(snap.available).toBe(true);
    expect(snap.music.target).toBe("system");
    expect(snap.music.title).toBe("櫻ノ詩");
    expect(snap.music.sourceLabel).toBe("QQ 音乐");
    expect(snap.music.cover.ok).toBe(true);
    expect(snap.music.lyrics.lines).toHaveLength(3);
    expect(snap.music.lyrics.lines[1].translation).toBe("描绘梦境的延续吧");
    expect(snap.companion).toMatchObject({
      characterPackId: "cecilia",
      outfitId: "default",
      expressionId: "listening",
      musicMotionActive: true,
    });
    // 2 seconds elapsed from anchor 10000 -> 44.0s
    expect(estimateDisplayPosition(snap.music, 12000)).toBeCloseTo(44.0, 2);
  });

  it("keeps paused position pinned and returns null when timeline is unavailable", () => {
    const paused = readCornerLiveSnapshot(
      makeSystemSnapshot({
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            trackKey: "qq::paused",
            title: "Song",
            playbackStatus: "paused",
            isPlaying: false,
            positionSeconds: 124.064,
            durationSeconds: 240,
            timelineUpdatedAt: 10000,
            hasTimeline: true,
          },
        },
      }),
      10000,
    );
    expect(estimateDisplayPosition(paused.music, 30000)).toBeCloseTo(124.064, 3);

    const noTimeline = readCornerLiveSnapshot(
      makeSystemSnapshot({
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            trackKey: "qq::notl",
            title: "Song",
            playbackStatus: "playing",
            isPlaying: true,
            positionSeconds: null,
            durationSeconds: 0,
            hasTimeline: false,
          },
        },
      }),
      10000,
    );
    expect(noTimeline.music.hasTimeline).toBe(false);
    expect(estimateDisplayPosition(noTimeline.music, 20000)).toBeNull();
  });

  it("rejects mismatched cover/lyrics trackKey to prevent cross-track bleed", () => {
    const snap = readCornerLiveSnapshot(
      makeSystemSnapshot({
        music: {
          systemCover: {
            ok: true,
            status: "ready",
            trackKey: "qq::other-track",
            dataUrl: "data:image/png;base64,AAAA",
            revision: 9,
          },
          systemLyrics: {
            ok: true,
            status: "ready",
            trackKey: "qq::other-track",
            revision: 9,
            segments: [{ timeSeconds: 1, text: "wrong song" }],
          },
        },
      }),
      10000,
    );
    expect(snap.music.cover.ok).toBe(false);
    expect(snap.music.cover.dataUrl).toBe("");
    expect(snap.music.lyrics.lines).toHaveLength(0);
  });

  it("merges lightweight progress pulse without dropping lyrics/cover and flags revision resync", () => {
    const snap = readCornerLiveSnapshot(makeSystemSnapshot(), 10000);
    const sameTrack = mergeMusicProgressPulse(
      snap.music,
      {
        activeTarget: "system",
        local: { trackKey: "", lyricsRevision: 0 },
        system: {
          trackKey: "qq::sakura",
          playbackStatus: "playing",
          isPlaying: true,
          positionSeconds: 55.5,
          durationSeconds: 260,
          timelineUpdatedAt: 23500,
          hasTimeline: true,
          lyricsRevision: 3,
          coverRevision: 2,
        },
      },
      23500,
    );
    expect(sameTrack.needsFullResync).toBe(false);
    expect(sameTrack.music.anchorPositionSeconds).toBe(55.5);
    expect(sameTrack.music.lyrics.lines).toHaveLength(3);
    expect(sameTrack.music.cover.ok).toBe(true);

    const newerLyrics = mergeMusicProgressPulse(
      sameTrack.music,
      {
        activeTarget: "system",
        local: { trackKey: "", lyricsRevision: 0 },
        system: {
          trackKey: "qq::sakura",
          playbackStatus: "playing",
          isPlaying: true,
          positionSeconds: 57,
          durationSeconds: 260,
          timelineUpdatedAt: 25000,
          hasTimeline: true,
          lyricsRevision: 4,
          coverRevision: 2,
        },
      },
      25000,
    );
    expect(newerLyrics.needsFullResync).toBe(true);
    expect(newerLyrics.resyncReasons).toContain("system_lyrics_updated");
  });

  it("formats media source labels, times and cycles play modes", () => {
    expect(formatMediaSourceLabel("QQMusic.exe")).toBe("QQ 音乐");
    expect(formatMediaSourceLabel("cloudmusic.exe")).toBe("网易云音乐");
    expect(formatMediaSourceLabel("CustomPlayer.exe")).toBe("CustomPlayer");
    expect(formatTimeSeconds(125.9)).toBe("02:05");
    expect(formatTimeSeconds(null)).toBe("--:--");
    expect(nextPlayMode("顺序播放")).toBe("列表循环");
    expect(nextPlayMode("随机播放")).toBe("顺序播放");
  });
});

describe("useCornerLive controller", () => {
  it("requests resync on pulse revision bump and updates dock state from native port", async () => {
    let snapCb: ((raw: Record<string, unknown>) => void) | undefined;
    let pulseCb: ((raw: Record<string, unknown>) => void) | undefined;
    let dockCb: ((state: PetDockState) => void) | undefined;
    const commands: Array<{ command: string; value: unknown }> = [];
    let nowMs = 10000;

    const port: CornerLivePort = {
      subscribeSnapshot: async (cb) => {
        snapCb = cb;
        return () => {};
      },
      subscribeProgress: async (cb) => {
        pulseCb = cb;
        return () => {};
      },
      subscribeDockState: async (cb) => {
        dockCb = cb;
        return () => {};
      },
      getDockState: async () => ({ docked: false, mainVisible: true }),
      setDocked: async (docked) => ({ docked, mainVisible: !docked, reason: "ok" }),
      command: async (command, value) => {
        commands.push({ command, value });
        return { command, ok: true, status: "completed", reason: "" };
      },
    };

    const controller = useCornerLive({
      port,
      now: () => nowMs,
      tickIntervalMs: 5000,
      resyncMinGapMs: 400,
    });
    await controller.connect();
    expect(commands.map((c) => c.command)).toEqual(["requestSnapshot"]);

    snapCb?.(makeSystemSnapshot());
    expect(controller.music.value.title).toBe("櫻ノ詩");
    expect(controller.activeLyricIndex.value).toBe(1);

    nowMs = 11000;
    pulseCb?.({
      activeTarget: "system",
      local: { trackKey: "", lyricsRevision: 0 },
      system: {
        trackKey: "qq::sakura",
        isPlaying: true,
        playbackStatus: "playing",
        positionSeconds: 82,
        durationSeconds: 260,
        timelineUpdatedAt: 11000,
        hasTimeline: true,
        lyricsRevision: 4,
        coverRevision: 2,
      },
    });
    expect(controller.activeLyricIndex.value).toBe(2);
    expect(commands.map((c) => c.command)).toEqual(["requestSnapshot", "requestSnapshot"]);

    const ok = await controller.toggleDock();
    expect(ok).toBe(true);
    expect(controller.docked.value).toBe(true);
    expect(controller.mainVisible.value).toBe(false);

    // External release event (e.g., main window activated) syncs back cleanly.
    dockCb?.({ docked: false, mainVisible: true, reason: "main_activated" });
    expect(controller.docked.value).toBe(false);

    await controller.refreshLyrics();
    expect(commands[commands.length - 1]).toEqual({
      command: "refreshSystemLyrics",
      value: { forceRefresh: true },
    });

    await controller.setMusicVolume(0.6);
    expect(commands[commands.length - 1]).toEqual({
      command: "setMusicVolume",
      value: 0.6,
    });

    controller.dispose();
  });

  it("reports honest error when dock port fails or command is unreached", async () => {
    const port: CornerLivePort = {
      subscribeSnapshot: async () => () => {},
      setDocked: vi.fn().mockRejectedValue(new Error("workbench_window_required")),
      command: async (command) => ({
        command,
        ok: false,
        status: "unreached",
        reason: "pet_command_unreached",
      }),
    };
    const controller = useCornerLive({ port });
    const dockOk = await controller.setDocked(true);
    expect(dockOk).toBe(false);
    expect(controller.dockError.value).toBe("请先打开书桌窗口再切换停泊。");

    const playOk = await controller.togglePlay();
    expect(playOk).toBe(false);
    expect(controller.actionError.value).toBe("桌宠窗口暂时忙线，请稍后再试。");
    controller.dispose();
  });

  it("humanizes internal media reason codes and auto-clears transient errors on playback update", async () => {
    expect(formatCornerActionError("media_state_not_confirmed", "fallback")).toBe(
      "已发送指令，等待播放器响应…",
    );
    expect(formatCornerActionError("operation_already_submitted", "fallback")).toBe("");
    expect(formatCornerActionError("session_rejected", "fallback")).toBe(
      "当前播放器暂不接受系统媒体控制。",
    );

    const listeners: Array<(payload: Record<string, unknown>) => void> = [];
    const port: CornerLivePort = {
      subscribeSnapshot: async (cb) => {
        listeners.push(cb);
        return () => {
          listeners.length = 0;
        };
      },
      command: async (command) => ({
        command,
        ok: false,
        status: "execution_unknown",
        reason: "media_state_not_confirmed",
      }),
    };
    const controller = useCornerLive({ port });
    await controller.connect();
    listeners[0]?.(makeSystemSnapshot());
    expect(controller.music.value.playing).toBe(true);

    const ok = await controller.togglePlay();
    expect(ok).toBe(false);
    expect(controller.actionError.value).toBe("已发送指令，等待播放器响应…");

    // Once the player actually reflects paused state, clear the transient notice immediately.
    listeners[0]?.(
      makeSystemSnapshot({
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            trackKey: "qq::1",
            title: "一样的月光",
            artist: "徐佳莹",
            playbackStatus: "paused",
            isPlaying: false,
            positionSeconds: 18,
            durationSeconds: 240,
            hasTimeline: true,
            capturedAt: Date.now(),
          },
          control: { target: "system" },
        },
      }),
    );
    expect(controller.actionError.value).toBe("");
    controller.dispose();
  });

  it("anchors extrapolated SMTC position to capturedAt rather than stale timelineUpdatedAt", () => {
    const snap = readCornerLiveSnapshot(
      makeSystemSnapshot({
        music: {
          systemMedia: {
            ok: true,
            fresh: true,
            trackKey: "qq::stale-last-updated",
            title: "搁浅",
            artist: "周杰伦",
            playbackStatus: "playing",
            isPlaying: true,
            positionSeconds: 120,
            durationSeconds: 240,
            timelineUpdatedAt: 10000,
            capturedAt: 130000,
            hasTimeline: true,
          },
        },
      }),
      130000,
    );
    expect(snap.music.anchorAtMs).toBe(130000);
    // 2 seconds later must advance to 122s, NOT double-count the 120s gap since timelineUpdatedAt.
    expect(estimateDisplayPosition(snap.music, 132000)).toBeCloseTo(122, 3);
  });
});
