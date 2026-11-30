use super::{fail, mcp::Client, observation};
#[path = "tabs.rs"]
mod tabs;
#[cfg(test)]
#[path = "tabs_tests.rs"]
mod tabs_tests;
use crate::computer_use::protocol::string;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Mutex, OnceLock,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
static ENABLED: AtomicBool = AtomicBool::new(false);
static STATE: OnceLock<Mutex<Option<Session>>> = OnceLock::new();
static COUNTER: AtomicU64 = AtomicU64::new(0);
static LEDGER: OnceLock<Mutex<crate::device_operation_ledger::DeviceOperationLedger>> =
    OnceLock::new();
static GENERATION: AtomicU64 = AtomicU64::new(0);
static CHECKING: AtomicBool = AtomicBool::new(false);
static CONNECTION: OnceLock<Mutex<Connection>> = OnceLock::new();
static OWNER_EPOCH: OnceLock<Mutex<String>> = OnceLock::new();
#[derive(Default)]
struct Connection {
    status: &'static str,
    error: &'static str,
    adapter_ready: bool,
    tab_count: Option<usize>,
}
fn publish_connection(
    generation: u64,
    status: &'static str,
    error: &'static str,
    adapter_ready: bool,
    tab_count: Option<usize>,
) {
    if let Ok(mut value) = CONNECTION.get_or_init(Default::default).lock() {
        if GENERATION.load(Ordering::SeqCst) == generation {
            *value = Connection {
                status,
                error,
                adapter_ready,
                tab_count,
            };
        }
    }
}
fn clear_session(state: &mut Option<Session>) {
    if let Some(old) = state.take() {
        if let Ok(mut epoch) = OWNER_EPOCH.get_or_init(Default::default).lock() {
            epoch.clear();
        }
        if !old.scope.is_empty() {
            crate::control_lease::release("browser_page", &old.scope, &old.epoch);
        }
    }
}
fn clear_stale_session() {
    if let Ok(mut state) = STATE.get_or_init(Default::default).try_lock() {
        if state
            .as_ref()
            .is_some_and(|s| s.generation != GENERATION.load(Ordering::SeqCst))
        {
            clear_session(&mut state);
        }
    }
}
fn reference(kind: &str) -> String {
    format!(
        "{kind}_{:x}_{:x}",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis(),
        COUNTER.fetch_add(1, Ordering::Relaxed)
    )
}
struct Observation {
    id: String,
    tree: Value,
    captured: Instant,
    lease_revision: u64,
    exposed_refs: HashSet<String>,
    next_offsets: HashSet<usize>,
    view: observation::View,
    rows: Vec<Value>,
    captured_all: bool,
    truncated: bool,
}
struct Session {
    scope: String,
    epoch: String,
    id: String,
    client: Option<Client>,
    tabs: HashMap<String, Value>,
    owned_tabs: HashMap<String, u64>,
    selected: String,
    observation: Option<Observation>,
    connection_status: &'static str,
    generation: u64,
    deadline: Option<Instant>,
    recovery: Option<Value>,
}
pub fn configure(enabled: bool) -> Value {
    if enabled {
        if let Err(reason) = crate::control_lease::resume() {
            return fail(reason);
        }
    }
    ENABLED.store(enabled, Ordering::SeqCst);
    if !enabled {
        crate::control_lease::stop();
        disconnect();
    }
    status()
}
pub fn status() -> Value {
    let mut result = json!({"ok":true,"enabled":ENABLED.load(Ordering::SeqCst),"connected":false,"adapter_ready":false,"status":"idle","error":"","tab_count":null});
    result["check_in_progress"] = json!(CHECKING.load(Ordering::SeqCst));
    // Never wait on the session mutex held by adapter initialization/Chrome consent.
    if let Ok(value) = CONNECTION.get_or_init(Default::default).lock() {
        result["connected"] = json!(value.status == "connected");
        result["adapter_ready"] = json!(value.adapter_ready);
        result["status"] = json!(if value.status.is_empty() {
            "idle"
        } else {
            value.status
        });
        result["error"] = json!(value.error);
        result["tab_count"] = json!(value.tab_count);
    }
    result
}
pub fn disconnect() -> Value {
    let generation = GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
    publish_connection(generation, "disconnected", "", false, None);
    clear_stale_session();
    status()
}
pub fn check_connection() -> Value {
    if !ENABLED.load(Ordering::SeqCst) {
        return fail("personal_chrome_disabled");
    }
    if CHECKING
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return status();
    }
    let generation = GENERATION.load(Ordering::SeqCst);
    publish_connection(generation, "checking", "", false, None);
    // The authenticated local-control pipe has a short deadline. Return now and
    // let status polling observe this one worker; never block UI/stop/disable.
    std::thread::spawn(move || {
        let result = check_connection_with(generation, Client::start);
        if let Err(reason) = result {
            if reason != "chrome_connection_pending_check_browser" {
                publish_connection(generation, "connection_failed", reason, false, None);
            }
        }
        clear_stale_session();
        CHECKING.store(false, Ordering::SeqCst);
    });
    status()
}
fn check_connection_with(
    generation: u64,
    start: impl FnOnce() -> Result<Client, &'static str>,
) -> Result<(), &'static str> {
    let mut state = STATE
        .get_or_init(Default::default)
        .try_lock()
        .map_err(|_| "browser_busy")?;
    if generation != GENERATION.load(Ordering::SeqCst) || !ENABLED.load(Ordering::SeqCst) {
        return Err("browser_session_expired");
    }
    // An existing task keeps its actual scope/epoch/lease. The local check never
    // selects a tab, grants input, or takes ownership from computer_use.
    let _lease = if let Some(s) = state.as_ref().filter(|s| !s.scope.is_empty()) {
        if !crate::control_lease::epoch_valid(&s.epoch) {
            return Err("device_epoch_expired");
        }
        Some(crate::control_lease::acquire_read(
            "browser_page",
            &s.scope,
            &s.epoch,
            false,
        )?)
    } else {
        None
    };
    ensure_session(&mut state, "", "", generation, start)?;
    let session = state.as_mut().unwrap();
    session.deadline = Some(Instant::now() + Duration::from_secs(24));
    // Discard all page metadata; settings retain only a count, not page evidence.
    let result = session.call("list_pages", json!({}))?;
    let count = result["structuredContent"]["pages"]
        .as_array()
        .ok_or("chrome_pages_unavailable")?
        .len();
    session.connection_status = "connected";
    publish_connection(generation, "connected", "", true, Some(count));
    Ok(())
}
fn ensure_session(
    state: &mut Option<Session>,
    scope: &str,
    epoch: &str,
    generation: u64,
    start: impl FnOnce() -> Result<Client, &'static str>,
) -> Result<(), &'static str> {
    if generation != GENERATION.load(Ordering::SeqCst) || !ENABLED.load(Ordering::SeqCst) {
        return Err("browser_session_expired");
    }
    if state.as_ref().is_some_and(|s| {
        s.generation == generation
            && s.client.is_some()
            && (scope.is_empty() || s.scope.is_empty() || (s.scope == scope && s.epoch == epoch))
    }) {
        let s = state.as_mut().unwrap();
        if !scope.is_empty() && s.scope.is_empty() {
            // Adopt only an unowned local connector after the broker acquired
            // its real lease. No local tab/observation evidence crosses over.
            s.scope = scope.into();
            s.epoch = epoch.into();
            s.id = reference("browser");
            if let Ok(mut owner) = OWNER_EPOCH.get_or_init(Default::default).lock() {
                *owner = epoch.into();
            }
            s.tabs.clear();
            s.owned_tabs.clear();
            s.selected.clear();
            s.observation = None;
        }
        return Ok(());
    }
    clear_session(state);
    publish_connection(generation, "adapter_starting", "", false, None);
    let client = start().map_err(|reason| {
        publish_connection(generation, "connection_failed", reason, false, None);
        reason
    })?;
    if generation != GENERATION.load(Ordering::SeqCst) || !ENABLED.load(Ordering::SeqCst) {
        return Err("browser_session_expired");
    }
    *state = Some(Session {
        scope: scope.into(),
        epoch: epoch.into(),
        id: reference("browser"),
        client: Some(client),
        tabs: HashMap::new(),
        owned_tabs: HashMap::new(),
        selected: String::new(),
        observation: None,
        connection_status: "adapter_ready",
        generation,
        deadline: None,
        recovery: None,
    });
    if let Ok(mut owner) = OWNER_EPOCH.get_or_init(Default::default).lock() {
        *owner = epoch.into();
    }
    publish_connection(generation, "adapter_ready", "", true, None);
    Ok(())
}
pub fn connection_closed(epoch: &str) {
    let invalidated = if let Ok(owner) = OWNER_EPOCH.get_or_init(Default::default).lock() {
        if !owner.is_empty() && *owner == epoch {
            let generation = GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
            publish_connection(generation, "disconnected", "", false, None);
            true
        } else {
            false
        }
    } else {
        false
    };
    if invalidated {
        clear_stale_session();
    }
    // If a request is in flight, the connection guard's global stop still
    // prevents the next effect; its next epoch cannot reuse the old session.
}
pub fn execute(invocation: &str, args: &Value) -> Value {
    let scope = string(args, "_control_scope");
    let epoch = string(args, "_device_epoch");
    if scope.len() != 64 || epoch.is_empty() {
        return fail("caller_scope_missing");
    }
    if !crate::control_lease::epoch_valid(epoch) {
        return fail("device_epoch_expired");
    }
    let generation = GENERATION.load(Ordering::SeqCst);
    // New-page receipts remain queryable even while the session is busy or
    // this epoch has exhausted its budget for new operations.
    if let Some(mut pending) = tabs::receipt_status(args, scope, epoch, generation) {
        pending["operation_id"] = json!(invocation);
        return pending;
    }
    let (key, digest) = tabs::operation_identity(args, scope, epoch, invocation, generation);
    let ledger = LEDGER.get_or_init(Default::default);
    {
        let Ok(mut ledger) = ledger.lock() else {
            return fail("operation_ledger_unavailable");
        };
        let mut pending = json!({"ok":false,"backend":"personal_chrome","device_epoch":epoch,
            "operation_id":invocation,"action_state":"unknown","observation_state":"failed",
            "reason":"executing","next_action":"wait_or_query_status_do_not_replay"});
        if string(args, "action") == "new_tab" {
            pending["request_key"] = args["request_key"].clone();
            pending["browser_session_id"] = args["browser_session_id"].clone();
        }
        match ledger.reserve(epoch, key.clone(), digest.clone(), pending) {
            Ok(Some(result)) => return result,
            Ok(None) => {}
            Err(reason) => {
                let mut result = fail(reason);
                if reason == "operation_budget_exhausted" {
                    result["next_action"] = json!(
                        "reconnect_device_before_new_operations_existing_receipts_remain_queryable"
                    );
                }
                return result;
            }
        }
    }
    let mut result = run(args, scope, epoch, generation);
    if generation != GENERATION.load(Ordering::SeqCst) {
        clear_stale_session();
        // An input may already have executed before stop/disconnect. Preserve
        // its actual receipt rather than turning it into a retryable failure.
        if result["action_state"] == "executed" || result["action_state"] == "unknown" {
            result["ok"] = json!(false);
            result["observation_state"] = json!("failed");
            result["reason"] = json!("browser_session_expired");
            result["next_action"] = json!("do_not_replay");
            if result.get("owned").is_some() {
                result["owned"] = json!(false);
            }
        } else {
            result = fail("browser_session_expired");
        }
    }
    result["backend"] = json!("personal_chrome");
    result["device_epoch"] = json!(epoch);
    result["operation_id"] = json!(invocation);
    let mut retained = result.clone();
    if let Some(shots) = retained
        .get_mut("screenshots")
        .and_then(Value::as_array_mut)
    {
        for shot in shots {
            if let Some(obj) = shot.as_object_mut() {
                obj.remove("imageBase64");
            }
        }
    }
    if let Ok(mut ledger) = ledger.lock() {
        ledger.complete(epoch, &key, &digest, retained);
    }
    result
}
fn run(args: &Value, scope: &str, epoch: &str, generation: u64) -> Value {
    if generation != GENERATION.load(Ordering::SeqCst) {
        return fail("browser_session_expired");
    }
    let action = string(args, "action");
    if action == "disconnect" {
        let Ok(mut state) = STATE.get_or_init(Default::default).try_lock() else {
            return fail("browser_busy");
        };
        if !state.as_ref().is_some_and(|s| {
            s.scope == scope && s.epoch == epoch && s.id == string(args, "browser_session_id")
        }) || string(args, "device_epoch") != epoch
        {
            return fail("browser_session_mismatch");
        }
        clear_session(&mut state);
        crate::control_lease::release("browser_page", scope, epoch);
        publish_connection(
            GENERATION.load(Ordering::SeqCst),
            "disconnected",
            "",
            false,
            None,
        );
        return json!({"ok":true,"action_state":"not_started","observation_state":"complete","status":"disconnected"});
    }
    if !ENABLED.load(Ordering::SeqCst) && action != "disconnect" {
        return fail("personal_chrome_disabled");
    }
    let readonly = matches!(
        action,
        "connect"
            | "list_tabs"
            | "select_tab"
            | "status"
            | "current"
            | "snapshot"
            | "elements"
            | "screenshot"
            | "read_text"
    );
    let acquire = if readonly {
        crate::control_lease::acquire_read
    } else {
        crate::control_lease::acquire
    };
    let mut lease = match acquire("browser_page", scope, epoch, action == "connect") {
        Ok(v) => v,
        Err(r) => return fail(r),
    };
    let Ok(mut state) = STATE.get_or_init(Default::default).try_lock() else {
        return fail("browser_busy");
    };
    if action == "connect" {
        // Shared lease acquisition already guards active owners; an idle owner
        // may be replaced here, together with all of its tab/observation evidence.
        if let Err(reason) = ensure_session(&mut state, scope, epoch, generation, Client::start) {
            return fail(reason);
        }
        let mut out = success(state.as_ref().unwrap());
        out["capabilities"] = json!({"text":true,"screenshot":true,"element_actions":true,"coordinates":false,"download_transfer":false,"native_window_identity":false});
        out["next_action"] = json!("list_tabs_requires_chrome_connection_permission");
        return out;
    }
    let Some(session) = state.as_mut() else {
        return fail("browser_not_connected");
    };
    session.deadline = Some(Instant::now() + Duration::from_secs(24));
    if session.scope != scope
        || session.epoch != epoch
        || string(args, "device_epoch") != epoch
        || string(args, "browser_session_id") != session.id
    {
        return fail("browser_session_mismatch");
    }
    if !string(args, "cursor").is_empty() {
        return session.continue_observation(args);
    }
    if action == "handoff" {
        if session.generation != GENERATION.load(Ordering::SeqCst) {
            return fail("browser_session_expired");
        }
        session.observation = None;
        lease.handoff("computer_use");
        let mut out = success(session);
        out["next_action"] = json!("computer_use.list_windows_and_select_window");
        return out;
    }
    if action == "status" {
        if !string(args, "request_key").is_empty() {
            return tabs::operation_status(session, args);
        }
        return success(session);
    }
    if action == "list_tabs" {
        return match session.list_tabs() {
            Ok(v) => v,
            Err(r) => {
                let mut out = fail(r);
                if r == "chrome_connection_pending_check_browser" {
                    out["browser_session_id"] = json!(session.id);
                    out["status"] = json!("connecting");
                    out["next_action"] =
                        json!("check_chrome_connection_then_list_tabs_same_session");
                }
                out
            }
        };
    }
    if action == "select_tab" {
        let tab = string(args, "tab_id");
        if !session.tabs.contains_key(tab) {
            return fail("tab_reference_expired");
        }
        session.selected = tab.into();
        session.observation = None;
        // Page-ID routing is explicit; selecting does not steal OS foreground.
        let page = session.page_id().unwrap();
        if let Err(r) = session.call("select_page", json!({"pageId":page,"bringToFront":false})) {
            return fail(r);
        }
        return observe_with_readiness(session, args, &lease);
    }
    if matches!(action, "new_tab" | "close_tab") {
        if !crate::computer_use::input_enabled() {
            return fail("desktop_input_disabled");
        }
        return session.manage_tab(args, &lease);
    }
    if session.selected.is_empty() {
        return fail("select_tab_required");
    }
    if matches!(
        action,
        "current" | "snapshot" | "elements" | "screenshot" | "read_text"
    ) {
        return observe_with_readiness(session, args, &lease);
    }
    if !crate::computer_use::input_enabled() {
        return fail("desktop_input_disabled");
    }
    let page = match session.page_id() {
        Ok(v) => v,
        Err(r) => return fail(r),
    };
    let target = if action == "navigate" {
        // Navigation has an explicit destination and selected page. Like the
        // managed runner it does not need an unrelated page's frozen contents.
        if let Err(r) = session.verify_page(page) {
            return fail(r);
        }
        Value::Null
    } else {
        let Some(old) = session.observation.as_ref() else {
            return fail("observation_required");
        };
        if old.id != string(args, "observation_id")
            || old.lease_revision != lease.revision
            || old.captured.elapsed().as_secs() > 1800
        {
            return fail("observation_expired");
        }
        let old_tree = old.tree.clone();
        if matches!(action, "click" | "fill") && !old.exposed_refs.contains(string(args, "ref")) {
            return fail("element_reference_not_observed");
        }
        let fresh = match session.snapshot(page) {
            Ok(v) => v,
            Err(r) => return fail(r),
        };
        // Pinned adapter UIDs persist by loaderId/backendNodeId, not tree path.
        // A new document/root (including same-URL reload) invalidates evidence;
        // unrelated clocks, advertisements and list insertions do not.
        if old_tree["url"] != fresh["url"] || old_tree["id"] != fresh["id"] {
            session.observation = None;
            return fail("page_changed_reobserve");
        }
        if matches!(action, "click" | "fill") {
            let uid = string(args, "ref");
            match (find_node(&old_tree, uid), find_node(&fresh, uid)) {
                (Some(old), Some(new)) if target_identity(old) == target_identity(new) => {
                    new.clone()
                }
                _ => return fail("element_changed_reobserve"),
            }
        } else {
            Value::Null
        }
    };
    if target["disabled"] == true || target["role"] == "password" || target["password"] == true {
        return fail("element_unavailable");
    }
    if action == "fill"
        && !matches!(
            target["role"].as_str(),
            Some("textbox" | "searchbox" | "combobox")
        )
    {
        return fail("editable_target_required");
    }
    let tab = session
        .tabs
        .get(&session.selected)
        .cloned()
        .unwrap_or(Value::Null);
    let preview = json!({"action":action,"browser_session_id":session.id,"device_epoch":epoch,"tab_id":session.selected,
        "url":tab["url"],"target_role":target["role"],"target_name":target["name"],
        "text":args["text"],"key":args["key"],"destination":args["url"]});
    let binding = format!(
        "{:x}",
        Sha256::digest(format!("{scope}\0{preview}\0{}", target_identity(&target)).as_bytes())
    );
    let required = requires_approval(args, &target);
    if string(args, "_phase") == "prepare" {
        let mut out = success(session);
        out["authorization"] = json!({"required":required,"binding":binding,"preview":preview});
        return out;
    }
    if required && string(args, "_approval_binding") != binding {
        return fail("specific_approval_required");
    }
    if let Err(r) = lease.check() {
        return fail(r);
    }
    if !ENABLED.load(Ordering::SeqCst) {
        return fail("personal_chrome_disabled");
    }
    if session.generation != GENERATION.load(Ordering::SeqCst) {
        return fail("browser_session_expired");
    }
    let (method, params) = match action {
        "click" => ("click", json!({"pageId":page,"uid":target["id"]})),
        "fill" => (
            "fill",
            json!({"pageId":page,"uid":target["id"],"value":args["text"]}),
        ),
        "press" => ("press_key", json!({"pageId":page,"key":args["key"]})),
        "scroll" => (
            "press_key",
            json!({"pageId":page,"key":if args["scroll_delta"].as_i64().unwrap_or(800)<0{"PageUp"}else{"PageDown"}}),
        ),
        "navigate" => {
            let url = string(args, "url");
            if !public_url(url) {
                return fail("url_not_allowed");
            }
            (
                "navigate_page",
                json!({"pageId":page,"type":"url","url":url,"handleBeforeUnload":"dismiss","timeout":8000}),
            )
        }
        _ => return fail("chrome_action_unsupported"),
    };
    // Click-triggered windows are discovered candidates, never task-owned pages.
    let before_click = if action == "click" {
        match session.refresh_tabs() {
            Ok(pages) => Some(pages),
            Err(r) => return fail(r),
        }
    } else {
        None
    };
    if let Err(r) = session.effect_ready(&lease) {
        return fail(r);
    }
    session.observation = None;
    let result = session.call(method, params);
    let discovered = before_click.map(|before| session.discover_after_click(&before));
    let mut out = match result {
        Ok(_) => {
            let mut out = session.observe(args, lease.revision);
            out["action_state"] = json!("executed");
            out["effect_evidence"] =
                json!({"stage":"action_executed","delivery_confirmed":"unavailable"});
            if action == "fill" {
                out["effect_evidence"]["value_match_at_observation"] =
                    fill_value_match(&out, &target, args);
                if out["effect_evidence"]["value_match_at_observation"] == false {
                    out["next_action"] = json!("inspect_changed_field_value_do_not_replay");
                }
            }
            out
        }
        Err(r) => {
            let mut out = fail(r);
            let not_sent = matches!(
                r,
                "chrome_action_pending_do_not_replay"
                    | "chrome_request_budget_exhausted"
                    | "browser_not_connected"
                    | "chrome_action_unsupported"
            );
            out["action_state"] = json!(if not_sent { "not_started" } else { "unknown" });
            out["next_action"] = json!("observe_do_not_replay");
            out
        }
    };
    if let Some(discovered) = discovered {
        tabs::attach_discovered(&mut out, discovered);
    }
    out
}
fn success(s: &Session) -> Value {
    json!({"ok":true,"action_state":"not_started","observation_state":"complete","browser_session_id":s.id,"tab_id":s.selected})
}
fn fill_value_match(observed: &Value, target: &Value, args: &Value) -> Value {
    observed["elements"]
        .as_array()
        .and_then(|rows| rows.iter().find(|row| row["ref"] == target["id"]))
        .and_then(|row| row["value"].as_str())
        .map(|value| json!(Some(value) == args["text"].as_str()))
        .unwrap_or(Value::Null)
}
fn observe_with_readiness(
    session: &mut Session,
    args: &Value,
    lease: &crate::control_lease::LeaseGuard,
) -> Value {
    let mut out = session.observe(args, lease.revision);
    // Browser observations do not acknowledge or wait for global physical input.
    // Page freshness is rechecked before effects; explicit stop/input permissions
    // and the shared ownership lease still apply throughout this request.
    out["input_ready"] = json!(
        out["ok"] == true
            && session
                .observation
                .as_ref()
                .is_some_and(|o| out["observation_id"] == o.id)
            && crate::computer_use::input_enabled()
            && lease.check().is_ok()
    );
    out
}
fn requires_approval(args: &Value, target: &Value) -> bool {
    if string(args, "_permission_mode") == "trusted_auto_allow" {
        return false;
    }
    match string(args, "action") {
        "click" => target["role"] != "link",
        "press" => !matches!(
            string(args, "key"),
            "Escape"
                | "Tab"
                | "ArrowDown"
                | "ArrowUp"
                | "ArrowLeft"
                | "ArrowRight"
                | "PageDown"
                | "PageUp"
                | "Home"
                | "End"
        ),
        _ => false,
    }
}
impl Session {
    fn call(&mut self, name: &str, args: Value) -> Result<Value, &'static str> {
        let budget = Duration::from_secs(if name == "take_screenshot" { 4 } else { 8 });
        self.call_with_budget(name, args, budget)
    }
    fn call_with_budget(
        &mut self,
        name: &str,
        args: Value,
        budget: Duration,
    ) -> Result<Value, &'static str> {
        let timeout = self
            .deadline
            .map(|deadline| deadline.saturating_duration_since(Instant::now()))
            .unwrap_or(Duration::from_secs(24))
            .min(budget);
        if timeout.is_zero() {
            return Err("chrome_request_budget_exhausted");
        }
        let client = self.client.as_mut().ok_or("browser_not_connected")?;
        let result = client.call_with_timeout(name, args, timeout);
        if let Some((method, _, completed)) = client.take_completed_call() {
            self.recovery = Some(json!({"drained_method":method,"rpc_completed":true,
                "rpc_ok":completed.as_ref().is_ok_and(|value| value["isError"] != true),
                "original_action_receipt":"unchanged_do_not_replay"}));
            if completed
                .as_ref()
                .is_ok_and(|value| value["structuredContent"]["reconnected"] == true)
            {
                self.observation = None;
                self.tabs.clear();
                self.owned_tabs.clear();
                self.selected.clear();
                return Err("browser_reconnected_reselect");
            }
        }
        match result {
            Err("chrome_connection_pending_check_browser") => {
                self.observation = None;
                self.connection_status = "connecting";
                publish_connection(
                    self.generation,
                    "connecting",
                    "chrome_connection_pending_check_browser",
                    true,
                    None,
                );
                Err("chrome_connection_pending_check_browser")
            }
            Err(r @ ("chrome_adapter_timeout" | "chrome_action_pending_do_not_replay")) => {
                // A slow request is not a dead browser. Keep adapter identity,
                // owned tabs and selected page; the next read drains it by ID.
                Err(r)
            }
            Err(r @ ("chrome_adapter_protocol_error" | "chrome_action_unsupported")) => {
                // A complete JSON-RPC error is a failed request, not proof the
                // adapter or Chrome disconnected. Retain tab ownership/session.
                self.observation = None;
                Err(r)
            }
            Err(r) => {
                self.client = None;
                self.observation = None;
                self.connection_status = "connection_failed";
                self.tabs.clear();
                self.owned_tabs.clear();
                self.selected.clear();
                publish_connection(self.generation, "connection_failed", r, false, None);
                Err(r)
            }
            Ok(value) => {
                if value["structuredContent"]["reconnected"] == true {
                    self.observation = None;
                    self.tabs.clear();
                    self.owned_tabs.clear();
                    self.selected.clear();
                    return Err("browser_reconnected_reselect");
                }
                if value["isError"] == true {
                    if name == "list_pages" {
                        self.connection_status = "connection_failed";
                        publish_connection(
                            self.generation,
                            "connection_failed",
                            "chrome_action_failed_or_permission_required",
                            true,
                            None,
                        );
                    }
                    return Err("chrome_action_failed_or_permission_required");
                }
                Ok(value)
            }
        }
    }
    fn page_id(&self) -> Result<u64, &'static str> {
        self.tabs
            .get(&self.selected)
            .and_then(|p| p["id"].as_u64())
            .ok_or("tab_reference_expired")
    }
    fn verify_page(&mut self, page: u64) -> Result<Value, &'static str> {
        let result = self.call("list_pages", json!({}))?;
        let current = result["structuredContent"]["pages"]
            .as_array()
            .and_then(|items| items.iter().find(|p| p["id"] == page))
            .ok_or("tab_closed")?
            .clone();
        if !public_url(current["url"].as_str().unwrap_or("")) {
            return Err("url_not_allowed");
        }
        self.tabs.insert(self.selected.clone(), current.clone());
        Ok(current)
    }
    fn snapshot(&mut self, page: u64) -> Result<Value, &'static str> {
        let before = self.verify_page(page)?;
        let result = self.call("take_snapshot", json!({"pageId":page}))?;
        let mut tree = result["structuredContent"]["snapshot"].clone();
        if !tree.is_object() || tree["id"].as_str().is_none_or(str::is_empty) {
            return Err("chrome_snapshot_unavailable");
        }
        let after = self.verify_page(page)?;
        if before["url"] != after["url"] {
            return Err("page_changed_reobserve");
        }
        tree["url"] = after["url"].clone();
        Ok(tree)
    }
    fn capture_image(
        &mut self,
        page: u64,
        url: &Value,
        budget: Duration,
    ) -> Result<Value, &'static str> {
        let value = self.call_with_budget(
            "take_screenshot",
            json!({"pageId":page,"format":"png","fullPage":false}),
            budget,
        )?;
        if self.verify_page(page)?["url"] != *url {
            self.observation = None;
            return Err("page_changed_reobserve");
        }
        let image = value["content"]
            .as_array()
            .and_then(|items| {
                items
                    .iter()
                    .find(|v| v["type"] == "image" && v["mimeType"] == "image/png")
            })
            .ok_or("chrome_screenshot_unavailable")?;
        use base64::Engine;
        let encoded = image["data"]
            .as_str()
            .filter(|v| v.len() <= 12 * 1024 * 1024)
            .ok_or("chrome_screenshot_unavailable")?;
        let raw = base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .map_err(|_| "chrome_screenshot_unavailable")?;
        if raw.len() < 24 || !raw.starts_with(b"\x89PNG\r\n\x1a\n") {
            return Err("chrome_screenshot_unavailable");
        }
        let width = u32::from_be_bytes(raw[16..20].try_into().unwrap());
        let height = u32::from_be_bytes(raw[20..24].try_into().unwrap());
        Ok(
            json!({"screenshot_id":reference("browser_shot"),"width":width,"height":height,
            "mimeType":"image/png","imageBase64":encoded}),
        )
    }
    fn observe_visual(&mut self) -> Value {
        let page = match self.page_id() {
            Ok(v) => v,
            Err(r) => return fail(r),
        };
        let current = match self.verify_page(page) {
            Ok(v) => v,
            Err(r) => return fail(r),
        };
        // Pixels do not depend on the AX tree. Keep any previous frozen capture
        // separate: this screenshot never claims to refresh its element refs.
        let image = match self.capture_image(page, &current["url"], Duration::from_secs(8)) {
            Ok(image) => image,
            Err(reason) => return fail(reason),
        };
        let mut out = success(self);
        out["view"] = json!("visual");
        out["observation_id"] = json!(reference("browser_obs"));
        out["url"] = current["url"].clone();
        out["title"] = current["title"].clone();
        out["screenshots"] = json!([image]);
        out["complete"] = json!(true);
        if let Some(recovery) = self.recovery.take() {
            out["connection_recovery"] = recovery;
        }
        out
    }
    fn observe(&mut self, args: &Value, revision: u64) -> Value {
        if string(args, "action") == "screenshot" || string(args, "observation_mode") == "visual" {
            return self.observe_visual();
        }
        self.observation = None;
        let page = match self.page_id() {
            Ok(v) => v,
            Err(r) => return fail(r),
        };
        let tree = match self.snapshot(page) {
            Ok(v) => v,
            Err(r) => return fail(r),
        };
        let id = reference("browser_obs");
        let view = observation::View::for_action(string(args, "action"));
        let (rows, captured_all) = observation::project(&tree, view);
        let mut out = success(self);
        out["observation_id"] = json!(id);
        out["url"] = tree["url"].clone();
        out["title"] = tree["name"].clone();
        self.observation = Some(Observation {
            id: id.clone(),
            tree,
            captured: Instant::now(),
            lease_revision: revision,
            exposed_refs: HashSet::new(),
            next_offsets: HashSet::new(),
            view,
            rows,
            captured_all,
            truncated: false,
        });
        self.append_observation_page(&mut out, 0);
        out["screenshots"] = json!([]);
        // Text is sufficient for semantic actions. A requested image is optional
        // evidence, not a prerequisite for keeping an otherwise usable session.
        if string(args, "observation_mode") == "hybrid" {
            match self.capture_image(page, &out["url"], Duration::from_secs(4)) {
                Ok(image) => {
                    out["screenshots"] = json!([image]);
                }
                Err("page_changed_reobserve") => return fail("page_changed_reobserve"),
                Err(r) => {
                    out["observation_state"] = json!("partial");
                    out["reason"] = json!(r);
                }
            }
        }
        if let Some(recovery) = self.recovery.take() {
            out["connection_recovery"] = recovery;
        }
        out
    }
    fn append_observation_page(&mut self, out: &mut Value, offset: usize) {
        let Some(observation) = self.observation.as_mut() else {
            return;
        };
        let page = observation::page(&observation.rows, observation.view, offset);
        observation.exposed_refs.extend(page.refs);
        observation.truncated |= page.truncated;
        out["observation_id"] = json!(observation.id);
        out["url"] = observation.tree["url"].clone();
        out["title"] = observation.tree["name"].clone();
        out["view"] = json!(observation.view.name());
        out.as_object_mut()
            .unwrap()
            .extend(page.data.as_object().unwrap().clone());
        out["total"] = json!(observation.rows.len());
        out["complete"] = json!(
            observation.captured_all
                && !observation.truncated
                && page.end == observation.rows.len()
        );
        if observation.view == observation::View::Text {
            out["text_complete"] = out["complete"].clone();
        }
        out["next_cursor"] = if page.end < observation.rows.len() {
            observation.next_offsets.insert(page.end);
            json!(format!("{}:{}", observation.id, page.end))
        } else {
            Value::Null
        };
        if !observation.captured_all {
            out["reason"] = json!("chrome_snapshot_truncated");
        } else if observation.truncated {
            out["observation_state"] = json!("partial");
            out["reason"] = json!("chrome_snapshot_node_text_truncated");
            out["next_action"] = json!("read_text_for_full_labels");
        }
    }
    fn continue_observation(&mut self, args: &Value) -> Value {
        if !matches!(
            string(args, "action"),
            "snapshot" | "elements" | "read_text"
        ) {
            return fail("snapshot_cursor_action_invalid");
        }
        let Some((id, offset)) = string(args, "cursor").rsplit_once(':') else {
            return fail("snapshot_cursor_invalid");
        };
        let Ok(offset) = offset.parse::<usize>() else {
            return fail("snapshot_cursor_invalid");
        };
        let Some(observation) = self.observation.as_ref() else {
            return fail("observation_expired");
        };
        if id != observation.id
            || offset == 0
            || offset >= observation.rows.len()
            || !observation.next_offsets.contains(&offset)
            || observation.captured.elapsed().as_secs() > 1800
        {
            return fail("snapshot_cursor_invalid");
        }
        let mut out = success(self);
        // This is the same immutable capture, not a new page observation or input.
        self.append_observation_page(&mut out, offset);
        out
    }
}
fn target_identity(node: &Value) -> Value {
    // Identity/meaning and draft state matter; siblings, descendants, focus and
    // live-region chatter do not. Never resolve a vanished UID by tree position.
    let fields = [
        "id",
        "role",
        "name",
        "url",
        "value",
        "disabled",
        "password",
        "checked",
        "selected",
        "expanded",
        "description",
    ];
    Value::Object(
        fields
            .into_iter()
            .filter_map(|key| node.get(key).map(|value| (key.into(), value.clone())))
            .collect(),
    )
}
fn find_node<'a>(tree: &'a Value, id: &str) -> Option<&'a Value> {
    let mut pending = vec![tree];
    while let Some(node) = pending.pop() {
        if node["id"] == id {
            return Some(node);
        }
        if let Some(children) = node["children"].as_array() {
            pending.extend(children.iter().rev());
        }
    }
    None
}
fn public_url(raw: &str) -> bool {
    let Ok(url) = reqwest::Url::parse(raw) else {
        return false;
    };
    if !matches!(url.scheme(), "http" | "https")
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return false;
    }
    let host = url.host_str().unwrap_or("").trim_matches(['[', ']']);
    if host.is_empty()
        || host.eq_ignore_ascii_case("localhost")
        || host.ends_with(".local")
        || host.ends_with(".localhost")
    {
        return false;
    }
    if let Ok(ip) = host.parse::<std::net::IpAddr>() {
        match ip {
            std::net::IpAddr::V4(v) => {
                !v.is_private()
                    && !v.is_loopback()
                    && !v.is_link_local()
                    && !v.is_unspecified()
                    && !v.is_multicast()
                    && !v.is_broadcast()
            }
            std::net::IpAddr::V6(v) => {
                !v.is_loopback()
                    && !v.is_unspecified()
                    && !v.is_multicast()
                    && !v.is_unique_local()
                    && !v.is_unicast_link_local()
            }
        }
    } else {
        host.contains('.')
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn connection_controls_keep_failure_count_and_generation_not_page_evidence() {
        ENABLED.store(true, Ordering::SeqCst);
        disconnect();
        let generation = GENERATION.load(Ordering::SeqCst);
        let mut empty = None;
        assert_eq!(
            ensure_session(&mut empty, "", "", generation, || Err(
                "chrome_adapter_cache_missing"
            )),
            Err("chrome_adapter_cache_missing")
        );
        assert!(empty.is_none());
        assert_eq!(status()["status"], "connection_failed");
        assert_eq!(
            status()["error"],
            "chrome_adapter_cache_missing",
            "failure survives a separate status read"
        );

        check_connection_with(generation, || Ok(super::super::mcp::fixture_client(0))).unwrap();
        assert_eq!(status()["status"], "connected");
        assert_eq!(status()["tab_count"], 1);
        assert!(!status().to_string().contains("SECRET"));
        {
            let mut state = STATE.get_or_init(Default::default).lock().unwrap();
            let old_id = state.as_ref().unwrap().id.clone();
            assert!(
                state.as_ref().unwrap().tabs.is_empty(),
                "settings must not store page metadata"
            );
            ensure_session(
                &mut state,
                &"a".repeat(64),
                "current-epoch",
                generation,
                || panic!("must reuse local connector"),
            )
            .unwrap();
            assert_ne!(state.as_ref().unwrap().id, old_id);
            assert!(state.as_ref().unwrap().tabs.is_empty());
            connection_closed("old-epoch");
            assert_eq!(
                status()["status"],
                "connected",
                "old device epoch cannot close a new owner"
            );
            let started = Instant::now();
            CHECKING.store(true, Ordering::SeqCst);
            assert_eq!(
                check_connection()["ok"],
                true,
                "duplicate check only reads state"
            );
            let disabled = configure(false);
            assert!(
                started.elapsed().as_millis() < 500,
                "disable must not await a held session lock"
            );
            assert_eq!(disabled["enabled"], false);
            assert_eq!(disabled["status"], "disconnected");
            publish_connection(generation, "connected", "", true, Some(99));
            assert_eq!(
                status()["status"],
                "disconnected",
                "late worker cannot overwrite disable"
            );
        }
        CHECKING.store(false, Ordering::SeqCst);
        clear_stale_session();
        assert!(STATE.get().unwrap().lock().unwrap().is_none());
        ENABLED.store(true, Ordering::SeqCst);
        assert_eq!(
            ensure_session(&mut empty, "", "", generation, || panic!(
                "stale request must not start an adapter"
            )),
            Err("browser_session_expired")
        );
        ENABLED.store(false, Ordering::SeqCst);
    }
    #[test]
    fn fill_evidence_reports_exact_difference_without_guessing_its_cause() {
        let observed = json!({"elements":[{"ref":"field","value":"changed"}]});
        let target = json!({"id":"field"});
        assert_eq!(
            fill_value_match(&observed, &target, &json!({"text":" changed "})),
            false
        );
        assert_eq!(
            fill_value_match(&observed, &target, &json!({"text":"changed"})),
            true
        );
        assert_eq!(
            fill_value_match(&json!({"elements":[]}), &target, &json!({"text":"changed"})),
            Value::Null
        );
    }
    #[test]
    fn full_access_uses_only_host_metadata() {
        let target = json!({"role":"button"});
        assert!(requires_approval(&json!({"action":"click"}), &target));
        assert!(requires_approval(
            &json!({"action":"click","permission_mode":"trusted_auto_allow"}),
            &target
        ));
        assert!(!requires_approval(
            &json!({"action":"click","_permission_mode":"trusted_auto_allow"}),
            &target
        ));
        for field in ["permission_mode", "_permission_mode"] {
            let mut args = json!({"action":"connect"});
            args[field] = json!("trusted_auto_allow");
            assert!(!super::super::valid(args.as_object().unwrap()));
        }
    }
    #[test]
    fn snapshot_refs_never_rebind_by_tree_path_or_similar_name() {
        let old = json!({"id":"1_0","role":"RootWebArea","children":[{"id":"1_1","role":"button","name":"Send"}]});
        let new = json!({"id":"2_0","role":"RootWebArea","children":[{"id":"2_1","role":"button","name":"Send"}]});
        assert!(find_node(&new, "1_1").is_none());
        assert_ne!(
            target_identity(&old["children"][0]),
            target_identity(&new["children"][0])
        );
        let mut changed = new;
        changed["children"][0]["name"] = json!("Delete");
        assert_ne!(
            target_identity(&old["children"][0]),
            target_identity(&changed["children"][0])
        );
        assert!(!public_url("http://127.0.0.1/"));
        assert!(!public_url("chrome://settings"));
        assert!(public_url("https://example.com/"));
    }
    #[test]
    #[ignore = "Starts the installed official MCP adapter; discovery only, never calls Chrome"]
    fn official_adapter_discovery() {
        let c = Client::start().unwrap();
        assert!(c.tools.contains("take_snapshot"));
        assert!(!c.tools.contains("evaluate_script"));
    }
    #[test]
    #[ignore = "Owner-authorized real Chrome test; only the separately opened Selenium fixture tab"]
    fn chrome_actions_acceptance() {
        assert_eq!(
            std::env::var("AKANE_CHROME_ACTION_TEST").as_deref(),
            Ok("1")
        );
        const URL: &str = "https://www.selenium.dev/selenium/web/web-form.html";
        assert_eq!(
            crate::computer_use::local_control("configure", &json!({"enabled":true}))["ok"],
            true
        );
        assert_eq!(configure(true)["ok"], true);
        struct Cleanup;
        impl Drop for Cleanup {
            fn drop(&mut self) {
                configure(false);
                crate::computer_use::local_control("configure", &json!({"enabled":false}));
            }
        }
        let _cleanup = Cleanup;
        let mut number = 0;
        let mut call = |mut args: Value| {
            number += 1;
            args["_control_scope"] = json!("d".repeat(64));
            args["_device_epoch"] = json!("chrome-actions-test");
            args["device_epoch"] = json!("chrome-actions-test");
            args["_permission_mode"] = json!("trusted_auto_allow");
            execute(&format!("chrome-action-{number}"), &args)
        };
        let connected = call(json!({"action":"connect"}));
        assert_eq!(connected["ok"], true, "{}", connected["reason"]);
        let session = connected["browser_session_id"].clone();
        let mut listed = call(json!({"action":"list_tabs","browser_session_id":session}));
        for _ in 0..17 {
            if listed["reason"] != "chrome_connection_pending_check_browser" {
                break;
            }
            println!("Chrome connection pending: accept the visible Chrome prompt; the same adapter remains alive");
            listed = call(json!({"action":"list_tabs","browser_session_id":session}));
        }
        assert_eq!(listed["ok"], true, "{}", listed["reason"]);
        let pages: Vec<_> = listed["tabs"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|p| p["url"] == URL)
            .collect();
        assert_eq!(
            pages.len(),
            1,
            "Open exactly one disposable Selenium form tab first"
        );
        let mut observed = call(
            json!({"action":"select_tab","browser_session_id":session,"tab_id":pages[0]["tab_id"],"observation_mode":"text"}),
        );
        assert_eq!(observed["ok"], true, "{}", observed["reason"]);
        let input = observed["elements"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["role"] == "textbox" && e["name"] == "Text input")
            .expect("fixture textbox")["ref"]
            .clone();
        let value = " Akane browser acceptance 中文 ";
        observed = call(
            json!({"action":"fill","browser_session_id":session,"observation_id":observed["observation_id"],"ref":input,"text":value,"observation_mode":"text"}),
        );
        assert_eq!(
            observed["action_state"], "executed",
            "{}",
            observed["reason"]
        );
        let field = observed["elements"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["name"] == "Text input" && e["role"] == "textbox")
            .cloned()
            .unwrap_or(Value::Null);
        let exact_value = field["value"] == value;
        let check_row = observed["elements"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["role"] == "checkbox" && e["name"] == "Default checkbox")
            .expect("fixture checkbox");
        let expected_checked = check_row["checked"] != true;
        let check = check_row["ref"].clone();
        let args = json!({"action":"click","browser_session_id":session,"observation_id":observed["observation_id"],"ref":check,"observation_mode":"text"});
        let mut prepare = args.clone();
        prepare["_phase"] = json!("prepare");
        let prepared = call(prepare);
        assert_eq!(
            prepared["authorization"]["required"], false,
            "full access must reach the device"
        );
        observed = call(args);
        assert_eq!(
            observed["action_state"], "executed",
            "{}",
            observed["reason"]
        );
        assert!(
            observed["elements"]
                .as_array()
                .unwrap()
                .iter()
                .any(|e| e["name"] == "Default checkbox"
                    && (e["checked"] == true) == expected_checked)
        );
        let invalid = call(
            json!({"action":"click","browser_session_id":session,"observation_id":"expired","ref":check,"observation_mode":"text"}),
        );
        assert_eq!(invalid["reason"], "observation_expired");
        let shot = call(
            json!({"action":"screenshot","browser_session_id":session,"observation_mode":"visual"}),
        );
        assert!(
            shot["screenshots"]
                .as_array()
                .is_some_and(|v| !v.is_empty()),
            "{}",
            shot["reason"]
        );
        crate::control_lease::stop();
        let stopped = call(
            json!({"action":"snapshot","browser_session_id":session,"observation_mode":"text"}),
        );
        assert_eq!(stopped["ok"], true);
        assert_eq!(stopped["input_ready"], false);
        let blocked = call(
            json!({"action":"click","browser_session_id":session,"observation_id":stopped["observation_id"],"ref":check}),
        );
        assert_eq!(blocked["reason"], "stopped_requires_local_resume");
        let closed = call(json!({"action":"disconnect","browser_session_id":session}));
        assert_eq!(closed["ok"], true);
        assert!(exact_value, "actual field value must preserve whitespace");
        println!("PASS real Chrome: exact fixture selection, AX refs, fill including spaces/unicode, checkbox, full-access preflight, stale observation rejection, screenshot and detach; no form submission");
    }
    #[test]
    #[ignore = "Requires the owner's explicit Chrome connection consent; read-only"]
    fn chrome_readonly_acceptance() {
        assert_eq!(std::env::var("AKANE_CHROME_READ_TEST").as_deref(), Ok("1"));
        assert_eq!(configure(true)["ok"], true);
        struct Cleanup;
        impl Drop for Cleanup {
            fn drop(&mut self) {
                configure(false);
            }
        }
        let _cleanup = Cleanup;
        let mut number = 0;
        let mut call = |mut args: Value| {
            number += 1;
            args["_control_scope"] = json!("c".repeat(64));
            args["_device_epoch"] = json!("chrome-readonly-test");
            args["device_epoch"] = json!("chrome-readonly-test");
            execute(&format!("chrome-read-{number}"), &args)
        };
        let connected = call(json!({"action":"connect"}));
        assert_eq!(connected["ok"], true, "{}", connected["reason"]);
        let session = connected["browser_session_id"].clone();
        let listed = call(json!({"action":"list_tabs","browser_session_id":session}));
        assert_eq!(listed["ok"], true, "{}", listed["reason"]);
        let pages = listed["tabs"].as_array().expect("structured pages");
        println!(
            "Chrome connected; {} tabs listed (titles and URLs omitted)",
            pages.len()
        );
        // Read-only test preference, not an HWND/tab identity mapping or an
        // authority for input. MCP's selected flag means pages[0], not OS focus.
        #[cfg(windows)]
        let visible = crate::computer_use::visible_chrome_titles_for_readonly_test();
        #[cfg(not(windows))]
        let visible: Vec<String> = Vec::new();
        let page = pages
            .iter()
            .find(|p| {
                p["title"].as_str().is_some_and(|t| {
                    !t.is_empty() && visible.iter().any(|v| v == &format!("{t} - Google Chrome"))
                })
            })
            .or_else(|| pages.first());
        if let Some(page) = page {
            let snapshot = call(
                json!({"action":"select_tab","browser_session_id":session,"tab_id":page["tab_id"],"observation_mode":"text"}),
            );
            assert_eq!(snapshot["ok"], true, "{}", snapshot["reason"]);
            assert!(!snapshot["elements"].as_array().unwrap().is_empty());
            crate::control_lease::stop();
            let paused = call(
                json!({"action":"snapshot","browser_session_id":session,"observation_mode":"text"}),
            );
            assert_eq!(
                paused["ok"], true,
                "Read-only observation must work while input is stopped: {}",
                paused["reason"]
            );
            let shot = call(
                json!({"action":"screenshot","browser_session_id":session,"observation_mode":"visual"}),
            );
            assert!(
                shot["screenshots"]
                    .as_array()
                    .is_some_and(|a| !a.is_empty()),
                "{}",
                shot["reason"]
            );
            println!("Real Session facade: tab reference, AX, stopped-state read and PNG returned; no page action or file export");
        } else {
            println!("No HTTP(S) tab eligible for content inspection; connection verified only");
        }
        let disconnected = call(json!({"action":"disconnect","browser_session_id":session}));
        assert_eq!(disconnected["ok"], true);
        println!("Adapter detached; personal Chrome was not closed");
    }
}
