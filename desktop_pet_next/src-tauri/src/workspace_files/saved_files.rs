//! Only a finished native save may authorize Explorer to reveal a destination.
use std::{
    collections::VecDeque,
    path::{Path, PathBuf},
    sync::Mutex,
};

use crate::character_packs::storage::write_bytes_atomic;
use crate::local_files::system_open::reveal_path_in_file_manager;
use tauri::WebviewWindow;

static SAVED: Mutex<VecDeque<String>> = Mutex::new(VecDeque::new());

pub(super) fn remember_saved(path: &str) {
    let mut saved = SAVED.lock().unwrap_or_else(|p| p.into_inner());
    saved.retain(|p| p != path);
    saved.push_back(path.to_owned());
    if saved.len() > 64 {
        saved.pop_front();
    }
}

fn authorize_reveal(label: &str, path: &str) -> Result<(), String> {
    if label != "workbench"
        || !SAVED
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .contains(&path.to_owned())
    {
        return Err("saved_path_unregistered".into());
    }
    if !Path::new(path).is_file() {
        return Err("saved_file_missing".into());
    }
    Ok(())
}

#[tauri::command]
pub(crate) fn reveal_saved_workbench_file(
    window: WebviewWindow,
    path: String,
) -> Result<(), String> {
    authorize_reveal(window.label(), &path)?;
    reveal_path_in_file_manager(Path::new(&path)).map_err(|_| "saved_reveal_failed".into())
}

pub(super) fn save_as(
    bytes: &[u8],
    choose: impl FnOnce() -> Result<Option<PathBuf>, String>,
) -> Result<serde_json::Value, String> {
    let Some(path) = choose()? else {
        return Ok(serde_json::json!({"ok": false, "action": "save_as", "cancelled": true}));
    };
    let name = path.to_str().ok_or("save_path_invalid")?;
    write_bytes_atomic(&path, bytes).map_err(|_| "save_write_failed".to_string())?;
    remember_saved(name);
    Ok(serde_json::json!({"ok": true, "action": "save_as", "path": name}))
}

#[cfg(windows)]
pub(super) fn choose_target(window: &WebviewWindow, name: &str) -> Result<Option<PathBuf>, String> {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt};
    use windows::{
        core::{Result as WinResult, HSTRING},
        Win32::{
            Foundation::ERROR_CANCELLED,
            System::Com::{
                CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize,
                CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED,
            },
            UI::Shell::{
                FileSaveDialog, IFileSaveDialog, FOS_FORCEFILESYSTEM, FOS_NOCHANGEDIR,
                FOS_OVERWRITEPROMPT, FOS_PATHMUSTEXIST, SIGDN_FILESYSPATH,
            },
        },
    };
    let owner = window
        .hwnd()
        .map_err(|_| "save_dialog_failed".to_string())?;
    struct Apartment;
    impl Drop for Apartment {
        fn drop(&mut self) {
            unsafe { CoUninitialize() }
        }
    }
    // All COM interfaces live on this blocking worker until the modal dialog closes.
    let choose = || -> WinResult<Option<PathBuf>> {
        unsafe {
            CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok()?;
            let _apartment = Apartment;
            let dialog: IFileSaveDialog =
                CoCreateInstance(&FileSaveDialog, None, CLSCTX_INPROC_SERVER)?;
            dialog.SetOptions(
                dialog.GetOptions()?
                    | FOS_FORCEFILESYSTEM
                    | FOS_NOCHANGEDIR
                    | FOS_OVERWRITEPROMPT
                    | FOS_PATHMUSTEXIST,
            )?;
            dialog.SetTitle(&HSTRING::from("另存为"))?;
            dialog.SetFileName(&HSTRING::from(name))?;
            if let Some(ext) = Path::new(name).extension().and_then(|s| s.to_str()) {
                dialog.SetDefaultExtension(&HSTRING::from(ext))?;
            }
            match dialog.Show(Some(owner)) {
                Err(e) if e.code() == ERROR_CANCELLED.to_hresult() => return Ok(None),
                result => result?,
            }
            let wide = dialog.GetResult()?.GetDisplayName(SIGDN_FILESYSPATH)?;
            let path = OsString::from_wide(wide.as_wide());
            CoTaskMemFree(Some(wide.0.cast()));
            Ok(Some(path.into()))
        }
    };
    choose().map_err(|_| "save_dialog_failed".into())
}

#[cfg(not(windows))]
pub(super) fn choose_target(_: &WebviewWindow, _: &str) -> Result<Option<PathBuf>, String> {
    Err("save_dialog_unavailable".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    #[test]
    fn only_confirmed_successful_saves_grant_reveal() {
        let root = crate::runtime::files::unique_staging_path(&std::env::temp_dir(), "save-test");
        fs::create_dir(&root).unwrap();
        let path = root.join("使用者改名.bin");
        let name = path.to_str().unwrap();
        fs::write(&path, b"original").unwrap();
        assert!(authorize_reveal("workbench", name).is_err());
        assert_eq!(save_as(b"ignored", || Ok(None)).unwrap()["cancelled"], true);
        assert!(save_as(b"ignored", || Err("save_dialog_failed".into())).is_err());
        assert_eq!(fs::read(&path).unwrap(), b"original");
        // Some(path) is emitted only after Windows has confirmed overwrite.
        let bytes = [0, 0xff, 3, 0];
        assert_eq!(
            save_as(&bytes, || Ok(Some(path.clone()))).unwrap()["path"],
            name
        );
        assert_eq!(fs::read(&path).unwrap(), bytes);
        assert!(authorize_reveal("workbench", name).is_ok());
        assert!(authorize_reveal("main", name).is_err());
        let bad = path.join("cannot-create-here");
        assert_eq!(
            save_as(&bytes, || Ok(Some(bad.clone()))).unwrap_err(),
            "save_write_failed"
        );
        assert!(authorize_reveal("workbench", bad.to_str().unwrap()).is_err());
        fs::remove_dir_all(root).unwrap();
        assert_eq!(
            authorize_reveal("workbench", name).unwrap_err(),
            "saved_file_missing"
        );
    }
}
