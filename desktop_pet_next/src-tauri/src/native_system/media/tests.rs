use crate::native_system::media::cover::{
    build_system_media_cover_payload, SystemMediaCoverCache, MAX_SYSTEM_MEDIA_COVER_BYTES,
};
use crate::native_system::media::models::SystemMediaSnapshot;
use crate::native_system::media::outcomes::{
    system_media_control_early_outcome, system_media_control_post_send_outcome,
    system_media_target_confirmed,
};
use crate::native_system::media::timeline::estimate_media_position;
#[cfg(windows)]
use crate::native_system::media::windows::{
    read_current_system_media_cover_windows, system_media_session_candidates_windows,
};

fn media_snapshot(
    ok: bool,
    status: &str,
    reason: &str,
    playback_status: &str,
    track_key: &str,
) -> SystemMediaSnapshot {
    SystemMediaSnapshot {
        ok,
        status: status.to_string(),
        reason: reason.to_string(),
        captured_at: 1,
        platform: "windows".to_string(),
        track_key: track_key.to_string(),
        title: String::new(),
        artist: String::new(),
        album: String::new(),
        source_app: String::new(),
        playback_status: playback_status.to_string(),
        is_playing: playback_status == "playing",
        position_seconds: None,
        duration_seconds: None,
        media_type: "unknown".to_string(),
        timeline_updated_at: 0,
        playback_rate: 1.0,
        has_cover: false,
        cover_key: String::new(),
    }
}

#[cfg(windows)]
#[test]
#[ignore = "reads the interactive user's live media sessions"]
fn live_media_snapshot_probe() {
    let started = std::time::Instant::now();
    let candidates = system_media_session_candidates_windows().expect("SMTC enumeration");
    let snapshots: Vec<_> = candidates.iter().map(|(_, snapshot)| snapshot).collect();
    println!(
        "MEDIA_PROBE {}",
        serde_json::json!({"elapsed_ms": started.elapsed().as_secs_f64() * 1000.0, "sessions": snapshots})
    );
}

#[cfg(windows)]
#[test]
#[ignore = "reads the interactive user's live media cover thumbnail"]
fn live_media_cover_probe() {
    let first_started = std::time::Instant::now();
    let first = read_current_system_media_cover_windows(None).expect("live cover read 1");
    let first_ms = first_started.elapsed().as_secs_f64() * 1000.0;
    let second_started = std::time::Instant::now();
    let second = read_current_system_media_cover_windows(Some(&first.track_key)).expect("live cover read 2");
    let second_ms = second_started.elapsed().as_secs_f64() * 1000.0;
    let mismatch = read_current_system_media_cover_windows(Some("wrong::track::key")).expect("mismatch check");
    println!(
        "COVER_PROBE {}",
        serde_json::json!({
            "first": {
                "ok": first.ok,
                "status": first.status,
                "reason": first.reason,
                "trackKey": first.track_key,
                "coverKey": first.cover_key,
                "mimeType": first.mime_type,
                "bytes": first.bytes,
                "cached": first.cached,
                "dataUrlPrefix": first.data_url.chars().take(36).collect::<String>(),
                "elapsedMs": first_ms
            },
            "second": {
                "ok": second.ok,
                "status": second.status,
                "coverKey": second.cover_key,
                "cached": second.cached,
                "elapsedMs": second_ms
            },
            "mismatch": {
                "ok": mismatch.ok,
                "status": mismatch.status,
                "reason": mismatch.reason
            }
        })
    );
}

#[test]
fn cover_payload_validates_mime_size_and_empty_fallback() {
    let empty = build_system_media_cover_payload("track-a", &[]);
    assert!(!empty.ok);
    assert_eq!(empty.status, "empty");

    let oversized = vec![0xFFu8; MAX_SYSTEM_MEDIA_COVER_BYTES + 1];
    let too_large = build_system_media_cover_payload("track-a", &oversized);
    assert!(!too_large.ok);
    assert_eq!(too_large.status, "too_large");

    let bad = build_system_media_cover_payload("track-a", b"not-an-image");
    assert!(!bad.ok);
    assert_eq!(bad.status, "unsupported_format");

    let png = [0x89u8, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3];
    let ready = build_system_media_cover_payload("track-a", &png);
    assert!(ready.ok);
    assert_eq!(ready.status, "ready");
    assert_eq!(ready.mime_type, "image/png");
    assert!(ready.cover_key.starts_with("smtc:"));
    assert!(ready.data_url.starts_with("data:image/png;base64,"));
    assert_eq!(ready.bytes, png.len());
    assert!(!ready.cached);
}

#[test]
fn cover_cache_enforces_lru_eviction_and_marks_hits_cached() {
    let mut cache = SystemMediaCoverCache::new(2);
    let jpg_a = [0xFFu8, 0xD8, 0xFF, 0xE0, 1];
    let jpg_b = [0xFFu8, 0xD8, 0xFF, 0xE0, 2];
    let jpg_c = [0xFFu8, 0xD8, 0xFF, 0xE0, 3];

    let a = build_system_media_cover_payload("track-a", &jpg_a);
    let b = build_system_media_cover_payload("track-b", &jpg_b);
    let c = build_system_media_cover_payload("track-c", &jpg_c);

    cache.put(a.clone());
    cache.put(b.clone());
    assert_eq!(cache.peek_cover_key("track-a"), Some(a.cover_key.clone()));

    // Touch track-a so track-b becomes least recently used.
    let hit_a = cache.get("track-a").expect("hit a");
    assert!(hit_a.cached);
    assert_eq!(hit_a.cover_key, a.cover_key);

    cache.put(c.clone());
    assert!(cache.get("track-b").is_none());
    assert!(cache.get("track-a").is_some());
    assert!(cache.get("track-c").is_some());
}

#[test]
fn media_position_handles_progress_rate_seek_pause_and_missing_time() {
    assert_eq!(
        estimate_media_position(Some(10.0), Some(100.0), true, 2.0, 1000, 4000),
        Some(16.0)
    );
    assert_eq!(
        estimate_media_position(Some(60.0), Some(100.0), true, 1.0, 4000, 4000),
        Some(60.0)
    );
    assert_eq!(
        estimate_media_position(Some(5.0), Some(100.0), true, 1.0, 5000, 5000),
        Some(5.0)
    );
    assert_eq!(
        estimate_media_position(Some(5.0), Some(100.0), false, 1.0, 1000, 5000),
        Some(5.0)
    );
    assert_eq!(
        estimate_media_position(Some(99.0), Some(100.0), true, 1.0, 1000, 5000),
        Some(100.0)
    );
    assert_eq!(
        estimate_media_position(None, None, true, 1.0, 1000, 5000),
        None
    );
    assert_eq!(
        estimate_media_position(Some(10.0), None, true, 1.0, 0, 5000),
        Some(10.0)
    );
}

#[test]
fn media_target_confirmation_requires_observed_state_change() {
    let paused = media_snapshot(true, "ready", "", "paused", "track-a");
    let playing = media_snapshot(true, "ready", "", "playing", "track-a");
    let playing_b = media_snapshot(true, "ready", "", "playing", "track-b");

    // paused -> play -> playing is confirmed.
    assert!(system_media_target_confirmed(
        "play",
        Some(&paused),
        Some(&playing)
    ));
    // paused -> play -> still paused is NOT confirmed.
    assert!(!system_media_target_confirmed(
        "play",
        Some(&paused),
        Some(&paused)
    ));
    // next with a changed track is confirmed.
    assert!(system_media_target_confirmed(
        "next",
        Some(&playing),
        Some(&playing_b)
    ));
    // next with an unchanged track is NOT confirmed.
    assert!(!system_media_target_confirmed(
        "next",
        Some(&playing),
        Some(&playing)
    ));
    // pause -> paused is confirmed (paused or stopped both count).
    assert!(system_media_target_confirmed(
        "pause",
        Some(&playing),
        Some(&paused)
    ));
    // next cannot be confirmed when the before-track is unknown.
    let no_track = media_snapshot(true, "ready", "", "playing", "");
    assert!(!system_media_target_confirmed(
        "next",
        Some(&no_track),
        Some(&playing_b)
    ));
    // stop that ends the session with an explicit no_active_session result
    // is confirmed.
    let closed = media_snapshot(false, "unavailable", "no_active_session", "unknown", "");
    assert!(system_media_target_confirmed(
        "stop",
        Some(&playing),
        Some(&closed)
    ));
    // an unreadable snapshot is NOT proof that stop ended the session.
    let read_failed = media_snapshot(false, "unavailable", "read_failed", "unknown", "");
    assert!(!system_media_target_confirmed(
        "stop",
        Some(&playing),
        Some(&read_failed)
    ));
    // stop while still playing is NOT confirmed.
    assert!(!system_media_target_confirmed(
        "stop",
        Some(&playing),
        Some(&playing)
    ));
    // a missing post-send snapshot never confirms.
    assert!(!system_media_target_confirmed("play", Some(&paused), None));
}

#[test]
fn media_control_early_outcome_keeps_idempotent_success_and_no_session() {
    let playing = media_snapshot(true, "ready", "", "playing", "track-a");
    let paused = media_snapshot(true, "ready", "", "paused", "track-a");
    let no_session = media_snapshot(false, "unavailable", "no_active_session", "unknown", "");

    let already_play = system_media_control_early_outcome("play", Some(&playing)).unwrap();
    assert!(already_play.ok);
    assert_eq!(already_play.status, "already_playing");

    let already_pause = system_media_control_early_outcome("pause", Some(&paused)).unwrap();
    assert!(already_pause.ok);
    assert_eq!(already_pause.status, "already_paused");

    let no_session_play = system_media_control_early_outcome("play", Some(&no_session)).unwrap();
    assert!(!no_session_play.ok);
    assert_eq!(no_session_play.status, "unavailable");
    assert_eq!(no_session_play.reason, "no_active_session");

    let stopped_no_session = system_media_control_early_outcome("stop", Some(&no_session)).unwrap();
    assert!(stopped_no_session.ok);
    assert_eq!(stopped_no_session.status, "already_stopped");

    // A paused player that is asked to play must not short-circuit.
    assert!(system_media_control_early_outcome("play", Some(&paused)).is_none());
}

#[test]
fn media_control_post_send_distinguishes_executed_from_unknown() {
    let paused = media_snapshot(true, "ready", "", "paused", "track-a");
    let playing = media_snapshot(true, "ready", "", "playing", "track-a");
    let paused_b = media_snapshot(true, "ready", "", "paused", "track-b");
    let playing_b = media_snapshot(true, "ready", "", "playing", "track-b");

    let confirmed = system_media_control_post_send_outcome("play", Some(&paused), Some(&playing));
    assert!(confirmed.ok);
    assert_eq!(confirmed.status, "executed");
    assert_eq!(confirmed.playback_status, "playing");

    let unconfirmed =
        system_media_control_post_send_outcome("play", Some(&paused), Some(&paused_b));
    assert!(!unconfirmed.ok);
    assert_eq!(unconfirmed.status, "execution_unknown");
    assert_eq!(unconfirmed.reason, "media_state_not_confirmed");
    assert_eq!(unconfirmed.playback_status, "paused");

    let next_unknown =
        system_media_control_post_send_outcome("next", Some(&playing), Some(&playing));
    assert!(!next_unknown.ok);
    assert_eq!(next_unknown.status, "execution_unknown");

    let next_confirmed =
        system_media_control_post_send_outcome("next", Some(&playing), Some(&playing_b));
    assert!(next_confirmed.ok);
    assert_eq!(next_confirmed.status, "executed");

    // Snapshot read failures leave the previous state visible, unconfirmed.
    let read_failed = system_media_control_post_send_outcome("play", Some(&paused), None);
    assert!(!read_failed.ok);
    assert_eq!(read_failed.status, "execution_unknown");
    assert_eq!(read_failed.playback_status, "paused");
}
