use super::focus::focus_existing_window;
use tauri::{AppHandle, WebviewUrl, WebviewWindowBuilder};

// Panel and main may request this window together; create only one labeled window.
static MESH_TRIAL_WINDOW_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[tauri::command]
pub(crate) async fn open_mesh_trial_window(app: AppHandle) -> Result<(), String> {
    let _guard = MESH_TRIAL_WINDOW_LOCK.lock().await;
    if focus_existing_window(&app, "mesh-trial")? {
        return Ok(());
    }

    let window = WebviewWindowBuilder::new(
        &app,
        "mesh-trial",
        WebviewUrl::App("mesh-trial.html".into()),
    )
    .title("动态立绘试用")
    .inner_size(420.0, 720.0)
    .min_inner_size(320.0, 480.0)
    .transparent(true)
    .decorations(false)
    .shadow(false)
    .resizable(true)
    .always_on_top(true)
    .skip_taskbar(false)
    .center()
    .visible(true)
    .build()
    .map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}
