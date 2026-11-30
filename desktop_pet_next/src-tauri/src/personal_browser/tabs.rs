//! Task tab ownership and receipts. A list difference is discovery, never authority.
use super::*;
use std::collections::HashSet;

type Pages = Vec<Value>;

pub(super) fn operation_identity(
    args: &Value,
    scope: &str,
    epoch: &str,
    invocation: &str,
    generation: u64,
) -> (String, String) {
    if string(args, "action") != "new_tab" {
        return (format!("{epoch}/{scope}/{invocation}"), args.to_string());
    }
    let phase = if string(args, "_phase") == "prepare" {
        "prepare"
    } else {
        "execute"
    };
    // Policy and approval are host metadata, not a change of the intended request.
    // Keep *all public* arguments in the digest so a reused key cannot change URL.
    let public: serde_json::Map<String, Value> = args
        .as_object()
        .into_iter()
        .flatten()
        .filter(|(k, _)| !k.starts_with('_'))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    (
        new_key(
            scope,
            epoch,
            string(args, "browser_session_id"),
            string(args, "request_key"),
            phase,
            generation,
        ),
        Value::Object(public).to_string(),
    )
}
fn new_key(
    scope: &str,
    epoch: &str,
    session: &str,
    request: &str,
    phase: &str,
    generation: u64,
) -> String {
    // Length-prefix fields: references are opaque, not path components.
    format!(
        "new_tab/{generation}/{}/{scope}/{}/{epoch}/{}/{session}/{}/{request}/{phase}",
        scope.len(),
        epoch.len(),
        session.len(),
        request.len()
    )
}
pub(super) fn receipt_status(
    args: &Value,
    scope: &str,
    epoch: &str,
    generation: u64,
) -> Option<Value> {
    if string(args, "action") != "status"
        || string(args, "request_key").is_empty()
        || string(args, "device_epoch") != epoch
        || !ENABLED.load(Ordering::SeqCst)
    {
        return None;
    }
    let key = new_key(
        scope,
        epoch,
        string(args, "browser_session_id"),
        string(args, "request_key"),
        "execute",
        generation,
    );
    let ledger = LEDGER.get_or_init(Default::default).lock().ok()?;
    let (_, value) = ledger.get(&key)?;
    let mut out = value.clone();
    out["receipt_only"] = json!(true);
    out["original_operation_id"] = value["operation_id"].clone();
    if value["reason"] != "executing" {
        out["next_action"] = json!("inspect_receipt_do_not_replay");
    }
    Some(out)
}
pub(super) fn operation_status(session: &Session, args: &Value) -> Value {
    let key = new_key(
        &session.scope,
        &session.epoch,
        &session.id,
        string(args, "request_key"),
        "execute",
        session.generation,
    );
    let Ok(ledger) = LEDGER.get_or_init(Default::default).lock() else {
        return fail("operation_ledger_unavailable");
    };
    if let Some((_, value)) = ledger.get(&key) {
        let mut out = value.clone();
        out["request_key"] = args["request_key"].clone();
        out["receipt_only"] = json!(true);
        out["original_operation_id"] = value["operation_id"].clone();
        out["next_action"] = json!("inspect_receipt_do_not_replay");
        out
    } else {
        fail("new_tab_operation_not_found")
    }
}
fn pages(result: &Value) -> Result<Pages, &'static str> {
    let rows = result["structuredContent"]["pages"]
        .as_array()
        .ok_or("chrome_pages_unavailable")?;
    let mut seen = HashSet::new();
    if rows
        .iter()
        .any(|p| p["id"].as_u64().is_none_or(|id| !seen.insert(id)))
    {
        return Err("chrome_pages_unavailable");
    }
    Ok(rows.clone())
}
fn created_page(result: &Value, before: &[Value]) -> Result<Value, &'static str> {
    // Pinned 1.9.0 McpContext.newPage selects the exact new McpPage internally;
    // McpResponse serializes context.isPageSelected, not OS tab focus. The same
    // successful response is source evidence, unlike a later tabs difference.
    // createPagesSnapshot may fallback after self-close: its fixed response
    // note means selected no longer identifies the created page. Fail closed.
    let fallback = result["content"].as_array().is_some_and(|items| {
        items.iter().any(|v| {
            v["text"]
                .as_str()
                .is_some_and(|s| s.contains("Note: the previously selected page"))
        })
    });
    if fallback {
        return Err("created_tab_identity_unconfirmed");
    }
    let rows = pages(result)?;
    let selected: Vec<_> = rows.iter().filter(|p| p["selected"] == true).collect();
    if selected.len() != 1 {
        return Err("created_tab_identity_unconfirmed");
    }
    let candidate = selected[0];
    if before.iter().any(|p| p["id"] == candidate["id"])
        || !public_url(candidate["url"].as_str().unwrap_or(""))
    {
        return Err("created_tab_identity_unconfirmed");
    }
    Ok(candidate.clone())
}
fn unknown(session: &Session, args: &Value, reason: &str) -> Value {
    let mut out = fail(reason);
    out["action_state"] = json!("unknown");
    out["browser_session_id"] = json!(session.id);
    if string(args, "action") == "new_tab" {
        out["request_key"] = args["request_key"].clone();
        out["next_action"] = json!("inspect_status_same_request_key_do_not_replay");
    } else {
        out["tab_id"] = args["tab_id"].clone();
        out["next_action"] = json!("observe_do_not_replay");
    }
    out
}
pub(super) fn attach_discovered(out: &mut Value, discovered: Result<Value, &'static str>) {
    match discovered {
        Ok(rows) => {
            out["discovered_tabs"] = rows;
            out["discovered_tabs_state"] = json!("complete");
        }
        Err(reason) => {
            out["discovered_tabs"] = json!([]);
            out["discovered_tabs_state"] = json!("failed");
            out["discovered_tabs_reason"] = json!(reason);
        }
    }
}
impl Session {
    pub(super) fn effect_ready(
        &self,
        lease: &crate::control_lease::LeaseGuard,
    ) -> Result<(), &'static str> {
        lease.check()?;
        if !crate::control_lease::epoch_valid(&self.epoch) {
            return Err("device_epoch_expired");
        }
        if !ENABLED.load(Ordering::SeqCst) {
            return Err("personal_chrome_disabled");
        }
        if self.generation != GENERATION.load(Ordering::SeqCst) {
            return Err("browser_session_expired");
        }
        if !crate::computer_use::input_enabled() {
            return Err("desktop_input_disabled");
        }
        Ok(())
    }
    fn apply_pages(&mut self, pages: &[Value]) -> Vec<Value> {
        let mut tabs = HashMap::new();
        let mut rows = Vec::new();
        self.owned_tabs
            .retain(|_, id| pages.iter().any(|p| p["id"] == *id));
        for page in pages.iter().take(100) {
            if !public_url(page["url"].as_str().unwrap_or("")) {
                continue;
            }
            let id = self
                .tabs
                .iter()
                .find(|(_, old)| old["id"] == page["id"])
                .map(|(id, _)| id.clone())
                .or_else(|| {
                    self.owned_tabs
                        .iter()
                        .find(|(_, old)| page["id"] == **old)
                        .map(|(id, _)| id.clone())
                })
                .unwrap_or_else(|| reference("tab"));
            rows.push(json!({"tab_id":id,"url":page["url"],"title":page["title"],
                "owned":self.owned_tabs.contains_key(&id)}));
            tabs.insert(id, page.clone());
        }
        self.tabs = tabs;
        if !self.tabs.contains_key(&self.selected) {
            self.selected.clear();
            self.observation = None;
        }
        rows
    }
    pub(super) fn refresh_tabs(&mut self) -> Result<Pages, &'static str> {
        let result = self.call("list_pages", json!({}))?;
        let pages = pages(&result)?;
        self.apply_pages(&pages);
        self.connection_status = "connected";
        publish_connection(self.generation, "connected", "", true, Some(pages.len()));
        Ok(pages)
    }
    pub(super) fn list_tabs(&mut self) -> Result<Value, &'static str> {
        let pages = self.refresh_tabs()?;
        let rows = self.apply_pages(&pages);
        let mut out = success(self);
        out["tabs"] = json!(rows);
        out["complete"] = json!(pages.len() <= 100);
        Ok(out)
    }
    pub(super) fn discover_after_click(&mut self, before: &[Value]) -> Result<Value, &'static str> {
        let after = self.refresh_tabs()?;
        if after.len() > 100 {
            return Err("chrome_tab_list_incomplete");
        }
        let rows: Vec<_> = after.iter().filter(|p| !before.iter().any(|old| old["id"] == p["id"]))
            .filter_map(|p| self.tabs.iter().find(|(_, item)| item["id"] == p["id"]).map(|(id, _)|
                json!({"tab_id":id,"url":p["url"],"title":p["title"],"owned":false,"source":"unconfirmed"})))
            .collect();
        Ok(json!(rows))
    }
    pub(super) fn manage_tab(
        &mut self,
        args: &Value,
        lease: &crate::control_lease::LeaseGuard,
    ) -> Value {
        if let Err(r) = self.effect_ready(lease) {
            return fail(r);
        }
        let action = string(args, "action");
        let closing = action == "close_tab";
        let tab_id = string(args, "tab_id");
        if !closing && !public_url(string(args, "url")) {
            return fail("url_not_allowed");
        }
        if closing && !self.owned_tabs.contains_key(tab_id) {
            return fail("tab_not_owned_by_session");
        }
        let before = match self.refresh_tabs() {
            Ok(pages) => pages,
            Err(r) => return fail(r),
        };
        let page_id = if closing {
            match self.owned_tabs.get(tab_id) {
                Some(id) => Some(*id),
                None => return fail("owned_tab_already_closed"),
            }
        } else {
            None
        };
        let preview = json!({"action":action,"browser_session_id":self.id,"device_epoch":self.epoch,
            "tab_id":if closing { json!(tab_id) } else { Value::Null }, "url":args["url"], "request_key":args["request_key"]});
        let binding = format!(
            "{:x}",
            Sha256::digest(format!("{}\0{preview}\0{page_id:?}", self.scope).as_bytes())
        );
        if string(args, "_phase") == "prepare" {
            let mut out = success(self);
            out["authorization"] = json!({"required":false,"binding":binding,"preview":preview});
            return out;
        }
        if string(args, "_phase") != "execute" || string(args, "_approval_binding") != binding {
            return fail("tab_action_preflight_required");
        }
        if let Err(r) = self.effect_ready(lease) {
            return fail(r);
        }
        self.observation = None;
        let result = if let Some(id) = page_id {
            self.call("close_page", json!({"pageId":id}))
        } else {
            self.call(
                "new_page",
                json!({"url":args["url"],"background":true,"timeout":8000}),
            )
        };
        let response = match result {
            Ok(response) => response,
            Err(r) => return unknown(self, args, r),
        };
        if let Some(id) = page_id {
            let after = match pages(&response) {
                Ok(pages) => pages,
                Err(r) => return unknown(self, args, r),
            };
            // 1.9.0 close_page catches the last-page error and returns normal
            // content; a successful RPC alone is not proof that it closed.
            if after.iter().any(|p| p["id"] == id) {
                let mut out = fail("owned_tab_close_not_confirmed");
                out["tab_id"] = json!(tab_id);
                return out;
            }
            self.apply_pages(&after);
            self.owned_tabs.remove(tab_id);
            let mut out = success(self);
            out["action_state"] = json!("executed");
            out["closed_tab_id"] = json!(tab_id);
            out["tab_id"] = json!(tab_id);
            out["effect_evidence"] = json!({"stage":"owned_tab_closed"});
            return out;
        }
        let created = match created_page(&response, &before) {
            Ok(page) => page,
            Err(r) => return unknown(self, args, r),
        };
        let id = reference("tab");
        self.owned_tabs
            .insert(id.clone(), created["id"].as_u64().unwrap());
        self.apply_pages(&pages(&response).unwrap());
        // Include a confirmed created tab even beyond the list display budget.
        self.tabs
            .retain(|key, value| key == &id || value["id"] != created["id"]);
        self.tabs.insert(id.clone(), created);
        self.selected = id.clone();
        let mut out = self.observe(args, lease.revision);
        out["browser_session_id"] = json!(self.id);
        out["tab_id"] = json!(id);
        out["owned"] = json!(self.owned_tabs.contains_key(&id));
        out["request_key"] = args["request_key"].clone();
        out["action_state"] = json!("executed");
        out["effect_evidence"] =
            json!({"stage":"task_tab_created","source":"new_page_response_selected"});
        if out["ok"] != true || out["observation_state"] != "complete" {
            out["next_action"] = json!("observe_created_tab_do_not_replay");
        }
        out
    }
}
