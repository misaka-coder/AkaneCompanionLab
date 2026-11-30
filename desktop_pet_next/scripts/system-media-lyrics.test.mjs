import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test, { after } from "node:test";
import { loadPetRuntime } from "./pet-runtime-harness.mjs";

const runtime = await loadPetRuntime();
const { createChatController } = await runtime.load("/src/pet/chat.js");
const { createLifecycle } = await runtime.load("/src/pet/lifecycle.js");
const { createMusicSnapshotController } = await runtime.load("/src/pet/music/snapshot.js");
const { createSettingsController } = await runtime.load("/src/pet/settings.js");
const { createSystemMediaController } = await runtime.load("/src/pet/system-media.js");
const { SETTINGS_SNAPSHOT_EVENT, SETTINGS_MUSIC_PROGRESS_EVENT } = await runtime.load("/src/shared/settings-events.js");
after(() => runtime.close());

// Exercise the Python service's real public response, rather than a second
// hand-written fixture that could repeat the timestamp contract mismatch.
const repo = fileURLToPath(new URL("../../", import.meta.url));
const python = fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url));
const generated = spawnSync(python, ["-c", `
import json
from companion_v01.music.lyrics.service import OnlineLyricsService
service = OnlineLyricsService(base_dir=None, search_func=lambda *_: "[00:02.50]First test line\\n[00:05.00]Second test line")
print(json.dumps(service.resolve_lyrics(profile_user_id="fixture", payload={"trackKey":"track-a", "title":"Test song", "artist":"Test artist"})))
`], { cwd: repo, encoding: "utf8" });
assert.equal(generated.status, 0, generated.stderr);
const serviceResult = JSON.parse(generated.stdout);

function fixture(result = serviceResult, options = {}) {
  const state = { sessionId: "fixture", profileUserId: "fixture" };
  const scope = { capture: () => state.sessionId, isCurrent: value => value === state.sessionId };
  const lifecycle = createLifecycle(globalThis);
  let media = {
    ok: true,
    status: "ready",
    trackKey: "track-a",
    title: "Test song",
    artist: "Test artist",
    album: "Test album",
    sourceApp: "QQMusic.exe",
    playbackStatus: "playing",
    isPlaying: true,
    mediaType: "music",
    positionSeconds: 3,
    durationSeconds: 20,
    timelineUpdatedAt: Date.now(),
    capturedAt: Date.now(),
    hasCover: Boolean(options.hasCover),
    coverKey: options.coverKey || ""
  };
  const lyricsCalls = [];
  const coverCalls = [];
  const events = [];
  const platform = {
    isTauriRuntime: true,
    window: globalThis,
    tauriCall: async (command, payload) => {
      if (command === "get_current_system_media") return media;
      if (command === "get_system_media_cover") {
        coverCalls.push(payload);
        if (options.coverHandler) return options.coverHandler(payload);
        return {
          ok: true,
          status: "ready",
          reason: "",
          trackKey: payload?.expectedTrackKey || media.trackKey,
          coverKey: "smtc:deadbeef",
          mimeType: "image/png",
          dataUrl: "data:image/png;base64,iVBORw0KGgo=",
          bytes: 8,
          cached: false
        };
      }
      throw new Error(`unexpected tauriCall: ${command}`);
    },
    backendFetch: async (_url, init) => {
      const body = init?.body ? JSON.parse(init.body) : {};
      lyricsCalls.push(body);
      const payload = typeof result === "function" ? await result(body) : result;
      return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
    }
  };
  const settings = {
    scheduleMusicSnapshot: () => events.push("music-snapshot"),
    scheduleMusicProgress: () => events.push("music-progress")
  };
  const system = createSystemMediaController({
    state,
    resourceState: { health: "online" },
    els: {},
    platform,
    lifecycle,
    scope,
    persistence: { getProfileUserId: () => state.profileUserId },
    backend: { buildBackendEndpointUrl: () => "/lyrics" },
    settings,
    panel: { schedulePanelStateSync() {}, recordRecentTrack() {} },
    music: { musicPlaying: false, scheduleMusicEmotionRestore() {}, setMusicEmotion() {} }
  });
  const music = createMusicSnapshotController({
    state,
    els: { musicPlayer: {} },
    systemMedia: system,
    playback: {
      musicTrack: null,
      musicQueue: [],
      musicQueueIndex: -1,
      musicPlaying: false,
      musicPaused: false,
      musicPlaybackLoading: false,
      getPreviousMusicTrack: () => null,
      getNextMusicTrack: () => null,
      getMusicQueueLabel: () => "",
      hasPreviousMusicTrack: () => false,
      hasNextMusicTrack: () => false,
      getMusicDisplayName: () => ""
    },
    workspace: { workspaceMusicRecommendations: [], workspaceAudioCatalog: [], musicLoading: false },
    controls: { buildActiveMediaControlSnapshot: () => ({ target: "system" }) },
    timeline: { readMusicTimelineTrack: t => t }
  });
  return {
    state,
    scope,
    lifecycle,
    platform,
    system,
    music,
    lyricsCalls,
    coverCalls,
    events,
    setMedia(patch) { media = { ...media, ...patch }; }
  };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

test("online lyrics survive normalization (including endSeconds and full segments) and reach the real chat request", async (t) => {
  const f = fixture();
  t.after(() => f.lifecycle.dispose());
  await f.system.refreshSystemMediaSnapshot();
  await f.system.hydrateSystemMediaLyricsForTurn("歌词", { waitForLyricsHydration: true });
  assert.equal(f.system.systemMediaLyrics.segments.length, 2);
  assert.equal(f.system.systemMediaLyrics.segments[0].endSeconds, 5);
  const summarized = f.system.summarizeSystemMediaLyrics();
  assert.equal(summarized.ok, true);
  assert.equal(summarized.hasLyrics, true);
  assert.equal(summarized.segments.length, 2);
  assert.equal(summarized.segments[0].endSeconds, 5);
  assert.equal(f.system.buildSystemMediaLyricSnapshot(3).text, "First test line");
  assert.equal(f.system.buildSystemMediaLyricSnapshot(6).text, "Second test line");
  assert.equal(f.system.buildSystemMediaLyricSnapshot(0).nextText, "First test line");

  const requests = [];
  const chat = createChatController({ ...f, resourceState: {}, els: {}, systemMedia: f.system,
    music: f.music, platform: { ...f.platform, backendFetch: async (_url, init) => {
      requests.push(JSON.parse(init.body));
      return new Response("", { status: 200 });
    } },
    persistence: { getProfileUserId: () => f.state.profileUserId },
    perception: { latestDesktopScreenFramesForThink: async () => [] },
    character: { getCurrentCharacterPackId: () => "fixture", buildCurrentVisual: () => ({}) },
    bubble: { buildClientCapabilities: () => ["audio_playback"] },
    backend: { buildBackendEndpointUrl: () => "/think", async *readNdjsonEvents() {} },
    care: { buildDesktopCareContext: () => null, getCareFeatureStatus: () => ({ enabled: false }) } });
  const stream = chat.sendThinkStream("当前歌词是什么", chat.beginTurn("message"));
  await stream.next();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].desktop_activity.lyric_current, "First test line");
  assert.equal(requests[0].desktop_activity.lyric_next, "Second test line");
  assert.equal(requests[0].desktop_activity.lyric_line_count, 2);
});

test("an unavailable provider retains its failure without invented lyrics", async (t) => {
  const f = fixture({ ok: false, status: "unavailable", reason: "lyrics_provider_failed", trackKey: "track-a", segments: [] });
  t.after(() => f.lifecycle.dispose());
  await f.system.refreshSystemMediaSnapshot();
  await f.system.hydrateSystemMediaLyricsForTurn("歌词", { waitForLyricsHydration: true });
  const activity = f.music.buildDesktopMusicActivity();
  assert.equal(activity.lyric_current, "");
  assert.equal(activity.lyric_status, "unavailable");
  assert.equal(activity.lyric_reason, "lyrics_provider_failed");
});

test("rapid track switch discards stale lyrics and stale cover results without cross-talk", async (t) => {
  const lyricsA = deferred();
  const coverA = deferred();
  const f = fixture(
    (body) => {
      if (body.trackKey === "track-a") return lyricsA.promise;
      return {
        ok: true,
        status: "ready",
        trackKey: "track-b",
        source: "syncedlyrics",
        segments: [
          { start: 1, end: 4, text: "Track B line 1", time_seconds: 1 },
          { start: 4, end: 8, text: "Track B line 2", time_seconds: 4 }
        ]
      };
    },
    {
      hasCover: true,
      coverHandler: (payload) => {
        if (payload.expectedTrackKey === "track-a") return coverA.promise;
        return {
          ok: true,
          status: "ready",
          trackKey: "track-b",
          coverKey: "smtc:bbbbbbbb",
          mimeType: "image/jpeg",
          dataUrl: "data:image/jpeg;base64,/9j/4AAQ",
          bytes: 6,
          cached: false
        };
      }
    }
  );
  t.after(() => f.lifecycle.dispose());

  // Track A starts slow lyrics + cover fetch.
  await f.system.refreshSystemMediaSnapshot();
  assert.equal(f.lyricsCalls.length, 1);
  assert.equal(f.coverCalls.length, 1);

  // Immediately switch to Track B before Track A resolves.
  f.setMedia({ trackKey: "track-b", title: "Song B", artist: "Artist B", positionSeconds: 2, capturedAt: Date.now(), hasCover: true });
  await f.system.refreshSystemMediaSnapshot();
  await Promise.resolve();
  await Promise.resolve();

  // Now resolve stale Track A responses late.
  lyricsA.resolve({
    ok: true,
    status: "ready",
    trackKey: "track-a",
    source: "syncedlyrics",
    segments: [{ start: 0, end: 5, text: "Stale Track A", time_seconds: 0 }]
  });
  coverA.resolve({
    ok: true,
    status: "ready",
    trackKey: "track-a",
    coverKey: "smtc:aaaaaaaa",
    mimeType: "image/png",
    dataUrl: "data:image/png;base64,AAAA",
    bytes: 4,
    cached: false
  });
  await new Promise(resolve => setTimeout(resolve, 10));

  const snapshot = f.music.buildMusicSnapshot();
  assert.equal(snapshot.systemMedia.trackKey, "track-b");
  assert.equal(snapshot.systemLyrics.trackKey, "track-b");
  assert.equal(snapshot.systemLyrics.segments[0].text, "Track B line 1");
  assert.equal(snapshot.systemCover.trackKey, "track-b");
  assert.equal(snapshot.systemCover.coverKey, "smtc:bbbbbbbb");
  assert.equal(snapshot.systemCover.dataUrl, "data:image/jpeg;base64,/9j/4AAQ");
});

test("progress ticks emit lightweight updates without re-fetching cover or resending full snapshots", async (t) => {
  const f = fixture(serviceResult, { hasCover: true });
  t.after(() => f.lifecycle.dispose());
  await f.system.refreshSystemMediaSnapshot();
  await new Promise(resolve => setTimeout(resolve, 10));

  assert.equal(f.coverCalls.length, 1);
  assert.equal(f.lyricsCalls.length, 1);
  const fullBefore = f.events.filter(e => e === "music-snapshot").length;

  // Simulate two playback progress ticks on the same track.
  f.setMedia({ positionSeconds: 6.5, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  f.setMedia({ positionSeconds: 10.2, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();

  assert.equal(f.coverCalls.length, 1);
  assert.equal(f.lyricsCalls.length, 1);
  assert.equal(f.events.filter(e => e === "music-snapshot").length, fullBefore);
  assert.equal(f.events.filter(e => e === "music-progress").length, 2);

  const progress = f.music.buildMusicProgressSnapshot();
  assert.equal(progress.system.trackKey, "track-a");
  assert.equal(progress.system.hasTimeline, true);
  assert.equal("segments" in progress.system, false);
  assert.equal("dataUrl" in progress.system, false);
  assert.ok(progress.system.lyricsRevision > 0);
  assert.ok(progress.system.coverRevision > 0);

  // Full snapshot (used on init/reconnect) restores full lyrics and cover cleanly.
  const full = f.music.buildMusicSnapshot();
  assert.equal(full.systemLyrics.segments.length, 2);
  assert.equal(full.systemCover.ok, true);
  assert.ok(full.systemCover.dataUrl.startsWith("data:image/png;base64,"));

  // Switching away and back hits in-memory cover cache without calling Rust again.
  f.setMedia({ trackKey: "track-b", title: "Other", hasCover: false, positionSeconds: 1, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  assert.equal(f.music.buildMusicSnapshot().systemCover.ok, false);
  f.setMedia({ trackKey: "track-a", title: "Test song", hasCover: true, positionSeconds: 4, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  assert.equal(f.coverCalls.length, 1);
  assert.equal(f.music.buildMusicSnapshot().systemCover.cached, true);
});

test("missing timeline keeps full lyrics readable without fabricating active position", async (t) => {
  const f = fixture(serviceResult);
  t.after(() => f.lifecycle.dispose());
  f.setMedia({ positionSeconds: 0, durationSeconds: null, timelineUpdatedAt: 0, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  await new Promise(resolve => setTimeout(resolve, 10));

  const snapshot = f.music.buildMusicSnapshot();
  assert.equal(snapshot.systemMedia.hasTimeline, false);
  assert.equal(snapshot.systemMedia.positionSeconds, null);
  assert.equal(snapshot.systemLyrics.ok, true);
  assert.equal(snapshot.systemLyrics.segments.length, 2);
  assert.equal(snapshot.systemLyrics.index, -1);
  assert.equal(snapshot.systemLyrics.current, "");
});

test("forceRefresh queries backend with forceRefresh=true and preserves prior ready lyrics on transient failure", async (t) => {
  let attempt = 0;
  const f = fixture((body) => {
    attempt += 1;
    if (attempt === 1) return serviceResult;
    if (attempt === 2) return { ok: false, status: "unavailable", reason: "network_down", trackKey: body.trackKey, segments: [] };
    return {
      ok: true,
      status: "ready",
      trackKey: body.trackKey,
      source: "syncedlyrics",
      segments: [
        { start: 1, end: 3, text: "Refreshed line 1", time_seconds: 1 },
        { start: 3, end: 6, text: "Refreshed line 2", time_seconds: 3 }
      ]
    };
  });
  t.after(() => f.lifecycle.dispose());

  await f.system.refreshSystemMediaSnapshot();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(f.system.summarizeSystemMediaLyrics().segments[0].text, "First test line");

  const failedRefresh = await f.system.refreshSystemMediaLyrics({ forceRefresh: true });
  assert.equal(failedRefresh.ok, false);
  assert.equal(f.lyricsCalls[1].forceRefresh, true);
  // Existing ready lyrics must stay intact after a transient refresh failure.
  assert.equal(f.system.summarizeSystemMediaLyrics().segments[0].text, "First test line");

  const okRefresh = await f.system.refreshSystemMediaLyrics({ forceRefresh: true });
  assert.equal(okRefresh.ok, true);
  assert.equal(f.system.summarizeSystemMediaLyrics().segments[0].text, "Refreshed line 1");
});

test("settings bridge separates lightweight progress from full reconnect snapshots and handles music commands", async (t) => {
  const f = fixture(serviceResult, { hasCover: true });
  t.after(() => f.lifecycle.dispose());
  await f.system.refreshSystemMediaSnapshot();
  await new Promise(resolve => setTimeout(resolve, 10));

  const emitted = [];
  const state = {
    sessionId: "fixture",
    backendUrl: "http://127.0.0.1:12001",
    backendMode: "local",
    activeCharacterPackId: "cecilia",
    petScale: 1,
    alwaysOnTop: true,
    voiceEnabled: false,
    voiceInputEnabled: true,
    voiceVolume: 0.8,
    musicVolume: 0.55,
    screenVisionEnabled: false,
    proactiveWakeEnabled: false,
    proactiveWakeIntervalSec: 120,
    hitTestEnabled: true,
    hitboxOverlay: false,
    musicPlayMode: "顺序播放"
  };
  let appliedMusicVolume = state.musicVolume;
  const settings = createSettingsController({
    state,
    resourceState: {
      health: "online",
      healthMessage: "ok",
      healthEndpoint: "/health",
      contractVersion: "1",
      contractSource: "live",
      capabilities: [],
      endpoints: {},
      tts: {},
      asr: {},
      source: "live",
      manifest: {},
      loadedAt: 0
    },
    els: {
      status: { textContent: "" },
      bubble: { classList: { contains: () => false } },
      stage: { classList: { contains: () => false } }
    },
    visualRenderer: { getStatus: () => ({ mode: "2d" }) },
    platform: {
      isTauriRuntime: true,
      emitTo: async (target, event, payload) => { emitted.push({ target, event, payload }); },
      emit: async (event, payload) => { emitted.push({ target: "broadcast", event, payload }); },
      listen: async () => () => {}
    },
    lifecycle: f.lifecycle,
    status: { runtimeMode: "idle", getRuntimeStatus: () => ({ text: "", mode: "idle" }), setRuntimeStatus() {}, setStatus() {} },
    backend: {
      backendRetryTimer: 0,
      getBackendMeta: () => ({}),
      getBackendCapabilities: () => ({}),
      buildBackendStatusSnapshot: () => ({})
    },
    character: {
      getCharacterPacks: () => [],
      getCurrentCharacterPack: () => null,
      getCurrentCharacterPackId: () => "cecilia",
      getActiveOutfit: () => ({ id: "default", name: "默认" }),
      getActiveEmotions: () => [],
      buildResourceIssues: () => ({ missingRequired: [], missingRecommended: [] }),
      getCharacterRuntimeKey: () => "cecilia",
      buildCharacterRuntimeSnapshot: () => [],
      getManifestDefaultOutfit: () => "default",
      getManifestDefaultEmotion: () => "neutral",
      getAvailableOutfits: () => [],
      serializeOutfit: item => item,
      serializeEmotion: item => item,
      buildCurrentExpressionSnapshot: () => ({})
    },
    window: { getWindowBoundsSnapshot: () => ({}) },
    voice: {
      voiceInputState: "idle",
      realtimeVoiceTurn: null,
      realtimeVoiceCall: null,
      hasRealtimeVoiceCallPlayback: () => false,
      hasRealtimeVoiceCallCommittedTurn: () => false,
      hasRealtimeVoiceCallFallbackPending: () => false,
      getVoiceStatusSnapshot: () => ({}),
      getVoiceInputStatusSnapshot: () => ({})
    },
    tts: {
      ttsActive: false,
      ttsQueue: [],
      hasLocalTtsPlayback: () => false
    },
    music: {
      musicPlaying: false,
      musicPaused: false,
      buildMusicSnapshot: () => f.music.buildMusicSnapshot(),
      buildMusicProgressSnapshot: () => f.music.buildMusicProgressSnapshot(),
      setMusicVolume: (val) => { state.musicVolume = Number(val); appliedMusicVolume = state.musicVolume; },
      setMusicPlayMode: (val) => { state.musicPlayMode = val; },
      refreshLocalLyrics: async () => ({ ok: false, status: "empty" })
    },
    systemMedia: f.system,
    care: {
      isCareRuntimeActive: () => false,
      getCareFeatureStatus: () => ({ enabled: false })
    },
    attachments: {
      pendingAttachments: {
        list: () => [],
        token: () => "",
        importing: () => 0
      }
    },
    perception: {
      screenVisionStatus: "off",
      screenVisionError: "",
      screenObservation: { snapshot: () => [], revision: 0 },
      screenObservationScope: () => "fixture",
      proactiveWakeRunning: false,
      proactivePreparation: { status: "idle", error: "" },
      proactiveWakeLastAt: 0,
      proactiveWakeStatus: "idle"
    },
    chat: { sending: false },
    bubble: { bubbleKind: "", replyDisplayActive: false },
    workspace: {},
    panel: {}
  });

  // 1. Lightweight progress pulse carries timing/revisions only, no segments or base64 cover.
  await settings.broadcastMusicProgress();
  const progressEvent = emitted.find(e => e.target === "workbench" && e.event === SETTINGS_MUSIC_PROGRESS_EVENT);
  assert.ok(progressEvent);
  assert.equal(progressEvent.payload.system.trackKey, "track-a");
  assert.equal(progressEvent.payload.system.hasTimeline, true);
  assert.equal("segments" in progressEvent.payload.system, false);
  assert.equal("dataUrl" in progressEvent.payload.system, false);

  // 2. Window reconnect via requestSnapshot restores full lyrics and cover payload.
  emitted.length = 0;
  const reconnectResult = await settings.handleSettingsCommand({ command: "requestSnapshot", operationId: "op-reconnect" });
  assert.equal(reconnectResult?.ok, true, JSON.stringify(reconnectResult));
  const fullEvent = emitted.find(e => e.target === "workbench" && e.event === SETTINGS_SNAPSHOT_EVENT);
  assert.ok(fullEvent);
  assert.equal(fullEvent.payload.state.musicVolume, 0.55);
  assert.equal("musicVolumeNormalization" in fullEvent.payload.state, false);
  assert.equal(fullEvent.payload.music.systemLyrics.segments.length, 2);
  assert.equal(fullEvent.payload.music.systemCover.ok, true);
  assert.ok(fullEvent.payload.music.systemCover.dataUrl.startsWith("data:image/png;base64,"));

  // 3. setMusicVolume updates musicVolume independently without touching voiceVolume.
  const volumeResult = await settings.handleSettingsCommand({ command: "setMusicVolume", value: 0.35, operationId: "op-vol" });
  assert.equal(volumeResult?.ok, true, JSON.stringify(volumeResult));
  assert.equal(appliedMusicVolume, 0.35);
  assert.equal(state.voiceVolume, 0.8);

  // 4. refreshSystemLyrics forwards forceRefresh=true and returns a result receipt.
  const callsBefore = f.lyricsCalls.length;
  const refreshResult = await settings.handleSettingsCommand({ command: "refreshSystemLyrics", forceRefresh: true, operationId: "op-lyrics" });
  assert.equal(refreshResult?.ok, true, JSON.stringify(refreshResult));
  assert.equal(f.lyricsCalls.length, callsBefore + 1);
  assert.equal(f.lyricsCalls.at(-1).forceRefresh, true);
  assert.equal(f.lyricsCalls.at(-1).durationSeconds, 20);
});

test("single-track repeat brief stopped or transient unavailable never leaves lyrics stuck at not-found", async (t) => {
  const f = fixture(serviceResult, { hasCover: true });
  t.after(() => f.lifecycle.dispose());

  // 1. Song plays and loads lyrics into memory cache.
  await f.system.refreshSystemMediaSnapshot();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(f.lyricsCalls.length, 1);
  assert.equal(f.system.summarizeSystemMediaLyrics().status, "ready");
  assert.equal(f.system.summarizeSystemMediaLyrics().segments.length, 2);

  // 2. Single-track repeat boundary: QQ Music briefly reports playbackStatus="stopped" on the SAME trackKey.
  f.setMedia({ playbackStatus: "stopped", isPlaying: false, positionSeconds: 0, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  const duringStop = f.system.summarizeSystemMediaLyrics();
  assert.equal(duringStop.ok, true);
  assert.equal(duringStop.status, "ready");
  assert.equal(duringStop.segments.length, 2);

  // 3. Playback resumes on the same trackKey: lyrics remain ready without re-fetching.
  f.setMedia({ playbackStatus: "playing", isPlaying: true, positionSeconds: 1.5, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  const afterLoop = f.system.summarizeSystemMediaLyrics();
  assert.equal(afterLoop.ok, true);
  assert.equal(afterLoop.status, "ready");
  assert.equal(afterLoop.segments.length, 2);
  assert.equal(f.lyricsCalls.length, 1);

  // 4. Even after a transient "closed" status clears active lyrics on the same trackKey,
  // returning to "playing" restores ready lyrics immediately from memory cache.
  const revBeforeClose = f.system.systemMediaLyricsRevision;
  f.setMedia({ playbackStatus: "closed", isPlaying: false, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  assert.equal(f.system.summarizeSystemMediaLyrics().ok, false);
  assert.equal(f.system.summarizeSystemMediaLyrics().status, "unavailable");

  f.setMedia({ playbackStatus: "playing", isPlaying: true, positionSeconds: 2.0, capturedAt: Date.now() });
  await f.system.refreshSystemMediaSnapshot();
  const restored = f.system.summarizeSystemMediaLyrics();
  assert.equal(restored.ok, true);
  assert.equal(restored.status, "ready");
  assert.equal(restored.segments.length, 2);
  assert.ok(f.system.systemMediaLyricsRevision > revBeforeClose + 1);
  assert.equal(f.lyricsCalls.length, 1);
});
