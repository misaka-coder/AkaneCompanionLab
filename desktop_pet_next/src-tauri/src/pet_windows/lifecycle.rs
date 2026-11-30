use std::{
    fs,
    path::PathBuf,
    process::Command,
    sync::atomic::{AtomicBool, Ordering},
};
use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, Window};
#[cfg(windows)]
use windows::{
    core::PCWSTR,
    Win32::{
        Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0},
        System::Threading::{CreateEventW, WaitForSingleObject, INFINITE},
    },
};

use crate::runtime::config::{
    env_flag_enabled, is_loopback_backend_host, runtime_backend_url, runtime_instance_id,
};
use crate::runtime::paths::akane_data_root;

pub(crate) const DESKTOP_ACTIVATION_EVENT_PREFIX: &str = "Local\\Akane.Desktop.Activate.";
pub(crate) const WORKBENCH_ACTIVATION_EVENT_PREFIX: &str = "Local\\Akane.Workbench.Activate.";
pub(crate) const PET_DOCK_CHANGED_EVENT: &str = "akane-pet-dock-changed";

static PET_DOCKED_IN_WORKBENCH: AtomicBool = AtomicBool::new(false);

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct PetDockState {
    pub(crate) docked: bool,
    pub(crate) main_visible: bool,
    pub(crate) reason: String,
}

fn current_pet_dock_state(main_visible: bool, reason: impl Into<String>) -> PetDockState {
    PetDockState {
        docked: PET_DOCKED_IN_WORKBENCH.load(Ordering::Acquire),
        main_visible,
        reason: reason.into(),
    }
}

fn read_main_visible(app: &AppHandle) -> bool {
    app.get_webview_window("main")
        .and_then(|window| window.is_visible().ok())
        .unwrap_or(false)
}

fn emit_pet_dock_state(app: &AppHandle, state: &PetDockState) {
    let _ = app.emit(PET_DOCK_CHANGED_EVENT, state);
}

#[tauri::command]
pub(crate) fn get_pet_dock_state(app: AppHandle) -> Result<PetDockState, String> {
    let main_visible = read_main_visible(&app);
    // Keep the flag honest if another path made main visible again.
    if main_visible && PET_DOCKED_IN_WORKBENCH.load(Ordering::Acquire) {
        PET_DOCKED_IN_WORKBENCH.store(false, Ordering::Release);
    }
    Ok(current_pet_dock_state(main_visible, ""))
}

#[tauri::command]
pub(crate) fn set_pet_docked(app: AppHandle, docked: bool) -> Result<PetDockState, String> {
    let main_window = app
        .get_webview_window("main")
        .ok_or_else(|| "main_window_missing".to_string())?;
    if docked {
        // Never hide the desktop pet into a desk that is not open.
        if app.get_webview_window("workbench").is_none() {
            return Err("workbench_window_required".to_string());
        }
        main_window.hide().map_err(|error| error.to_string())?;
        PET_DOCKED_IN_WORKBENCH.store(true, Ordering::Release);
        let state = current_pet_dock_state(read_main_visible(&app), "docked_in_workbench");
        emit_pet_dock_state(&app, &state);
        return Ok(state);
    }

    PET_DOCKED_IN_WORKBENCH.store(false, Ordering::Release);
    if !crate::runtime::launch::ui_presentation_ready() {
        let state = current_pet_dock_state(read_main_visible(&app), "main_presentation_not_ready");
        emit_pet_dock_state(&app, &state);
        return Ok(state);
    }
    main_window.show().map_err(|error| error.to_string())?;
    let _ = main_window.unminimize();
    #[cfg(windows)]
    if let Ok(hwnd) = main_window.hwnd() {
        crate::pet_windows::hit_test::refresh_native_child_hit_test_hooks(
            windows::Win32::Foundation::HWND(hwnd.0 as _),
        );
    }
    let state = current_pet_dock_state(read_main_visible(&app), "released_to_desktop");
    emit_pet_dock_state(&app, &state);
    Ok(state)
}

pub(crate) fn release_pet_dock_if_needed(app: &AppHandle) {
    if !PET_DOCKED_IN_WORKBENCH.swap(false, Ordering::AcqRel) {
        return;
    }
    if crate::runtime::launch::ui_presentation_ready() {
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.show();
            let _ = window.unminimize();
            #[cfg(windows)]
            if let Ok(hwnd) = window.hwnd() {
                crate::pet_windows::hit_test::refresh_native_child_hit_test_hooks(
                    windows::Win32::Foundation::HWND(hwnd.0 as _),
                );
            }
        }
    }
    let state = current_pet_dock_state(read_main_visible(app), "workbench_closed");
    emit_pet_dock_state(app, &state);
}

#[tauri::command]
pub(crate) fn close_window(window: Window) -> Result<(), String> {
    window.close().map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) fn close_pet_app(app: AppHandle) -> Result<(), String> {
    // Keep the main WebView alive: the single-instance activation event must
    // still have a window to show after the user closes the desktop view.
    for window in app.webview_windows().values() {
        window.hide().map_err(|error| error.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub(crate) fn quit_akane() -> Result<(), String> {
    let launcher = PathBuf::from(
        std::env::var_os("AKANE_MANAGED_LAUNCHER").ok_or("managed_launcher_unavailable")?,
    );
    if !launcher.is_absolute()
        || !launcher.is_file()
        || launcher.file_name().and_then(|name| name.to_str()) != Some("start_akane_next.ps1")
    {
        return Err("managed_launcher_invalid".into());
    }
    let root = akane_data_root()?;
    let instance = runtime_instance_id()?;
    let backend = reqwest::Url::parse(&runtime_backend_url()).map_err(|_| "invalid_backend_url")?;
    let stop_backend = env_flag_enabled("AKANE_MANAGED_STOP_BACKEND");
    if stop_backend && !is_loopback_backend_host(backend.host_str().unwrap_or("")) {
        return Err("refusing_to_stop_remote_backend".into());
    }
    let logs = root.join("logs");
    fs::create_dir_all(&logs).map_err(|error| error.to_string())?;
    let output =
        fs::File::create(logs.join("managed-quit.log")).map_err(|error| error.to_string())?;
    let mut command = Command::new("pwsh");
    command
        .arg("-NoProfile")
        .arg("-File")
        .arg(launcher)
        .args(["-Action", "Stop", "-InstanceId", &instance, "-DataRoot"])
        .arg(root)
        .arg("-BackendPort")
        .arg(backend.port_or_known_default().unwrap_or(9999).to_string())
        .stdout(output.try_clone().map_err(|error| error.to_string())?)
        .stderr(output);
    if !stop_backend {
        command.arg("-SkipBackend");
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    // The existing launcher verifies process and instance ownership, then
    // stops the view, device and owned backend. This acknowledges handoff.
    command.spawn().map_err(|error| error.to_string())?;
    Ok(())
}

pub(crate) fn activate_main_window(app: &AppHandle) {
    if !crate::runtime::launch::ui_presentation_ready() {
        return;
    }
    let was_docked = PET_DOCKED_IN_WORKBENCH.swap(false, Ordering::AcqRel);
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
    if was_docked {
        let state = current_pet_dock_state(read_main_visible(app), "main_activated");
        emit_pet_dock_state(app, &state);
    }
}

#[cfg(windows)]
pub(crate) fn start_desktop_activation_listener(app: AppHandle) {
    start_activation_listener(app.clone(), DESKTOP_ACTIVATION_EVENT_PREFIX, false);
    start_activation_listener(app, WORKBENCH_ACTIVATION_EVENT_PREFIX, true);
}

#[cfg(windows)]
fn start_activation_listener(app: AppHandle, prefix: &str, workbench: bool) {
    use std::os::windows::ffi::OsStrExt;

    let Ok(instance_id) = runtime_instance_id() else {
        return;
    };
    let event_name = format!("{prefix}{instance_id}");
    let mut wide_name: Vec<u16> = std::ffi::OsStr::new(&event_name)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    let event = unsafe { CreateEventW(None, false, false, PCWSTR(wide_name.as_mut_ptr())) };
    let Ok(event) = event else {
        eprintln!("Akane activation event could not be created");
        return;
    };
    // Raw Win32 handles contain a pointer-sized value and are not `Send` in
    // the bindings. Move the numeric value into the listener thread, then
    // reconstruct the handle there.
    let event_handle = event.0 as usize;
    std::thread::spawn(move || {
        let event = HANDLE(event_handle as *mut std::ffi::c_void);
        loop {
            let result = unsafe { WaitForSingleObject(event, INFINITE) };
            if result != WAIT_OBJECT_0 {
                break;
            }
            if workbench {
                let app = app.clone();
                tauri::async_runtime::spawn(async move {
                    if let Err(error) = super::secondary::open_workbench_window(app).await {
                        eprintln!("Akane workbench activation failed: {error}");
                    }
                });
            } else {
                activate_main_window(&app);
            }
        }
        let _ = unsafe { CloseHandle(event) };
    });
}

#[cfg(not(windows))]
pub(crate) fn start_desktop_activation_listener(_app: AppHandle) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pet_dock_state_serializes_with_camel_case_fields() {
        PET_DOCKED_IN_WORKBENCH.store(true, Ordering::Release);
        let state = current_pet_dock_state(false, "docked_in_workbench");
        let value = serde_json::to_value(&state).expect("serialize PetDockState");
        assert_eq!(value["docked"], serde_json::json!(true));
        assert_eq!(value["mainVisible"], serde_json::json!(false));
        assert_eq!(value["reason"], serde_json::json!("docked_in_workbench"));
        PET_DOCKED_IN_WORKBENCH.store(false, Ordering::Release);
        let released = current_pet_dock_state(true, "released_to_desktop");
        assert!(!released.docked);
        assert!(released.main_visible);
    }
}
