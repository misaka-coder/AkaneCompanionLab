use crate::native_system::media::actions::normalize_system_media_control_action;
use crate::native_system::media::cover::system_media_cover_failure;
use crate::native_system::media::models::{
    SystemMediaControlResult, SystemMediaCoverResult, SystemMediaSnapshot,
};
use crate::native_system::media::outcomes::{
    system_media_control_unavailable, system_media_unavailable,
};
use crate::native_system::media::platform::{
    control_system_media_platform, read_current_system_media, read_current_system_media_cover,
};

#[tauri::command]
pub(crate) async fn get_current_system_media() -> SystemMediaSnapshot {
    tauri::async_runtime::spawn_blocking(read_current_system_media)
        .await
        .unwrap_or_else(|error| system_media_unavailable("join_failed", error.to_string()))
}

#[tauri::command]
pub(crate) async fn get_system_media_cover(
    expected_track_key: Option<String>,
) -> SystemMediaCoverResult {
    let expected = expected_track_key
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty());
    let fallback_track = expected.clone().unwrap_or_default();
    tauri::async_runtime::spawn_blocking(move || {
        read_current_system_media_cover(expected.as_deref())
    })
    .await
    .unwrap_or_else(|_| system_media_cover_failure(&fallback_track, "unavailable", "join_failed", 0))
}

#[tauri::command]
pub(crate) async fn control_system_media(action: String) -> SystemMediaControlResult {
    tauri::async_runtime::spawn_blocking(move || control_system_media_blocking(action))
        .await
        .unwrap_or_else(|error| {
            system_media_control_unavailable("", "join_failed", error.to_string())
        })
}

pub(crate) fn control_system_media_blocking(action: String) -> SystemMediaControlResult {
    let normalized = normalize_system_media_control_action(&action);
    if normalized.is_empty() {
        return system_media_control_unavailable(&action, "invalid_action", "");
    }
    control_system_media_platform(&normalized)
}
