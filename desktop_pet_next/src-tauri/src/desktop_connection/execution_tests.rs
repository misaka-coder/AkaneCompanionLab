use crate::desktop_connection::contracts::{
    DESKTOP_CONTEXT_SNAPSHOT_TOOL_ID, SYSTEM_MEDIA_SNAPSHOT_TOOL_ID,
};
use crate::desktop_connection::execution::execute_satellite_invocation_once;
use crate::native_system::media::outcomes::system_media_unavailable;

// These worker tests use injected closures only: no capture, audio or OS input.
#[tokio::test(flavor = "current_thread")]
async fn native_worker_yields_runtime_and_deduplicates_concurrent_calls() {
    use crate::desktop_connection::execution::execute_native_once;
    use crate::desktop_connection::ledger::satellite_terminal_result;
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let count = Arc::new(AtomicUsize::new(0));
    let (started_tx, started_rx) = tokio::sync::oneshot::channel();
    let (release_tx, release_rx) = std::sync::mpsc::channel();
    let first_count = count.clone();
    let first = tokio::spawn(execute_native_once(
        "native_worker_concurrent".into(),
        "fixture".into(),
        move || {
            first_count.fetch_add(1, Ordering::SeqCst);
            let _ = started_tx.send(());
            // Finite safety deadline also makes accidental inline execution fail
            // instead of hanging the test suite forever.
            release_rx
                .recv_timeout(std::time::Duration::from_secs(3))
                .expect("async runtime must stay responsive");
            satellite_terminal_result("fixture", "succeeded", "", serde_json::json!({"receipt":1}))
        },
    ));
    started_rx.await.unwrap();
    let second_count = count.clone();
    let second = tokio::spawn(execute_native_once(
        "native_worker_concurrent".into(),
        "fixture".into(),
        move || {
            second_count.fetch_add(1, Ordering::SeqCst);
            panic!("duplicate must use original receipt")
        },
    ));
    tokio::time::sleep(std::time::Duration::from_millis(20)).await;
    release_tx.send(()).unwrap();
    let first = first.await.unwrap();
    let second = second.await.unwrap();
    assert_eq!(count.load(Ordering::SeqCst), 1);
    assert_eq!(first.status, "succeeded");
    assert_eq!(second.data, first.data);
}

#[tokio::test(flavor = "current_thread")]
async fn native_worker_failure_keeps_unknown_receipt_without_poisoning_worker() {
    use crate::desktop_connection::execution::execute_native_once;
    use crate::desktop_connection::ledger::satellite_terminal_result;
    let first = execute_native_once("native_worker_panic".into(), "fixture".into(), || {
        panic!("fixture failure")
    })
    .await;
    let retry = execute_native_once("native_worker_panic".into(), "fixture".into(), || {
        panic!("must not replay")
    })
    .await;
    assert_eq!(first.status, "execution_unknown");
    assert_eq!(retry.reason, "executor_worker_failed");
    let next = execute_native_once("native_worker_after_panic".into(), "fixture".into(), || {
        satellite_terminal_result("fixture", "succeeded", "", serde_json::Value::Null)
    })
    .await;
    assert_eq!(next.status, "succeeded");
}

#[tokio::test]
async fn satellite_context_result_is_serialized_and_idempotent() {
    let first = execute_satellite_invocation_once(
        "call_context_snapshot_rust",
        DESKTOP_CONTEXT_SNAPSHOT_TOOL_ID,
        &serde_json::json!({}),
    )
    .await;
    let second = execute_satellite_invocation_once(
        "call_context_snapshot_rust",
        DESKTOP_CONTEXT_SNAPSHOT_TOOL_ID,
        &serde_json::json!({}),
    )
    .await;
    assert_eq!(
        first.status,
        if first.data["ok"] == true {
            "succeeded"
        } else {
            "failed"
        }
    );
    assert_eq!(first.reason.is_empty(), first.data["ok"] == true);
    assert!(first.data.get("foreground").is_some());
    assert_eq!(first.status, second.status);
    assert_eq!(first.reason, second.reason);
    assert_eq!(first.data, second.data);
}

#[tokio::test]
async fn satellite_system_media_snapshot_calls_the_real_local_reader() {
    let result = execute_satellite_invocation_once(
        "call_system_media_snapshot_rust",
        SYSTEM_MEDIA_SNAPSHOT_TOOL_ID,
        &serde_json::json!({}),
    )
    .await;
    assert_eq!(result.status, "succeeded");
    assert!(result.data.get("status").is_some());
    assert!(result.data.get("platform").is_some());
}

#[test]
fn satellite_media_results_serialize_without_local_paths() {
    let media = system_media_unavailable("no_active_session", "private detail");
    let data = serde_json::to_value(media).expect("media result should serialize");
    assert_eq!(
        data.get("reason").and_then(serde_json::Value::as_str),
        Some("no_active_session")
    );
    let serialized = data.to_string().to_ascii_lowercase();
    assert!(!serialized.contains("private detail"));
    assert!(!serialized.contains("absolute_path"));
}
