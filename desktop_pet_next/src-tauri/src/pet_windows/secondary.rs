use super::focus::focus_existing_window;
use tauri::{AppHandle, Emitter, WebviewUrl, WebviewWindowBuilder};

use crate::runtime::config::env_flag_enabled;
static WORKBENCH_WINDOW_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

pub(crate) fn sanitize_settings_page(raw: Option<&str>) -> Option<&'static str> {
    match raw.map(str::trim).unwrap_or("") {
        "capabilities" => Some("capabilities"),
        "perception" => Some("perception"),
        "appearance" => Some("appearance"),
        "character" => Some("character"),
        "model" => Some("model"),
        "voice" => Some("voice"),
        "memory" => Some("memory"),
        "messages" => Some("messages"),
        "system" => Some("system"),
        _ => None,
    }
}

pub(crate) fn workbench_settings_url_for(
    open_qq_setup: bool,
    open_model_settings: bool,
    requested_page: Option<&str>,
) -> String {
    let page = sanitize_settings_page(requested_page).or_else(|| {
        if open_qq_setup {
            Some("messages")
        } else if open_model_settings {
            Some("model")
        } else {
            None
        }
    });
    match page {
        Some(page) => format!("workbench.html?settings=1&settingsPage={page}"),
        None => "workbench.html?settings=1".to_string(),
    }
}

fn resolve_startup_settings_page(requested_page: Option<&str>) -> Option<&'static str> {
    sanitize_settings_page(requested_page).or_else(|| {
        if env_flag_enabled("AKANE_OPEN_QQ_SETUP") {
            Some("messages")
        } else if env_flag_enabled("AKANE_OPEN_MODEL_SETTINGS") {
            Some("model")
        } else {
            None
        }
    })
}

#[cfg(test)]
pub(crate) fn settings_window_url_for(open_model_settings: bool) -> String {
    workbench_settings_url_for(false, open_model_settings, None)
}

#[allow(dead_code)]
pub(crate) fn settings_window_url() -> String {
    workbench_settings_url_for(
        env_flag_enabled("AKANE_OPEN_QQ_SETUP"),
        env_flag_enabled("AKANE_OPEN_MODEL_SETTINGS"),
        None,
    )
}

#[tauri::command]
pub(crate) async fn open_settings_window(
    app: AppHandle,
    page: Option<String>,
) -> Result<(), String> {
    let target_page = resolve_startup_settings_page(page.as_deref());
    let _guard = WORKBENCH_WINDOW_LOCK.lock().await;
    if focus_existing_window(&app, "workbench")? {
        let _ = app.emit_to(
            "workbench",
            "akane-workbench-open-settings",
            serde_json::json!({ "page": target_page }),
        );
        return Ok(());
    }

    let url = workbench_settings_url_for(
        env_flag_enabled("AKANE_OPEN_QQ_SETUP"),
        env_flag_enabled("AKANE_OPEN_MODEL_SETTINGS"),
        page.as_deref(),
    );
    let window = WebviewWindowBuilder::new(&app, "workbench", WebviewUrl::App(url.into()))
        .title("她的书桌 · Agent 工作台")
        .inner_size(1440.0, 920.0)
        .min_inner_size(760.0, 560.0)
        .resizable(true)
        .decorations(true)
        .always_on_top(false)
        .skip_taskbar(false)
        .center()
        .visible(true)
        .build()
        .map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) async fn open_workspace_window(app: AppHandle) -> Result<(), String> {
    if focus_existing_window(&app, "workspace")? {
        return Ok(());
    }

    let builder =
        WebviewWindowBuilder::new(&app, "workspace", WebviewUrl::App("workspace.html".into()))
            .title("Akane Next 手边物品")
            .inner_size(760.0, 620.0)
            .min_inner_size(520.0, 420.0)
            .resizable(true)
            .decorations(true)
            .always_on_top(false)
            .skip_taskbar(false)
            .center()
            .visible(true);

    let window = builder.build().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) async fn open_workbench_window(app: AppHandle) -> Result<(), String> {
    let _guard = WORKBENCH_WINDOW_LOCK.lock().await;
    if focus_existing_window(&app, "workbench")? {
        return Ok(());
    }
    let window = WebviewWindowBuilder::new(&app, "workbench", WebviewUrl::App("workbench.html".into()))
        .title("她的书桌 · Agent 工作台")
        .inner_size(1440.0, 920.0)
        .min_inner_size(760.0, 560.0)
        .resizable(true)
        .decorations(true)
        .always_on_top(false)
        .skip_taskbar(false)
        .center()
        .visible(true)
        .build().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) async fn open_shop_window(app: AppHandle) -> Result<(), String> {
    if focus_existing_window(&app, "shop")? {
        return Ok(());
    }

    let builder = WebviewWindowBuilder::new(&app, "shop", WebviewUrl::App("shop.html".into()))
        .title("Akane · 片刻小卖铺")
        .inner_size(820.0, 690.0)
        .min_inner_size(480.0, 420.0)
        .resizable(true)
        .decorations(true)
        .always_on_top(false)
        .skip_taskbar(false)
        .center()
        .visible(true);

    let window = builder.build().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) async fn open_workshop_window(app: AppHandle) -> Result<(), String> {
    if focus_existing_window(&app, "workshop")? {
        return Ok(());
    }

    let builder =
        WebviewWindowBuilder::new(&app, "workshop", WebviewUrl::App("workshop.html".into()))
            .title("角色工坊")
            .inner_size(860.0, 620.0)
            .min_inner_size(640.0, 460.0)
            .resizable(true)
            .decorations(true)
            .always_on_top(false)
            .skip_taskbar(false)
            .center()
            .visible(true);

    let window = builder.build().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}
