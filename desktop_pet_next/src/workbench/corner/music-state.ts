/**
 * Pure music & companion runtime projection + smooth timeline controller for
 * Her Corner ("她的角落").
 *
 * Source of truth lives in the pet window (`src/pet/music/` + `src/pet/settings.js`).
 * This module consumes two separate cross-window channels:
 *   1. Full snapshot (`SETTINGS_SNAPSHOT_EVENT`): track metadata, queue, full
 *      lyrics segments, SMTC album cover, volume/playMode, live companion state.
 *   2. Lightweight progress pulse (`SETTINGS_MUSIC_PROGRESS_EVENT`): playback
 *      anchor position, playing/paused flag, and revisions (no lyric/cover blobs).
 *
 * Honesty rules:
 *   - Never fabricate a moving timeline when `hasTimeline` is false (`displayPosition` stays `null`).
 *   - Never drift when paused (`displayPosition` stays pinned to anchor).
 *   - Request a throttled full snapshot resync whenever a lightweight pulse reports
 *     a newer track key, lyrics revision, or cover revision.
 */

import { computed, getCurrentScope, onScopeDispose, reactive, ref, watch, type Ref } from "vue";
import type { PetCommandOptions, PetCommandReceipt, PetDockState } from "../transport/api";

type UnknownRecord = Record<string, unknown>;

export const MUSIC_PLAY_MODES = ["顺序播放", "列表循环", "单曲循环", "随机播放"] as const;
export type MusicPlayMode = (typeof MUSIC_PLAY_MODES)[number];

export type ActiveMediaTarget = "system" | "local" | "none";

export interface RawLyricSegment {
  timeSeconds: number;
  endSeconds: number | null;
  text: string;
}

export interface LyricDisplayLine {
  key: string;
  timeSeconds: number;
  endSeconds: number | null;
  text: string;
  translation: string;
}

export interface MusicQueueTrack {
  sourceId: string;
  displayName: string;
  title: string;
  artist: string;
  durationSeconds: number;
  hasLyrics: boolean;
}

export interface MusicCoverProjection {
  ok: boolean;
  status: string;
  reason: string;
  trackKey: string;
  coverKey: string;
  mimeType: string;
  dataUrl: string;
  revision: number;
}

export interface MusicLyricsProjection {
  ok: boolean;
  status: string;
  reason: string;
  source: string;
  confidence: string;
  trackKey: string;
  lineCount: number;
  revision: number;
  lines: LyricDisplayLine[];
}

export interface LiveCompanionProjection {
  characterPackId: string;
  outfitId: string;
  expressionId: string;
  expressionName: string;
  motion: string;
  musicMotionActive: boolean;
  speaking: boolean;
  sending: boolean;
}

export interface ActiveMusicProjection {
  available: boolean;
  target: ActiveMediaTarget;
  trackKey: string;
  title: string;
  artist: string;
  album: string;
  sourceLabel: string;
  sourceApp: string;
  playing: boolean;
  paused: boolean;
  loading: boolean;
  controllable: boolean;
  canSeek: boolean;
  hasTimeline: boolean;
  anchorPositionSeconds: number | null;
  anchorAtMs: number;
  durationSeconds: number;
  playbackRate: number;
  cover: MusicCoverProjection;
  lyrics: MusicLyricsProjection;
  playMode: MusicPlayMode;
  musicVolume: number;
  queue: MusicQueueTrack[];
  queueIndex: number;
  hasPrevious: boolean;
  hasNext: boolean;
  /** Internal revisions tracked for pulse resync checks. */
  localTrackKey: string;
  localLyricsRevision: number;
  systemTrackKey: string;
  systemLyricsRevision: number;
  systemCoverRevision: number;
}

export interface CornerLiveSnapshot {
  available: boolean;
  receivedAt: number;
  music: ActiveMusicProjection;
  companion: LiveCompanionProjection;
}

export interface ProgressPulseMergeResult {
  music: ActiveMusicProjection;
  needsFullResync: boolean;
  resyncReasons: string[];
}

export interface CornerLivePort {
  subscribeSnapshot(callback: (snapshot: Record<string, unknown>) => void): Promise<() => void>;
  subscribeProgress?(callback: (pulse: Record<string, unknown>) => void): Promise<() => void>;
  command(command: string, value?: unknown, options?: PetCommandOptions): Promise<PetCommandReceipt>;
  getDockState?(): Promise<PetDockState>;
  setDocked?(docked: boolean): Promise<PetDockState>;
  subscribeDockState?(callback: (state: PetDockState) => void): Promise<() => void>;
}

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const str = (value: unknown): string => (typeof value === "string" ? value.trim() : "");
const num = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

const SOURCE_APP_LABELS: Record<string, string> = {
  "qqmusic.exe": "QQ 音乐",
  "cloudmusic.exe": "网易云音乐",
  "spotify.exe": "Spotify",
  "lx-music-desktop.exe": "洛雪音乐",
  "yesplaymusic.exe": "YesPlayMusic",
  "kugou.exe": "酷狗音乐",
  "kwmusic.exe": "酷我音乐",
  "foobar2000.exe": "foobar2000",
  "musicbee.exe": "MusicBee",
  "applemusic.exe": "Apple Music",
  "potplayermini64.exe": "PotPlayer",
  "potplayermini.exe": "PotPlayer",
  "aimp.exe": "AIMP",
  "chrome.exe": "Chrome",
  "msedge.exe": "Edge",
  "firefox.exe": "Firefox",
};

export function formatMediaSourceLabel(sourceApp: string, fallback = "系统媒体"): string {
  const clean = str(sourceApp);
  if (!clean) return fallback;
  const base = clean.split(/[\\/]/).pop() || clean;
  const lower = base.toLowerCase();
  if (SOURCE_APP_LABELS[lower]) return SOURCE_APP_LABELS[lower];
  return base.replace(/\.exe$/i, "") || fallback;
}

export function formatTimeSeconds(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "--:--";
  const whole = Math.floor(seconds);
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function normalizePlayMode(value: unknown): MusicPlayMode {
  const raw = str(value);
  return (MUSIC_PLAY_MODES as readonly string[]).includes(raw)
    ? (raw as MusicPlayMode)
    : "顺序播放";
}

export function nextPlayMode(current: MusicPlayMode): MusicPlayMode {
  const index = MUSIC_PLAY_MODES.indexOf(current);
  return MUSIC_PLAY_MODES[(index + 1) % MUSIC_PLAY_MODES.length];
}

/**
 * Group raw lyric segments into display lines.
 *
 * Bilingual LRC files commonly emit two consecutive entries at the exact same
 * (or within 0.15s) timestamp: original lyric first, translation second.
 * Grouping them preserves clean primary + secondary typography without mutating
 * single-language lines.
 */
export function groupLyricLines(rawSegments: unknown): LyricDisplayLine[] {
  if (!Array.isArray(rawSegments) || !rawSegments.length) return [];
  const parsed: RawLyricSegment[] = [];
  for (const item of rawSegments) {
    if (!isRecord(item)) continue;
    const text = str(item.text);
    if (!text) continue;
    const timeSeconds = Math.max(0, num(item.timeSeconds) ?? 0);
    const endRaw = num(item.endSeconds);
    const endSeconds = endRaw !== null && endRaw >= timeSeconds ? endRaw : null;
    parsed.push({ timeSeconds, endSeconds, text });
  }
  if (!parsed.length) return [];

  const grouped: LyricDisplayLine[] = [];
  for (let i = 0; i < parsed.length; i += 1) {
    const seg = parsed[i];
    const prev = grouped[grouped.length - 1];
    const sameTimestamp =
      prev !== undefined &&
      !prev.translation &&
      Math.abs(seg.timeSeconds - prev.timeSeconds) <= 0.15 &&
      seg.text !== prev.text;
    if (sameTimestamp) {
      prev.translation = seg.text;
      if (seg.endSeconds !== null && (prev.endSeconds === null || seg.endSeconds > prev.endSeconds)) {
        prev.endSeconds = seg.endSeconds;
      }
      continue;
    }
    grouped.push({
      key: `${Math.round(seg.timeSeconds * 100)}-${grouped.length}`,
      timeSeconds: seg.timeSeconds,
      endSeconds: seg.endSeconds,
      text: seg.text,
      translation: "",
    });
  }
  return grouped;
}

/**
 * Convert internal media/IPC error codes into concise user-facing Chinese text.
 * Returns an empty string for benign duplicate clicks that should stay silent.
 */
export function formatCornerActionError(reason: string, fallback: string): string {
  const normalized = str(reason);
  if (!normalized) return fallback;
  const key = normalized.toLowerCase();
  if (key === "operation_already_submitted" || key === "duplicate") {
    return "";
  }
  if (key === "media_state_not_confirmed" || key === "execution_unknown") {
    return "已发送指令，等待播放器响应…";
  }
  if (key === "pet_command_unreached" || key === "unreached" || key === "timeout") {
    return "桌宠窗口暂时忙线，请稍后再试。";
  }
  if (key === "no_active_media" || key === "no_active_session") {
    return "当前没有可控制的播放器。";
  }
  if (key === "session_rejected") {
    return "当前播放器暂不接受系统媒体控制。";
  }
  if (key === "desktop_runtime_required") {
    return "此操作仅在桌面端可用。";
  }
  if (key === "workbench_window_required") {
    return "请先打开书桌窗口再切换停泊。";
  }
  if (key === "main_window_missing") {
    return "桌宠主窗口暂未就绪。";
  }
  if (/^[a-z0-9_:-]+$/i.test(normalized)) {
    return fallback;
  }
  return normalized;
}

/**
 * Find the active lyric index for a verified playback position.
 * Returns -1 when there is no reliable timeline (`positionSeconds === null`)
 * or before the first lyric starts.
 */
export function findActiveLyricIndex(
  lines: readonly LyricDisplayLine[],
  positionSeconds: number | null,
): number {
  if (positionSeconds === null || !Number.isFinite(positionSeconds) || !lines.length) {
    return -1;
  }
  // Tiny 80ms lead keeps visual transitions crisp without rushing lyrics.
  const target = positionSeconds + 0.08;
  let active = -1;
  for (let i = 0; i < lines.length; i += 1) {
    if (lines[i].timeSeconds <= target) {
      active = i;
    } else {
      break;
    }
  }
  return active;
}

export function estimateDisplayPosition(
  music: Pick<
    ActiveMusicProjection,
    | "available"
    | "target"
    | "hasTimeline"
    | "playing"
    | "anchorPositionSeconds"
    | "anchorAtMs"
    | "durationSeconds"
    | "playbackRate"
  >,
  nowMs: number,
): number | null {
  if (!music.available || music.target === "none" || !music.hasTimeline) return null;
  if (music.anchorPositionSeconds === null || !Number.isFinite(music.anchorPositionSeconds)) {
    return null;
  }
  const base = Math.max(0, music.anchorPositionSeconds);
  const raw = music.playing
    ? base + Math.max(0, (nowMs - music.anchorAtMs) / 1000) * (music.playbackRate || 1)
    : base;
  if (music.durationSeconds > 0) {
    return Math.min(music.durationSeconds, Math.max(0, raw));
  }
  return Math.max(0, raw);
}

export function emptyCoverProjection(): MusicCoverProjection {
  return {
    ok: false,
    status: "empty",
    reason: "",
    trackKey: "",
    coverKey: "",
    mimeType: "",
    dataUrl: "",
    revision: 0,
  };
}

export function emptyLyricsProjection(): MusicLyricsProjection {
  return {
    ok: false,
    status: "idle",
    reason: "",
    source: "",
    confidence: "",
    trackKey: "",
    lineCount: 0,
    revision: 0,
    lines: [],
  };
}

export function emptyMusicProjection(): ActiveMusicProjection {
  return {
    available: false,
    target: "none",
    trackKey: "",
    title: "",
    artist: "",
    album: "",
    sourceLabel: "",
    sourceApp: "",
    playing: false,
    paused: false,
    loading: false,
    controllable: false,
    canSeek: false,
    hasTimeline: false,
    anchorPositionSeconds: null,
    anchorAtMs: 0,
    durationSeconds: 0,
    playbackRate: 1,
    cover: emptyCoverProjection(),
    lyrics: emptyLyricsProjection(),
    playMode: "顺序播放",
    musicVolume: 0.85,
    queue: [],
    queueIndex: -1,
    hasPrevious: false,
    hasNext: false,
    localTrackKey: "",
    localLyricsRevision: 0,
    systemTrackKey: "",
    systemLyricsRevision: 0,
    systemCoverRevision: 0,
  };
}

export function emptyCompanionProjection(): LiveCompanionProjection {
  return {
    characterPackId: "",
    outfitId: "",
    expressionId: "",
    expressionName: "",
    motion: "idle",
    musicMotionActive: false,
    speaking: false,
    sending: false,
  };
}

function readQueue(rawQueue: unknown): MusicQueueTrack[] {
  if (!Array.isArray(rawQueue)) return [];
  const items: MusicQueueTrack[] = [];
  for (const entry of rawQueue) {
    if (!isRecord(entry)) continue;
    const sourceId = str(entry.sourceId || entry.id);
    const displayName = str(entry.displayName || entry.title || entry.fileName);
    if (!sourceId && !displayName) continue;
    items.push({
      sourceId: sourceId || displayName,
      displayName: displayName || sourceId,
      title: str(entry.title) || displayName || sourceId,
      artist: str(entry.artist),
      durationSeconds: Math.max(0, num(entry.durationSeconds) ?? 0),
      hasLyrics: entry.hasLyrics === true || (num(entry.lyricLineCount) ?? 0) > 0,
    });
  }
  return items;
}

function splitTitleArtist(displayName: string): { title: string; artist: string } {
  const clean = str(displayName);
  const parts = clean.split(/\s+-\s+/);
  if (parts.length >= 2) {
    return { title: parts[0].trim(), artist: parts.slice(1).join(" - ").trim() };
  }
  return { title: clean, artist: "" };
}

function readCover(raw: unknown): MusicCoverProjection {
  if (!isRecord(raw)) return emptyCoverProjection();
  const dataUrl = str(raw.dataUrl);
  const safeDataUrl = dataUrl.startsWith("data:image/") ? dataUrl : "";
  return {
    ok: raw.ok === true && Boolean(safeDataUrl),
    status: str(raw.status) || "empty",
    reason: str(raw.reason),
    trackKey: str(raw.trackKey),
    coverKey: str(raw.coverKey),
    mimeType: str(raw.mimeType),
    dataUrl: safeDataUrl,
    revision: Math.max(0, Math.floor(num(raw.revision) ?? 0)),
  };
}

function readLyrics(raw: unknown): MusicLyricsProjection {
  if (!isRecord(raw)) return emptyLyricsProjection();
  const lines = groupLyricLines(raw.segments);
  const ok = raw.ok === true && lines.length > 0;
  return {
    ok,
    status: str(raw.status) || (ok ? "ready" : "idle"),
    reason: str(raw.reason),
    source: str(raw.source),
    confidence: str(raw.confidence),
    trackKey: str(raw.trackKey),
    lineCount: lines.length || Math.max(0, Math.floor(num(raw.lineCount) ?? 0)),
    revision: Math.max(0, Math.floor(num(raw.revision) ?? 0)),
    lines,
  };
}

function resolveAnchorTimestamp(primaryMs: number, fallbackMs: number, nowMs: number): number {
  const candidate = primaryMs > 0 ? primaryMs : fallbackMs > 0 ? fallbackMs : nowMs;
  // Guard against wildly out-of-range timestamps (> 10 minutes ahead or > 6 hours old).
  if (candidate > nowMs + 600_000 || nowMs - candidate > 21_600_000) {
    return nowMs;
  }
  return candidate;
}

export function readCornerLiveSnapshot(raw: unknown, nowMs = Date.now()): CornerLiveSnapshot {
  if (!isRecord(raw) || !isRecord(raw.state)) {
    return {
      available: false,
      receivedAt: nowMs,
      music: emptyMusicProjection(),
      companion: emptyCompanionProjection(),
    };
  }

  const state = raw.state;
  const active = isRecord(raw.active) ? raw.active : {};
  const visual = isRecord(raw.visual) ? raw.visual : {};
  const idleAnimation = isRecord(visual.idleAnimation) ? visual.idleAnimation : {};
  const expression = isRecord(raw.currentExpression) ? raw.currentExpression : {};

  const companion: LiveCompanionProjection = {
    characterPackId: str(expression.characterPackId) || str(state.characterPackId),
    outfitId: str(expression.outfitId) || str(state.outfit),
    expressionId: str(expression.id) || str(state.currentEmotion),
    expressionName: str(expression.name) || str(expression.id) || str(state.currentEmotion),
    motion: str(visual.motion) || "idle",
    musicMotionActive: idleAnimation.music === true,
    speaking: active.speaking === true,
    sending: active.sending === true,
  };

  const musicRaw = isRecord(raw.music) ? raw.music : null;
  if (!musicRaw) {
    return {
      available: true,
      receivedAt: nowMs,
      music: { ...emptyMusicProjection(), available: true },
      companion,
    };
  }

  const control = isRecord(musicRaw.control) ? musicRaw.control : {};
  const sys = isRecord(musicRaw.systemMedia) ? musicRaw.systemMedia : {};
  const localTrack = isRecord(musicRaw.track) ? musicRaw.track : null;
  const localLyrics = readLyrics(musicRaw.localLyrics);
  const systemLyrics = readLyrics(musicRaw.systemLyrics);
  const systemCover = readCover(musicRaw.systemCover);
  const queue = readQueue(musicRaw.queue);
  const queueIndex = Math.floor(num(musicRaw.queueIndex) ?? -1);
  const playMode = normalizePlayMode(musicRaw.playMode ?? state.musicPlayMode);
  const rawMusicVolume = num(musicRaw.musicVolume ?? state.musicVolume);
  const musicVolume =
    rawMusicVolume === null ? 0.85 : Math.min(1, Math.max(0, rawMusicVolume));

  const localTrackKey = str(localTrack?.sourceId);
  const systemTrackKey = str(sys.trackKey);
  const rawControlTarget = str(control.target);

  let target: ActiveMediaTarget = "none";
  if (rawControlTarget === "system" || rawControlTarget === "local") {
    target = rawControlTarget;
  } else if (sys.ok === true && sys.fresh !== false && (str(sys.title) || systemTrackKey)) {
    target = "system";
  } else if (localTrack && (musicRaw.playing === true || musicRaw.paused === true || localTrackKey)) {
    target = "local";
  }

  if (target === "system") {
    const durationSeconds = Math.max(0, num(sys.durationSeconds) ?? 0);
    const hasTimeline = sys.hasTimeline === true;
    const rawPos = num(sys.positionSeconds);
    const anchorPositionSeconds = hasTimeline && rawPos !== null ? Math.max(0, rawPos) : null;
    const timelineUpdatedAt = num(sys.timelineUpdatedAt) ?? 0;
    const capturedAt = num(sys.capturedAt) ?? 0;
    const anchorTimestamp = Math.max(capturedAt, timelineUpdatedAt);
    const playing = sys.isPlaying === true;
    const playbackStatus = str(sys.playbackStatus).toLowerCase();
    const paused = !playing && (playbackStatus === "paused" || playbackStatus === "stopped");
    const coverMatches = systemCover.ok && (!systemTrackKey || systemCover.trackKey === systemTrackKey);
    const lyricsMatches = !systemTrackKey || !systemLyrics.trackKey || systemLyrics.trackKey === systemTrackKey;
    return {
      available: true,
      receivedAt: nowMs,
      companion,
      music: {
        available: true,
        target: "system",
        trackKey: systemTrackKey,
        title: str(sys.title) || "系统媒体",
        artist: str(sys.artist),
        album: str(sys.album),
        sourceLabel: formatMediaSourceLabel(str(sys.sourceApp)),
        sourceApp: str(sys.sourceApp),
        playing,
        paused,
        loading: false,
        controllable: sys.controllable !== false,
        canSeek: false,
        hasTimeline,
        anchorPositionSeconds,
        anchorAtMs: resolveAnchorTimestamp(anchorTimestamp, capturedAt || timelineUpdatedAt, nowMs),
        durationSeconds,
        playbackRate: Math.max(0.25, Math.min(4, num(sys.playbackRate) ?? 1)),
        cover: coverMatches ? systemCover : { ...emptyCoverProjection(), revision: systemCover.revision },
        lyrics: lyricsMatches ? systemLyrics : { ...emptyLyricsProjection(), revision: systemLyrics.revision },
        playMode,
        musicVolume,
        queue,
        queueIndex,
        hasPrevious: sys.controllable !== false,
        hasNext: sys.controllable !== false,
        localTrackKey,
        localLyricsRevision: localLyrics.revision,
        systemTrackKey,
        systemLyricsRevision: systemLyrics.revision,
        systemCoverRevision: systemCover.revision,
      },
    };
  }

  if (target === "local") {
    const displayName = str(musicRaw.displayName) || str(localTrack?.displayName) || "本地音频";
    const split = splitTitleArtist(displayName);
    const durationSeconds = Math.max(0, num(musicRaw.durationSeconds) ?? num(localTrack?.durationSeconds) ?? 0);
    const rawPos = num(musicRaw.progressSeconds);
    const hasTimeline = Boolean(localTrack && durationSeconds > 0);
    const capturedAt = num(musicRaw.capturedAt) ?? nowMs;
    return {
      available: true,
      receivedAt: nowMs,
      companion,
      music: {
        available: true,
        target: "local",
        trackKey: localTrackKey,
        title: str(localTrack?.title) || split.title || displayName,
        artist: str(localTrack?.artist) || split.artist,
        album: "",
        sourceLabel: "本地播放",
        sourceApp: "local",
        playing: musicRaw.playing === true,
        paused: musicRaw.paused === true,
        loading: musicRaw.loading === true,
        controllable: true,
        canSeek: hasTimeline,
        hasTimeline,
        anchorPositionSeconds: hasTimeline && rawPos !== null ? Math.max(0, rawPos) : null,
        anchorAtMs: resolveAnchorTimestamp(capturedAt, nowMs, nowMs),
        durationSeconds,
        playbackRate: 1,
        cover: emptyCoverProjection(),
        lyrics: localLyrics,
        playMode,
        musicVolume,
        queue,
        queueIndex,
        hasPrevious: musicRaw.hasPrevious === true || queue.length > 1,
        hasNext: musicRaw.hasNext === true || queue.length > 1,
        localTrackKey,
        localLyricsRevision: localLyrics.revision,
        systemTrackKey,
        systemLyricsRevision: systemLyrics.revision,
        systemCoverRevision: systemCover.revision,
      },
    };
  }

  return {
    available: true,
    receivedAt: nowMs,
    companion,
    music: {
      ...emptyMusicProjection(),
      available: true,
      playMode,
      musicVolume,
      queue,
      queueIndex,
      localTrackKey,
      localLyricsRevision: localLyrics.revision,
      systemTrackKey,
      systemLyricsRevision: systemLyrics.revision,
      systemCoverRevision: systemCover.revision,
    },
  };
}

/**
 * Merge a lightweight `SETTINGS_MUSIC_PROGRESS_EVENT` pulse into an existing
 * full projection without discarding cached lyrics or album cover.
 * Reports `needsFullResync` whenever track identity or revisions advanced.
 */
export function mergeMusicProgressPulse(
  current: ActiveMusicProjection,
  rawPulse: unknown,
  nowMs = Date.now(),
): ProgressPulseMergeResult {
  if (!isRecord(rawPulse)) {
    return { music: current, needsFullResync: false, resyncReasons: [] };
  }

  const reasons: string[] = [];
  const rawTarget = str(rawPulse.activeTarget);
  const pulseTarget: ActiveMediaTarget =
    rawTarget === "system" || rawTarget === "local" ? rawTarget : "none";
  const local = isRecord(rawPulse.local) ? rawPulse.local : null;
  const sys = isRecord(rawPulse.system) ? rawPulse.system : null;

  if (!current.available) {
    reasons.push("snapshot_missing");
  }
  if (pulseTarget !== current.target) {
    reasons.push("target_changed");
  }

  if (local) {
    const pulseLocalKey = str(local.trackKey);
    const pulseLocalLyricRev = Math.max(0, Math.floor(num(local.lyricsRevision) ?? 0));
    if (pulseLocalKey !== current.localTrackKey) reasons.push("local_track_changed");
    if (pulseLocalLyricRev > current.localLyricsRevision) reasons.push("local_lyrics_updated");
  }

  if (sys) {
    const pulseSysKey = str(sys.trackKey);
    const pulseSysLyricRev = Math.max(0, Math.floor(num(sys.lyricsRevision) ?? 0));
    const pulseSysCoverRev = Math.max(0, Math.floor(num(sys.coverRevision) ?? 0));
    if (pulseSysKey !== current.systemTrackKey) reasons.push("system_track_changed");
    if (pulseSysLyricRev > current.systemLyricsRevision) reasons.push("system_lyrics_updated");
    if (pulseSysCoverRev > current.systemCoverRevision) reasons.push("system_cover_updated");
  }

  let next = current;
  if (current.available && pulseTarget === current.target) {
    if (pulseTarget === "system" && sys && str(sys.trackKey) === current.systemTrackKey) {
      const hasTimeline = sys.hasTimeline === true;
      const rawPos = num(sys.positionSeconds);
      const durationSeconds = Math.max(0, num(sys.durationSeconds) ?? current.durationSeconds);
      const playing = sys.isPlaying === true;
      const playbackStatus = str(sys.playbackStatus).toLowerCase();
      const timelineUpdatedAt = num(sys.timelineUpdatedAt) ?? 0;
      const capturedAt = num(sys.capturedAt) ?? 0;
      const anchorTimestamp = Math.max(capturedAt, timelineUpdatedAt);
      next = {
        ...current,
        playing,
        paused: !playing && (playbackStatus === "paused" || playbackStatus === "stopped"),
        hasTimeline,
        anchorPositionSeconds: hasTimeline && rawPos !== null ? Math.max(0, rawPos) : null,
        anchorAtMs: resolveAnchorTimestamp(anchorTimestamp, capturedAt || timelineUpdatedAt, nowMs),
        durationSeconds,
        playbackRate: Math.max(0.25, Math.min(4, num(sys.playbackRate) ?? current.playbackRate)),
      };
    } else if (pulseTarget === "local" && local && str(local.trackKey) === current.localTrackKey) {
      const durationSeconds = Math.max(0, num(local.durationSeconds) ?? current.durationSeconds);
      const hasTimeline = local.hasTimeline === true && durationSeconds > 0;
      const rawPos = num(local.progressSeconds);
      const capturedAt = num(local.capturedAt) ?? nowMs;
      next = {
        ...current,
        playing: local.playing === true,
        paused: local.paused === true,
        loading: local.loading === true,
        canSeek: hasTimeline,
        hasTimeline,
        anchorPositionSeconds: hasTimeline && rawPos !== null ? Math.max(0, rawPos) : null,
        anchorAtMs: resolveAnchorTimestamp(capturedAt, nowMs, nowMs),
        durationSeconds,
        playbackRate: Math.max(0.25, Math.min(4, num(local.playbackRate) ?? 1)),
      };
    }
  }

  return {
    music: next,
    needsFullResync: reasons.length > 0,
    resyncReasons: reasons,
  };
}

export interface CornerLiveOptions {
  port?: CornerLivePort;
  initialSnapshot?: Record<string, unknown> | null;
  initialDocked?: boolean;
  now?: () => number;
  tickIntervalMs?: number;
  resyncMinGapMs?: number;
}

export function useCornerLive(options: CornerLiveOptions = {}) {
  const now = options.now ?? (() => Date.now());
  const tickIntervalMs = options.tickIntervalMs ?? 120;
  const resyncMinGapMs = options.resyncMinGapMs ?? 400;

  const initial = options.initialSnapshot
    ? readCornerLiveSnapshot(options.initialSnapshot, now())
    : {
        available: false,
        receivedAt: 0,
        music: emptyMusicProjection(),
        companion: emptyCompanionProjection(),
      };

  const snapshotAvailable = ref(initial.available);
  const music = ref<ActiveMusicProjection>(initial.music);
  const companion = ref<LiveCompanionProjection>(initial.companion);
  const clockMs = ref(now());

  const dockAvailable = ref(Boolean(options.port?.setDocked));
  const docked = ref(Boolean(options.initialDocked));
  const mainVisible = ref(!docked.value);
  const dockBusy = ref(false);
  const dockError = ref("");

  const actionBusy = reactive({
    transport: false,
    lyrics: false,
    queue: false,
  });
  const actionError = ref("");

  const displayPositionSeconds = computed(() =>
    estimateDisplayPosition(music.value, clockMs.value),
  );

  const progressRatio = computed(() => {
    const pos = displayPositionSeconds.value;
    const dur = music.value.durationSeconds;
    if (pos === null || dur <= 0) return null;
    return Math.min(1, Math.max(0, pos / dur));
  });

  const activeLyricIndex = computed(() =>
    findActiveLyricIndex(music.value.lyrics.lines, displayPositionSeconds.value),
  );

  let disposed = false;
  let unlistenSnapshot: (() => void) | undefined;
  let unlistenProgress: (() => void) | undefined;
  let unlistenDock: (() => void) | undefined;
  let tickTimer: ReturnType<typeof setInterval> | undefined;
  let actionErrorTimer: ReturnType<typeof setTimeout> | undefined;
  let dockErrorTimer: ReturnType<typeof setTimeout> | undefined;
  let lastResyncAt = 0;
  let lastLiveEventAt = initial.available ? now() : 0;
  let lastKeepaliveAt = 0;
  const SYSTEM_KEEPALIVE_STALE_MS = 4500;
  const FEEDBACK_AUTO_CLEAR_MS = 3500;

  function clearActionError() {
    if (actionErrorTimer) {
      clearTimeout(actionErrorTimer);
      actionErrorTimer = undefined;
    }
    actionError.value = "";
  }

  function setActionError(message: string, durationMs = FEEDBACK_AUTO_CLEAR_MS) {
    if (actionErrorTimer) {
      clearTimeout(actionErrorTimer);
      actionErrorTimer = undefined;
    }
    const clean = message.trim();
    actionError.value = clean;
    if (clean && durationMs > 0) {
      actionErrorTimer = setTimeout(() => {
        actionErrorTimer = undefined;
        actionError.value = "";
      }, durationMs);
    }
  }

  function setDockError(message: string, durationMs = FEEDBACK_AUTO_CLEAR_MS) {
    if (dockErrorTimer) {
      clearTimeout(dockErrorTimer);
      dockErrorTimer = undefined;
    }
    const clean = message.trim();
    dockError.value = clean;
    if (clean && durationMs > 0) {
      dockErrorTimer = setTimeout(() => {
        dockErrorTimer = undefined;
        dockError.value = "";
      }, durationMs);
    }
  }

  function syncTicker() {
    const shouldTick =
      !disposed &&
      music.value.available &&
      music.value.target !== "none" &&
      music.value.hasTimeline &&
      music.value.playing;
    if (shouldTick && !tickTimer) {
      clockMs.value = now();
      tickTimer = setInterval(() => {
        if (disposed) return;
        const currentNow = now();
        clockMs.value = currentNow;
        // When the pet main window is hidden (docked into Her Corner), WebView2 may
        // throttle background timers after several minutes. Keep SMTC fresh via an
        // IPC-backed snapshot check whenever pulses go silent during active playback.
        if (
          options.port &&
          music.value.target === "system" &&
          music.value.playing &&
          lastLiveEventAt > 0 &&
          currentNow - lastLiveEventAt >= SYSTEM_KEEPALIVE_STALE_MS &&
          currentNow - lastKeepaliveAt >= SYSTEM_KEEPALIVE_STALE_MS
        ) {
          lastKeepaliveAt = currentNow;
          requestSnapshot(false);
        }
      }, tickIntervalMs);
    } else if (!shouldTick && tickTimer) {
      clearInterval(tickTimer);
      tickTimer = undefined;
    }
  }

  function applyFullSnapshot(raw: Record<string, unknown>) {
    if (disposed) return;
    const t = now();
    const prevPlaying = music.value.playing;
    const prevTrackKey = music.value.trackKey;
    const parsed = readCornerLiveSnapshot(raw, t);
    snapshotAvailable.value = parsed.available;
    music.value = parsed.music;
    companion.value = parsed.companion;
    clockMs.value = t;
    lastLiveEventAt = t;
    if (
      actionError.value &&
      (parsed.music.playing !== prevPlaying || parsed.music.trackKey !== prevTrackKey)
    ) {
      clearActionError();
    }
    syncTicker();
  }

  function requestSnapshot(force = false) {
    if (disposed || !options.port) return;
    const t = now();
    if (!force && t - lastResyncAt < resyncMinGapMs) return;
    lastResyncAt = t;
    void options.port.command("requestSnapshot").catch(() => {});
  }

  function applyProgressPulse(raw: Record<string, unknown>) {
    if (disposed) return;
    const t = now();
    const prevPlaying = music.value.playing;
    const prevTrackKey = music.value.trackKey;
    const merged = mergeMusicProgressPulse(music.value, raw, t);
    music.value = merged.music;
    clockMs.value = t;
    lastLiveEventAt = t;
    if (
      actionError.value &&
      (merged.music.playing !== prevPlaying || merged.music.trackKey !== prevTrackKey)
    ) {
      clearActionError();
    }
    syncTicker();
    if (merged.needsFullResync) {
      requestSnapshot(false);
    }
  }

  function applyDockState(next: PetDockState) {
    if (disposed) return;
    docked.value = Boolean(next.docked);
    mainVisible.value = Boolean(next.mainVisible);
  }

  async function connect() {
    if (disposed || !options.port) return;
    dockAvailable.value = Boolean(options.port.setDocked);
    try {
      const stopSnap = await options.port.subscribeSnapshot(applyFullSnapshot);
      if (disposed) stopSnap();
      else unlistenSnapshot = stopSnap;
    } catch {
      // Snapshot channel unavailable; keep honest unavailable state.
    }
    if (options.port.subscribeProgress) {
      try {
        const stopProg = await options.port.subscribeProgress(applyProgressPulse);
        if (disposed) stopProg();
        else unlistenProgress = stopProg;
      } catch {
        // Optional lightweight pulse channel; full snapshots still work.
      }
    }
    if (options.port.subscribeDockState) {
      try {
        const stopDock = await options.port.subscribeDockState(applyDockState);
        if (disposed) stopDock();
        else unlistenDock = stopDock;
      } catch {
        // Dock event listener unavailable.
      }
    }
    if (options.port.getDockState) {
      try {
        const state = await options.port.getDockState();
        applyDockState(state);
      } catch {
        // Keep initial dock state when host cannot report it.
      }
    }
    requestSnapshot(true);
  }

  async function runCommand(
    command: string,
    value?: unknown,
    opts?: { bucket?: keyof typeof actionBusy; timeoutMs?: number; errorFallback?: string },
  ): Promise<boolean> {
    clearActionError();
    if (!options.port) {
      setActionError("当前未连接桌宠实时通道。");
      return false;
    }
    const bucket = opts?.bucket;
    if (bucket) {
      if (actionBusy[bucket]) return false;
      actionBusy[bucket] = true;
    }
    try {
      const receipt = await options.port.command(command, value, {
        timeoutMs: opts?.timeoutMs,
      });
      if (!receipt.ok) {
        const message = formatCornerActionError(
          receipt.reason || receipt.status,
          opts?.errorFallback || "操作未成功完成。",
        );
        if (message) setActionError(message);
        return false;
      }
      return true;
    } catch (error) {
      const raw = error instanceof Error ? error.message : String(error);
      const message = formatCornerActionError(raw, opts?.errorFallback || "操作未成功完成。");
      if (message) setActionError(message);
      return false;
    } finally {
      if (bucket) actionBusy[bucket] = false;
    }
  }

  async function setDocked(nextDocked: boolean): Promise<boolean> {
    setDockError("");
    if (!options.port?.setDocked) {
      setDockError("当前环境不支持切换桌宠停泊状态。");
      return false;
    }
    if (dockBusy.value) return false;
    dockBusy.value = true;
    try {
      const next = await options.port.setDocked(nextDocked);
      applyDockState(next);
      return true;
    } catch (error) {
      const raw = error instanceof Error ? error.message : String(error);
      setDockError(formatCornerActionError(raw, "未能切换桌宠停泊状态。"));
      return false;
    } finally {
      dockBusy.value = false;
    }
  }

  function toggleDock(): Promise<boolean> {
    return setDocked(!docked.value);
  }

  function togglePlay() {
    return runCommand("toggleActiveMusic", undefined, {
      bucket: "transport",
      timeoutMs: 4500,
      errorFallback: "播放切换未生效。",
    });
  }

  function previousTrack() {
    return runCommand("previousMusic", undefined, {
      bucket: "transport",
      timeoutMs: 4500,
      errorFallback: "无法切换到上一首。",
    });
  }

  function nextTrack() {
    return runCommand("nextMusic", undefined, {
      bucket: "transport",
      timeoutMs: 4500,
      errorFallback: "无法切换到下一首。",
    });
  }

  function seekTo(seconds: number) {
    if (!music.value.canSeek) return Promise.resolve(false);
    const clamped = Math.max(0, Math.min(music.value.durationSeconds || seconds, seconds));
    return runCommand("seekMusic", clamped, {
      errorFallback: "未能调整播放进度。",
    });
  }

  function setMusicVolume(volume: number) {
    const clamped = Math.min(1, Math.max(0, Number(volume)));
    if (!Number.isFinite(clamped)) return Promise.resolve(false);
    music.value = { ...music.value, musicVolume: clamped };
    return runCommand("setMusicVolume", clamped, {
      errorFallback: "音乐音量设置未生效。",
    });
  }

  function setPlayMode(mode: MusicPlayMode) {
    const normalized = normalizePlayMode(mode);
    return runCommand("setMusicPlayMode", normalized, {
      errorFallback: "播放模式切换未生效。",
    });
  }

  function cyclePlayMode() {
    return setPlayMode(nextPlayMode(music.value.playMode));
  }

  function playQueueTrack(sourceId: string) {
    return runCommand("playMusicTrack", sourceId, {
      bucket: "queue",
      timeoutMs: 6000,
      errorFallback: "未能播放所选曲目。",
    });
  }

  function removeQueueTrack(sourceId: string) {
    return runCommand("removeMusicTrack", sourceId, {
      bucket: "queue",
      errorFallback: "未能移除该曲目。",
    });
  }

  function clearQueue() {
    return runCommand("clearMusicQueue", undefined, {
      bucket: "queue",
      errorFallback: "未能清空队列。",
    });
  }

  function refreshLyrics() {
    if (music.value.target === "system") {
      return runCommand(
        "refreshSystemLyrics",
        { forceRefresh: true },
        { bucket: "lyrics", timeoutMs: 12000, errorFallback: "歌词刷新失败，请稍后重试。" },
      );
    }
    if (music.value.target === "local") {
      return runCommand("refreshLocalLyrics", undefined, {
        bucket: "lyrics",
        timeoutMs: 12000,
        errorFallback: "本地歌词刷新失败。",
      });
    }
    return Promise.resolve(false);
  }

  watch(
    () => [music.value.playing, music.value.hasTimeline, music.value.target],
    () => syncTicker(),
    { immediate: true },
  );

  function dispose() {
    if (disposed) return;
    disposed = true;
    if (tickTimer) {
      clearInterval(tickTimer);
      tickTimer = undefined;
    }
    if (actionErrorTimer) {
      clearTimeout(actionErrorTimer);
      actionErrorTimer = undefined;
    }
    if (dockErrorTimer) {
      clearTimeout(dockErrorTimer);
      dockErrorTimer = undefined;
    }
    unlistenSnapshot?.();
    unlistenProgress?.();
    unlistenDock?.();
    unlistenSnapshot = undefined;
    unlistenProgress = undefined;
    unlistenDock = undefined;
  }

  if (getCurrentScope()) onScopeDispose(dispose);

  return {
    snapshotAvailable: snapshotAvailable as Readonly<Ref<boolean>>,
    music: music as Readonly<Ref<ActiveMusicProjection>>,
    companion: companion as Readonly<Ref<LiveCompanionProjection>>,
    displayPositionSeconds,
    progressRatio,
    activeLyricIndex,
    dockAvailable: dockAvailable as Readonly<Ref<boolean>>,
    docked: docked as Readonly<Ref<boolean>>,
    mainVisible: mainVisible as Readonly<Ref<boolean>>,
    dockBusy: dockBusy as Readonly<Ref<boolean>>,
    dockError,
    actionBusy,
    actionError,
    connect,
    requestSnapshot,
    applyFullSnapshot,
    applyProgressPulse,
    setDocked,
    toggleDock,
    togglePlay,
    previousTrack,
    nextTrack,
    seekTo,
    setMusicVolume,
    setPlayMode,
    cyclePlayMode,
    playQueueTrack,
    removeQueueTrack,
    clearQueue,
    refreshLyrics,
    dispose,
  };
}
