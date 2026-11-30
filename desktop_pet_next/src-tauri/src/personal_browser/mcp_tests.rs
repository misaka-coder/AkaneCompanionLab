use super::*;

fn fixture_command(script: &str) -> Command {
    // Isolated JSON-RPC process, never loads the adapter or contacts Chrome.
    let node = std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default())
        .map(|p| p.join(if cfg!(windows) { "node.exe" } else { "node" }))
        .find(|p| p.is_file())
        .expect("Node.js is required for isolated MCP fixtures");
    let mut command = Command::new(node);
    command.args(["-e", script]);
    command
}
pub(super) fn fixture_script(script: &str) -> Client {
    Client::start_command(fixture_command(script), Duration::from_secs(3))
        .expect("isolated MCP script fixture")
}
pub(super) fn fixture_client(delay_ms: u64) -> Client {
    let script = format!(
        r#"
      const rl = require('node:readline').createInterface({{input:process.stdin}});
      let calls=0;
      rl.on('line', line=>{{
        const m=JSON.parse(line); if (!m.id) return;
        const reply=result=>process.stdout.write(JSON.stringify({{jsonrpc:'2.0',id:m.id,result}})+'\n');
        if(m.method==='initialize') reply({{}});
        else if(m.method==='tools/list') reply({{tools:['list_pages','select_page','take_snapshot','take_screenshot','click','fill','press_key','navigate_page','new_page','close_page'].map(name=>({{name}}))}});
        else {{ calls++; setTimeout(()=>reply({{structuredContent:{{pages:[{{id:1,url:'https://private.invalid/token=SECRET',title:'PRIVATE TITLE'}}],calls}}}}), {delay_ms}); }}
      }});
    "#
    );
    Client::start_command(fixture_command(&script), Duration::from_secs(3))
        .expect("isolated MCP fixture")
}

#[test]
fn missing_node_or_npm_has_fixed_codes_without_paths() {
    assert_eq!(
        adapter_command(None).err(),
        Some("chrome_adapter_node_missing")
    );
    let path = std::env::temp_dir().join(format!("akane-node-fixture-{}", std::process::id()));
    std::fs::create_dir_all(&path).unwrap();
    let node = path.join(if cfg!(windows) { "node.exe" } else { "node" });
    std::fs::write(&node, b"not an executable").unwrap();
    let result = adapter_command(Some(path.clone().into_os_string())).err();
    std::fs::remove_dir_all(path).unwrap();
    assert_eq!(result, Some("chrome_adapter_npm_missing"));
}
#[test]
fn stderr_classification_is_bounded_and_discards_secrets() {
    assert_eq!(
        classify_stderr(b"npm error code ENOTCACHED C:/PRIVATE?token=SECRET"),
        Some("chrome_adapter_cache_missing")
    );
    assert_eq!(
        classify_stderr(b"npm error EPERM private cache"),
        Some("chrome_adapter_access_denied")
    );
    assert_eq!(
        classify_stderr(b"npm error EBADENGINE private version"),
        Some("chrome_adapter_environment_unsupported")
    );
    let summary = Mutex::new(None);
    let mut bytes = vec![b'x'; 4093];
    bytes.extend_from_slice(b" ENOTCACHED SECRET");
    summarize_stderr(std::io::Cursor::new(bytes), &summary);
    assert_eq!(
        *summary.lock().unwrap(),
        Some("chrome_adapter_cache_missing")
    );
    let capped = Mutex::new(None);
    let mut long = vec![b'x'; 128 * 1024];
    long.extend_from_slice(b"ENOTCACHED");
    let mut input = std::io::Cursor::new(long);
    summarize_stderr(&mut input, &capped);
    assert_eq!(
        input.position(),
        input.get_ref().len() as u64,
        "drain even after inspection budget"
    );
    assert_eq!(*capped.lock().unwrap(), None);
}
#[test]
fn exited_adapter_reports_cache_or_generic_exit_without_raw_stderr() {
    for (script, code) in [
        (
            "process.stderr.write('npm error ENOTCACHED private-path SECRET'); process.exit(1)",
            "chrome_adapter_cache_missing",
        ),
        (
            "process.stderr.write('SECRET private unknown failure'); process.exit(1)",
            "chrome_adapter_exited",
        ),
    ] {
        let observed = Client::start_command(fixture_command(script), Duration::from_secs(3)).err();
        if code == "chrome_adapter_exited" {
            // Pipe EOF may precede Windows making process exit observable.
            assert!(matches!(
                observed,
                Some("chrome_adapter_exited" | "chrome_adapter_disconnected")
            ));
        } else {
            assert_eq!(observed, Some(code));
        }
    }
}
#[test]
fn initialize_timeout_and_protocol_failure_are_distinct() {
    assert_eq!(
        Client::start_command(
            fixture_command("setInterval(()=>{},1000)"),
            Duration::from_millis(30)
        )
        .err(),
        Some("chrome_adapter_initialize_timeout")
    );
    let script = "require('readline').createInterface({input:process.stdin}).on('line',s=>{let m=JSON.parse(s);process.stdout.write(JSON.stringify({id:m.id,error:{message:'SECRET'}})+'\\n')})";
    assert_eq!(
        Client::start_command(fixture_command(script), Duration::from_secs(3)).err(),
        Some("chrome_adapter_initialize_failed")
    );
}
#[test]
fn pending_consent_resumes_one_request_in_the_same_adapter() {
    let mut client = fixture_client(80);
    assert_eq!(
        client
            .call_with_timeout("list_pages", json!({}), Duration::from_millis(1))
            .err(),
        Some("chrome_connection_pending_check_browser")
    );
    let request = client.pending_list;
    assert!(request.is_some());
    assert_eq!(
        client.call("take_snapshot", json!({})).err(),
        Some("chrome_connection_pending_check_browser")
    );
    assert_eq!(client.pending_list, request);
    let value = client
        .call_with_timeout("list_pages", json!({}), Duration::from_secs(2))
        .unwrap();
    assert_eq!(
        value["structuredContent"]["calls"], 1,
        "no second tools/call"
    );
    assert!(client.pending_list.is_none());
}

fn delayed_rpc_fixture(delayed_name: &str, late_protocol_error: bool) -> Client {
    fixture_script(&format!(
        r#"
        const rl=require('node:readline').createInterface({{input:process.stdin}});
        let calls=0,effects=0;
        rl.on('line',line=>{{
            const m=JSON.parse(line); if(!m.id) return;
            const reply=result=>process.stdout.write(JSON.stringify({{id:m.id,result}})+'\n');
            if(m.method==='initialize') return reply({{}});
            if(m.method==='tools/list') return reply({{tools:['list_pages','select_page','take_snapshot','take_screenshot','click','fill','press_key','navigate_page','new_page','close_page'].map(name=>({{name}}))}});
            calls++;
            const name=m.params.name, args=m.params.arguments;
            if(!['list_pages','take_snapshot','take_screenshot'].includes(name)) effects++;
            const result={{structuredContent:{{calls,effects,name,args}}}};
            if(name==='{delayed_name}') setTimeout(()=>{{
                if({late_protocol_error}) process.stdout.write(JSON.stringify({{id:m.id,error:{{message:'fixture error'}}}})+'\n');
                else reply(result);
            }},100);
            else reply(result);
        }});
        "#
    ))
}

#[test]
fn timed_out_effect_is_not_replayed_and_late_result_is_retained() {
    let mut client = delayed_rpc_fixture("click", false);
    let args = json!({"pageId":1,"uid":"stable_target"});
    assert_eq!(
        client
            .call_with_timeout("click", args.clone(), Duration::from_millis(1))
            .err(),
        Some("chrome_adapter_timeout")
    );
    let id = client.pending_call.as_ref().unwrap().id;
    for name in ["click", "fill", "new_page", "select_page"] {
        assert_eq!(
            client
                .call_with_timeout(name, args.clone(), Duration::from_millis(1))
                .err(),
            Some("chrome_action_pending_do_not_replay")
        );
        assert_eq!(client.next_id, id, "no additional effect RPC was written");
    }
    assert_eq!(
        client
            .call_with_timeout("list_pages", json!({}), Duration::from_millis(1))
            .err(),
        Some("chrome_action_pending_do_not_replay")
    );
    assert_eq!(client.next_id, id, "reads wait behind the pending effect");
    let read = client
        .call_with_timeout("list_pages", json!({}), Duration::from_secs(2))
        .unwrap();
    assert_eq!(read["structuredContent"]["name"], "list_pages");
    assert_eq!(read["structuredContent"]["effects"], 1);
    assert_eq!(read["structuredContent"]["calls"], 2);
    let (name, original_args, result) = client.take_completed_call().unwrap();
    assert_eq!(name, "click");
    assert_eq!(original_args, args);
    assert_eq!(result.unwrap()["structuredContent"]["calls"], 1);
    assert!(client.take_completed_call().is_none());
    assert!(client.pending_call.is_none());
}

#[test]
fn timed_out_read_resumes_the_original_rpc_only_for_matching_arguments() {
    let mut client = delayed_rpc_fixture("take_snapshot", false);
    let args = json!({"pageId":1});
    assert_eq!(
        client
            .call_with_timeout("take_snapshot", args.clone(), Duration::from_millis(1))
            .err(),
        Some("chrome_adapter_timeout")
    );
    let id = client.next_id;
    let resumed = client
        .call_with_timeout("take_snapshot", args, Duration::from_secs(2))
        .unwrap();
    assert_eq!(resumed["structuredContent"]["calls"], 1);
    assert_eq!(client.next_id, id);
    assert!(client.take_completed_call().is_none());

    assert_eq!(
        client
            .call_with_timeout(
                "take_snapshot",
                json!({"pageId":2}),
                Duration::from_millis(1)
            )
            .err(),
        Some("chrome_adapter_timeout")
    );
    let latest = client
        .call_with_timeout("take_snapshot", json!({"pageId":3}), Duration::from_secs(2))
        .unwrap();
    assert_eq!(latest["structuredContent"]["args"]["pageId"], 3);
    assert_eq!(latest["structuredContent"]["calls"], 3);
    let (name, old_args, result) = client.take_completed_call().unwrap();
    assert_eq!(name, "take_snapshot");
    assert_eq!(old_args["pageId"], 2);
    assert_eq!(result.unwrap()["structuredContent"]["calls"], 2);
}

#[test]
fn late_protocol_failure_is_retained_without_replaying_or_poisoning_transport() {
    let mut client = delayed_rpc_fixture("click", true);
    assert_eq!(
        client
            .call_with_timeout("click", json!({}), Duration::from_millis(1))
            .err(),
        Some("chrome_adapter_timeout")
    );
    assert_eq!(
        client
            .call_with_timeout("list_pages", json!({}), Duration::from_secs(2))
            .err(),
        Some("chrome_adapter_protocol_error")
    );
    let (_, _, result) = client.take_completed_call().unwrap();
    assert_eq!(result.err(), Some("chrome_adapter_protocol_error"));
    assert!(client.pending_call.is_none());
    let read = client
        .call_with_timeout("list_pages", json!({}), Duration::from_secs(2))
        .unwrap();
    assert_eq!(read["structuredContent"]["effects"], 1);
    assert_eq!(read["structuredContent"]["calls"], 2);
}

#[test]
fn pending_rpc_reports_actual_process_exit_instead_of_another_timeout() {
    let mut client = delayed_rpc_fixture("click", false);
    assert_eq!(
        client
            .call_with_timeout("click", json!({}), Duration::from_millis(1))
            .err(),
        Some("chrome_adapter_timeout")
    );
    client.child.kill().unwrap();
    client.child.wait().unwrap();
    assert_eq!(
        client
            .call_with_timeout("list_pages", json!({}), Duration::from_secs(2))
            .err(),
        Some("chrome_adapter_exited")
    );
    assert!(client.pending_call.is_none());
    let (_, _, result) = client.take_completed_call().unwrap();
    assert_eq!(result.err(), Some("chrome_adapter_exited"));
}
