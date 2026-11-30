//! Device-local, persistent stdio transport for the pinned official Chrome adapter.
//! No shell, remote debugging flags, cookie export, or browser process termination.
use serde_json::{json, Value};
#[cfg(windows)]
use std::os::windows::{io::AsRawHandle, process::CommandExt};
use std::{
    collections::HashSet,
    io::{BufRead, BufReader, Read, Write},
    path::PathBuf,
    process::{Child, ChildStdin, Command, Stdio},
    sync::{mpsc, Arc, Mutex},
    time::{Duration, Instant},
};

pub struct Client {
    child: Child,
    stdin: ChildStdin,
    receiver: mpsc::Receiver<Value>,
    next_id: u64,
    pub tools: HashSet<String>,
    pending_list: Option<u64>,
    pending_call: Option<PendingCall>,
    completed_call: Option<(String, Value, Result<Value, &'static str>)>,
    diagnostic: Arc<Mutex<Option<&'static str>>>,
    stderr_done: mpsc::Receiver<()>,
    #[cfg(windows)]
    job: windows::Win32::Foundation::HANDLE,
}
struct PendingCall {
    id: u64,
    name: String,
    args: Value,
}

fn read_only_call(name: &str) -> bool {
    matches!(name, "list_pages" | "take_snapshot" | "take_screenshot")
}
#[cfg(test)]
pub(super) fn fixture_script(script: &str) -> Client {
    tests::fixture_script(script)
}
// The job handle is owned and only closed when this client is dropped under its mutex.
#[cfg(windows)]
unsafe impl Send for Client {}
impl Client {
    pub fn start() -> Result<Self, &'static str> {
        let mut command = adapter_command(std::env::var_os("PATH"))?;
        command.args([
            "--offline",
            "--yes",
            "chrome-devtools-mcp@1.9.0",
            "--autoConnect",
            "--no-usage-statistics",
            "--no-performance-crux",
            "--no-category-network",
            "--no-category-performance",
            "--no-category-emulation",
            "--no-javascript-evaluation",
            "--experimentalStructuredContent",
            "--screenshot-max-width=1280",
            "--screenshot-max-height=960",
        ]);
        Self::start_command(command, Duration::from_secs(15))
    }
    fn start_command(
        mut command: Command,
        initialize_timeout: Duration,
    ) -> Result<Self, &'static str> {
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
        let mut child = command.spawn().map_err(|_| "chrome_adapter_start_failed")?;
        #[cfg(windows)]
        let job = match unsafe { job_for(&child) } {
            Ok(job) => job,
            Err(reason) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(reason);
            }
        };
        let stdin = child.stdin.take().ok_or("chrome_adapter_stdin_missing")?;
        let stdout = child.stdout.take().ok_or("chrome_adapter_stdout_missing")?;
        let stderr = child.stderr.take().ok_or("chrome_adapter_stderr_missing")?;
        let diagnostic = Arc::new(Mutex::new(None));
        let summary = diagnostic.clone();
        let (done, stderr_done) = mpsc::sync_channel(1);
        std::thread::spawn(move || {
            summarize_stderr(stderr, &summary);
            let _ = done.send(());
        });
        let (sender, receiver) = mpsc::sync_channel(8);
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            loop {
                // fill_buf bounds memory even for a broken adapter's unterminated line.
                let mut line = Vec::new();
                loop {
                    let Ok(bytes) = reader.fill_buf() else {
                        return;
                    };
                    if bytes.is_empty() {
                        return;
                    }
                    let end = bytes
                        .iter()
                        .position(|v| *v == b'\n')
                        .map(|i| i + 1)
                        .unwrap_or(bytes.len());
                    if line.len() + end > 12 * 1024 * 1024 {
                        return;
                    }
                    let done = bytes[end - 1] == b'\n';
                    line.extend_from_slice(&bytes[..end]);
                    reader.consume(end);
                    if done {
                        break;
                    }
                }
                if let Ok(value) = serde_json::from_slice::<Value>(&line) {
                    if value.get("id").is_some() && sender.send(value).is_err() {
                        return;
                    }
                }
            }
        });
        let mut client = Self {
            child,
            stdin,
            receiver,
            next_id: 0,
            tools: HashSet::new(),
            pending_list: None,
            pending_call: None,
            completed_call: None,
            diagnostic,
            stderr_done,
            #[cfg(windows)]
            job,
        };
        client
            .request(
                "initialize",
                json!({"protocolVersion":"2025-03-26","capabilities":{},
            "clientInfo":{"name":"Akane personal browser","version":"1.0.0"}}),
                initialize_timeout,
            )
            .map_err(|reason| match reason {
                "chrome_adapter_timeout" => "chrome_adapter_initialize_timeout",
                "chrome_adapter_protocol_error" => "chrome_adapter_initialize_failed",
                other => other,
            })?;
        client.write(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}))?;
        let discovered = client.request("tools/list", json!({}), Duration::from_secs(5))?;
        for tool in discovered["tools"]
            .as_array()
            .ok_or("chrome_adapter_tools_invalid")?
        {
            if let Some(name) = tool["name"].as_str() {
                client.tools.insert(name.into());
            }
        }
        if ![
            "list_pages",
            "select_page",
            "take_snapshot",
            "take_screenshot",
            "click",
            "fill",
            "press_key",
            "navigate_page",
            "new_page",
            "close_page",
        ]
        .iter()
        .all(|t| client.tools.contains(*t))
        {
            return Err("chrome_adapter_contract_unsupported");
        }
        Ok(client)
    }
    fn failure(&mut self, fallback: &'static str) -> &'static str {
        if fallback == "chrome_adapter_disconnected" {
            // stdout and stderr close independently. Give the bounded classifier
            // a short window to finish, never expose the original output.
            let _ = self.stderr_done.recv_timeout(Duration::from_millis(100));
        }
        self.diagnostic
            .lock()
            .ok()
            .and_then(|v| *v)
            .unwrap_or_else(|| {
                if self.child.try_wait().ok().flatten().is_some() {
                    "chrome_adapter_exited"
                } else {
                    fallback
                }
            })
    }
    fn write(&mut self, message: &Value) -> Result<(), &'static str> {
        if writeln!(self.stdin, "{message}")
            .and_then(|_| self.stdin.flush())
            .is_err()
        {
            return Err(self.failure("chrome_adapter_disconnected"));
        }
        Ok(())
    }
    fn request(
        &mut self,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<Value, &'static str> {
        self.next_id += 1;
        let id = self.next_id;
        self.write(&json!({"jsonrpc":"2.0","id":id,"method":method,"params":params}))?;
        self.receive(id, timeout)
    }
    fn receive(&mut self, id: u64, timeout: Duration) -> Result<Value, &'static str> {
        let deadline = Instant::now() + timeout;
        loop {
            let remaining = deadline
                .checked_duration_since(Instant::now())
                .ok_or("chrome_adapter_timeout")?;
            let response = match self.receiver.recv_timeout(remaining) {
                Ok(value) => value,
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    return Err(self.failure("chrome_adapter_timeout"))
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(self.failure("chrome_adapter_disconnected"))
                }
            };
            if response["id"] != id {
                continue;
            }
            if response.get("error").is_some() {
                return Err("chrome_adapter_protocol_error");
            }
            return response
                .get("result")
                .cloned()
                .ok_or("chrome_adapter_protocol_error");
        }
    }
    #[cfg(test)]
    pub fn call(&mut self, name: &str, args: Value) -> Result<Value, &'static str> {
        self.call_with_timeout(
            name,
            args,
            Duration::from_secs(if name == "list_pages" { 10 } else { 12 }),
        )
    }
    pub(super) fn call_with_timeout(
        &mut self,
        name: &str,
        args: Value,
        timeout: Duration,
    ) -> Result<Value, &'static str> {
        if !self.tools.contains(name) {
            return Err("chrome_action_unsupported");
        }
        let deadline = Instant::now() + timeout;
        if self.pending_call.is_some() {
            // An effect with an unknown result must never be sent twice, even
            // with identical arguments. Only reads may settle the original RPC.
            if !read_only_call(name) {
                return Err("chrome_action_pending_do_not_replay");
            }
            let pending = self.pending_call.take().unwrap();
            let result = self.receive(pending.id, timeout);
            if result == Err("chrome_adapter_timeout") {
                self.pending_call = Some(pending);
                return Err("chrome_action_pending_do_not_replay");
            }
            let same_read =
                read_only_call(&pending.name) && pending.name == name && pending.args == args;
            if same_read {
                return result;
            }
            // One bounded completion slot retains a late effect's real result.
            // It is not the result of the new read and never authorizes replay.
            self.completed_call = Some((pending.name, pending.args, result.clone()));
            result?;
        }
        let remaining = deadline
            .checked_duration_since(Instant::now())
            .ok_or("chrome_adapter_timeout")?;
        // Retain the original read request and adapter across Chrome consent.
        if name == "list_pages" {
            let id = if let Some(id) = self.pending_list.take() {
                id
            } else {
                self.next_id += 1;
                let id = self.next_id;
                self.write(&json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}}))?;
                id
            };
            return match self.receive(id, remaining) {
                Err("chrome_adapter_timeout") => {
                    self.pending_list = Some(id);
                    Err("chrome_connection_pending_check_browser")
                }
                result => result,
            };
        }
        if self.pending_list.is_some() {
            return Err("chrome_connection_pending_check_browser");
        }
        self.next_id += 1;
        let id = self.next_id;
        self.write(&json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}}))?;
        let result = self.receive(id, remaining);
        if result == Err("chrome_adapter_timeout") {
            self.pending_call = Some(PendingCall {
                id,
                name: name.into(),
                args,
            });
        }
        result
    }

    /// A late RPC completion, not evidence that any subsequently requested
    /// action executed. The owner may consume it to reconcile an unknown receipt.
    pub fn take_completed_call(&mut self) -> Option<(String, Value, Result<Value, &'static str>)> {
        self.completed_call.take()
    }
}

fn adapter_command(path: Option<std::ffi::OsString>) -> Result<Command, &'static str> {
    let node = path
        .into_iter()
        .flat_map(|v| std::env::split_paths(&v).collect::<Vec<_>>())
        .map(|p| p.join(if cfg!(windows) { "node.exe" } else { "node" }))
        .find(|p| p.is_file())
        .ok_or("chrome_adapter_node_missing")?;
    let npx = node
        .parent()
        .unwrap_or(&PathBuf::new())
        .join("node_modules/npm/bin/npx-cli.js");
    if !npx.is_file() {
        return Err("chrome_adapter_npm_missing");
    }
    let mut command = Command::new(node);
    command.arg(npx);
    Ok(command)
}

fn classify_stderr(bytes: &[u8]) -> Option<&'static str> {
    let text = String::from_utf8_lossy(bytes).to_ascii_lowercase();
    if text.contains("enotcached") {
        Some("chrome_adapter_cache_missing")
    } else if text.contains("ebadengine") || text.contains("unsupported engine") {
        Some("chrome_adapter_environment_unsupported")
    } else if text.contains("eacces") || text.contains("eperm") {
        Some("chrome_adapter_access_denied")
    } else {
        None
    }
}

fn summarize_stderr(mut input: impl Read, summary: &Mutex<Option<&'static str>>) {
    let mut buffer = [0_u8; 4096];
    let mut overlap = Vec::new();
    let mut inspected = 0;
    while let Ok(size) = input.read(&mut buffer) {
        if size == 0 {
            break;
        }
        // Inspect only the first 64 KiB, then drain without retaining/logging.
        if inspected < 64 * 1024 {
            overlap.extend_from_slice(&buffer[..size.min(64 * 1024 - inspected)]);
            if let Some(reason) = classify_stderr(&overlap) {
                if let Ok(mut value) = summary.lock() {
                    *value = Some(reason);
                }
            }
            inspected += size;
            if overlap.len() > 64 {
                overlap.drain(..overlap.len() - 64);
            }
        }
    }
}
impl Drop for Client {
    fn drop(&mut self) {
        // Killing only this MCP job detaches Puppeteer from the user's external Chrome.
        #[cfg(windows)]
        unsafe {
            let _ = windows::Win32::Foundation::CloseHandle(self.job);
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
#[cfg(test)]
#[path = "mcp_tests.rs"]
mod tests;

#[cfg(test)]
pub(super) fn fixture_client(delay_ms: u64) -> Client {
    tests::fixture_client(delay_ms)
}

#[cfg(windows)]
unsafe fn job_for(child: &Child) -> Result<windows::Win32::Foundation::HANDLE, &'static str> {
    use windows::Win32::{
        Foundation::{CloseHandle, HANDLE},
        System::JobObjects::*,
    };
    let job = CreateJobObjectW(None, None).map_err(|_| "chrome_adapter_job_failed")?;
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let result = SetInformationJobObject(
        job,
        JobObjectExtendedLimitInformation,
        &limits as *const _ as *const _,
        std::mem::size_of_val(&limits) as u32,
    )
    .and_then(|_| AssignProcessToJobObject(job, HANDLE(child.as_raw_handle())));
    if result.is_err() {
        let _ = CloseHandle(job);
        return Err("chrome_adapter_job_failed");
    }
    Ok(job)
}
