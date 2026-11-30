//! Durable isolated JSON-RPC tests. No installed adapter or personal Chrome.
use super::*;

fn client(mode: &str, counts_file: &std::path::Path) -> Client {
    let script = r#"
const mode = MODE;
const countsFile = COUNTS_FILE;
let pages=[{id:1,url:'https://user.example/',title:'User',selected:true}];
let counts={new_page:0,close_page:0,click:0};
let calls={};
let snapshots=0;
let fieldValue='draft';
const saveCounts=()=>require('fs').writeFileSync(countsFile,JSON.stringify(counts));
saveCounts();
const reply=(m,result)=>process.stdout.write(JSON.stringify({id:m.id,jsonrpc:'2.0',result})+'\n');
require('readline').createInterface({input:process.stdin}).on('line',s=>{
 const m=JSON.parse(s);if(!m.id)return;
 if(m.method==='initialize')return reply(m,{});
 if(m.method==='tools/list')return reply(m,{tools:['list_pages','select_page','take_snapshot','take_screenshot','click','fill','press_key','navigate_page','new_page','close_page','fixture_stats'].map(name=>({name}))});
 const name=m.params.name,args=m.params.arguments;
 calls[name]=(calls[name]||0)+1;
 let content=[];
 if(name==='fixture_stats')return reply(m,{structuredContent:{counts,calls,snapshots}});
 if(name==='new_page'){
   counts.new_page++;
   saveCounts();
   pages.forEach(p=>p.selected=false);
   pages.push({id:2,url:args.url,title:'Task',selected:true});
   if(mode==='concurrent'||mode==='self_close')pages.push({id:3,url:args.url,title:'Concurrent user',selected:false});
   if(mode==='self_close'){
     pages=pages.filter(p=>p.id!==2);
     pages.forEach(p=>p.selected=p.id===3);
     content=[{type:'text',text:'Note: the previously selected page was closed. Page 3 is now selected.'}];
   }
   if(mode==='timeout')return;
   if(mode==='slow')return setTimeout(()=>reply(m,{structuredContent:{pages},content}),250);
 }
 if(name==='close_page'){
   counts.close_page++;
   saveCounts();
   if(mode!=='last_page')pages=pages.filter(p=>p.id!==args.pageId);
 }
 if(name==='click'){
   counts.click++;
   pages.push({id:4,url:'https://popup.example/',title:'Popup',selected:true});
   pages.push({id:5,url:'https://user-concurrent.example/',title:'User concurrent',selected:false});
   if(mode==='budget')for(let id=6;id<106;id++)pages.push({id,url:'https://extra.example/',title:'Extra',selected:false});
   if(mode==='protocol_once')return process.stdout.write(JSON.stringify({id:m.id,jsonrpc:'2.0',error:{code:-32602,message:'fixture request failure'}})+'\n');
   if(mode==='late_effect'||mode==='late_reconnect')return setTimeout(()=>reply(m,{structuredContent:{pages,reconnected:mode==='late_reconnect'}}),8100);
 }
 if(name==='navigate_page')pages.find(p=>p.id===args.pageId).url=args.url;
 if(name==='fill')fieldValue=args.value;
 if(name==='take_screenshot'){
   if(mode==='screenshot_error')return reply(m,{isError:true,content:[{type:'text',text:'fixture capture failed'}]});
   if(mode==='screenshot_slow')return setTimeout(()=>reply(m,{content:[]}),4100);
   if(mode==='screenshot_page_changed')pages.find(p=>p.id===args.pageId).url='https://changed.example/';
   return reply(m,{content:[{type:'image',mimeType:'image/png',data:'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGM4cekOAATcAncvoGGLAAAAAElFTkSuQmCC'}]});
 }
 if(name==='take_snapshot'){
   if(mode==='observation_failure')return reply(m,{structuredContent:{}});
   snapshots++;
   const tree={id:'root',role:'RootWebArea',name:'Fixture',children:[{id:'link',role:'link',name:'Open',url:'https://destination.example/'},{id:'field',role:'textbox',name:'Draft',value:fieldValue}]};
   if(mode==='long')tree.children=Array.from({length:300},(_,i)=>({id:'row_'+i,role:'link',name:'Row '+i}));
   if(mode==='long_labels')tree.children=Array.from({length:300},(_,i)=>({id:'row_'+i,role:'link',name:'Row '+i+' '+('文'.repeat(200))}));
   if(mode==='oversized_label')tree.name='文'.repeat(9000);
   if(mode==='long_text')tree.children=[{id:'article',role:'StaticText',name:'文'.repeat(18000)}];
   if(mode==='reading')tree.children=[
     ...Array.from({length:80},(_,i)=>({id:'blank_'+i,role:'generic',name:''})),
     ...Array.from({length:40},(_,i)=>({id:'button_'+i,role:'button',name:'Save',children:[{id:'nested_'+i,role:'StaticText',name:'Save'}]})),
     ...Array.from({length:250},(_,i)=>({id:'body_'+i,role:'StaticText',name:'Content '+i})),
     {id:'password',role:'textbox',name:'Password',password:true,value:'private-value'}
   ];
   if(snapshots>1){
     if(mode==='dynamic'){tree.name='Clock '+snapshots;tree.children.unshift({id:'tick_'+snapshots,role:'StaticText',name:'Time '+snapshots});}
     if(mode==='page_changed')tree.id='new_loader_root';
     if(mode==='replace_uid')tree.children[0].id='replacement';
     if(mode==='missing_target')tree.children.shift();
     if(mode==='target_name')tree.children[0].name='Delete';
     if(mode==='target_url')tree.children[0].url='https://different.example/';
     if(mode==='target_disabled')tree.children[0].disabled=true;
     if(mode==='target_value')tree.children[1].value='owner edit';
   }
   if(mode==='between_phases' && snapshots>2)tree.children[0].name='Delete';
   return reply(m,{structuredContent:{snapshot:tree}});
 }
 reply(m,{structuredContent:{pages},content});
});
"#.replace("MODE", &json!(mode).to_string())
    .replace("COUNTS_FILE", &json!(counts_file.to_str().unwrap()).to_string());
    super::super::mcp::fixture_script(&script)
}
struct Fixture {
    id: String,
    scope: String,
    epoch: String,
    next: u64,
    counts_file: std::path::PathBuf,
}
impl Fixture {
    fn new(mode: &str) -> Self {
        disconnect();
        LEDGER.get_or_init(Default::default).lock().unwrap().clear();
        crate::control_lease::stop();
        let scope = "e".repeat(64);
        let epoch = reference("tabs_epoch");
        let counts_file = std::env::temp_dir().join(format!("akane-{}-counts.json", epoch));
        crate::control_lease::begin_connection(&epoch);
        assert_eq!(
            crate::computer_use::local_control("configure", &json!({"enabled":true}))["ok"],
            true
        );
        assert_eq!(configure(true)["ok"], true);
        // Establish the real lease; injecting only an adapter does not grant input.
        drop(crate::control_lease::acquire("browser_page", &scope, &epoch, true).unwrap());
        let mut state = STATE.get_or_init(Default::default).lock().unwrap();
        ensure_session(
            &mut state,
            &scope,
            &epoch,
            GENERATION.load(Ordering::SeqCst),
            || Ok(client(mode, &counts_file)),
        )
        .unwrap();
        let id = state.as_ref().unwrap().id.clone();
        Self {
            id,
            scope,
            epoch,
            next: 0,
            counts_file,
        }
    }
    fn args(&self, mut args: Value) -> Value {
        args["browser_session_id"] = json!(self.id);
        args["device_epoch"] = json!(self.epoch);
        args["_control_scope"] = json!(self.scope);
        args["_device_epoch"] = json!(self.epoch);
        args["_permission_mode"] = json!("trusted_auto_allow");
        if args.get("observation_mode").is_none() {
            args["observation_mode"] = json!("text");
        }
        args
    }
    fn call(&mut self, args: Value) -> Value {
        self.next += 1;
        execute(
            &format!("tabs-test-{}-{}", self.id, self.next),
            &self.args(args),
        )
    }
    fn effect(&mut self, args: Value) -> Value {
        let mut prepare = args.clone();
        prepare["_phase"] = json!("prepare");
        let ready = self.call(prepare);
        assert_eq!(ready["ok"], true, "{ready}");
        assert_eq!(ready["action_state"], "not_started");
        let mut execute = args;
        execute["_phase"] = json!("execute");
        execute["_approval_binding"] = ready["authorization"]["binding"].clone();
        self.call(execute)
    }
    fn new_tab(&mut self) -> Value {
        self.effect(
            json!({"action":"new_tab","url":"https://task.example/","request_key":"create_001"}),
        )
    }
    fn counts(&self) -> Value {
        STATE
            .get()
            .unwrap()
            .lock()
            .unwrap()
            .as_mut()
            .unwrap()
            .call("fixture_stats", json!({}))
            .unwrap()["structuredContent"]["counts"]
            .clone()
    }
}
impl Fixture {
    fn observe_user(&mut self) -> Value {
        let tabs = self.call(json!({"action":"list_tabs"}));
        self.call(json!({"action":"select_tab","tab_id":tabs["tabs"][0]["tab_id"]}))
    }
    fn rpc_calls(&self) -> Value {
        STATE
            .get()
            .unwrap()
            .lock()
            .unwrap()
            .as_mut()
            .unwrap()
            .call("fixture_stats", json!({}))
            .unwrap()["structuredContent"]["calls"]
            .clone()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        configure(false);
        crate::computer_use::local_control("configure", &json!({"enabled":false}));
        let _ = std::fs::remove_file(&self.counts_file);
    }
}
#[test]
fn task_tabs_create_close_only_owned_and_prepare_has_no_effect() {
    let mut f = Fixture::new("normal");
    let listed = f.call(json!({"action":"list_tabs"}));
    let user = listed["tabs"][0]["tab_id"].clone();
    assert_eq!(listed["tabs"][0]["owned"], false);
    let denied = f.call(json!({"action":"close_tab","tab_id":user,"_phase":"prepare"}));
    assert_eq!(denied["reason"], "tab_not_owned_by_session");
    assert_eq!(f.counts()["close_page"], 0);
    let direct = f
        .call(json!({"action":"new_tab","url":"https://task.example/","request_key":"direct_001"}));
    assert_eq!(direct["reason"], "tab_action_preflight_required");
    assert_eq!(f.counts()["new_page"], 0);
    let created = f.new_tab();
    assert_eq!(created["action_state"], "executed", "{created}");
    assert_eq!(created["owned"], true);
    assert_eq!(f.counts()["new_page"], 1);
    let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(closed["action_state"], "executed", "{closed}");
    assert_eq!(closed["closed_tab_id"], created["tab_id"]);
    let remaining = f.call(json!({"action":"list_tabs"}));
    assert_eq!(remaining["tabs"].as_array().unwrap().len(), 1);
    assert_eq!(remaining["tabs"][0]["tab_id"], user);
    assert_eq!(f.counts()["close_page"], 1);
}
#[test]
fn operation_budget_keeps_new_tab_receipts_queryable_and_new_epoch_recovers() {
    let mut f = Fixture::new("normal");
    let created = f.new_tab();
    assert_eq!(created["action_state"], "executed");
    // Fill the remaining budget with synthetic pending receipts, not RPCs.
    {
        let mut ledger = LEDGER.get().unwrap().lock().unwrap();
        for i in 0..2048 {
            if ledger
                .reserve(
                    &f.epoch,
                    format!("budget-{i}"),
                    "d".into(),
                    json!({"action_state":"unknown","reason":"executing"}),
                )
                .is_err()
            {
                break;
            }
        }
    }
    let exhausted = f.call(json!({"action":"list_tabs"}));
    assert_eq!(exhausted["reason"], "operation_budget_exhausted");
    assert!(exhausted["next_action"]
        .as_str()
        .unwrap()
        .contains("reconnect_device"));
    let status = f.call(json!({"action":"status","request_key":"create_001"}));
    assert_eq!(status["tab_id"], created["tab_id"]);
    assert_eq!(status["receipt_only"], true);
    let duplicate = f.effect(
        json!({"action":"new_tab","url":"https://task.example/","request_key":"create_001"}),
    );
    assert_eq!(duplicate["tab_id"], created["tab_id"]);
    assert_eq!(f.counts()["new_page"], 1);
    let old_args = f.args(json!({"action":"status","request_key":"create_001"}));
    let new_epoch = reference("budget-next");
    crate::control_lease::begin_connection(&new_epoch);
    assert_eq!(execute("old", &old_args)["reason"], "device_epoch_expired");
    let mut new_args = old_args;
    new_args["_device_epoch"] = json!(new_epoch);
    new_args["device_epoch"] = json!(new_epoch);
    // A mismatched browser session still fails safely, but no longer because
    // the expired epoch consumed every operation slot.
    assert_ne!(
        execute("new", &new_args)["reason"],
        "operation_budget_exhausted"
    );
}

#[test]
fn task_tabs_same_key_reuses_receipt_and_changed_url_conflicts() {
    let mut f = Fixture::new("normal");
    let first = f.new_tab();
    let duplicate = f.effect(
        json!({"action":"new_tab","url":"https://task.example/","request_key":"create_001"}),
    );
    assert_eq!(first["tab_id"], duplicate["tab_id"]);
    assert_eq!(f.counts()["new_page"], 1);
    let conflict = f.call(json!({"action":"new_tab","url":"https://changed.example/","request_key":"create_001","_phase":"execute"}));
    assert_eq!(conflict["reason"], "invocation_id_request_conflict");
    let status = f.call(json!({"action":"status","request_key":"create_001"}));
    assert_eq!(status["receipt_only"], true);
    assert_eq!(status["tab_id"], first["tab_id"]);
    assert_eq!(status["original_operation_id"], first["operation_id"]);
    assert_eq!(f.counts()["new_page"], 1);
}
#[test]
#[cfg(windows)]
fn browser_activity_before_creation_observation_and_effects_does_not_block() {
    let mut f = Fixture::new("normal");
    crate::computer_use::simulate_user_activity();
    let created = f.new_tab();
    assert_eq!(created["action_state"], "executed", "{created}");
    crate::computer_use::simulate_user_activity();
    let observed = f.call(json!({"action":"snapshot"}));
    assert_eq!(observed["input_ready"], true, "{observed}");
    let args = json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"});
    let mut prepare = args.clone();
    prepare["_phase"] = json!("prepare");
    let ready = f.call(prepare);
    assert_eq!(ready["ok"], true, "{ready}");
    crate::computer_use::simulate_user_activity();
    let mut execute = args;
    execute["_phase"] = json!("execute");
    execute["_approval_binding"] = ready["authorization"]["binding"].clone();
    let clicked = f.call(execute);
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    crate::computer_use::simulate_user_activity();
    let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(closed["action_state"], "executed", "{closed}");
    assert_eq!(f.counts(), json!({"new_page":1,"close_page":1,"click":1}));
}

#[test]
#[cfg(windows)]
fn browser_activity_does_not_hide_changed_pages_or_explicit_stop() {
    let mut f = Fixture::new("page_changed");
    let created = f.new_tab();
    assert_eq!(created["action_state"], "executed", "{created}");
    crate::computer_use::simulate_user_activity();
    let denied = f.call(json!({"action":"click","observation_id":created["observation_id"],"ref":"link","_phase":"prepare"}));
    assert_eq!(denied["reason"], "page_changed_reobserve", "{denied}");
    assert_eq!(f.counts()["click"], 0);
    let refreshed = f.call(json!({"action":"snapshot"}));
    assert_eq!(refreshed["input_ready"], true, "{refreshed}");
    crate::control_lease::stop();
    crate::computer_use::simulate_user_activity();
    let paused = f.call(json!({"action":"snapshot"}));
    assert_eq!(paused["ok"], true, "{paused}");
    assert_eq!(paused["input_ready"], false);
    let blocked =
        f.call(json!({"action":"close_tab","tab_id":created["tab_id"],"_phase":"prepare"}));
    assert_eq!(blocked["reason"], "stopped_requires_local_resume");
    assert_eq!(f.counts()["close_page"], 0);
}

#[test]
fn task_tabs_timeout_retains_unknown_and_same_key_does_not_recreate() {
    let mut f = Fixture::new("timeout");
    let unknown = f.new_tab();
    assert_eq!(unknown["action_state"], "unknown", "{unknown}");
    let retry = f.call(json!({"action":"new_tab","url":"https://task.example/","request_key":"create_001","_phase":"execute"}));
    assert_eq!(
        retry, unknown,
        "same key must return the durable receipt even after transport loss"
    );
    let status = f.call(json!({"action":"status","request_key":"create_001"}));
    assert_eq!(status["action_state"], "unknown");
    assert_eq!(status["receipt_only"], true);
    assert!(STATE
        .get()
        .unwrap()
        .lock()
        .unwrap()
        .as_ref()
        .unwrap()
        .owned_tabs
        .is_empty());
}
#[test]
fn task_tabs_creation_receipt_survives_observation_failure() {
    let mut f = Fixture::new("observation_failure");
    let created = f.new_tab();
    assert_eq!(created["ok"], false);
    assert_eq!(created["action_state"], "executed");
    assert_eq!(created["observation_state"], "failed");
    assert!(created["tab_id"].as_str().is_some_and(|s| !s.is_empty()));
    assert_eq!(created["owned"], true);
    let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(closed["action_state"], "executed");
}
#[test]
fn task_tabs_concurrent_user_page_is_not_owned_and_fallback_cannot_be_claimed() {
    let mut f = Fixture::new("concurrent");
    let created = f.new_tab();
    assert_eq!(created["owned"], true);
    let listed = f.call(json!({"action":"list_tabs"}));
    assert_eq!(
        listed["tabs"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|p| p["owned"] == true)
            .count(),
        1
    );
    let concurrent = listed["tabs"]
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["title"] == "Concurrent user")
        .unwrap()["tab_id"]
        .clone();
    let denied = f.call(json!({"action":"close_tab","tab_id":concurrent,"_phase":"prepare"}));
    assert_eq!(denied["reason"], "tab_not_owned_by_session");
    drop(f);
    let mut f = Fixture::new("self_close");
    let unknown = f.new_tab();
    assert_eq!(unknown["action_state"], "unknown");
    assert_eq!(unknown["reason"], "created_tab_identity_unconfirmed");
    assert!(STATE
        .get()
        .unwrap()
        .lock()
        .unwrap()
        .as_ref()
        .unwrap()
        .owned_tabs
        .is_empty());
}
#[test]
fn task_tabs_last_page_rpc_success_does_not_claim_closed() {
    let mut f = Fixture::new("last_page");
    let created = f.new_tab();
    let denied = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(denied["reason"], "owned_tab_close_not_confirmed");
    assert_ne!(denied["action_state"], "executed");
}
#[test]
fn task_tabs_click_discovers_but_never_owns_or_autoselects_new_pages() {
    let mut f = Fixture::new("normal");
    let listed = f.call(json!({"action":"list_tabs"}));
    let user = listed["tabs"][0]["tab_id"].clone();
    let observed = f.call(json!({"action":"select_tab","tab_id":user}));
    assert_eq!(observed["ok"], true, "{observed}");
    let clicked = f
        .effect(json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    assert_eq!(clicked["tab_id"], user);
    assert_eq!(clicked["discovered_tabs"].as_array().unwrap().len(), 2);
    for page in clicked["discovered_tabs"].as_array().unwrap() {
        assert_eq!(page["source"], "unconfirmed");
        assert_eq!(page["owned"], false);
        let denied =
            f.call(json!({"action":"close_tab","tab_id":page["tab_id"],"_phase":"prepare"}));
        assert_eq!(denied["reason"], "tab_not_owned_by_session");
    }
}
#[test]
fn task_tabs_stop_disable_epoch_and_session_do_not_grant_inputs() {
    let mut f = Fixture::new("normal");
    let mut prepare = f.args(json!({"action":"new_tab","url":"https://task.example/","request_key":"blocked01","_phase":"prepare"}));
    prepare["browser_session_id"] = json!("expired-session");
    let mismatch = execute("wrong-session", &prepare);
    assert_eq!(mismatch["reason"], "browser_session_mismatch");
    crate::control_lease::stop();
    let stopped = f.call(json!({"action":"new_tab","url":"https://task.example/","request_key":"blocked02","_phase":"prepare"}));
    assert_eq!(stopped["reason"], "stopped_requires_local_resume");
    assert_eq!(
        f.call(json!({"action":"list_tabs"}))["ok"],
        true,
        "read-only remains available while stopped"
    );
    assert_eq!(f.counts()["new_page"], 0);
    configure(false);
    assert_eq!(f.call(json!({"action":"new_tab","url":"https://task.example/","request_key":"blocked03","_phase":"prepare"}))["reason"], "personal_chrome_disabled");
    crate::control_lease::begin_connection("replacement-tabs-epoch");
    assert_eq!(f.call(json!({"action":"new_tab","url":"https://task.example/","request_key":"blocked04","_phase":"prepare"}))["reason"], "device_epoch_expired");
}
#[test]
fn task_tabs_public_validator_is_strict_and_does_not_require_unrelated_observation() {
    let base = json!({"action":"new_tab","url":"https://task.example/","request_key":"create_001","browser_session_id":"browser1","device_epoch":"epoch1"});
    assert!(super::super::valid(base.as_object().unwrap()));
    for url in ["", "  ", "\t\r\n"] {
        let mut args = base.clone();
        args["url"] = json!(url);
        assert!(!super::super::valid(args.as_object().unwrap()));
        args["action"] = json!("navigate");
        args.as_object_mut().unwrap().remove("request_key");
        args["observation_id"] = json!("observation1");
        assert!(!super::super::valid(args.as_object().unwrap()));
    }
    for value in ["short", "invalid space", "中文中文中文", "../badkey"] {
        let mut args = base.clone();
        args["request_key"] = json!(value);
        assert!(!super::super::valid(args.as_object().unwrap()));
    }
    let close = json!({"action":"close_tab","tab_id":"tab1","browser_session_id":"browser1","device_epoch":"epoch1"});
    assert!(super::super::valid(close.as_object().unwrap()));
    let mut leak = close;
    leak["request_key"] = json!("create_001");
    assert!(!super::super::valid(leak.as_object().unwrap()));
}

#[test]
fn task_tabs_inflight_duplicate_and_status_never_send_a_second_create() {
    let mut f = Fixture::new("slow");
    let args = json!({"action":"new_tab","url":"https://task.example/","request_key":"pending01"});
    let mut prepare = args.clone();
    prepare["_phase"] = json!("prepare");
    let ready = f.call(prepare);
    assert_eq!(ready["ok"], true, "{ready}");
    let mut args = f.args(args);
    args["_phase"] = json!("execute");
    args["_approval_binding"] = ready["authorization"]["binding"].clone();
    let first_args = args.clone();
    let first = std::thread::spawn(move || execute("pending-first", &first_args));
    let mut started = false;
    for _ in 0..100 {
        let counts = std::fs::read(&f.counts_file)
            .ok()
            .and_then(|s| serde_json::from_slice::<Value>(&s).ok());
        if counts.is_some_and(|v| v["new_page"] == 1) {
            started = true;
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(2));
    }
    assert!(started, "fixture must be in the new_page request");
    let duplicate = execute("pending-second", &args);
    assert_eq!(duplicate["action_state"], "unknown");
    assert_eq!(duplicate["reason"], "executing");
    let status = f.call(json!({"action":"status","request_key":"pending01"}));
    assert_eq!(status["reason"], "executing");
    assert_eq!(status["receipt_only"], true);
    let created = first.join().unwrap();
    assert_eq!(created["action_state"], "executed", "{created}");
    assert_eq!(f.counts()["new_page"], 1);
}

#[test]
fn task_tabs_stop_after_prepare_and_input_disable_are_rechecked() {
    let mut f = Fixture::new("normal");
    let mut args = json!({"action":"new_tab","url":"https://task.example/","request_key":"prepare01","_phase":"prepare"});
    let ready = f.call(args.clone());
    assert_eq!(ready["ok"], true);
    args["_phase"] = json!("execute");
    args["_approval_binding"] = ready["authorization"]["binding"].clone();
    crate::control_lease::stop();
    let blocked = f.call(args);
    assert_eq!(blocked["reason"], "stopped_requires_local_resume");
    assert_eq!(f.counts()["new_page"], 0);
    crate::computer_use::local_control("configure", &json!({"enabled":false}));
    // Browser enable cannot silently enable desktop input.
    configure(true);
    // A local resume clears the lease; explicitly reconnect before testing the
    // still-disabled desktop input gate (rather than its earlier lease gate).
    assert_eq!(f.call(json!({"action":"connect"}))["ok"], true);
    let disabled = f.call(json!({"action":"new_tab","url":"https://task.example/","request_key":"disabled1","_phase":"prepare"}));
    assert_eq!(disabled["reason"], "desktop_input_disabled");
    assert_eq!(f.counts()["new_page"], 0);
}

#[test]
fn task_tabs_disconnect_does_not_close_created_or_user_pages() {
    let mut f = Fixture::new("normal");
    let created = f.new_tab();
    assert_eq!(created["action_state"], "executed");
    let detached = f.call(json!({"action":"disconnect"}));
    assert_eq!(detached["ok"], true, "{detached}");
    assert!(STATE.get().unwrap().lock().unwrap().is_none());
    let counts: Value = serde_json::from_slice(&std::fs::read(&f.counts_file).unwrap()).unwrap();
    assert_eq!(counts["new_page"], 1);
    assert_eq!(counts["close_page"], 0, "detach must not issue close_page");
}

#[test]
fn task_tabs_click_over_display_budget_does_not_report_discovery_complete() {
    let mut f = Fixture::new("budget");
    let listed = f.call(json!({"action":"list_tabs"}));
    let observed = f.call(json!({"action":"select_tab","tab_id":listed["tabs"][0]["tab_id"]}));
    let clicked = f
        .effect(json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    assert_eq!(clicked["discovered_tabs_state"], "failed");
    assert_eq!(
        clicked["discovered_tabs_reason"],
        "chrome_tab_list_incomplete"
    );
    assert_eq!(clicked["discovered_tabs"], json!([]));
}

#[test]
fn browser_dynamic_siblings_and_clocks_do_not_block_stable_target_actions() {
    let mut f = Fixture::new("dynamic");
    let observed = f.observe_user();
    assert_eq!(observed["ok"], true, "{observed}");
    let clicked = f
        .effect(json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    let filled = f.effect(json!({"action":"fill","observation_id":clicked["observation_id"],"ref":"field","text":"new draft"}));
    assert_eq!(filled["action_state"], "executed", "{filled}");
    assert_eq!(
        filled["effect_evidence"]["value_match_at_observation"],
        true
    );
    let scrolled = f.effect(
        json!({"action":"scroll","observation_id":filled["observation_id"],"scroll_delta":800}),
    );
    assert_eq!(scrolled["action_state"], "executed", "{scrolled}");
    let navigated = f.effect(json!({"action":"navigate","url":"https://next.example/"}));
    assert_eq!(navigated["action_state"], "executed", "{navigated}");
    assert_eq!(navigated["url"], "https://next.example/");
    assert_eq!(
        f.rpc_calls()["take_screenshot"],
        Value::Null,
        "text is the default"
    );
}

#[test]
fn browser_target_replacement_or_changed_meaning_never_rebinds() {
    for mode in [
        "replace_uid",
        "missing_target",
        "target_name",
        "target_url",
        "target_disabled",
        "target_value",
    ] {
        let mut f = Fixture::new(mode);
        let observed = f.observe_user();
        let args = if mode == "target_value" {
            json!({"action":"fill","observation_id":observed["observation_id"],"ref":"field","text":"new draft","_phase":"prepare"})
        } else {
            json!({"action":"click","observation_id":observed["observation_id"],"ref":"link","_phase":"prepare"})
        };
        let denied = f.call(args);
        assert_eq!(
            denied["reason"], "element_changed_reobserve",
            "{mode}: {denied}"
        );
        assert_eq!(f.counts()["click"], 0);
        assert_eq!(f.rpc_calls()["fill"], Value::Null);
    }
}

#[test]
fn browser_target_is_rechecked_between_prepare_and_execute() {
    let mut f = Fixture::new("between_phases");
    let observed = f.observe_user();
    let denied = f
        .effect(json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"}));
    assert_eq!(denied["reason"], "element_changed_reobserve", "{denied}");
    assert_eq!(f.counts()["click"], 0);
}

#[test]
fn browser_frozen_observation_pages_expose_later_refs_without_new_rpc() {
    let mut f = Fixture::new("long");
    let first = f.observe_user();
    assert_eq!(first["elements"].as_array().unwrap().len(), 128);
    assert_eq!(first["input_ready"], true, "first page refs are usable");
    assert_eq!(first["total"], 301);
    assert_eq!(first["complete"], false);
    let not_seen = f.call(json!({"action":"click","observation_id":first["observation_id"],"ref":"row_250","_phase":"prepare"}));
    assert_eq!(not_seen["reason"], "element_reference_not_observed");
    let before = f.rpc_calls();
    let second = f.call(json!({"action":"read_text","cursor":first["next_cursor"]}));
    let third = f.call(json!({"action":"snapshot","cursor":second["next_cursor"]}));
    assert_eq!(
        f.rpc_calls()["take_snapshot"],
        before["take_snapshot"],
        "continuations must not fetch Chrome"
    );
    assert_eq!(second["observation_id"], first["observation_id"]);
    assert!(second["elements"]
        .as_array()
        .unwrap()
        .iter()
        .any(|row| row["name"] == "Row 250"));
    assert!(
        second.get("text").is_none(),
        "structure is not duplicated as text"
    );
    assert_eq!(third["complete"], true);
    assert_eq!(third["next_cursor"], Value::Null);
    let clicked = f.effect(
        json!({"action":"click","observation_id":second["observation_id"],"ref":"row_250"}),
    );
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    let old_cursor = f.call(json!({"action":"read_text","cursor":first["next_cursor"]}));
    assert_eq!(old_cursor["reason"], "snapshot_cursor_invalid");
    let empty_page = f.call(json!({"action":"read_text","cursor":format!("{}:512", clicked["observation_id"].as_str().unwrap())}));
    assert_eq!(empty_page["reason"], "snapshot_cursor_invalid");
}

#[test]
fn browser_optional_screenshot_error_or_timeout_keeps_ax_and_owned_tab() {
    for mode in ["screenshot_error", "screenshot_slow"] {
        let mut f = Fixture::new(mode);
        let created = f.new_tab();
        let screenshot = f.call(json!({"action":"snapshot","observation_mode":"hybrid"}));
        assert_eq!(screenshot["ok"], true, "{mode}: {screenshot}");
        assert_eq!(screenshot["observation_state"], "partial");
        assert_eq!(screenshot["input_ready"], true);
        assert!(screenshot["elements"]
            .as_array()
            .unwrap()
            .iter()
            .any(|row| row["name"] == "Open"));
        let clicked = f.effect(
            json!({"action":"click","observation_id":screenshot["observation_id"],"ref":"link"}),
        );
        assert_eq!(clicked["action_state"], "executed", "{clicked}");
        let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
        assert_eq!(closed["action_state"], "executed", "{closed}");
    }
}

#[test]
fn browser_late_effect_readback_preserves_session_without_replaying() {
    let mut f = Fixture::new("late_effect");
    let created = f.new_tab();
    let clicked =
        f.effect(json!({"action":"click","observation_id":created["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "unknown", "{clicked}");
    let observed = f.call(json!({"action":"snapshot"}));
    assert_eq!(observed["ok"], true, "{observed}");
    assert_eq!(
        observed["browser_session_id"],
        created["browser_session_id"]
    );
    assert_eq!(observed["connection_recovery"]["drained_method"], "click");
    assert_eq!(observed["connection_recovery"]["rpc_ok"], true);
    assert_eq!(f.counts()["click"], 1);
    let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(closed["action_state"], "executed", "{closed}");
}

#[test]
fn browser_total_deadline_prevents_another_rpc_without_destroying_session() {
    let mut f = Fixture::new("normal");
    let created = f.new_tab();
    {
        let mut state = STATE.get().unwrap().lock().unwrap();
        let s = state.as_mut().unwrap();
        s.deadline = Some(Instant::now());
        assert_eq!(
            s.call("click", json!({"pageId":2,"uid":"link"})),
            Err("chrome_request_budget_exhausted")
        );
        assert!(s.client.is_some());
        assert!(s
            .owned_tabs
            .contains_key(created["tab_id"].as_str().unwrap()));
    }
    assert_eq!(f.call(json!({"action":"snapshot"}))["ok"], true);
    assert_eq!(f.counts()["click"], 0);
}

#[test]
fn browser_text_pages_respect_wire_character_limit_without_losing_rows() {
    let mut f = Fixture::new("long_labels");
    let mut page = f.observe_user();
    let mut refs = HashSet::new();
    let mut count = 0;
    loop {
        assert!(page["elements"].to_string().len() <= 24000);
        assert!(page.get("text").is_none());
        refs.extend(
            page["elements"]
                .as_array()
                .unwrap()
                .iter()
                .map(|row| row["ref"].as_str().unwrap().to_owned()),
        );
        count += 1;
        if page["next_cursor"].is_null() {
            break;
        }
        assert!(count < 20);
        page = f.call(json!({"action":"read_text","cursor":page["next_cursor"]}));
        assert_eq!(page["ok"], true, "{page}");
    }
    assert_eq!(refs.len(), 301);
    assert_eq!(page["complete"], true);
    assert_eq!(f.rpc_calls()["take_snapshot"], 1);
    drop(f);
    let mut f = Fixture::new("oversized_label");
    let page = f.observe_user();
    assert_eq!(page["reason"], "chrome_snapshot_node_text_truncated");
    assert_eq!(page["complete"], false);
    assert_eq!(page["elements"][0]["details_omitted"], true);
    assert_eq!(page["next_action"], "read_text_for_full_labels");
}

#[test]
fn browser_reading_views_are_compact_and_keep_distinct_controls_and_refs() {
    let mut f = Fixture::new("reading");
    let snapshot = f.observe_user();
    assert_eq!(snapshot["complete"], false);
    assert_eq!(snapshot["total"], 412);
    let elements = f.call(json!({"action":"elements"}));
    assert_eq!(elements["view"], "elements");
    assert_eq!(elements["total"], 41);
    assert_eq!(elements["complete"], true, "{elements}");
    assert!(elements.get("text").is_none());
    let mut text = f.call(json!({"action":"read_text"}));
    assert!(text.get("elements").is_none());
    assert_eq!(text["view"], "read_text");
    assert!(text["text"]
        .as_str()
        .unwrap()
        .contains("[button_0] button: Save"));
    assert!(text["text"]
        .as_str()
        .unwrap()
        .contains("[button_1] button: Save"));
    let before = f.rpc_calls();
    let mut body = String::new();
    loop {
        let part = text["text"].as_str().unwrap();
        assert!(part.chars().count() <= 8000);
        body.push_str(part);
        if text["next_cursor"].is_null() {
            break;
        }
        text = f.call(json!({"action":"read_text","cursor":text["next_cursor"]}));
    }
    assert_eq!(text["complete"], true);
    assert!(body.contains("Content 249"));
    assert!(
        !body.contains("[nested_"),
        "identical nested labels are not repeated"
    );
    assert!(!body.contains("[blank_"));
    assert!(!body.contains("private-value"));
    assert_eq!(f.rpc_calls()["take_snapshot"], before["take_snapshot"]);
    assert_eq!(body.matches("] StaticText: Content ").count(), 250);
    let clicked = f
        .effect(json!({"action":"click","observation_id":text["observation_id"],"ref":"button_0"}));
    assert_eq!(
        clicked["action_state"], "executed",
        "text-exposed refs remain actionable: {clicked}"
    );
}

#[test]
fn browser_long_single_text_node_can_be_read_without_losing_the_tail() {
    let mut f = Fixture::new("long_text");
    f.observe_user();
    let mut page = f.call(json!({"action":"read_text"}));
    let mut count = 0;
    while page["next_cursor"].is_string() {
        assert!(page["text"].as_str().unwrap().chars().count() <= 8000);
        count += page["text"]
            .as_str()
            .unwrap()
            .chars()
            .filter(|c| *c == '文')
            .count();
        page = f.call(json!({"action":"read_text","cursor":page["next_cursor"]}));
    }
    count += page["text"]
        .as_str()
        .unwrap()
        .chars()
        .filter(|c| *c == '文')
        .count();
    assert_eq!(count, 18000);
    assert_eq!(page["complete"], true);
    assert_eq!(page["text_complete"], true);
    assert_eq!(f.rpc_calls()["take_snapshot"], 2);
}

#[test]
fn browser_visual_capture_does_not_require_ax_or_claim_fresh_element_refs() {
    let mut f = Fixture::new("observation_failure");
    let failed_ax = f.observe_user();
    assert_eq!(failed_ax["reason"], "chrome_snapshot_unavailable");
    let before = f.rpc_calls();
    let screenshot = f.call(json!({"action":"screenshot"}));
    assert_eq!(screenshot["ok"], true, "{screenshot}");
    assert_eq!(screenshot["view"], "visual");
    assert_eq!(screenshot["screenshots"][0]["width"], 1);
    assert_eq!(screenshot["input_ready"], false);
    assert!(screenshot.get("elements").is_none());
    assert_eq!(f.rpc_calls()["take_snapshot"], before["take_snapshot"]);
    assert_eq!(
        f.rpc_calls()["list_pages"].as_u64().unwrap() - before["list_pages"].as_u64().unwrap(),
        2
    );
}

#[test]
fn browser_visual_failure_keeps_prior_capture_but_never_fakes_an_image() {
    let mut f = Fixture::new("screenshot_error");
    let observed = f.observe_user();
    let failed = f.call(json!({"action":"screenshot"}));
    assert_eq!(failed["ok"], false);
    assert_eq!(failed["input_ready"], false);
    assert_eq!(
        failed["reason"],
        "chrome_action_failed_or_permission_required"
    );
    let clicked = f
        .effect(json!({"action":"click","observation_id":observed["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "executed", "{clicked}");
    drop(f);
    let mut f = Fixture::new("screenshot_page_changed");
    f.observe_user();
    let screenshot = f.call(json!({"action":"screenshot"}));
    assert_eq!(screenshot["ok"], false);
    assert_eq!(screenshot["reason"], "page_changed_reobserve");
    assert!(STATE
        .get()
        .unwrap()
        .lock()
        .unwrap()
        .as_ref()
        .unwrap()
        .observation
        .is_none());
}

#[test]
fn browser_request_protocol_error_is_not_a_transport_disconnect() {
    let mut f = Fixture::new("protocol_once");
    let created = f.new_tab();
    let failed =
        f.effect(json!({"action":"click","observation_id":created["observation_id"],"ref":"link"}));
    assert_eq!(
        failed["reason"], "chrome_adapter_protocol_error",
        "{failed}"
    );
    let observed = f.call(json!({"action":"snapshot"}));
    assert_eq!(observed["ok"], true, "{observed}");
    assert_eq!(
        observed["browser_session_id"],
        created["browser_session_id"]
    );
    let closed = f.effect(json!({"action":"close_tab","tab_id":created["tab_id"]}));
    assert_eq!(closed["action_state"], "executed", "{closed}");
}

#[test]
fn browser_late_reconnect_flag_invalidates_old_page_ownership() {
    let mut f = Fixture::new("late_reconnect");
    let created = f.new_tab();
    let clicked =
        f.effect(json!({"action":"click","observation_id":created["observation_id"],"ref":"link"}));
    assert_eq!(clicked["action_state"], "unknown", "{clicked}");
    assert_eq!(
        clicked["discovered_tabs_reason"],
        "browser_reconnected_reselect"
    );
    {
        let mut state = STATE.get().unwrap().lock().unwrap();
        let s = state.as_mut().unwrap();
        assert!(s.client.is_some());
        assert!(s.owned_tabs.is_empty());
        assert!(s.selected.is_empty());
        assert!(s.tabs.is_empty());
    }
    let denied =
        f.call(json!({"action":"close_tab","tab_id":created["tab_id"],"_phase":"prepare"}));
    assert_eq!(denied["reason"], "tab_not_owned_by_session");
    assert_eq!(f.counts()["close_page"], 0);
}
