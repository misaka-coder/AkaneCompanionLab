use super::placement::panel_position;
use crate::pet_windows::models::WindowGeometry;
use std::sync::{Mutex, OnceLock};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, Position, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};

static DOCKED_WINDOW_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

fn docked_window_lock() -> &'static Mutex<()> {
    DOCKED_WINDOW_LOCK.get_or_init(|| Mutex::new(()))
}

fn position_docked_window_next_to_pet(
    app: &AppHandle,
    window: &WebviewWindow,
    fallback_size: (f64, f64),
) {
    let Some(pet) = app.get_webview_window("main") else {
        return;
    };
    let (Ok(pos), Ok(pet_size)) = (pet.outer_position(), pet.outer_size()) else {
        return;
    };
    let window_size = window.outer_size().unwrap_or(tauri::PhysicalSize::new(
        fallback_size.0 as u32,
        fallback_size.1 as u32,
    ));
    let area = pet
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| pet.primary_monitor().ok().flatten())
        .map(|monitor| {
            let work = monitor.work_area();
            WindowGeometry {
                x: work.position.x,
                y: work.position.y,
                width: work.size.width,
                height: work.size.height,
            }
        })
        .unwrap_or(WindowGeometry {
            x: 0,
            y: 0,
            width: 1920,
            height: 1080,
        });
    let pet_geometry = WindowGeometry {
        x: pos.x,
        y: pos.y,
        width: pet_size.width,
        height: pet_size.height,
    };
    let (x, y) = panel_position(
        &pet_geometry,
        (window_size.width, window_size.height),
        &area,
    );
    let _ = window.set_position(Position::Physical(PhysicalPosition::new(x, y)));
}

/// Shared native shell for small frameless windows next to the pet.
/// Each caller still registers its command, HTML entry and window permissions.
pub(super) fn open_docked_window(
    app: &AppHandle,
    label: &str,
    title: &str,
    size: (f64, f64),
    min_size: (f64, f64),
    shadow: bool,
    hide_on_close: bool,
) -> Result<(), String> {
    let _guard = docked_window_lock()
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());

    if let Some(window) = app.get_webview_window(label) {
        if hide_on_close {
            position_docked_window_next_to_pet(app, &window, size);
        }
        window.show().map_err(|error| error.to_string())?;
        let _ = window.unminimize();
        window.set_focus().map_err(|error| error.to_string())?;
        if hide_on_close {
            let _ = app.emit_to(label, "panel:reopened", ());
        }
        return Ok(());
    }
    let window =
        WebviewWindowBuilder::new(app, label, WebviewUrl::App(format!("{label}.html").into()))
            .title(title)
            .inner_size(size.0, size.1)
            .min_inner_size(min_size.0, min_size.1)
            .decorations(false)
            .transparent(true)
            .always_on_top(true)
            .skip_taskbar(true)
            .resizable(false)
            .shadow(shadow)
            .center()
            .visible(false)
            .build()
            .map_err(|error| error.to_string())?;

    if hide_on_close {
        let close_handle = window.clone();
        window.on_window_event(move |event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = close_handle.hide();
            }
        });
    }

    position_docked_window_next_to_pet(app, &window, size);
    window.show().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}
