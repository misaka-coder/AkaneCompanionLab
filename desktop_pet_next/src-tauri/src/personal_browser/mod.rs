mod mcp;
mod observation;
mod session;
use serde_json::{json, Value};
pub const TOOL_ID: &str = "browser_page_personal";
pub const SPEC_VERSION: &str = "1.3.0";
pub const SCHEMA_VERSION: u64 = 3;
pub const SCHEMA_HASH: &str =
    "sha256:7971de9703b44afcdc0e8507a2afe4240c51ebe79407fa397f86a72f50ecc46e";
pub fn execute(id: &str, args: &Value) -> Value {
    session::execute(id, args)
}
pub fn valid(args: &serde_json::Map<String, Value>) -> bool {
    let Some(action) = args.get("action").and_then(Value::as_str) else {
        return false;
    };
    if ![
        "connect",
        "list_tabs",
        "select_tab",
        "new_tab",
        "close_tab",
        "disconnect",
        "handoff",
        "current",
        "snapshot",
        "elements",
        "screenshot",
        "read_text",
        "navigate",
        "scroll",
        "click",
        "fill",
        "press",
        "status",
    ]
    .contains(&action)
    {
        return false;
    }
    if action != "connect"
        && ["browser_session_id", "device_epoch"]
            .iter()
            .any(|k| !args.contains_key(*k))
    {
        return false;
    }
    if matches!(action, "scroll" | "click" | "fill" | "press")
        && !args.contains_key("observation_id")
    {
        return false;
    }
    if match action {
        "select_tab" | "close_tab" => !args.contains_key("tab_id"),
        "new_tab" => !args.contains_key("url") || !args.contains_key("request_key"),
        "navigate" => !args.contains_key("url"),
        "click" => !args.contains_key("ref"),
        "fill" => !args.contains_key("ref") || !args.contains_key("text"),
        "press" => !args.contains_key("key"),
        _ => false,
    } {
        return false;
    }
    args.iter().all(|(key, v)| match key.as_str() {
        "action" => true,
        "browser_session_id" | "device_epoch" | "tab_id" | "observation_id" | "ref" => {
            v.as_str().is_some_and(|v| !v.is_empty() && v.len() <= 160)
        }
        "cursor" => {
            matches!(action, "snapshot" | "elements" | "read_text")
                && v.as_str()
                    .is_some_and(|v| !v.is_empty() && v.chars().count() <= 160)
        }
        "url" => v.as_str().is_some_and(|v| {
            v.chars().count() <= 1600
                && (!matches!(action, "new_tab" | "navigate") || !v.trim().is_empty())
        }),
        "request_key" => {
            matches!(action, "new_tab" | "status")
                && v.as_str().is_some_and(|v| {
                    (8..=64).contains(&v.len())
                        && v.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
                })
        }
        "text" => v
            .as_str()
            .is_some_and(|v| v.chars().count() <= 500 && !v.contains(['\r', '\n', '\t', '\0'])),
        "key" => v.as_str().is_some_and(|v| {
            [
                "Enter",
                "Escape",
                "Tab",
                "ArrowDown",
                "ArrowUp",
                "ArrowLeft",
                "ArrowRight",
                "PageDown",
                "PageUp",
                "Home",
                "End",
            ]
            .contains(&v)
        }),
        "scroll_delta" => v.as_i64().is_some_and(|v| (-2400..=2400).contains(&v)),
        "observation_mode" => matches!(v.as_str(), Some("text" | "hybrid" | "visual")),
        _ => false,
    })
}
#[tauri::command]
pub async fn configure_personal_browser(enabled: bool) -> Value {
    crate::device_control::request("chrome_configure", json!({"enabled":enabled})).await
}
#[tauri::command]
pub async fn get_personal_browser_status() -> Value {
    crate::device_control::request("chrome_status", json!({})).await
}
#[tauri::command]
pub async fn check_personal_browser_connection() -> Value {
    crate::device_control::request("chrome_check", json!({})).await
}
#[tauri::command]
pub async fn disconnect_personal_browser() -> Value {
    crate::device_control::request("chrome_disconnect", json!({})).await
}
pub(crate) fn local_control(action: &str, args: &Value) -> Value {
    match action {
        "chrome_status" => session::status(),
        "chrome_check" => session::check_connection(),
        "chrome_disconnect" => session::disconnect(),
        "chrome_configure" => args["enabled"]
            .as_bool()
            .map(session::configure)
            .unwrap_or_else(|| fail("invalid_control_arguments")),
        _ => fail("unknown_local_control"),
    }
}
pub fn connection_closed(epoch: &str) {
    session::connection_closed(epoch);
}
pub fn fail(reason: &str) -> Value {
    let mut out = crate::computer_use::protocol::fail(reason);
    out["backend"] = json!("personal_chrome");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn personal_cursor_requires_read_action_and_session() {
        for action in ["snapshot", "elements", "read_text"] {
            let base = json!({"action":action,"browser_session_id":"session","device_epoch":"epoch","cursor":"页".repeat(160)});
            assert!(valid(base.as_object().unwrap()));
            for cursor in [json!(""), json!("x".repeat(161)), json!(false), Value::Null] {
                let mut args = base.clone();
                args["cursor"] = cursor;
                assert!(!valid(args.as_object().unwrap()));
            }
            for key in ["action", "browser_session_id", "device_epoch"] {
                let mut args = base.as_object().unwrap().clone();
                args.remove(key);
                assert!(!valid(&args));
            }
        }
        for action in [
            "connect",
            "current",
            "screenshot",
            "navigate",
            "scroll",
            "click",
            "fill",
            "press",
            "status",
            "new_tab",
            "close_tab",
            "list_tabs",
            "select_tab",
            "disconnect",
            "handoff",
        ] {
            let mut args = json!({"action":action,"browser_session_id":"session","device_epoch":"epoch",
                "cursor":"cursor","observation_id":"obs","url":"https://example.com/","ref":"1_1","text":"draft","key":"Enter","tab_id":"tab"});
            if action == "new_tab" {
                args["request_key"] = json!("tab-test-0001");
            }
            assert!(!valid(args.as_object().unwrap()));
        }
    }

    #[test]
    fn personal_navigate_does_not_require_observation() {
        let args = json!({"action":"navigate","browser_session_id":"session","device_epoch":"epoch","url":"https://example.com/"});
        assert!(valid(args.as_object().unwrap()));
        for action in ["scroll", "click", "fill", "press"] {
            let args = json!({"action":action,"browser_session_id":"session","device_epoch":"epoch","ref":"1_1","text":"draft","key":"Enter"});
            assert!(!valid(args.as_object().unwrap()));
        }
    }
}
