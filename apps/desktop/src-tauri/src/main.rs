use reqwest::blocking::Client;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{fs, path::PathBuf, process::{Child, Command, Stdio}, sync::Mutex, time::{Duration, Instant}};
use tauri::{Manager, State};

#[derive(Deserialize)]
struct Connection { url: String, token: String, pid: u32, #[serde(default)] identity: Option<Value> }
struct Runtime { child: Option<Child>, connection: Connection, client: Client, service: PathBuf, profile: PathBuf, extra: Vec<String> }

/// What one HTTP call needs, copied out of the Runtime so no lock is held while a request is in flight.
/// The blocking Client is Arc-backed, so cloning is cheap; it must be used and dropped off async workers.
#[derive(Clone)]
struct Api { client: Client, url: String, token: String }

impl Api {
    fn request(&self, method: &str, path: &str, body: Value) -> Result<Value, String> {
        self.request_with(method, path, body, Duration::from_secs(3))
    }
    fn request_with(&self, method: &str, path: &str, body: Value, timeout: Duration) -> Result<Value, String> {
        let url = format!("{}{}", self.url, path);
        let response = if method == "GET" { self.client.get(url) } else { self.client.post(url).json(&body) }
            .timeout(timeout).bearer_auth(&self.token).send().map_err(|_| "Local service unavailable".to_string())?;
        if !response.status().is_success() {
            let code = response.status().as_u16();
            // Pass through the supervisor's own explanation (never secrets), e.g. "engine not ready".
            let reason = response.json::<Value>().ok().and_then(|v| v.get("detail").or(v.get("error")).and_then(Value::as_str).map(str::to_string));
            return Err(match reason { Some(r) if r.len() <= 300 => r, _ => format!("Local request refused ({code})") });
        }
        response.json().map_err(|_| "Invalid local service response".to_string())
    }
}

fn valid_loopback_url(raw: &str) -> bool {
    reqwest::Url::parse(raw)
        .map(|url| url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port().is_some() && url.username().is_empty() && url.password().is_none() && url.path() == "/" && url.query().is_none() && url.fragment().is_none())
        .unwrap_or(false)
}

impl Runtime {
    fn try_attach(service: &PathBuf, profile: &PathBuf, extra: &[String], client: &Client) -> Option<Self> {
        let data = fs::read(profile.join("connection.json")).ok()?;
        let connection: Connection = serde_json::from_slice(&data).ok()?;
        if !valid_loopback_url(&connection.url) { return None; }
        let health: Value = client.get(format!("{}/v1/health", connection.url)).bearer_auth(&connection.token).timeout(Duration::from_millis(1500)).send().ok().filter(|r| r.status().is_success())?.json().ok()?;
        if let Some(ref expected_id) = connection.identity {
            if health.get("identity") != Some(expected_id) { return None; }
        }
        let status: Value = client.get(format!("{}/v1/service/status", connection.url)).bearer_auth(&connection.token).timeout(Duration::from_millis(1500)).send().ok().filter(|r| r.status().is_success())?.json().ok()?;
        if status.get("enabled").and_then(Value::as_bool) != Some(true) { return None; }
        if status.get("supervisor_pid").and_then(Value::as_u64) != Some(connection.pid as u64) { return None; }
        Some(Self { child: None, connection, client: client.clone(), service: service.clone(), profile: profile.clone(), extra: extra.to_vec() })
    }
    fn start(service: PathBuf, profile: PathBuf, extra: Vec<String>) -> Result<Self, String> {
        fs::create_dir_all(&profile).map_err(|e| e.to_string())?;
        let client = Client::builder().no_proxy().timeout(Duration::from_secs(3)).build().map_err(|e| e.to_string())?;
        if let Some(attached) = Self::try_attach(&service, &profile, &extra, &client) {
            return Ok(attached);
        }
        let mut child = Command::new(&service).arg("--state").arg(&profile).arg("--parent-pid")
            .arg(std::process::id().to_string()).args(&extra).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
            .spawn().map_err(|e| format!("Unable to start bundled supervisor: {e}"))?;
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if child.try_wait().map_err(|e| e.to_string())?.is_some() { return Err("Supervisor exited before readiness; profile may already be open".into()); }
            if let Ok(data) = fs::read(profile.join("connection.json")) {
                if let Ok(connection) = serde_json::from_slice::<Connection>(&data) {
                    let valid_url = reqwest::Url::parse(&connection.url).map(|url| url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port().is_some() && url.username().is_empty() && url.password().is_none() && url.path() == "/" && url.query().is_none() && url.fragment().is_none()).unwrap_or(false);
                    if connection.pid == child.id() && valid_url && client.get(format!("{}/v1/health", connection.url)).bearer_auth(&connection.token).send().map(|r| r.status().is_success()).unwrap_or(false) {
                        return Ok(Self { child: Some(child), connection, client, service, profile, extra });
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill(); let _ = child.wait();
        Err("Supervisor readiness timed out".into())
    }
    fn api(&self) -> Api { Api { client: self.client.clone(), url: self.connection.url.clone(), token: self.connection.token.clone() } }
    fn background_enabled(&self) -> bool {
        self.api().request_with("GET", "/v1/service/status", json!({}), Duration::from_millis(1500))
            .ok().and_then(|v| v.get("enabled").and_then(Value::as_bool)).unwrap_or(false)
    }
    fn on_window_exit(&mut self) {
        if self.background_enabled() {
            return;
        }
        self.stop();
    }
    fn stop(&mut self) {
        let _ = self.api().request_with("POST", "/v1/shutdown", json!({}), Duration::from_millis(2500));
        let deadline = Instant::now() + Duration::from_secs(8);
        if let Some(ref mut child) = self.child {
            while Instant::now() < deadline {
                if child.try_wait().ok().flatten().is_some() {
                    let _ = fs::remove_file(self.profile.join("connection.json"));
                    return;
                }
                std::thread::sleep(Duration::from_millis(30));
            }
            let _ = child.kill();
            let _ = child.wait();
            let _ = fs::remove_file(self.profile.join("connection.json"));
        } else {
            while Instant::now() < deadline {
                if !self.profile.join("connection.json").exists() { return; }
                let alive = self.client.get(format!("{}/v1/health", self.connection.url)).bearer_auth(&self.connection.token).timeout(Duration::from_millis(250)).send().map(|r| r.status().is_success()).unwrap_or(false);
                if !alive {
                    let _ = fs::remove_file(self.profile.join("connection.json"));
                    return;
                }
                std::thread::sleep(Duration::from_millis(30));
            }
        }
    }
}

struct Product { runtime: Mutex<Runtime>, smoke: Option<PathBuf> }

fn uuid_field<'a>(data: &'a Value, field: &str) -> Result<&'a str, String> {
    let id = data.get(field).and_then(Value::as_str).ok_or(format!("{field} required"))?;
    let parts: Vec<&str> = id.split('-').collect();
    if parts.len() != 5 || parts.iter().zip([8,4,4,4,12]).any(|(part,len)| part.len()!=len || !part.bytes().all(|b| b.is_ascii_hexdigit())) {
        return Err(format!("Invalid {field}"));
    }
    Ok(id)
}

fn job_path(data: &Value, action: &str) -> Result<String, String> {
    let id = uuid_field(data, "job_id")?;
    Ok(format!("/v1/jobs/{id}/{action}"))
}

fn smoke_workspace_root(state:&Product)->Result<PathBuf,String> {
    if state.smoke.is_none() {return Err("Smoke mode is not enabled".into());}
    let runtime=state.runtime.lock().map_err(|_|"Service state unavailable")?;
    Ok(runtime.profile.parent().ok_or("Smoke profile needs a parent")?.join("workspace-fixture"))
}

// Async so the main (UI) thread never blocks; the blocking HTTP call runs on the blocking pool. Only restart
// holds the runtime lock for its whole duration, so e.g. settings_set (strict local) reaches the supervisor and
// interrupts source traffic while a slow models_review/discover/check request is still in flight.
#[tauri::command]
async fn product_request(app: tauri::AppHandle, operation: String, payload: Option<Value>) -> Result<Value, String> {
    let is_quit_service = operation == "service_control"
        && payload.as_ref().and_then(|v| v.get("action")).and_then(Value::as_str) == Some("quit_service");
    let handle = app.clone();
    let result = tauri::async_runtime::spawn_blocking(move || dispatch(handle.try_state::<Product>().ok_or("Service state unavailable")?.inner(), &operation, payload.unwrap_or(json!({}))))
        .await.map_err(|_| "Desktop request failed".to_string())??;
    if is_quit_service {
        if let Some(state) = app.try_state::<Product>() {
            if state.smoke.is_none() {
                if let Ok(mut rt) = state.runtime.lock() { rt.stop(); }
                app.exit(0);
            }
        }
    }
    Ok(result)
}

fn dispatch(state: &Product, operation: &str, data: Value) -> Result<Value, String> {
    match operation {
        // Replacing the Runtime is the only exclusive operation; other requests wait for the new connection.
        "restart" => {
            let mut runtime = state.runtime.lock().map_err(|_| "Service state unavailable")?;
            let old_token = runtime.connection.token.clone();
            let service = runtime.service.clone(); let profile = runtime.profile.clone(); let extra = runtime.extra.clone();
            runtime.stop();
            *runtime = Runtime::start(service, profile, extra)?;
            return Ok(json!({"credential_rotated": old_token != runtime.connection.token}));
        },
        "smoke_mode" => return Ok(json!({"enabled": state.smoke.is_some()})),
        _ => {},
    }
    // The guard is a temporary: the lock is released at the end of this statement, before any HTTP call.
    let api = state.runtime.lock().map_err(|_| "Service state unavailable")?.api();
    match operation {
        "health" => api.request("GET", "/v1/health", json!({})),
        "events" => { let after = data.get("after").and_then(Value::as_u64).filter(|n| *n <= i64::MAX as u64).ok_or("Valid event cursor required")?; api.request("GET", &format!("/v1/events?after={after}"), json!({})) },
        "events_pending" => {
            let consumer = data.get("consumer").and_then(Value::as_str).unwrap_or("desktop_ui");
            if consumer.is_empty() || consumer.len() > 64 || !consumer.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-') {
                return Err("Invalid consumer".into());
            }
            api.request("GET", &format!("/v1/events/pending?consumer={consumer}"), json!({}))
        },
        "ack_events" => api.request("POST", "/v1/events/ack", data),
        "jobs" => api.request("GET", "/v1/jobs", json!({})),
        "start_check" => api.request("POST", "/v1/commands/check", data),
        "cancel" => api.request("POST", &job_path(&data, "cancel")?, json!({})),
        "revoke" => api.request("POST", &job_path(&data, "revoke")?, json!({})),
        "runtime" => api.request("GET", "/v1/runtime", json!({})),
        "runtime_start" => api.request("POST", "/v1/runtime/start", json!({})),
        "runtime_compute" => api.request_with("POST", "/v1/runtime/compute", data, Duration::from_secs(15)),
        "runtime_probe" => api.request("POST", "/v1/runtime/probe", json!({})),
        // Stopping waits for the engine's process group to exit.
        "runtime_stop" => api.request_with("POST", "/v1/runtime/stop", json!({}), Duration::from_secs(15)),
        "conversations" => api.request("GET", "/v1/conversations", json!({})),
        "conversation" => { let id = uuid_field(&data, "conversation_id")?; api.request("GET", &format!("/v1/conversations/{id}"), json!({})) },
        "conversation_rename" => { let id = uuid_field(&data, "conversation_id")?; api.request("POST", &format!("/v1/conversations/{id}/rename"), json!({"title": data.get("title")})) },
        // Erasure is a direct owner action; the supervisor validates the body strictly.
        "conversation_delete" | "history_delete" => {
            let (field, prefix) = if operation == "conversation_delete" {("conversation_id", "/v1/conversations")} else {("session_id", "/v1/history/sessions")};
            let id = uuid_field(&data, field)?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove(field);
            api.request_with("POST", &format!("{prefix}/{id}/delete"), body, Duration::from_secs(30))
        },
        // Tool gateway. Calls run only through the supervisor's policy checks; the
        // renderer chooses a registered tool and arguments, never a grant.
        "tools" => api.request("GET", "/v1/tools", json!({})),
        "tool_call" => api.request("POST", "/v1/tools/calls", data),
        "tool_calls" => {
            let path = if data.get("session_id").filter(|v| !v.is_null()).is_some() {
                format!("/v1/tools/calls?session_id={}", uuid_field(&data, "session_id")?)
            } else { "/v1/tools/calls".to_string() };
            api.request("GET", &path, json!({}))
        },
        "tool_call_get" => { let id = uuid_field(&data, "call_id")?; api.request("GET", &format!("/v1/tools/calls/{id}"), json!({})) },
        "tool_cancel" => { let id = uuid_field(&data, "call_id")?; api.request("POST", &format!("/v1/tools/calls/{id}/cancel"), json!({})) },
        "tool_effects" => { let id = uuid_field(&data, "call_id")?; api.request("GET", &format!("/v1/tools/calls/{id}/effects"), json!({})) },
        "tool_approve" | "tool_decline" => {
            let id = uuid_field(&data, "call_id")?.to_string();
            let action = if operation == "tool_approve" {"approve"} else {"decline"};
            api.request("POST", &format!("/v1/tools/calls/{id}/{action}"), json!({"idempotency_key": data.get("idempotency_key")}))
        },
        "tool_revert" => {
            let id = uuid_field(&data, "changeset_id")?;
            api.request("POST", &format!("/v1/tools/changesets/{id}/revert"), json!({"idempotency_key": data.get("idempotency_key")}))
        },
        "tool_reconcile" => {
            let id = uuid_field(&data, "call_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("call_id");
            api.request("POST", &format!("/v1/tools/calls/{id}/reconcile"), body)
        },
        // Read-only traces: how a reply or action was produced.
        "browser_status" => api.request("GET", "/v1/tools/browser", json!({})),
        "browser_stop" => api.request_with("POST", "/v1/tools/browser/stop", data, Duration::from_secs(15)),
        "browser_clear" => api.request_with("POST", "/v1/tools/browser/clear", data, Duration::from_secs(15)),
        "browser_sign_in" => api.request_with("POST", "/v1/tools/browser/sign-in", data, Duration::from_secs(30)),
        "tool_image" => { let id = uuid_field(&data, "call_id")?; api.request("GET", &format!("/v1/tools/calls/{id}/image"), json!({})) },
        "tool_sites" => api.request("GET", "/v1/tools/sites", json!({})),
        "tool_site_add" => api.request("POST", "/v1/tools/sites", data),
        "tool_site_remove" => api.request("POST", "/v1/tools/sites/remove", data),
        "trace_message" => { let id = uuid_field(&data, "message_id")?; api.request("GET", &format!("/v1/traces/messages/{id}"), json!({})) },
        "trace_session" => { let id = uuid_field(&data, "session_id")?; api.request("GET", &format!("/v1/traces/sessions/{id}"), json!({})) },
        "trace_harness" => { let id = uuid_field(&data, "run_id")?; api.request("GET", &format!("/v1/traces/harness/{id}"), json!({})) },
        "trace_configuration" => {
            let sha = data.get("sha256").and_then(Value::as_str).filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())).ok_or("Valid configuration hash required")?;
            api.request("GET", &format!("/v1/traces/configurations/{sha}"), json!({}))
        },
        "customizations" => api.request("GET", "/v1/customizations", json!({})),
        "customizations_update" => api.request_with("POST", "/v1/customizations", data, Duration::from_secs(15)),
        "customizations_rollback" => api.request_with("POST", "/v1/customizations/rollback", data, Duration::from_secs(15)),
        "harness" => api.request("GET", "/v1/harness", json!({})),
        "harness_start" => api.request_with("POST", "/v1/harness/runs", data, Duration::from_secs(15)),
        "harness_get" => { let id = uuid_field(&data, "run_id")?; api.request("GET", &format!("/v1/harness/runs/{id}"), json!({})) },
        "harness_cancel" => { let id = uuid_field(&data, "run_id")?; api.request("POST", &format!("/v1/harness/runs/{id}/cancel"), json!({})) },
        "harness_revoke" => { let id = uuid_field(&data, "run_id")?; api.request("POST", &format!("/v1/harness/runs/{id}/revoke"), json!({})) },
        "routing" => api.request("GET", "/v1/routing", json!({})),
        "providers" => api.request("GET", "/v1/providers", json!({})),
        "provider_save" => api.request_with("POST", "/v1/providers", data, Duration::from_secs(15)),
        "provider_test" => {
            let id = uuid_field(&data, "provider_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("provider_id");
            api.request_with("POST", &format!("/v1/providers/{id}/test"), body, Duration::from_secs(60))
        },
        "provider_remove" => {
            let id = uuid_field(&data, "provider_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("provider_id");
            api.request_with("POST", &format!("/v1/providers/{id}/remove"), body, Duration::from_secs(15))
        },
        "provider_call_cancel" => { let id = uuid_field(&data, "call_id")?; api.request("POST", &format!("/v1/providers/calls/{id}/cancel"), json!({})) },
        "external_grants" => {
            let path = if data.get("session_id").filter(|v| !v.is_null()).is_some() {
                format!("/v1/external/grants?session_id={}", uuid_field(&data, "session_id")?)
            } else { "/v1/external/grants".to_string() };
            api.request("GET", &path, json!({}))
        },
        "external_grant_create" => api.request_with("POST", "/v1/external/grants", data, Duration::from_secs(15)),
        "external_grant_revoke" => {
            let id = uuid_field(&data, "grant_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("grant_id");
            api.request_with("POST", &format!("/v1/external/grants/{id}/revoke"), body, Duration::from_secs(15))
        },
        "external_command" => api.request_with("POST", "/v1/external/commands", data, Duration::from_secs(15)),
        "external_preview" => api.request_with("POST", "/v1/external/preview", data, Duration::from_secs(30)),
        "external_send" => api.request_with("POST", "/v1/external/messages", data, Duration::from_secs(90)),
        "data_overview" => api.request("GET", "/v1/data", json!({})),
        "data_export" => api.request_with("POST", "/v1/data/export", data, Duration::from_secs(120)),
        "data_inspect" => api.request_with("POST", "/v1/data/import/inspect", data, Duration::from_secs(120)),
        "data_import" => api.request_with("POST", "/v1/data/import", data, Duration::from_secs(300)),
        "backup_delete" => api.request_with("POST", "/v1/data/backups/delete", data, Duration::from_secs(60)),
        // The body is validated strictly by the supervisor; caller identity comes from the route.
        "send_message" => api.request_with("POST", "/v1/messages", data, Duration::from_secs(15)),
        "cancel_message" => { let id = uuid_field(&data, "message_id")?; api.request("POST", &format!("/v1/messages/{id}/cancel"), json!({})) },
        // Logical history recording and inspection. The renderer never receives
        // the service credential; recording does not execute or authorize tools.
        "history_project" => api.request("POST", "/v1/history/projects", data),
        "history_folder" => api.request("POST", "/v1/history/folders", data),
        "history_create" => api.request("POST", "/v1/history/sessions", data),
        "history_record" => api.request("POST", "/v1/history/actions", data),
        "history_sessions" => {
            let path = if data.get("project_id").filter(|v| !v.is_null()).is_some() {
                format!("/v1/history/sessions?project_id={}", uuid_field(&data, "project_id")?)
            } else { "/v1/history/sessions".to_string() };
            api.request("GET", &path, json!({}))
        },
        "history_detail" => {
            let id = uuid_field(&data, "session_id")?;
            let after = data.get("after").map(|v| v.as_u64().filter(|n| *n <= i64::MAX as u64).ok_or("Invalid history cursor")).transpose()?.unwrap_or(0);
            api.request("GET", &format!("/v1/history/sessions/{id}?after={after}"), json!({}))
        },
        "history_finish" => {
            let id = uuid_field(&data, "session_id")?;
            let body = json!({"outcome":data.get("outcome"),"summary":data.get("summary")});
            api.request("POST", &format!("/v1/history/sessions/{id}/finish"), body)
        },
        "history_resolve" => api.request("POST", "/v1/history/resolve", data),
        "history_artifact" => { let id = uuid_field(&data, "artifact_id")?; api.request("GET", &format!("/v1/history/artifacts/{id}"), json!({})) },
        "message_context" => { let id=uuid_field(&data,"message_id")?; api.request("GET",&format!("/v1/messages/{id}/context"),json!({})) },
        "memory_create" => api.request("POST", "/v1/memory/facts", data),
        "memory_fact" => { let id=uuid_field(&data,"fact_id")?;api.request("GET",&format!("/v1/memory/facts/{id}"),json!({})) },
        "memory_confirm" | "memory_correct" | "memory_forget" | "memory_reject" => {
            let id=uuid_field(&data,"fact_id")?.to_string();
            let action=match operation {"memory_confirm"=>"confirm","memory_correct"=>"correct","memory_reject"=>"reject",_=>"forget"};
            let mut body=data.clone();body.as_object_mut().ok_or("Object required")?.remove("fact_id");
            api.request("POST",&format!("/v1/memory/facts/{id}/{action}"),body)
        },
        "memory_facts" => {
            let mut url="/v1/memory/facts?".to_string();
            for field in ["project_id","folder_id"] {if !data.get(field).unwrap_or(&Value::Null).is_null() {let id=uuid_field(&data,field)?;url.push_str(&format!("{field}={id}&"));}}
            if let Some(status)=data.get("status").and_then(Value::as_str) {
                if !["proposed","active","superseded","expired","deleted"].contains(&status) {return Err("Invalid memory status".into());}
                url.push_str(&format!("status={status}&"));
            }
            if data.get("all_scopes").and_then(Value::as_bool)==Some(true) {url.push_str("all_scopes=true&");}
            let offset=data.get("offset").map(|v|v.as_u64().filter(|n|*n<=i32::MAX as u64).ok_or("Invalid offset")).transpose()?.unwrap_or(0);
            api.request("GET",&format!("{url}offset={offset}"),json!({}))
        },
        "memory_extractions" => api.request("GET","/v1/memory/extractions",json!({})),
        "memory_retry" => {
            let id=uuid_field(&data,"extraction_id")?.to_string();let mut body=data.clone();
            body.as_object_mut().ok_or("Object required")?.remove("extraction_id");
            api.request("POST",&format!("/v1/memory/extractions/{id}/retry"),body)
        },
        "memory_extract" => api.request("POST","/v1/memory/extractions",data),
        "memory_query" => api.request("POST", "/v1/memory/query", data),
        "workspaces" => api.request("GET", "/v1/workspaces", json!({})),
        "workspace_register" => api.request("POST", "/v1/workspaces", data),
        "workspace_coverage" => {
            let id=uuid_field(&data,"project_id")?;
            let offset=data.get("offset").map(|v|v.as_u64().filter(|n|*n<=i32::MAX as u64).ok_or("Invalid folder offset")).transpose()?.unwrap_or(0);
            api.request("GET",&format!("/v1/workspaces/{id}?offset={offset}"),json!({}))
        },
        "workspace_rescan" => { let id=uuid_field(&data,"project_id")?; api.request("POST",&format!("/v1/workspaces/{id}/rescan"),json!({})) },
        "workspace_exclusions" | "workspace_control" | "workspace_reconcile" | "workspace_relocate" => {
            let id=uuid_field(&data,"project_id")?.to_string();
            let action=match operation {"workspace_control"=>"control","workspace_reconcile"=>"reconcile","workspace_relocate"=>"relocate",_=>"exclusions"};
            let mut body=data.clone();body.as_object_mut().ok_or("Object required")?.remove("project_id");
            api.request_with("POST",&format!("/v1/workspaces/{id}/{action}"),body,Duration::from_secs(15))
        },
        "workspace_projection" => { let id=uuid_field(&data,"folder_id")?; api.request("GET",&format!("/v1/folders/{id}/projection"),json!({})) },
        // These fixture-only operations cannot choose arbitrary paths and are
        // disabled unless the desktop was explicitly started in smoke mode.
        "smoke_workspace_fixture" => {
            let root=smoke_workspace_root(state)?;
            if root.exists() {return Err("Smoke fixture already exists".into());}
            for name in ["one","two","untouched","foreign","node_modules"] {fs::create_dir_all(root.join(name)).map_err(|e|e.to_string())?;}
            fs::write(root.join("foreign/.session"),"foreign-owner-marker").map_err(|e|e.to_string())?;
            Ok(json!({"root_path":root.to_str().ok_or("Invalid fixture path")?}))
        },
        // Fixed smoke-only filesystem change: rename one fixture folder and copy
        // another (with its .session) so the UI must ask for reconciliation.
        "smoke_workspace_mutate" => {
            let root=smoke_workspace_root(state)?;
            if root.join("renamed-two").exists() || root.join("one-copy").exists() {return Err("Smoke fixture already changed".into());}
            fs::rename(root.join("two"),root.join("renamed-two")).map_err(|e|e.to_string())?;
            fs::create_dir(root.join("one-copy")).map_err(|e|e.to_string())?;
            fs::copy(root.join("one/.session"),root.join("one-copy/.session")).map_err(|e|e.to_string())?;
            Ok(json!({"renamed":"renamed-two","copied":"one-copy","one_session_path":root.join("one/.session").to_str().ok_or("Invalid fixture path")?}))
        },
        // Fixed smoke-only export folder beside the test profile (never arbitrary).
        "smoke_data_dir" => {
            let root=smoke_workspace_root(state)?.with_file_name("data-fixture");
            fs::create_dir_all(&root).map_err(|e|e.to_string())?;
            Ok(json!({"directory":root.to_str().ok_or("Invalid fixture path")?}))
        },
        "smoke_workspace_read" => {
            let root=smoke_workspace_root(state)?;
            let read=|name:&str|->Value{fs::read(root.join(name).join(".session")).ok().and_then(|b|serde_json::from_slice::<Value>(&b).ok()).map(|v|v["folder_id"].clone()).unwrap_or(Value::Null)};
            // Fixed marker written by the smoke's own deletable report (never caller-supplied).
            let mentions=fs::read(root.join("one/.session")).map(|b|String::from_utf8_lossy(&b).contains("smokeDeleteMarker306")).unwrap_or(false);
            Ok(json!({"renamed_folder_id":read("renamed-two"),"copy_folder_id":read("one-copy"),"one_folder_id":read("one"),"one_mentions_marker":mentions}))
        },
        "smoke_workspace_verify" => {
            let root=smoke_workspace_root(state)?;
            let session=uuid_field(&data,"session_id")?;
            let one:Value=serde_json::from_slice(&fs::read(root.join("one/.session")).map_err(|e|e.to_string())?).map_err(|e|e.to_string())?;
            let untouched:Value=serde_json::from_slice(&fs::read(root.join("untouched/.session")).map_err(|e|e.to_string())?).map_err(|e|e.to_string())?;
            Ok(json!({"projection_on_disk":one["schema_version"]==1 && one["recent_sessions"][0]["session_id"]==format!("session_{session}"),
              "untouched_empty":untouched["recent_sessions"].as_array().map(|v|v.is_empty()).unwrap_or(false),
              "foreign_preserved":fs::read(root.join("foreign/.session")).ok().as_deref()==Some(b"foreign-owner-marker"),
              "excluded_unwritten":!root.join("node_modules/.session").exists()}))
        },
        // Engine installation, models and settings. Bodies are validated strictly by the supervisor.
        "install_status" => api.request("GET", "/v1/runtime/install", json!({})),
        "install_start" => api.request("POST", "/v1/runtime/install", data),
        "install_cancel" => api.request("POST", "/v1/runtime/install/cancel", json!({})),
        "runtime_verify" => api.request("POST", "/v1/runtime/verify", json!({})),
        "settings" => api.request("GET", "/v1/settings", json!({})),
        "settings_set" => api.request("POST", "/v1/settings", data),
        "models" => api.request("GET", "/v1/models", json!({})),
        "models_download" => api.request("POST", "/v1/models/download", data),
        "models_cancel" => api.request("POST", "/v1/models/cancel", json!({})),
        "models_delete" => api.request_with("POST", "/v1/models/delete", data, Duration::from_secs(15)),
        "models_unload" => api.request_with("POST", "/v1/models/unload", data, Duration::from_secs(15)),
        "models_use" => api.request("POST", "/v1/models/use", data),
        "models_check_updates" => api.request_with("POST", "/v1/models/check-updates", json!({}), Duration::from_secs(60)),
        "models_discover" => api.request_with("POST", "/v1/models/discover", json!({}), Duration::from_secs(60)),
        "models_review" => api.request_with("POST", "/v1/models/review", data, Duration::from_secs(30)),
        "models_pin" => api.request_with("POST", "/v1/models/pin", data, Duration::from_secs(30)),
        "models_monitor" => api.request("POST", "/v1/models/monitor", data),
        "models_import" => api.request("POST", "/v1/models/import", json!({})),
        // M6 persistent local agents, wakeups, steering, bounded child runs, and explicit background service.
        "service_status" => api.request("GET", "/v1/service/status", json!({})),
        "service_control" => api.request_with("POST", "/v1/service/control", data, Duration::from_secs(15)),
        "agents" => api.request("GET", "/v1/agents", json!({})),
        "agent_create" => api.request_with("POST", "/v1/agents", data, Duration::from_secs(15)),
        "agent_detail" => { let id = uuid_field(&data, "responsibility_id")?; api.request("GET", &format!("/v1/agents/{id}"), json!({})) },
        "agent_run_detail" => { let id = uuid_field(&data, "run_id")?; api.request("GET", &format!("/v1/agents/runs/{id}"), json!({})) },
        "agent_update" | "agent_start" | "agent_pause" | "agent_resume" | "agent_stop" | "agent_steer" | "agent_spawn_child" | "agent_schedule_wakeup" => {
            let id = uuid_field(&data, "responsibility_id")?.to_string();
            let suffix = match operation {
                "agent_update" => "update",
                "agent_start" => "start",
                "agent_pause" => "pause",
                "agent_resume" => "resume",
                "agent_stop" => "stop",
                "agent_steer" => "steer",
                "agent_spawn_child" => "children",
                _ => "wakeups",
            };
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("responsibility_id");
            let timeout = if operation == "agent_stop" { Duration::from_secs(60) } else { Duration::from_secs(15) };
            api.request_with("POST", &format!("/v1/agents/{id}/{suffix}"), body, timeout)
        },
        "agent_command" => api.request_with("POST", "/v1/agents/commands", data, Duration::from_secs(60)),
        "agent_stop_all" => api.request_with("POST", "/v1/agents/stop-all", data, Duration::from_secs(60)),
        "agent_scheduler_tick" => api.request_with("POST", "/v1/agents/scheduler/tick", json!({}), Duration::from_secs(15)),
        "agent_notification_read" => {
            let id = uuid_field(&data, "notification_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("notification_id");
            api.request("POST", &format!("/v1/agents/notifications/{id}/read"), body)
        },
        // M7 user-owned remote workers, guided cloud onboarding, snapshot manifests, fenced dispatches, and resumable sync.
        "workers" => api.request("GET", "/v1/workers", json!({})),
        "worker_save" => api.request_with("POST", "/v1/workers", data, Duration::from_secs(30)),
        "worker_command" => api.request_with("POST", "/v1/workers/commands", data, Duration::from_secs(60)),
        "worker_grant_create" => api.request_with("POST", "/v1/workers/grants", data, Duration::from_secs(15)),
        "worker_enroll" | "worker_probe" | "worker_diagnose" | "worker_revoke" | "worker_sync" => {
            let id = uuid_field(&data, "worker_id")?.to_string();
            let suffix = match operation {
                "worker_enroll" => "enroll",
                "worker_probe" => "probe",
                "worker_diagnose" => "diagnose",
                "worker_revoke" => "revoke",
                _ => "sync",
            };
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("worker_id");
            api.request_with("POST", &format!("/v1/workers/{id}/{suffix}"), body, Duration::from_secs(60))
        },
        "worker_snapshot_preview" => api.request_with("POST", "/v1/workers/snapshots/preview", data, Duration::from_secs(30)),
        "worker_dispatch" => api.request_with("POST", "/v1/workers/dispatches", data, Duration::from_secs(60)),
        "worker_agent_move" => api.request_with("POST", "/v1/workers/agents/move", data, Duration::from_secs(60)),
        "worker_dispatch_cancel" | "worker_dispatch_reconcile" => {
            let id = uuid_field(&data, "dispatch_id")?.to_string();
            let suffix = if operation == "worker_dispatch_cancel" { "cancel" } else { "reconcile" };
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("dispatch_id");
            api.request_with("POST", &format!("/v1/workers/dispatches/{id}/{suffix}"), body, Duration::from_secs(60))
        },
        "worker_changeset_resolve" => {
            let id = uuid_field(&data, "changeset_id")?.to_string();
            let mut body = data.clone(); body.as_object_mut().ok_or("Object required")?.remove("changeset_id");
            api.request_with("POST", &format!("/v1/workers/changesets/{id}/resolve"), body, Duration::from_secs(15))
        },
        _ => Err("Unknown desktop operation".into()),
    }
}

#[tauri::command]
fn finish_smoke(app: tauri::AppHandle, state: State<Product>, report: Value) -> Result<(), String> {
    let path = state.smoke.as_ref().ok_or("Smoke mode is not enabled")?;
    fs::write(path, serde_json::to_vec_pretty(&report).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    app.exit(0); Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let profile = args.windows(2).find(|v| v[0]=="--profile").map(|v| PathBuf::from(&v[1]));
    let smoke = args.windows(2).find(|v| v[0]=="--smoke-report").map(|v| PathBuf::from(&v[1]));
    // Optional development/test overrides for the verified runtime and model store.
    // Only absolute paths are forwarded; the supervisor verifies the runtime pin.
    let mut extra: Vec<String> = Vec::new();
    for flag in ["--runtime-home", "--models-dir"] {
        if let Some(v) = args.windows(2).find(|v| v[0]==flag) {
            if !PathBuf::from(&v[1]).is_absolute() { panic!("{flag} requires an absolute path"); }
            extra.push(flag.to_string()); extra.push(v[1].clone());
        }
    }
    if smoke.is_some() { extra.push("--isolated-secrets".to_string()); }
    let app = tauri::Builder::default().setup(move |app| {
        let service = app.path().resource_dir()?.join("service/fyp-supervisor");
        let profile = match &profile { Some(p) => p.clone(), None => app.path().app_data_dir()? };
        let runtime = Runtime::start(service, profile, extra.clone())?;
        app.manage(Product { runtime: Mutex::new(runtime), smoke: smoke.clone() }); Ok(())
    }).invoke_handler(tauri::generate_handler![product_request, finish_smoke]).build(tauri::generate_context!()).expect("Desktop startup failed");
    app.run(|handle, event| { if matches!(event, tauri::RunEvent::Exit) { if let Some(state) = handle.try_state::<Product>() { if let Ok(mut runtime) = state.runtime.lock() { runtime.on_window_exit(); } } } });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{io::{Read, Write}, net::TcpListener, sync::Arc, thread};

    // Minimal local supervisor stand-in: discover is slow, everything else answers at once.
    fn fake_supervisor(slow: Duration) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        thread::spawn(move || for stream in listener.incoming() {
            let mut stream = stream.unwrap();
            thread::spawn(move || {
                let mut buf = Vec::new(); let mut chunk = [0u8; 4096];
                while !buf.windows(4).any(|w| w == b"\r\n\r\n") { let n = stream.read(&mut chunk).unwrap(); if n == 0 { return; } buf.extend_from_slice(&chunk[..n]); }
                let head = String::from_utf8_lossy(&buf).to_string();
                if head.starts_with("POST /v1/models/discover ") { thread::sleep(slow); }
                let body = format!("{{\"path\":{:?}}}", head.split(' ').nth(1).unwrap_or(""));
                let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
            });
        });
        url
    }

    fn product(url: String) -> Arc<Product> {
        let child = Command::new("sleep").arg("30").spawn().unwrap();
        let client = Client::builder().no_proxy().timeout(Duration::from_secs(3)).build().unwrap();
        let connection = Connection { url, token: "test-token".into(), pid: child.id(), identity: None };
        Arc::new(Product { runtime: Mutex::new(Runtime { child: Some(child), connection, client, service: PathBuf::new(), profile: PathBuf::new(), extra: vec![] }), smoke: None })
    }

    fn kill_child(product: &Arc<Product>) {
        if let Some(ref mut c) = product.runtime.lock().unwrap().child {
            let _ = c.kill();
            let _ = c.wait();
        }
    }

    #[test]
    fn settings_set_is_not_blocked_by_in_flight_source_request() {
        let product = product(fake_supervisor(Duration::from_millis(2500)));
        let slow = { let product = product.clone(); thread::spawn(move || dispatch(&product, "models_discover", json!({}))) };
        thread::sleep(Duration::from_millis(300));
        let started = Instant::now();
        let set = dispatch(&product, "settings_set", json!({"strict_local": true})).unwrap();
        assert_eq!(set["path"], "/v1/settings");
        assert!(started.elapsed() < Duration::from_secs(1), "settings_set waited for discover: {:?}", started.elapsed());
        assert!(!slow.is_finished(), "discover should still be in flight");
        // The 60 s per-operation timeout still applies to discover (longer than the 3 s default).
        assert_eq!(slow.join().unwrap().unwrap()["path"], "/v1/models/discover");
        kill_child(&product);
    }

    #[test]
    fn default_timeout_still_bounds_ordinary_requests() {
        let product = product(fake_supervisor(Duration::from_millis(4000)));
        // Ordinary operations keep the 3 s default; a slow answer on that path is reported as unavailable.
        let api = product.runtime.lock().unwrap().api();
        let started = Instant::now();
        assert_eq!(api.request("POST", "/v1/models/discover", json!({})).unwrap_err(), "Local service unavailable");
        assert!(started.elapsed() < Duration::from_millis(3800));
        kill_child(&product);
    }

    #[test]
    fn window_exit_preserves_supervisor_when_background_service_enabled_and_stops_when_off() {
        use std::sync::atomic::{AtomicBool, Ordering};
        let bg_enabled = Arc::new(AtomicBool::new(true));
        let shutdown_called = Arc::new(AtomicBool::new(false));
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        {
            let bg_enabled = bg_enabled.clone();
            let shutdown_called = shutdown_called.clone();
            thread::spawn(move || for stream in listener.incoming().flatten() {
                let mut stream = stream;
                let bg_enabled = bg_enabled.clone();
                let shutdown_called = shutdown_called.clone();
                thread::spawn(move || {
                    let mut buf = Vec::new(); let mut chunk = [0u8; 4096];
                    while !buf.windows(4).any(|w| w == b"\r\n\r\n") {
                        let n = stream.read(&mut chunk).unwrap_or(0);
                        if n == 0 { return; }
                        buf.extend_from_slice(&chunk[..n]);
                    }
                    let head = String::from_utf8_lossy(&buf).to_string();
                    let body = if head.starts_with("GET /v1/service/status ") {
                        format!("{{\"enabled\":{}}}", bg_enabled.load(Ordering::SeqCst))
                    } else if head.starts_with("POST /v1/shutdown ") {
                        shutdown_called.store(true, Ordering::SeqCst);
                        "{\"stopping\":true}".to_string()
                    } else {
                        "{\"ok\":true}".to_string()
                    };
                    let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
                });
            });
        }
        let child = Command::new("sleep").arg("30").spawn().unwrap();
        let client = Client::builder().no_proxy().timeout(Duration::from_secs(3)).build().unwrap();
        let connection = Connection { url: url.clone(), token: "test-token".into(), pid: child.id(), identity: None };
        let mut rt = Runtime { child: Some(child), connection, client, service: PathBuf::new(), profile: PathBuf::new(), extra: vec![] };

        // With background_service enabled, closing the window must NOT shut down or kill the supervisor.
        rt.on_window_exit();
        assert!(!shutdown_called.load(Ordering::SeqCst));
        assert!(rt.child.as_mut().unwrap().try_wait().unwrap().is_none());

        // With background_service off, closing the window shuts down and reaps the child supervisor.
        bg_enabled.store(false, Ordering::SeqCst);
        if let Some(ref mut c) = rt.child { let _ = c.kill(); }
        rt.on_window_exit();
        assert!(shutdown_called.load(Ordering::SeqCst));
        assert!(rt.child.as_mut().unwrap().try_wait().unwrap().is_some());
    }

    #[test]
    fn try_attach_reuses_background_service_only_when_enabled_and_dispatches_m6_routes() {
        use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
        let bg_enabled = Arc::new(AtomicBool::new(false));
        let reported_pid = Arc::new(AtomicU64::new(99999));
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        {
            let bg_enabled = bg_enabled.clone();
            let reported_pid = reported_pid.clone();
            thread::spawn(move || for stream in listener.incoming().flatten() {
                let mut stream = stream;
                let bg_enabled = bg_enabled.clone();
                let reported_pid = reported_pid.clone();
                thread::spawn(move || {
                    let mut buf = Vec::new(); let mut chunk = [0u8; 4096];
                    while !buf.windows(4).any(|w| w == b"\r\n\r\n") {
                        let n = stream.read(&mut chunk).unwrap_or(0);
                        if n == 0 { return; }
                        buf.extend_from_slice(&chunk[..n]);
                    }
                    let head = String::from_utf8_lossy(&buf).to_string();
                    let path = head.split(' ').nth(1).unwrap_or("");
                    let body = if path == "/v1/health" {
                        "{\"identity\":{\"user_id\":\"u1\",\"machine_id\":\"m1\"}}".to_string()
                    } else if path == "/v1/service/status" {
                        format!(
                            "{{\"enabled\":{},\"supervisor_pid\":{},\"path\":\"{path}\"}}",
                            bg_enabled.load(Ordering::SeqCst),
                            reported_pid.load(Ordering::SeqCst),
                        )
                    } else {
                        format!("{{\"path\":{:?}}}", path)
                    };
                    let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
                });
            });
        }
        let dir = std::env::temp_dir().join(format!("fyp-tauri-b603-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("connection.json"),
            serde_json::to_vec(&json!({"url": url, "token": "tok", "pid": 99999, "identity": {"user_id": "u1", "machine_id": "m1"}})).unwrap(),
        ).unwrap();
        let client = Client::builder().no_proxy().timeout(Duration::from_secs(3)).build().unwrap();

        // Disabled background service must NOT attach (preserves single-instance profile lock).
        assert!(Runtime::try_attach(&PathBuf::new(), &dir, &[], &client).is_none());

        // Mismatched supervisor_pid must NOT attach even when enabled == true.
        bg_enabled.store(true, Ordering::SeqCst);
        reported_pid.store(12345, Ordering::SeqCst);
        assert!(Runtime::try_attach(&PathBuf::new(), &dir, &[], &client).is_none());

        // Mismatched profile identity must NOT attach even when PID matches.
        reported_pid.store(99999, Ordering::SeqCst);
        fs::write(
            dir.join("connection.json"),
            serde_json::to_vec(&json!({"url": url, "token": "tok", "pid": 99999, "identity": {"user_id": "other", "machine_id": "m1"}})).unwrap(),
        ).unwrap();
        assert!(Runtime::try_attach(&PathBuf::new(), &dir, &[], &client).is_none());

        // Matching identity, PID, and enabled == true attaches cleanly with child == None.
        fs::write(
            dir.join("connection.json"),
            serde_json::to_vec(&json!({"url": url, "token": "tok", "pid": 99999, "identity": {"user_id": "u1", "machine_id": "m1"}})).unwrap(),
        ).unwrap();
        let attached = Runtime::try_attach(&PathBuf::new(), &dir, &[], &client).expect("should attach");
        assert!(attached.child.is_none());

        let state = Product { runtime: Mutex::new(attached), smoke: None };
        assert_eq!(dispatch(&state, "service_status", json!({})).unwrap()["path"], "/v1/service/status");
        assert_eq!(dispatch(&state, "agents", json!({})).unwrap()["path"], "/v1/agents");
        assert_eq!(dispatch(&state, "events_pending", json!({"consumer": "desktop_ui"})).unwrap()["path"], "/v1/events/pending?consumer=desktop_ui");
        assert!(dispatch(&state, "events_pending", json!({"consumer": "../bad"})).is_err());
        let rid = "11111111-2222-3333-4444-555555555555";
        assert_eq!(dispatch(&state, "agent_start", json!({"responsibility_id": rid, "idempotency_key": "k1"})).unwrap()["path"], format!("/v1/agents/{rid}/start"));
        assert_eq!(dispatch(&state, "agent_spawn_child", json!({"responsibility_id": rid, "idempotency_key": "k2"})).unwrap()["path"], format!("/v1/agents/{rid}/children"));
        assert_eq!(dispatch(&state, "agent_stop_all", json!({"idempotency_key": "k3"})).unwrap()["path"], "/v1/agents/stop-all");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn dispatches_m7_worker_routes_and_rejects_non_uuid_ids() {
        let product = product(fake_supervisor(Duration::from_millis(10)));
        let wid = "22222222-3333-4444-5555-666666666666";
        let did = "33333333-4444-5555-6666-777777777777";
        let cid = "44444444-5555-6666-7777-888888888888";
        assert_eq!(dispatch(&product, "workers", json!({})).unwrap()["path"], "/v1/workers");
        assert_eq!(dispatch(&product, "worker_save", json!({"idempotency_key": "k1"})).unwrap()["path"], "/v1/workers");
        assert_eq!(dispatch(&product, "worker_command", json!({"idempotency_key": "k2", "command": "/worker list"})).unwrap()["path"], "/v1/workers/commands");
        assert_eq!(dispatch(&product, "worker_enroll", json!({"worker_id": wid, "idempotency_key": "k3"})).unwrap()["path"], format!("/v1/workers/{wid}/enroll"));
        assert_eq!(dispatch(&product, "worker_diagnose", json!({"worker_id": wid, "idempotency_key": "k3d"})).unwrap()["path"], format!("/v1/workers/{wid}/diagnose"));
        assert_eq!(dispatch(&product, "worker_sync", json!({"worker_id": wid, "idempotency_key": "k4"})).unwrap()["path"], format!("/v1/workers/{wid}/sync"));
        assert_eq!(dispatch(&product, "worker_snapshot_preview", json!({"idempotency_key": "k5"})).unwrap()["path"], "/v1/workers/snapshots/preview");
        assert_eq!(dispatch(&product, "worker_dispatch", json!({"idempotency_key": "k6"})).unwrap()["path"], "/v1/workers/dispatches");
        assert_eq!(dispatch(&product, "worker_agent_move", json!({"idempotency_key": "k7"})).unwrap()["path"], "/v1/workers/agents/move");
        assert_eq!(dispatch(&product, "worker_dispatch_cancel", json!({"dispatch_id": did, "idempotency_key": "k8"})).unwrap()["path"], format!("/v1/workers/dispatches/{did}/cancel"));
        assert_eq!(dispatch(&product, "worker_dispatch_reconcile", json!({"dispatch_id": did, "idempotency_key": "k9"})).unwrap()["path"], format!("/v1/workers/dispatches/{did}/reconcile"));
        assert_eq!(dispatch(&product, "worker_changeset_resolve", json!({"changeset_id": cid, "idempotency_key": "k10", "resolution": "keep_local"})).unwrap()["path"], format!("/v1/workers/changesets/{cid}/resolve"));
        assert!(dispatch(&product, "worker_enroll", json!({"worker_id": "../bad", "idempotency_key": "kx"})).is_err());
        assert!(dispatch(&product, "worker_diagnose", json!({"worker_id": "../bad", "idempotency_key": "kxd"})).is_err());
        assert!(dispatch(&product, "worker_dispatch_cancel", json!({"dispatch_id": "../bad", "idempotency_key": "ky"})).is_err());
        assert!(dispatch(&product, "worker_changeset_resolve", json!({"changeset_id": "../bad", "idempotency_key": "kz"})).is_err());
        kill_child(&product);
    }
}
