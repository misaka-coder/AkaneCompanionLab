import { mediaPosition, mediaKind, hasReliableMediaTimeline } from "../media-awareness.js";
import { simpleHash, normalizeTimelineLyricSegments } from "../desktop-music-player.js";
import { readJsonResponse } from "../desktop-voice-session.js";
import { createMediaCommandQueue } from "../media-control.js";
import { SYSTEM_MEDIA_POLL_MS, SYSTEM_MEDIA_MAX_AGE_MS, SYSTEM_MEDIA_LYRICS_RETRY_MS, SYSTEM_MEDIA_LYRICS_TURN_WAIT_FOCUSED_MS, SYSTEM_MEDIA_LYRICS_TURN_WAIT_MS } from './constants.js';

/** Owns system-media behavior and its temporary runtime state. */
export function createSystemMediaController({
  state,
  resourceState,
  els,
  platform: platformPort,
  lifecycle,
  scope: runtimeScope,
  perception: perceptionPort,
  chat: chatPort,
  panel: panelPort,
  music: musicPort,
  settings: settingsPort,
  persistence: statePort,
  backend: backendPort,
  activity: activityPort,
  status: statusPort,
  bubble: bubblePort
}) {
  let systemMediaPollTimer = 0;

  let systemMediaReadPending = null;

  let systemMedia = emptySystemMediaSnapshot();

  let systemMediaLyrics = emptySystemMediaLyricsSnapshot();

  let systemMediaLyricsRevision = 0;

  let systemMediaLyricsSeq = 0;

  let systemMediaLyricsActiveSeq = 0;

  let systemMediaLyricsLastAttemptAt = 0;

  const systemMediaLyricsCache = new Map();

  const systemMediaLyricsRequests = new Map();

  let systemMediaCover = emptySystemMediaCoverSnapshot();

  let systemMediaCoverRevision = 0;

  let systemMediaCoverSeq = 0;

  let systemMediaCoverActiveSeq = 0;

  const systemMediaCoverCache = new Map();

  const systemMediaCoverRequests = new Map();

  const LYRICS_CACHE_MAX_ENTRIES = 40;
  const COVER_CACHE_MAX_ENTRIES = 12;
  const LYRICS_NEGATIVE_CACHE_TTL_MS = 300_000;
  const LYRICS_LOW_CONFIDENCE_CACHE_TTL_MS = 60_000;

  function scheduleSystemMediaPoll({ immediate = false } = {}) {
    lifecycle.clearTimeout(systemMediaPollTimer);
    systemMediaPollTimer = 0;
    if (!platformPort.isTauriRuntime) return;

    const delay = immediate ? 0 : SYSTEM_MEDIA_POLL_MS;
    systemMediaPollTimer = lifecycle.setTimeout(async () => {
      systemMediaPollTimer = 0;
      await refreshSystemMediaSnapshot();
      scheduleSystemMediaPoll();
    }, delay);
  }

  function refreshSystemMediaSnapshot() {
    if (!systemMediaReadPending) {
      systemMediaReadPending = readAndApplySystemMediaSnapshot().finally(() => { systemMediaReadPending = null; });
    }
    return systemMediaReadPending;
  }

  async function readAndApplySystemMediaSnapshot() {
    const requestScope = runtimeScope.capture();
    const previous = systemMedia;
    const snapshot = await platformPort.tauriCall("get_current_system_media", {}, { quiet: true });
    if (!runtimeScope.isCurrent(requestScope)) return null;
    systemMedia = normalizeSystemMediaSnapshot(snapshot);
    const trackChanged = systemMedia.trackKey !== previous.trackKey;
    const statusChanged =
      systemMedia.playbackStatus !== previous.playbackStatus ||
      systemMedia.status !== previous.status ||
      systemMedia.isPlaying !== previous.isPlaying;
    const coverChanged =
      systemMedia.hasCover !== previous.hasCover ||
      (Boolean(systemMedia.coverKey) && systemMedia.coverKey !== previous.coverKey);
    const progressChanged = Math.abs(safePositiveSeconds(systemMedia.positionSeconds) - safePositiveSeconds(previous.positionSeconds)) >= 1.2;
    const positionJumped = mediaPosition(previous) !== null && systemMedia.positionSeconds !== null
      && Math.abs(systemMedia.positionSeconds - mediaPosition(previous)) > 3;
    if (state.screenVisionEnabled && ["video", "browser_media"].includes(mediaKind(systemMedia))
        && (trackChanged || positionJumped)) {
      // A seek/switch invalidates the scene behind an in-flight proactive remark.
      if (perceptionPort.proactiveWakeRunning) chatPort.interruptReply({ announce: false });
      perceptionPort.clearScreenVisionWorkspace({ quiet: true });
      perceptionPort.scheduleScreenVisionCapture({ immediate: true });
    }
    if (trackChanged) {
      applySystemMediaLyricsForTrack(systemMedia);
      applySystemMediaCoverForTrack(systemMedia);
      if (previous.title && previous.trackKey && mediaKind(previous) === "music") {
        panelPort.recordRecentTrack(previous.title, previous.artist);
      }
    }
    const isMusicTrack = mediaKind(systemMedia) === "music";
    if (isFreshSystemMedia(systemMedia) && isMusicTrack) {
      void ensureSystemMediaLyrics(systemMedia);
    } else if (isControllableSystemMedia(systemMedia) && isMusicTrack) {
      // Transient "stopped" state on the same controllable music track (for example
      // at a single-track repeat boundary in QQ Music): preserve ready lyrics or
      // restore them from memory cache instead of clobbering status to "not-found".
      const trackKey = String(systemMedia.trackKey || "").trim();
      const cached = trackKey ? readLyricsCache(trackKey) : null;
      if (cached && cached.status === "ready") {
        syncSystemMediaLyricsFromCache(trackKey, cached, { scheduleSnapshot: true });
      }
    } else if (trackChanged || statusChanged) {
      systemMediaLyrics = emptySystemMediaLyricsSnapshot({
        trackKey: systemMedia.trackKey || "",
        status: "unavailable",
        reason: systemMedia.reason || "system_media_unavailable"
      });
      systemMediaLyricsRevision += 1;
    }
    if (isFreshSystemMedia(systemMedia) && systemMedia.hasCover) {
      if (trackChanged || coverChanged || systemMediaCover.status === "idle") {
        void ensureSystemMediaCover(systemMedia);
      }
    } else if (!systemMedia.ok || !systemMedia.hasCover) {
      if (systemMediaCover.ok || systemMediaCover.dataUrl || systemMediaCover.status !== "empty") {
        systemMediaCover = emptySystemMediaCoverSnapshot({
          trackKey: systemMedia.trackKey || "",
          status: "empty",
          reason: systemMedia.ok ? "no_thumbnail" : "no_active_track"
        });
        systemMediaCoverRevision += 1;
        settingsPort.scheduleMusicSnapshot(120);
      }
    }
    if (trackChanged || statusChanged) {
      if (isMusicEmotionSourceActive()) {
        musicPort.scheduleMusicEmotionRestore({ delayMs: 0 });
      } else if (!musicPort.musicPlaying) {
        musicPort.setMusicEmotion(false);
      }
    }
    if (trackChanged || statusChanged) {
      settingsPort.scheduleMusicSnapshot(120);
    } else if (systemMedia.ok && (progressChanged || positionJumped)) {
      if (typeof settingsPort.scheduleMusicProgress === "function") {
        settingsPort.scheduleMusicProgress(160);
      } else {
        settingsPort.scheduleMusicSnapshot(160);
      }
    }
    if (
      trackChanged ||
      statusChanged ||
      (systemMedia.ok && progressChanged)
    ) {
      panelPort.schedulePanelStateSync(200);
    }
  }

  function emptySystemMediaSnapshot() {
    return {
      ok: false,
      status: "unavailable",
      reason: "not-polled",
      capturedAt: 0,
      platform: "",
      trackKey: "",
      title: "",
      artist: "",
      album: "",
      sourceApp: "",
      playbackStatus: "unknown",
      isPlaying: false,
      mediaType: "unknown",
      playbackRate: 1,
      timelineUpdatedAt: 0,
      positionSeconds: null,
      durationSeconds: 0,
      hasTimeline: false,
      hasCover: false,
      coverKey: ""
    };
  }

  function emptySystemMediaCoverSnapshot(overrides = {}) {
    return {
      ok: false,
      status: "empty",
      reason: "",
      trackKey: "",
      coverKey: "",
      mimeType: "",
      dataUrl: "",
      bytes: 0,
      cached: false,
      updatedAt: 0,
      ...overrides
    };
  }

  function normalizeSystemMediaSnapshot(value) {
    if (!value || typeof value !== "object") return emptySystemMediaSnapshot();
    const title = cleanSystemMediaText(value.title, 120);
    const artist = cleanSystemMediaText(value.artist, 100);
    const album = cleanSystemMediaText(value.album, 120);
    const sourceApp = cleanSystemMediaText(value.sourceApp || value.source_app, 120);
    const playbackStatus = String(value.playbackStatus || value.playback_status || "unknown").trim().toLowerCase() || "unknown";
    const trackKey =
      cleanSystemMediaText(value.trackKey || value.track_key, 220) ||
      simpleHash(`${sourceApp}|${title}|${artist}|${album}`);
    const capturedAt = Number(value.capturedAt || value.captured_at || Date.now());
    const ok = Boolean(value.ok) && Boolean(title || artist) && !isOwnSystemMediaSource(sourceApp);
    const timelineUpdatedAt = Number(value.timelineUpdatedAt ?? value.timeline_updated_at ?? 0) || 0;
    const positionSeconds = value.positionSeconds == null && value.position_seconds == null
      ? null
      : safePositiveSeconds(value.positionSeconds ?? value.position_seconds);
    const durationSeconds = safePositiveSeconds(value.durationSeconds ?? value.duration_seconds);
    const hasTimeline = ok && hasReliableMediaTimeline({ positionSeconds, durationSeconds, timelineUpdatedAt });
    const hasCover = Boolean(ok && (value.hasCover ?? value.has_cover ?? false));
    const coverKey = hasCover ? cleanSystemMediaText(value.coverKey ?? value.cover_key, 120) : "";
    return {
      ok,
      status: String(value.status || "").trim().toLowerCase() || (value.ok ? "ready" : "unavailable"),
      reason: cleanSystemMediaText(value.reason, 180),
      capturedAt: Number.isFinite(capturedAt) ? capturedAt : Date.now(),
      platform: cleanSystemMediaText(value.platform, 40),
      trackKey,
      title,
      artist,
      album,
      sourceApp,
      playbackStatus,
      isPlaying: Boolean(value.isPlaying || value.is_playing || playbackStatus === "playing"),
      mediaType: mediaKind(value),
      playbackRate: Number.isFinite(Number(value.playbackRate)) && value.playbackRate != null ? Number(value.playbackRate) : 1,
      timelineUpdatedAt,
      positionSeconds,
      durationSeconds,
      hasTimeline,
      hasCover,
      coverKey
    };
  }

  function cleanSystemMediaText(value, limit = 120) {
    const text = String(value || "").replace(/\x00/g, " ").replace(/\s+/g, " ").trim();
    return limit > 0 && text.length > limit ? text.slice(0, limit) : text;
  }

  function safePositiveSeconds(value) {
    const seconds = Number(value);
    return Number.isFinite(seconds) ? Math.max(0, seconds) : 0;
  }

  function isOwnSystemMediaSource(sourceApp) {
    const source = String(sourceApp || "").toLowerCase();
    return source.includes("akane_desktop_pet_next") || source.includes("akane desktop pet");
  }

  function isFreshSystemMedia(snapshot = systemMedia) {
    if (!isControllableSystemMedia(snapshot)) return false;
    return snapshot.playbackStatus !== "stopped";
  }

  function isControllableSystemMedia(snapshot = systemMedia) {
    if (!snapshot?.ok || snapshot.status !== "ready") return false;
    if (!snapshot.title && !snapshot.artist) return false;
    if (snapshot.playbackStatus === "closed") return false;
    const capturedAt = Number(snapshot.capturedAt || 0);
    return capturedAt > 0 && Date.now() - capturedAt <= SYSTEM_MEDIA_MAX_AGE_MS;
  }

  function isMusicEmotionSourceActive() {
    return Boolean(musicPort.musicPlaying || (isFreshSystemMedia(systemMedia) && systemMedia.isPlaying && mediaKind(systemMedia) === "music"));
  }

  function summarizeSystemMedia(snapshot = systemMedia) {
    const coverKey = snapshot?.coverKey || (snapshot?.trackKey && systemMediaCover.trackKey === snapshot.trackKey ? systemMediaCover.coverKey : "");
    return {
      ok: Boolean(snapshot?.ok),
      status: snapshot?.status || "unavailable",
      reason: snapshot?.reason || "",
      capturedAt: Number(snapshot?.capturedAt || 0),
      platform: snapshot?.platform || "",
      trackKey: snapshot?.trackKey || "",
      title: snapshot?.title || "",
      artist: snapshot?.artist || "",
      album: snapshot?.album || "",
      sourceApp: snapshot?.sourceApp || "",
      playbackStatus: snapshot?.playbackStatus || "unknown",
      isPlaying: Boolean(snapshot?.isPlaying),
      mediaType: mediaKind(snapshot),
      positionSeconds: mediaPosition(snapshot),
      durationSeconds: safePositiveSeconds(snapshot?.durationSeconds),
      timelineUpdatedAt: Number(snapshot?.timelineUpdatedAt || 0),
      playbackRate: Number.isFinite(Number(snapshot?.playbackRate)) ? Number(snapshot.playbackRate) : 1,
      hasTimeline: Boolean(snapshot?.hasTimeline ?? hasReliableMediaTimeline(snapshot)),
      hasCover: Boolean(snapshot?.hasCover),
      coverKey: coverKey || "",
      fresh: isFreshSystemMedia(snapshot),
      controllable: isControllableSystemMedia(snapshot)
    };
  }

  function readCoverCache(trackKey) {
    if (!trackKey || !systemMediaCoverCache.has(trackKey)) return null;
    const entry = systemMediaCoverCache.get(trackKey);
    systemMediaCoverCache.delete(trackKey);
    systemMediaCoverCache.set(trackKey, entry);
    return entry;
  }

  function writeCoverCache(trackKey, entry) {
    if (!trackKey || !entry?.ok || !entry?.dataUrl) return;
    systemMediaCoverCache.delete(trackKey);
    systemMediaCoverCache.set(trackKey, entry);
    while (systemMediaCoverCache.size > COVER_CACHE_MAX_ENTRIES) {
      const oldest = systemMediaCoverCache.keys().next().value;
      if (oldest === undefined) break;
      systemMediaCoverCache.delete(oldest);
    }
  }

  function applySystemMediaCoverForTrack(snapshot = systemMedia) {
    const trackKey = String(snapshot?.trackKey || "").trim();
    systemMediaCoverActiveSeq = ++systemMediaCoverSeq;
    if (!snapshot?.ok || !trackKey || !snapshot?.hasCover) {
      systemMediaCover = emptySystemMediaCoverSnapshot({
        trackKey,
        status: "empty",
        reason: snapshot?.ok ? "no_thumbnail" : "no_active_track"
      });
      systemMediaCoverRevision += 1;
      return;
    }
    const cached = readCoverCache(trackKey);
    if (cached && (!snapshot.coverKey || !cached.coverKey || cached.coverKey === snapshot.coverKey)) {
      systemMediaCover = { ...cached, cached: true };
      systemMediaCoverRevision += 1;
      return;
    }
    systemMediaCover = emptySystemMediaCoverSnapshot({ trackKey, status: "idle", reason: "" });
    systemMediaCoverRevision += 1;
  }

  async function ensureSystemMediaCover(snapshot = systemMedia, { force = false } = {}) {
    if (!platformPort.isTauriRuntime) return systemMediaCover;
    if (!snapshot?.ok || !snapshot?.hasCover) return systemMediaCover;
    const trackKey = String(snapshot.trackKey || "").trim();
    if (!trackKey) return systemMediaCover;
    if (!force) {
      const cached = readCoverCache(trackKey);
      if (cached && (!snapshot.coverKey || !cached.coverKey || cached.coverKey === snapshot.coverKey)) {
        if (String(systemMedia.trackKey || "").trim() === trackKey && (!systemMediaCover.ok || systemMediaCover.trackKey !== trackKey || systemMediaCover.coverKey !== cached.coverKey)) {
          systemMediaCover = { ...cached, cached: true };
          systemMediaCoverRevision += 1;
          settingsPort.scheduleMusicSnapshot(100);
        }
        return systemMediaCover;
      }
      const pending = systemMediaCoverRequests.get(trackKey);
      if (pending) return pending;
    }

    const requestScope = runtimeScope.capture();
    const requestSeq = ++systemMediaCoverSeq;
    if (String(systemMedia.trackKey || "").trim() === trackKey) {
      systemMediaCoverActiveSeq = requestSeq;
      systemMediaCover = emptySystemMediaCoverSnapshot({ trackKey, status: "loading", reason: "" });
    }

    const request = (async () => {
      try {
        const raw = await platformPort.tauriCall("get_system_media_cover", { expectedTrackKey: trackKey }, { quiet: true });
        if (!runtimeScope.isCurrent(requestScope)) return null;
        const returnedTrackKey = cleanSystemMediaText(raw?.trackKey || raw?.track_key, 220);
        if (returnedTrackKey && returnedTrackKey !== trackKey) return null;
        const status = String(raw?.status || (raw?.ok ? "ready" : "empty")).trim().toLowerCase() || "empty";
        const dataUrl = String(raw?.dataUrl || raw?.data_url || "").trim();
        const ok = Boolean(raw?.ok && status === "ready" && dataUrl.startsWith("data:image/"));
        const normalized = emptySystemMediaCoverSnapshot({
          ok,
          status: ok ? "ready" : status,
          reason: cleanSystemMediaText(raw?.reason, 120),
          trackKey,
          coverKey: ok ? cleanSystemMediaText(raw?.coverKey || raw?.cover_key, 120) : "",
          mimeType: ok ? cleanSystemMediaText(raw?.mimeType || raw?.mime_type, 64) : "",
          dataUrl: ok ? dataUrl : "",
          bytes: ok ? Number(raw?.bytes || 0) || 0 : 0,
          cached: Boolean(raw?.cached),
          updatedAt: Date.now()
        });
        if (ok) writeCoverCache(trackKey, normalized);
        if (String(systemMedia.trackKey || "").trim() === trackKey && requestSeq === systemMediaCoverActiveSeq) {
          systemMediaCover = normalized;
          if (ok && normalized.coverKey && !systemMedia.coverKey) {
            systemMedia = { ...systemMedia, coverKey: normalized.coverKey };
          }
          systemMediaCoverRevision += 1;
          settingsPort.scheduleMusicSnapshot(100);
        }
        return normalized;
      } catch {
        if (!runtimeScope.isCurrent(requestScope)) return null;
        const failed = emptySystemMediaCoverSnapshot({ trackKey, status: "unavailable", reason: "cover_read_failed", updatedAt: Date.now() });
        if (String(systemMedia.trackKey || "").trim() === trackKey && requestSeq === systemMediaCoverActiveSeq) {
          systemMediaCover = failed;
          systemMediaCoverRevision += 1;
          settingsPort.scheduleMusicSnapshot(120);
        }
        return failed;
      } finally {
        if (systemMediaCoverRequests.get(trackKey) === request) {
          systemMediaCoverRequests.delete(trackKey);
        }
      }
    })();
    systemMediaCoverRequests.set(trackKey, request);
    return request;
  }

  function summarizeSystemMediaCover() {
    const currentTrackKey = String(systemMedia.trackKey || "").trim();
    if (!systemMedia.ok || !currentTrackKey || systemMediaCover.trackKey !== currentTrackKey) {
      return {
        ok: false,
        status: systemMedia.ok && systemMedia.hasCover ? "idle" : "empty",
        reason: systemMedia.ok ? (systemMedia.hasCover ? "" : "no_thumbnail") : "no_active_track",
        trackKey: currentTrackKey,
        coverKey: "",
        mimeType: "",
        dataUrl: "",
        bytes: 0,
        cached: false,
        revision: systemMediaCoverRevision
      };
    }
    return {
      ok: Boolean(systemMediaCover.ok),
      status: systemMediaCover.status || "empty",
      reason: systemMediaCover.reason || "",
      trackKey: systemMediaCover.trackKey || currentTrackKey,
      coverKey: systemMediaCover.coverKey || "",
      mimeType: systemMediaCover.mimeType || "",
      dataUrl: systemMediaCover.ok ? systemMediaCover.dataUrl || "" : "",
      bytes: Number(systemMediaCover.bytes || 0) || 0,
      cached: Boolean(systemMediaCover.cached),
      revision: systemMediaCoverRevision
    };
  }

  function readLyricsCache(trackKey) {
    if (!trackKey || !systemMediaLyricsCache.has(trackKey)) return null;
    const entry = systemMediaLyricsCache.get(trackKey);
    if (!entry) {
      systemMediaLyricsCache.delete(trackKey);
      return null;
    }
    const status = String(entry.status || "").trim().toLowerCase();
    if (status !== "ready") {
      const ttl = status === "low-confidence"
        ? LYRICS_LOW_CONFIDENCE_CACHE_TTL_MS
        : LYRICS_NEGATIVE_CACHE_TTL_MS;
      const age = Date.now() - Number(entry.updatedAt || 0);
      if (!entry.updatedAt || age < 0 || age >= ttl) {
        systemMediaLyricsCache.delete(trackKey);
        return null;
      }
    }
    systemMediaLyricsCache.delete(trackKey);
    systemMediaLyricsCache.set(trackKey, entry);
    return entry;
  }

  function writeLyricsCache(trackKey, entry) {
    if (!trackKey || !entry) return;
    systemMediaLyricsCache.delete(trackKey);
    systemMediaLyricsCache.set(trackKey, entry);
    while (systemMediaLyricsCache.size > LYRICS_CACHE_MAX_ENTRIES) {
      const oldest = systemMediaLyricsCache.keys().next().value;
      if (oldest === undefined) break;
      systemMediaLyricsCache.delete(oldest);
    }
  }

  function emptySystemMediaLyricsSnapshot(overrides = {}) {
    return {
      ok: false,
      status: "unavailable",
      reason: "not-polled",
      trackKey: "",
      source: "",
      confidence: "",
      lineCount: 0,
      segments: [],
      cached: false,
      updatedAt: 0,
      ...overrides
    };
  }

  function applySystemMediaLyricsForTrack(snapshot = systemMedia) {
    systemMediaLyricsLastAttemptAt = 0;
    systemMediaLyricsActiveSeq = ++systemMediaLyricsSeq;
    const trackKey = String(snapshot?.trackKey || "").trim();
    if (!trackKey) {
      systemMediaLyrics = emptySystemMediaLyricsSnapshot({ reason: "track_key_missing" });
      systemMediaLyricsRevision += 1;
      return;
    }
    const cached = readLyricsCache(trackKey);
    if (cached) {
      systemMediaLyrics = { ...cached, cached: true, segments: Array.isArray(cached.segments) ? [...cached.segments] : [] };
      systemMediaLyricsRevision += 1;
      return;
    }
    systemMediaLyrics = emptySystemMediaLyricsSnapshot({
      status: "pending",
      reason: "lyrics_lookup_pending",
      trackKey
    });
    systemMediaLyricsRevision += 1;
  }

  function syncSystemMediaLyricsFromCache(trackKey, cached, { scheduleSnapshot = true } = {}) {
    if (!trackKey || !cached) return false;
    const currentSegments = Array.isArray(systemMediaLyrics.segments) ? systemMediaLyrics.segments : [];
    const cachedSegments = Array.isArray(cached.segments) ? cached.segments : [];
    const needsSync =
      systemMediaLyrics.trackKey !== trackKey ||
      systemMediaLyrics.status !== cached.status ||
      Boolean(systemMediaLyrics.ok) !== Boolean(cached.ok) ||
      currentSegments.length !== cachedSegments.length ||
      systemMediaLyrics.source !== cached.source ||
      systemMediaLyrics.reason !== cached.reason;
    if (!needsSync) return false;
    systemMediaLyrics = { ...cached, cached: true, segments: [...cachedSegments] };
    systemMediaLyricsRevision += 1;
    if (scheduleSnapshot) settingsPort.scheduleMusicSnapshot(120);
    return true;
  }

  async function ensureSystemMediaLyrics(snapshot = systemMedia, options = {}) {
    const requestScope = runtimeScope.capture();
    if (!isFreshSystemMedia(snapshot)) return;
    const trackKey = String(snapshot.trackKey || "").trim();
    if (!trackKey || !snapshot.title) return;
    const force = Boolean(options.force);
    const forceRefresh = Boolean(options.forceRefresh);
    const cached = !forceRefresh ? readLyricsCache(trackKey) : null;
    if (cached) {
      syncSystemMediaLyricsFromCache(trackKey, cached, { scheduleSnapshot: true });
      return cached;
    }
    if (!forceRefresh) {
      const pendingRequest = systemMediaLyricsRequests.get(trackKey);
      if (pendingRequest) return pendingRequest;
    } else {
      systemMediaLyricsCache.delete(trackKey);
    }
    const now = Date.now();
    if (!force && !forceRefresh && systemMediaLyricsLastAttemptAt && now - systemMediaLyricsLastAttemptAt < SYSTEM_MEDIA_LYRICS_RETRY_MS) return;
    if (resourceState.health !== "online") {
      const offline = emptySystemMediaLyricsSnapshot({
        status: "unavailable",
        reason: "backend_offline",
        trackKey
      });
      if (String(systemMedia.trackKey || "").trim() === trackKey) {
        systemMediaLyrics = offline;
        systemMediaLyricsRevision += 1;
        settingsPort.scheduleMusicSnapshot(120);
      }
      return offline;
    }

    systemMediaLyricsLastAttemptAt = now;
    const requestSeq = ++systemMediaLyricsSeq;
    const currentTrackKey = String(systemMedia.trackKey || "").trim();
    const previousReady =
      currentTrackKey === trackKey && systemMediaLyrics.trackKey === trackKey && systemMediaLyrics.status === "ready"
        ? systemMediaLyrics
        : null;
    if (currentTrackKey === trackKey) {
      systemMediaLyricsActiveSeq = requestSeq;
      if (!forceRefresh || !previousReady) {
        systemMediaLyrics = {
          ...systemMediaLyrics,
          trackKey,
          status: systemMediaLyrics.status === "ready" ? systemMediaLyrics.status : "pending",
          reason: "lyrics_lookup_pending"
        };
        systemMediaLyricsRevision += 1;
        settingsPort.scheduleMusicSnapshot(120);
      }
    }

    const request = (async () => {
      try {
        const sessionId = state.sessionId || "desktop_pet_next";
        const profileUserId = statePort.getProfileUserId();
        const response = await platformPort.backendFetch(
          backendPort.buildBackendEndpointUrl("music_lyrics", "/capabilities/music/lyrics", {
            user_id: sessionId,
            session_id: sessionId,
            real_user_id: profileUserId,
            t: Date.now()
          }),
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            cache: "no-store",
            body: JSON.stringify({
              user_id: sessionId,
              session_id: sessionId,
              real_user_id: profileUserId,
              trackKey,
              title: snapshot.title || "",
              artist: snapshot.artist || "",
              album: snapshot.album || "",
              source: "system_media",
              positionSeconds: safePositiveSeconds(snapshot.positionSeconds),
              durationSeconds: safePositiveSeconds(snapshot.durationSeconds),
              ...(forceRefresh ? { forceRefresh: true } : {})
            }),
            connectTimeout: 20_000
          }
        );
        if (!runtimeScope.isCurrent(requestScope)) return null;
        const payload = await readJsonResponse(response);
        if (!runtimeScope.isCurrent(requestScope)) return null;
        const returnedTrackKey = cleanSystemMediaText(payload?.trackKey || payload?.track_key, 220);
        if (returnedTrackKey && returnedTrackKey !== trackKey) return null;
        const normalized = normalizeSystemMediaLyricsSnapshot(payload, trackKey);
        if (["ready", "not-found", "low-confidence", "disabled"].includes(normalized.status)) {
          writeLyricsCache(trackKey, normalized);
        }
        if (String(systemMedia.trackKey || "").trim() === trackKey && requestSeq === systemMediaLyricsActiveSeq) {
          if (forceRefresh && normalized.status === "unavailable" && previousReady) {
            return normalized;
          }
          systemMediaLyrics = normalized;
          systemMediaLyricsRevision += 1;
          settingsPort.scheduleMusicSnapshot(100);
        }
        return normalized;
      } catch {
        if (!runtimeScope.isCurrent(requestScope)) return null;
        const failed = emptySystemMediaLyricsSnapshot({
          status: "unavailable",
          reason: "lyrics_request_failed",
          trackKey
        });
        if (String(systemMedia.trackKey || "").trim() === trackKey && requestSeq === systemMediaLyricsActiveSeq) {
          if (forceRefresh && previousReady) {
            return failed;
          }
          systemMediaLyrics = failed;
          systemMediaLyricsRevision += 1;
          settingsPort.scheduleMusicSnapshot(120);
        }
        return failed;
      } finally {
        if (systemMediaLyricsRequests.get(trackKey) === request) {
          systemMediaLyricsRequests.delete(trackKey);
        }
      }
    })();
    systemMediaLyricsRequests.set(trackKey, request);
    return request;
  }

  async function refreshSystemMediaLyrics({ forceRefresh = true } = {}) {
    if (!isFreshSystemMedia(systemMedia) || mediaKind(systemMedia) !== "music" || !systemMedia.title) {
      return {
        ok: false,
        status: systemMedia.ok ? "not-supported" : "empty",
        reason: systemMedia.ok ? "lyrics_not_applicable" : "no_active_track",
        trackKey: systemMedia.trackKey || ""
      };
    }
    const result = await ensureSystemMediaLyrics(systemMedia, { force: true, forceRefresh: Boolean(forceRefresh) });
    return {
      ok: Boolean(result?.ok && result?.status === "ready" && Array.isArray(result?.segments) && result.segments.length > 0),
      status: result?.status || "unavailable",
      reason: result?.reason || "",
      source: result?.source || "",
      lineCount: Number(result?.lineCount || 0) || 0,
      cached: Boolean(result?.cached),
      trackKey: result?.trackKey || systemMedia.trackKey || ""
    };
  }

  function isLyricsFocusedTurnMessage(message) {
    const text = String(message || "").trim().toLowerCase();
    if (!text) return false;
    return /歌词|唱到|唱的是|哪一句|这一句|当前.*(歌|音乐)|这首|正在放|播放|听/.test(text);
  }

  function shouldWaitForSystemMediaLyricsForTurn(message, options = {}) {
    if (mediaKind(systemMedia) !== "music" || options.turnKind === "desktop_pet_proactive") return false;
    if (options.waitForLyricsHydration === false) return false;
    if (options.waitForLyricsHydration === true) return true;
    return isLyricsFocusedTurnMessage(message);
  }

  function waitForSystemMediaLyrics(request, timeoutMs) {
    if (!request || !Number.isFinite(timeoutMs) || timeoutMs <= 0) return Promise.resolve({ timedOut: false });
    let timeoutId = 0;
    return Promise.race([
      Promise.resolve(request).then((value) => ({ timedOut: false, value })),
      new Promise((resolve) => {
        timeoutId = lifecycle.setTimeout(() => resolve({ timedOut: true }), timeoutMs);
      })
    ]).finally(() => {
      if (timeoutId) lifecycle.clearTimeout(timeoutId);
    });
  }

  async function hydrateSystemMediaLyricsForTurn(message, options = {}) {
    const requestScope = runtimeScope.capture();
    if (!isFreshSystemMedia(systemMedia) || mediaKind(systemMedia) !== "music") return { waited: false, status: "unavailable" };
    const trackKey = String(systemMedia.trackKey || "").trim();
    if (!trackKey || !systemMedia.title) return { waited: false, status: "unavailable" };
    const cached = readLyricsCache(trackKey);
    if (cached) {
      systemMediaLyrics = { ...cached, cached: true, segments: Array.isArray(cached.segments) ? [...cached.segments] : [] };
      systemMediaLyricsRevision += 1;
      return { waited: false, status: "cached" };
    }
    if (
      systemMediaLyrics.trackKey === trackKey &&
      systemMediaLyrics.status === "ready" &&
      Array.isArray(systemMediaLyrics.segments) &&
      systemMediaLyrics.segments.length > 0
    ) {
      return { waited: false, status: "ready" };
    }
    const focused = isLyricsFocusedTurnMessage(message);
    const shouldWait = shouldWaitForSystemMediaLyricsForTurn(message, options);
    const timeoutMs = shouldWait
      ? (focused ? SYSTEM_MEDIA_LYRICS_TURN_WAIT_FOCUSED_MS : SYSTEM_MEDIA_LYRICS_TURN_WAIT_MS)
      : 0;
    const force =
      focused ||
      (systemMediaLyrics.trackKey === trackKey && systemMediaLyrics.reason === "backend_offline");
    const request = ensureSystemMediaLyrics(systemMedia, { force });
    if (!timeoutMs) return { waited: false, status: "background" };
    const result = await waitForSystemMediaLyrics(request, timeoutMs);
    if (!runtimeScope.isCurrent(requestScope)) return null;
    if (
      result.timedOut &&
      String(systemMedia.trackKey || "").trim() === trackKey &&
      systemMediaLyrics.trackKey === trackKey &&
      systemMediaLyrics.status === "pending"
    ) {
      systemMediaLyrics = {
        ...systemMediaLyrics,
        reason: "lyrics_lookup_slow",
        updatedAt: Date.now()
      };
      settingsPort.scheduleMusicSnapshot(120);
    }
    return {
      waited: true,
      timedOut: Boolean(result.timedOut),
      status: systemMediaLyrics.status || "unavailable"
    };
  }

  function normalizeSystemMediaLyricsSnapshot(payload, fallbackTrackKey = "") {
    const value = payload && typeof payload === "object" ? payload : {};
    const status = String(value.status || (value.ok ? "ready" : "unavailable")).trim().toLowerCase() || "unavailable";
    const confidence = String(value.confidence || "").trim().toLowerCase();
    const source = cleanSystemMediaText(value.source || value.provider || "", 80);
    const segments =
      status === "ready" && confidence !== "low"
        ? normalizeTimelineLyricSegments(value.segments)
        : [];
    return emptySystemMediaLyricsSnapshot({
      ok: Boolean(value.ok) && status === "ready" && segments.length > 0,
      status,
      reason: cleanSystemMediaText(value.reason, 120),
      trackKey: cleanSystemMediaText(value.trackKey || value.track_key || fallbackTrackKey, 220),
      source,
      confidence,
      lineCount: segments.length || Number(value.lineCount || value.line_count || 0) || 0,
      segments,
      cached: Boolean(value.cached),
      updatedAt: Date.now()
    });
  }

  function buildSystemMediaLyricSnapshot(timeSeconds = mediaPosition(systemMedia)) {
    const trackKey = String(systemMedia.trackKey || "").trim();
    if (!trackKey || systemMediaLyrics.trackKey !== trackKey) return null;
    const status = String(systemMediaLyrics.status || "unavailable").trim().toLowerCase();
    const lines = Array.isArray(systemMediaLyrics.segments) ? systemMediaLyrics.segments : [];
    if (status !== "ready" || !lines.length || systemMediaLyrics.confidence === "low") {
      return {
        source: systemMediaLyrics.source ? `online:${systemMediaLyrics.source}` : "online",
        status,
        reason: systemMediaLyrics.reason || "",
        confidence: systemMediaLyrics.confidence || "",
        lineCount: Number(systemMediaLyrics.lineCount || 0),
        index: -1,
        timeSeconds: 0,
        text: "",
        previousText: "",
        nextText: ""
      };
    }
    if (timeSeconds === null || timeSeconds === undefined || !Number.isFinite(Number(timeSeconds))) {
      return {
        source: systemMediaLyrics.source ? `online:${systemMediaLyrics.source}` : "online",
        status,
        reason: systemMediaLyrics.reason || "",
        confidence: systemMediaLyrics.confidence || "",
        lineCount: lines.length,
        index: -1,
        timeSeconds: null,
        text: "",
        previousText: "",
        nextText: ""
      };
    }
    let currentIndex = -1;
    const currentTime = Math.max(0, Number(timeSeconds));
    for (let index = 0; index < lines.length; index += 1) {
      const start = safePositiveSeconds(lines[index].timeSeconds);
      const end = safePositiveSeconds(lines[index].endSeconds);
      if (start <= currentTime + 0.12) currentIndex = index;
      if (end > currentTime + 0.12) break;
    }
    const current = currentIndex >= 0 ? lines[currentIndex] : null;
    const previous = currentIndex > 0 ? lines[currentIndex - 1] : null;
    const next = lines[Math.max(0, currentIndex + 1)] || null;
    return {
      source: systemMediaLyrics.source ? `online:${systemMediaLyrics.source}` : "online",
      status,
      reason: systemMediaLyrics.reason || "",
      confidence: systemMediaLyrics.confidence || "",
      lineCount: lines.length,
      index: currentIndex,
      timeSeconds: current?.timeSeconds ?? 0,
      text: cleanSystemMediaText(current?.text || "", 120),
      previousText: cleanSystemMediaText(previous?.text || "", 100),
      nextText: cleanSystemMediaText(next?.text || "", 100)
    };
  }

  function summarizeSystemMediaLyrics() {
    const currentTrackKey = String(systemMedia.trackKey || "").trim();
    const matchesTrack = Boolean(currentTrackKey && systemMediaLyrics.trackKey === currentTrackKey);
    const lyric = buildSystemMediaLyricSnapshot();
    const readySegments =
      matchesTrack &&
      systemMediaLyrics.status === "ready" &&
      systemMediaLyrics.confidence !== "low" &&
      Array.isArray(systemMediaLyrics.segments)
        ? systemMediaLyrics.segments.map((item) => ({
            timeSeconds: Number(item.timeSeconds || 0),
            endSeconds: item.endSeconds ?? null,
            text: String(item.text || "")
          }))
        : [];
    if (!lyric || !matchesTrack) {
      return {
        ok: false,
        status: matchesTrack ? (systemMediaLyrics.status || "unavailable") : "idle",
        reason: matchesTrack ? (systemMediaLyrics.reason || "") : "",
        source: matchesTrack ? (systemMediaLyrics.source || "") : "",
        confidence: matchesTrack ? (systemMediaLyrics.confidence || "") : "",
        trackKey: currentTrackKey,
        lineCount: matchesTrack ? Number(systemMediaLyrics.lineCount || 0) : 0,
        cached: matchesTrack ? Boolean(systemMediaLyrics.cached) : false,
        revision: systemMediaLyricsRevision,
        updatedAt: matchesTrack ? Number(systemMediaLyrics.updatedAt || 0) : 0,
        hasLyrics: false,
        segments: [],
        index: -1,
        current: "",
        previous: "",
        next: ""
      };
    }
    return {
      ok: readySegments.length > 0,
      status: lyric.status || "unavailable",
      reason: lyric.reason || "",
      source: lyric.source || "",
      confidence: lyric.confidence || "",
      trackKey: currentTrackKey,
      lineCount: readySegments.length || Number(lyric.lineCount || 0),
      cached: Boolean(systemMediaLyrics.cached),
      revision: systemMediaLyricsRevision,
      updatedAt: Number(systemMediaLyrics.updatedAt || 0),
      hasLyrics: readySegments.length > 0,
      segments: readySegments,
      index: lyric.index ?? -1,
      current: lyric.text || "",
      previous: lyric.previousText || "",
      next: lyric.nextText || ""
    };
  }

  function isSystemMediaControlAction(action) {
    return ["play", "resume", "pause", "stop", "next", "skip", "previous", "prev"].includes(String(action || "").trim().toLowerCase());
  }

  function normalizeSystemMediaControlAction(action) {
    const normalized = String(action || "").trim().toLowerCase();
    if (normalized === "resume") return "play";
    if (normalized === "skip") return "next";
    if (normalized === "prev") return "previous";
    return normalized;
  }

  function normalizeSystemMediaControlActionLabel(action) {
    const normalized = normalizeSystemMediaControlAction(action);
    if (normalized === "play") return "播放";
    if (normalized === "pause") return "暂停";
    if (normalized === "stop") return "停止";
    if (normalized === "next") return "切到下一首";
    if (normalized === "previous") return "切到上一首";
    return "媒体";
  }

  function activityExplicitlyTargetsSystemMedia(activity, sourceId) {
    const source = String(sourceId || "").trim().toLowerCase();
    const handle = String(activity?.handle || activity?.target || "").trim().toLowerCase();
    return (
      source.startsWith("system_media:") ||
      source === "system_media_current" ||
      handle === "system_media" ||
      handle === "system_media_current" ||
      activity?.system_media === true ||
      String(activity?.source_kind || activity?.sourceKind || "").trim().toLowerCase() === "system_media"
    );
  }

  function shouldControlSystemMediaForActivity(activity, action, sourceId) {
    if (!isSystemMediaControlAction(action) || !isFreshSystemMedia(systemMedia)) return false;
    if (activityExplicitlyTargetsSystemMedia(activity, sourceId)) return true;
    if (!musicPort.musicTrack) return true;
    const normalized = normalizeSystemMediaControlAction(action);
    if (!musicPort.musicPlaying && systemMedia.isPlaying && ["pause", "stop", "next", "previous"].includes(normalized)) return true;
    if (!musicPort.musicPlaying && !musicPort.musicPaused && ["play", "next", "previous"].includes(normalized)) return true;
    return false;
  }

  function systemMediaControlMessage(action, result) {
    const normalized = normalizeSystemMediaControlAction(action);
    const title = [result?.title || systemMedia.title, result?.artist || systemMedia.artist].filter(Boolean).join(" - ");
    const suffix = title ? `：${title}` : "";
    if (normalized === "play") return `已请求系统播放器继续播放${suffix}`;
    if (normalized === "pause") return `已请求系统播放器暂停${suffix}`;
    if (normalized === "stop") return `已请求系统播放器停止${suffix}`;
    if (normalized === "next") return "已请求系统播放器切到下一首。";
    if (normalized === "previous") return "已请求系统播放器切到上一首。";
    return "已请求系统播放器执行操作。";
  }

  function triggerPetReachGesture() {
    const PEAK_MS = 600;
    const TOTAL_MS = 1200;
    return new Promise((resolve) => {
      const stage = els.stage;
      if (!stage) {
        resolve();
        return;
      }
      stage.classList.remove("is-reaching");
      void stage.offsetWidth;
      stage.classList.add("is-reaching");
      lifecycle.setTimeout(resolve, PEAK_MS);
      lifecycle.setTimeout(() => stage.classList.remove("is-reaching"), TOTAL_MS);
    });
  }

  async function controlSystemMediaPlayback(action, { operationId = "" } = {}) {
    if (!platformPort.isTauriRuntime) {
      musicPort.notifyMusicActivityUnavailable("系统媒体控制只在桌面端可用。");
      return { ok: false, status: "unavailable", reason: "desktop_runtime_required" };
    }
    const normalized = normalizeSystemMediaControlAction(action);
    if (!["play", "pause", "stop", "next", "previous"].includes(normalized)) {
      return { ok: false, status: "invalid_action", reason: "invalid_action", action: normalized };
    }

    const effectiveOperationId = String(operationId || `ui:${Date.now()}:${Math.random().toString(16).slice(2)}`).trim();
    if (activityPort.hasExecutedActivityOperation(`system:${effectiveOperationId}`)) {
      return {
        ok: false,
        status: "duplicate",
        reason: "operation_already_submitted",
        action: normalized,
        operationId: effectiveOperationId
      };
    }
    // Reserve before the gesture/IPC awaits so repeated frames or double clicks
    // cannot enqueue a second non-idempotent system-media command.
    activityPort.rememberActivityOperation(`system:${effectiveOperationId}`);

    void triggerPetReachGesture();

    const result = await platformPort.tauriCall("control_system_media", {
      action: normalized,
      operationId: effectiveOperationId
    }, { quiet: true });
    if (result?.ok) {
      const message = systemMediaControlMessage(normalized, result);
      const nextPlaybackStatus = String(result.playbackStatus || result.playback_status || "").trim().toLowerCase();
      if (nextPlaybackStatus && systemMedia?.ok) {
        const nextPlaying = nextPlaybackStatus === "playing";
        systemMedia = {
          ...systemMedia,
          playbackStatus: nextPlaybackStatus,
          isPlaying: nextPlaying,
          capturedAt: Number(result.capturedAt || result.captured_at) || Date.now()
        };
        settingsPort.scheduleMusicSnapshot(0);
      }
      statusPort.setRuntimeStatus(message, { mode: normalized === "pause" || normalized === "stop" ? "music-paused" : "music" });
      if (normalized === "stop") {
        bubblePort.showBubbleText(message, { transient: true, durationMs: 1800, kind: "music" });
      }
      void refreshSystemMediaSnapshot().catch(() => {});
      return { ...result, action: normalized };
    }
    if (result?.status === "execution_unknown") {
      const message = `已向系统播放器发送${normalizeSystemMediaControlActionLabel(normalized)}指令，但还没有确认到播放状态变化。`;
      statusPort.setRuntimeStatus(message, { mode: "music" });
      void refreshSystemMediaSnapshot().catch(() => {});
      return { ...result, ok: false, action: normalized };
    }
    const reason = String(result?.reason || "unavailable").trim();
    const message = reason === "no_active_session"
      ? "现在没有可控制的系统播放器。"
      : reason === "session_rejected"
        ? "这个播放器暂时不接受系统媒体控制。"
        : "系统媒体控制暂时不可用。";
    musicPort.notifyMusicActivityUnavailable(message);
    return { ...result, ok: false, status: result?.status || "unavailable", reason, action: normalized };
  }

  const controlActiveMusic = createMediaCommandQueue((action, payload) => musicPort.executeActiveMusicCommand(action, payload));

  return {
    get systemMediaPollTimer() { return systemMediaPollTimer; },
    get systemMedia() { return systemMedia; },
    get systemMediaLyrics() { return systemMediaLyrics; },
    get systemMediaLyricsRevision() { return systemMediaLyricsRevision; },
    get systemMediaCover() { return systemMediaCover; },
    get systemMediaCoverRevision() { return systemMediaCoverRevision; },
    scheduleSystemMediaPoll,
    refreshSystemMediaSnapshot,
    safePositiveSeconds,
    isFreshSystemMedia,
    isControllableSystemMedia,
    isMusicEmotionSourceActive,
    summarizeSystemMedia,
    ensureSystemMediaCover,
    summarizeSystemMediaCover,
    refreshSystemMediaLyrics,
    shouldWaitForSystemMediaLyricsForTurn,
    waitForSystemMediaLyrics,
    hydrateSystemMediaLyricsForTurn,
    buildSystemMediaLyricSnapshot,
    summarizeSystemMediaLyrics,
    shouldControlSystemMediaForActivity,
    controlSystemMediaPlayback,
    get controlActiveMusic() { return controlActiveMusic; }
  };
}
