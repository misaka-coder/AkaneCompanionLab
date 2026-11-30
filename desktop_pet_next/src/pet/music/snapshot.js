import { buildCurrentLyricSnapshot as buildCurrentLyricSnapshotHelper, dedupeMusicRecommendations, buildQueueMusicRecommendationsSnapshot as buildQueueMusicRecommendationsSnapshotHelper, summarizeMusicTrack, simpleHash } from '../../desktop-music-player.js';
import { MEDIA_CONTROL_TARGETS } from '../../media-control.js';
import { mediaKind, mediaPosition } from '../../media-awareness.js';

/** Builds music snapshots from owner interfaces without starting any work. */
export function createMusicSnapshotController({
  state, els, playback: musicPlaybackPort, workspace: musicWorkspacePort,
  controls: musicControlsPort, systemMedia: systemMediaPort, timeline: musicTimelinePort
}) {
  function buildCurrentLyricSnapshot(timeSeconds = Number(els.musicPlayer?.currentTime || 0)) {
    return buildCurrentLyricSnapshotHelper(musicTimelinePort.readMusicTimelineTrack(musicPlaybackPort.musicTrack), timeSeconds);
  }

  function buildLocalLyricsSnapshot(track) {
    const safeTrack = musicTimelinePort.readMusicTimelineTrack(track);
    if (!safeTrack) {
      return {
        ok: false,
        status: "empty",
        reason: "no_local_track",
        source: "",
        trackKey: "",
        fileName: "",
        lineCount: 0,
        revision: 0,
        segments: []
      };
    }
    const hasLocalLrc = Array.isArray(safeTrack.lyrics) && safeTrack.lyrics.length > 0;
    if (hasLocalLrc) {
      const segments = safeTrack.lyrics.map((line) => ({
        timeSeconds: Number(line.timeSeconds || 0),
        endSeconds: line.endSeconds ?? null,
        text: String(line.text || "")
      }));
      return {
        ok: true,
        status: "ready",
        reason: "",
        source: "local_lrc",
        trackKey: safeTrack.sourceId || "",
        fileName: safeTrack.lyricFileName || "",
        lineCount: segments.length,
        revision: Number(safeTrack.lyricsRevision || 1),
        segments
      };
    }
    const timelineLines = Array.isArray(safeTrack.timelineLyrics) ? safeTrack.timelineLyrics : [];
    const status = String(safeTrack.timelineStatus || "idle");
    const ok = status === "ready" && timelineLines.length > 0;
    const source = safeTrack.timelineQuality === "online"
      ? `online:${safeTrack.timelineSource || "syncedlyrics"}`
      : (safeTrack.timelineSource || (ok ? "backend_timeline" : ""));
    return {
      ok,
      status,
      reason: safeTrack.timelineError || "",
      source,
      trackKey: safeTrack.sourceId || "",
      fileName: "",
      lineCount: ok ? timelineLines.length : Number(safeTrack.timelineLyricLineCount || 0),
      revision: Number(safeTrack.lyricsRevision || 0),
      segments: ok
        ? timelineLines.map((line) => ({
            timeSeconds: Number(line.timeSeconds || 0),
            endSeconds: line.endSeconds ?? null,
            text: String(line.text || "")
          }))
        : []
    };
  }

  function buildQueueMusicRecommendationsSnapshot(limit = 3) {
    return buildQueueMusicRecommendationsSnapshotHelper(musicPlaybackPort.musicQueue, musicPlaybackPort.musicQueueIndex, Number(els.musicPlayer?.duration || 0), limit);
  }

  function buildMusicRecommendationsSnapshot(limit = 3) {
    return dedupeMusicRecommendations([
      ...buildQueueMusicRecommendationsSnapshot(limit),
      ...musicWorkspacePort.workspaceMusicRecommendations
    ]).slice(0, Math.max(0, limit));
  }

  function buildMusicSnapshot() {
    const previous = musicPlaybackPort.getPreviousMusicTrack();
    const next = musicPlaybackPort.getNextMusicTrack();
    const progress = Number(els.musicPlayer?.currentTime || 0);
    const duration = Number(els.musicPlayer?.duration || 0);
    const currentLyric = buildCurrentLyricSnapshot(progress);
    const activeTrack = musicTimelinePort.readMusicTimelineTrack(musicPlaybackPort.musicTrack);
    return {
      track: summarizeMusicTrack(activeTrack),
      queue: musicPlaybackPort.musicQueue.map(track => summarizeMusicTrack(musicTimelinePort.readMusicTimelineTrack(track))).filter(Boolean),
      queueIndex: musicPlaybackPort.musicQueueIndex,
      queueCount: musicPlaybackPort.musicQueue.length,
      queueLabel: musicPlaybackPort.getMusicQueueLabel(),
      playMode: state?.musicPlayMode || "顺序播放",
      musicVolume: Number.isFinite(Number(state?.musicVolume)) ? Number(state.musicVolume) : 0.85,
      hasPrevious: musicPlaybackPort.hasPreviousMusicTrack(),
      hasNext: musicPlaybackPort.hasNextMusicTrack(),
      previousDisplayName: previous?.displayName || "",
      nextDisplayName: next?.displayName || "",
      progressSeconds: Number.isFinite(progress) ? Math.max(0, progress) : 0,
      durationSeconds: Number.isFinite(duration) ? Math.max(0, duration) : 0,
      capturedAt: Date.now(),
      currentLyric,
      localLyrics: buildLocalLyricsSnapshot(activeTrack),
      playing: musicPlaybackPort.musicPlaying,
      paused: musicPlaybackPort.musicPaused,
      loading: musicWorkspacePort.musicLoading || musicPlaybackPort.musicPlaybackLoading,
      displayName: musicPlaybackPort.getMusicDisplayName(),
      systemMedia: systemMediaPort.summarizeSystemMedia(),
      systemLyrics: systemMediaPort.summarizeSystemMediaLyrics(),
      systemCover: typeof systemMediaPort.summarizeSystemMediaCover === "function"
        ? systemMediaPort.summarizeSystemMediaCover()
        : { ok: false, status: "empty", reason: "", trackKey: "", coverKey: "", mimeType: "", dataUrl: "", bytes: 0, cached: false, revision: 0 },
      recommendations: buildMusicRecommendationsSnapshot(),
      control: musicControlsPort.buildActiveMediaControlSnapshot()
    };
  }

  function buildMusicProgressSnapshot() {
    const now = Date.now();
    const progress = Number(els.musicPlayer?.currentTime || 0);
    const duration = Number(els.musicPlayer?.duration || 0);
    const safeProgress = Number.isFinite(progress) ? Math.max(0, progress) : 0;
    const safeDuration = Number.isFinite(duration) ? Math.max(0, duration) : 0;
    const activeTrack = musicTimelinePort.readMusicTimelineTrack(musicPlaybackPort.musicTrack);
    const currentLyric = buildCurrentLyricSnapshot(safeProgress);
    const systemSummary = systemMediaPort.summarizeSystemMedia() || {};
    const control = musicControlsPort.buildActiveMediaControlSnapshot();
    return {
      at: now,
      activeTarget: control?.target || "none",
      local: {
        trackKey: activeTrack?.sourceId || "",
        playing: musicPlaybackPort.musicPlaying,
        paused: musicPlaybackPort.musicPaused,
        loading: musicWorkspacePort.musicLoading || musicPlaybackPort.musicPlaybackLoading,
        progressSeconds: safeProgress,
        durationSeconds: safeDuration,
        hasTimeline: Boolean(activeTrack && safeDuration > 0),
        capturedAt: now,
        playbackRate: 1,
        lyricsRevision: Number(activeTrack?.lyricsRevision || (activeTrack?.lyrics?.length ? 1 : 0)),
        lyricIndex: currentLyric?.index ?? -1,
        lyricText: currentLyric?.text || ""
      },
      system: {
        ok: Boolean(systemSummary.ok),
        status: systemSummary.status || "unavailable",
        trackKey: systemSummary.trackKey || "",
        playbackStatus: systemSummary.playbackStatus || "unknown",
        isPlaying: Boolean(systemSummary.isPlaying),
        positionSeconds: systemSummary.positionSeconds ?? null,
        durationSeconds: Number(systemSummary.durationSeconds || 0),
        timelineUpdatedAt: Number(systemSummary.timelineUpdatedAt || 0),
        capturedAt: Number(systemSummary.capturedAt || 0),
        playbackRate: Number.isFinite(Number(systemSummary.playbackRate)) ? Number(systemSummary.playbackRate) : 1,
        hasTimeline: Boolean(systemSummary.hasTimeline),
        hasCover: Boolean(systemSummary.hasCover),
        coverKey: systemSummary.coverKey || "",
        lyricsRevision: Number(systemMediaPort.systemMediaLyricsRevision || 0),
        coverRevision: Number(systemMediaPort.systemMediaCoverRevision || 0)
      }
    };
  }

  function buildDesktopMusicActivity({ excludePaused = false } = {}) {
    const systemActivity = buildSystemMediaActivity();

    if (shouldUseSystemMediaActivity(systemActivity)) return excludePaused && systemActivity.status !== "running" ? null : systemActivity;
    return buildLocalMusicActivity({ excludePaused });
  }

  function buildLocalMusicActivity({ excludePaused = false } = {}) {
    const track = musicTimelinePort.readMusicTimelineTrack(musicPlaybackPort.musicTrack);
    if (excludePaused && !musicPlaybackPort.musicPlaying) return null;
    if (!track) return null;

    const currentTime = Number(els.musicPlayer?.currentTime || 0);
    const duration = Number(els.musicPlayer?.duration || 0);
    const currentLyric = buildCurrentLyricSnapshot(currentTime);
    const status = musicPlaybackPort.musicPlaying ? "running" : musicPlaybackPort.musicPaused ? "paused" : "stopped";
    const progressSeconds = Number.isFinite(currentTime) ? Math.max(0, currentTime) : 0;
    if (status === "stopped" && progressSeconds <= 0) return null;
    return {
      type: "audio_playback",
      title: musicPlaybackPort.getMusicDisplayName() || "未命名音乐",
      source_id: track.sourceId || "local_music_current",
      handle: "current",
      status,
      progress_seconds: progressSeconds,
      duration_seconds: Number.isFinite(duration) ? Math.max(0, duration) : 0,
      source_kind: "local_file",
      file_name: track.fileName,
      extension: track.extension,
      attachment_handle: track.backendAttachment?.handle || "",
      attachment_id: track.backendAttachment?.attachmentId || "",
      timeline_id: track.timeline?.timeline_id || "",
      timeline_status: track.timelineStatus || "",
      timeline_quality: track.timelineQuality || "",
      queue_count: musicPlaybackPort.musicQueue.length,
      queue_index: musicPlaybackPort.musicQueueIndex >= 0 ? musicPlaybackPort.musicQueueIndex + 1 : 0,
      previous_title: musicPlaybackPort.getPreviousMusicTrack()?.displayName || "",
      next_title: musicPlaybackPort.getNextMusicTrack()?.displayName || "",
      lyric_file_name: currentLyric?.fileName || "",
      lyric_line_count: currentLyric?.lineCount || 0,
      lyric_index: currentLyric?.index ?? -1,
      lyric_current: currentLyric?.text || "",
      lyric_previous: currentLyric?.previousText || "",
      lyric_next: currentLyric?.nextText || ""
    };
  }

  function shouldUseSystemMediaActivity(systemActivity) {
    return Boolean(systemActivity && musicControlsPort.buildActiveMediaControlSnapshot().target === MEDIA_CONTROL_TARGETS.system);
  }

  function buildSystemMediaActivity() {
    if (!systemMediaPort.isFreshSystemMedia(systemMediaPort.systemMedia)) return null;
    const titleParts = [systemMediaPort.systemMedia.title, systemMediaPort.systemMedia.artist].filter(Boolean);
    const title = titleParts.length ? titleParts.join(" - ") : "系统媒体";
    const kind = mediaKind(systemMediaPort.systemMedia);
    const position = mediaPosition(systemMediaPort.systemMedia);
    const currentLyric = kind === "music" ? systemMediaPort.buildSystemMediaLyricSnapshot(position) : null;
    const status = systemMediaPort.systemMedia.isPlaying
      ? "running"
      : systemMediaPort.systemMedia.playbackStatus === "paused"
        ? "paused"
        : "stopped";
    if (status === "stopped") return null;
    return {
      type: kind === "music" ? "audio_playback" : kind === "video" ? "video_playback" : "media_playback",
      media_kind: kind,
      captured_at: Date.now() / 1000,
      source_captured_at: systemMediaPort.systemMedia.capturedAt / 1000,
      timeline_updated_at: systemMediaPort.systemMedia.timelineUpdatedAt / 1000,
      title,
      source_id: `system_media:${systemMediaPort.systemMedia.trackKey || simpleHash(title)}`,
      handle: "system_media_current",
      status,
      progress_seconds: position,
      duration_seconds: systemMediaPort.safePositiveSeconds(systemMediaPort.systemMedia.durationSeconds),
      source_kind: "system_media",
      source_app: systemMediaPort.systemMedia.sourceApp || "",
      artist: systemMediaPort.systemMedia.artist || "",
      album: systemMediaPort.systemMedia.album || "",
      system_media: true,
      playback_status: systemMediaPort.systemMedia.playbackStatus || "unknown",
      ...(kind === "music" ? {
      lyric_file_name: currentLyric?.text ? currentLyric.source || "online" : "",
      lyric_line_count: currentLyric?.text ? currentLyric.lineCount || 0 : 0,
      lyric_index: currentLyric?.text ? currentLyric.index ?? -1 : -1,
      lyric_current: currentLyric?.text || "",
      lyric_previous: currentLyric?.previousText || "",
      lyric_next: currentLyric?.nextText || "",
      lyric_status: currentLyric?.status || systemMediaPort.systemMediaLyrics.status || "unavailable",
      lyric_reason: currentLyric?.reason || systemMediaPort.systemMediaLyrics.reason || "",
      lyric_confidence: currentLyric?.confidence || systemMediaPort.systemMediaLyrics.confidence || "",
      lyric_source: currentLyric?.source || systemMediaPort.systemMediaLyrics.source || ""
      } : {})
    };
  }

  return { buildMusicSnapshot, buildMusicProgressSnapshot, buildDesktopMusicActivity, buildLocalMusicActivity };
}
