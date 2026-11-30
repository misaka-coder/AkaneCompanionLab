//! WebView2 may exit while its transparent native host remains alive.
//! Hide the dead UI before attempting a bounded, UI-only process restart.
use serde::{Deserialize, Serialize};
use std::{
    fs,
    sync::atomic::{AtomicBool, Ordering},
};
use tauri::{AppHandle, Manager, WebviewWindow};
use webview2_com::{
    Microsoft::Web::WebView2::Win32::{
        COREWEBVIEW2_PROCESS_FAILED_KIND, COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED,
        COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED,
        COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_UNRESPONSIVE,
    },
    ProcessFailedEventHandler,
};

use crate::character_packs::storage::write_text_atomic;
use crate::runtime::{
    config::runtime_instance_id, launch, paths::akane_data_root, time::current_time_millis,
};

const RECOVERY_COOLDOWN_MS: u128 = 60_000;
const FAILURE_FILE: &str = "desktop-ui-failure.json";
static FAILURE_HANDLED: AtomicBool = AtomicBool::new(false);

#[derive(Deserialize, Serialize)]
struct UiFailure {
    schema_version: u8,
    instance_id: String,
    process_id: u32,
    reason: String,
    at: u128,
    auto_restart: bool,
}

fn failure_reason(kind: COREWEBVIEW2_PROCESS_FAILED_KIND) -> Option<&'static str> {
    match kind {
        COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED => Some("browser_process_exited"),
        COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED => Some("render_process_exited"),
        COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_UNRESPONSIVE => {
            Some("render_process_unresponsive")
        }
        // WebView2 recovers GPU/utility processes itself; an iframe failure
        // also does not establish that the main page is gone.
        _ => None,
    }
}

fn can_restart(was_presentable: bool, previous_at: Option<u128>, now: u128) -> bool {
    was_presentable && previous_at.is_none_or(|at| now.saturating_sub(at) >= RECOVERY_COOLDOWN_MS)
}

fn record_failure(reason: &str, was_presentable: bool) -> Result<bool, String> {
    let path = akane_data_root()?.join("run").join(FAILURE_FILE);
    let instance_id = runtime_instance_id()?;
    let previous = match fs::read(&path) {
        Ok(raw) => {
            let previous: UiFailure =
                serde_json::from_slice(&raw).map_err(|_| "ui_failure_state_invalid")?;
            if previous.schema_version != 1 || previous.instance_id != instance_id {
                return Err("ui_failure_state_binding_invalid".into());
            }
            Some(previous.at)
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(error) => return Err(error.to_string()),
    };
    let now = current_time_millis();
    let auto_restart = can_restart(was_presentable, previous, now);
    let state = UiFailure {
        schema_version: 1,
        instance_id,
        process_id: std::process::id(),
        reason: reason.into(),
        at: now,
        auto_restart,
    };
    let raw = serde_json::to_string(&state).map_err(|error| error.to_string())?;
    write_text_atomic(&path, &raw)?;
    Ok(auto_restart)
}

fn handle_failure(app: &AppHandle, reason: &str) {
    if FAILURE_HANDLED.swap(true, Ordering::AcqRel) {
        return;
    }
    let was_presentable = launch::ui_presentation_ready();
    // Block activation and late page readiness before hiding all views that
    // share the failed browser. The backend and headless device are separate.
    if let Err(error) = launch::report_ui_runtime_failure(reason) {
        eprintln!("Akane UI failure state could not be saved: {error}");
    }
    for window in app.webview_windows().values() {
        if let Err(error) = window.hide() {
            eprintln!("Akane failed UI could not be hidden: {error}");
            let _ = window.set_ignore_cursor_events(true);
        }
    }
    let auto_restart = match record_failure(reason, was_presentable) {
        Ok(restart) => restart,
        Err(error) => {
            eprintln!("Akane UI recovery state could not be saved: {error}");
            false
        }
    };
    eprintln!("Akane WebView2 failed: {reason}; auto_restart={auto_restart}");
    if auto_restart {
        app.request_restart();
    } else {
        // No invisible process to reactivate on the next launcher click.
        // The persisted reason survives both exit and successful recovery.
        app.exit(1);
    }
}

pub(crate) fn install(window: &WebviewWindow) -> Result<(), String> {
    let app = window.app_handle().clone();
    window
        .with_webview(move |webview| {
            let handler_app = app.clone();
            let handler = ProcessFailedEventHandler::create(Box::new(move |_sender, args| {
                if let Some(args) = args {
                    let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND::default();
                    unsafe {
                        args.ProcessFailedKind(&mut kind)?;
                    }
                    if let Some(reason) = failure_reason(kind) {
                        handle_failure(&handler_app, reason);
                    }
                }
                Ok(())
            }));
            let registration = unsafe {
                webview.controller().CoreWebView2().and_then(|core| {
                    let mut token = 0;
                    core.add_ProcessFailed(&handler, &mut token)
                })
            };
            if let Err(error) = registration {
                eprintln!("Akane WebView2 guard installation failed: {error}");
                handle_failure(&app, "webview_guard_install_failed");
            }
        })
        .map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        COREWEBVIEW2_PROCESS_FAILED_KIND_FRAME_RENDER_PROCESS_EXITED,
        COREWEBVIEW2_PROCESS_FAILED_KIND_GPU_PROCESS_EXITED,
    };

    #[test]
    fn only_main_page_failures_require_recovery() {
        assert_eq!(
            failure_reason(COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED),
            Some("browser_process_exited")
        );
        assert_eq!(
            failure_reason(COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED),
            Some("render_process_exited")
        );
        assert!(failure_reason(COREWEBVIEW2_PROCESS_FAILED_KIND_GPU_PROCESS_EXITED).is_none());
        assert!(
            failure_reason(COREWEBVIEW2_PROCESS_FAILED_KIND_FRAME_RENDER_PROCESS_EXITED).is_none()
        );
    }

    #[test]
    fn startup_failures_and_repeated_crashes_do_not_restart_forever() {
        assert!(!can_restart(false, None, 100_000));
        assert!(can_restart(true, None, 100_000));
        assert!(!can_restart(true, Some(99_000), 100_000));
        assert!(!can_restart(true, Some(101_000), 100_000));
        assert!(can_restart(true, Some(40_000), 100_000));
    }
}
