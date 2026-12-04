use serde_json::{json, Value};
use std::{path::PathBuf, process::Command, sync::Mutex};
use std::os::unix::fs::DirBuilderExt;
use tauri::{Manager, State};

struct Probe {
    result: Value,
    output: Option<PathBuf>,
    finished: Mutex<bool>,
}

#[tauri::command]
fn probe_status(state: State<Probe>) -> Value {
    state.result.clone()
}

#[tauri::command]
fn finish_probe(app: tauri::AppHandle, state: State<Probe>, rendered: bool) -> Result<(), String> {
    if !rendered {
        return Err("Probe page did not render the result".into());
    }
    let mut finished = state.finished.lock().map_err(|e| e.to_string())?;
    if *finished {
        return Err("Already finished".into());
    }
    *finished = true;
    if let Some(path) = &state.output {
        let mut report = state.result.clone();
        report["webview_ipc_completed"] = json!(true);
        report["offline_assets_embedded"] = json!(true);
        report["desktop_full_product"] = json!(false);
        std::fs::write(path, serde_json::to_vec_pretty(&report).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        app.exit(0);
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let output = args.windows(2).find(|a| a[0] == "--probe-report").map(|a| PathBuf::from(&a[1]));
    tauri::Builder::default()
        .setup(move |app| {
            let resources = app.path().resource_dir()?;
            let service = resources.join("service/fyp-supervisor");
            let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
            let state = std::env::temp_dir().join(format!("fyp-packaging-{}-{}", std::process::id(), nonce));
            std::fs::DirBuilder::new().mode(0o700).create(&state)?;
            let generated = Command::new(service).arg("--state").arg(&state).output();
            let _ = std::fs::remove_dir_all(&state);
            let generated = generated?;
            if !generated.status.success() {
                return Err(format!("Packaged service failed: {}", String::from_utf8_lossy(&generated.stderr)).into());
            }
            let result: Value = serde_json::from_slice(&generated.stdout)?;
            app.manage(Probe { result, output: output.clone(), finished: Mutex::new(false) });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![probe_status, finish_probe])
        .run(tauri::generate_context!())
        .expect("Packaging probe failed");
}
