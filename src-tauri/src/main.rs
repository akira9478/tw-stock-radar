#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use tauri::{AppHandle, Emitter};

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ProgressEventPayload {
    stage: String,
    percent: u32,
    message: String,
}

/// Resolve the Monorepo project root containing `backend/` and `output/`.
fn resolve_project_root() -> Result<PathBuf, String> {
    let cwd = std::env::current_dir().map_err(|e| format!("無法取得目前工作目錄: {e}"))?;
    if cwd.join("backend").is_dir() {
        return Ok(cwd);
    }
    if let Some(parent) = cwd.parent() {
        if parent.join("backend").is_dir() {
            return Ok(parent.to_path_buf());
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors() {
            if ancestor.join("backend").is_dir() {
                return Ok(ancestor.to_path_buf());
            }
        }
    }
    Err("找不到 backend/ 目錄，請確認從 TW-Stock-Radar 專案目錄啟動。".to_string())
}

/// Locate the best Python interpreter (prefers backend/.venv first, then system python).
fn resolve_python_executable(backend_dir: &PathBuf) -> String {
    let candidates = [
        backend_dir.join(".venv").join("Scripts").join("python.exe"),
        backend_dir.join(".venv").join("bin").join("python"),
        backend_dir.join("venv").join("Scripts").join("python.exe"),
        backend_dir.join("venv").join("bin").join("python"),
    ];
    for candidate in candidates {
        if candidate.is_file() {
            return candidate.to_string_lossy().to_string();
        }
    }
    if cfg!(target_os = "windows") {
        "python".to_string()
    } else {
        "python3".to_string()
    }
}

/// Read local `backend/config.yaml` (or fallback to `config.example.yaml` on first launch).
#[tauri::command]
fn read_config_yaml() -> Result<String, String> {
    let root = resolve_project_root()?;
    let backend_dir = root.join("backend");
    let config_path = backend_dir.join("config.yaml");
    let example_path = backend_dir.join("config.example.yaml");

    if config_path.is_file() {
        fs::read_to_string(&config_path)
            .map_err(|e| format!("讀取 config.yaml 失敗: {e}"))
    } else if example_path.is_file() {
        fs::read_to_string(&example_path)
            .map_err(|e| format!("讀取 config.example.yaml 失敗: {e}"))
    } else {
        Err("找不到 config.yaml 或 config.example.yaml".to_string())
    }
}

/// Write user-edited configuration to local `backend/config.yaml`.
#[tauri::command]
fn write_config_yaml(content: String) -> Result<String, String> {
    let root = resolve_project_root()?;
    let config_path = root.join("backend").join("config.yaml");
    fs::write(&config_path, content)
        .map_err(|e| format!("寫入 config.yaml 失敗: {e}"))?;
    Ok(config_path.to_string_lossy().to_string())
}

/// Read locally exported `output/daily_report.json` without needing R2 or GAS.
#[tauri::command]
fn read_latest_report() -> Result<String, String> {
    let root = resolve_project_root()?;
    let report_path = root.join("output").join("daily_report.json");
    if !report_path.is_file() {
        return Err(format!(
            "尚未產出本地報告 ({})，請先執行一次盤後選股或 Demo 試跑。",
            report_path.display()
        ));
    }
    fs::read_to_string(&report_path)
        .map_err(|e| format!("讀取 daily_report.json 失敗: {e}"))
}

/// Spawn local Python backend (`main.py --mode <mode> --json-progress`) and stream progress events to the GUI.
#[tauri::command]
async fn run_python_pipeline(app: AppHandle, mode: String, demo: bool) -> Result<String, String> {
    let allowed_modes = ["daily", "sync", "backtest"];
    if !allowed_modes.contains(&mode.as_str()) {
        return Err(format!("不支援的執行模式: {mode}"));
    }

    let root = resolve_project_root()?;
    let backend_dir = root.join("backend");
    let script_path = backend_dir.join("main.py");
    if !script_path.is_file() {
        return Err(format!("找不到 Python 主程式: {}", script_path.display()));
    }

    let python_bin = resolve_python_executable(&backend_dir);

    tauri::async_runtime::spawn_blocking(move || {
        let mut cmd = Command::new(&python_bin);
        cmd.current_dir(&backend_dir)
            .arg(&script_path)
            .arg("--mode")
            .arg(&mode)
            .arg("--json-progress")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if demo {
            cmd.arg("--demo");
        }

        let mut child = cmd.spawn().map_err(|e| {
            format!("啟動 Python 失敗 ({python_bin}): {e}。請確認已安裝 Python 並建立 .venv。")
        })?;

        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "無法擷取 Python 標準輸出".to_string())?;
        let reader = BufReader::new(stdout);
        let mut last_result_msg = format!("模式 {mode} 執行完成");

        for line_res in reader.lines() {
            if let Ok(line) = line_res {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                if let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) {
                    let msg_type = val.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    if msg_type == "progress" {
                        let payload = ProgressEventPayload {
                            stage: val
                                .get("stage")
                                .and_then(|v| v.as_str())
                                .unwrap_or("run")
                                .to_string(),
                            percent: val.get("percent").and_then(|v| v.as_u64()).unwrap_or(0)
                                as u32,
                            message: val
                                .get("message")
                                .and_then(|v| v.as_str())
                                .unwrap_or("")
                                .to_string(),
                        };
                        let _ = app.emit("python-progress", payload);
                        continue;
                    } else if msg_type == "result" {
                        last_result_msg = trimmed.to_string();
                        let _ = app.emit("python-log", trimmed);
                        continue;
                    } else if msg_type == "error" {
                        let err_msg = val
                            .get("message")
                            .and_then(|v| v.as_str())
                            .unwrap_or(trimmed)
                            .to_string();
                        let _ = app.emit("python-log", &err_msg);
                        last_result_msg = err_msg;
                        continue;
                    }
                }
                let _ = app.emit("python-log", trimmed);
            }
        }

        let status = child
            .wait()
            .map_err(|e| format!("等待 Python 執行結束失敗: {e}"))?;

        if status.success() {
            Ok(last_result_msg)
        } else {
            Err(format!("Python 引擎異常結束 (exit={status}): {last_result_msg}"))
        }
    })
    .await
    .map_err(|e| format!("背景任務錯誤: {e}"))?
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            read_config_yaml,
            write_config_yaml,
            read_latest_report,
            run_python_pipeline
        ])
        .run(tauri::generate_context!())
        .expect("error while running TW-Stock-Radar Tauri desktop application");
}
