use crate::pet_windows::secondary::{
    sanitize_settings_page, settings_window_url_for, workbench_settings_url_for,
};

#[test]
fn control_center_uses_one_canonical_entry() {
    assert_eq!(settings_window_url_for(false), "workbench.html?settings=1");
    assert_eq!(
        settings_window_url_for(true),
        "workbench.html?settings=1&settingsPage=model"
    );
    assert_eq!(
        workbench_settings_url_for(true, false, None),
        "workbench.html?settings=1&settingsPage=messages"
    );
    assert_eq!(
        workbench_settings_url_for(true, true, Some("capabilities")),
        "workbench.html?settings=1&settingsPage=capabilities"
    );
    assert_eq!(sanitize_settings_page(Some("invalid")), None);
}
