#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use tauri::{AppHandle, Emitter, Manager};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Embed default config template directly into the desktop binary so packaged builds
/// always initialize a writable user config without needing write access to Program Files.
const DEFAULT_CONFIG_TEMPLATE: &str = include_str!("../../backend/config.example.yaml");

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ProgressEventPayload {
    stage: String,
    percent: u32,
    message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PythonEnvInfo {
    available: bool,
    runtime_type: String, // "custom" | "sidecar" | "native" | "none"
    executable: String,
    label: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct EngineOverride {
    python_exe: String,
    script_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ScheduleStatus {
    supported: bool,
    enabled: bool,
    task_name: String,
    schedule_time: String,
    log_path: String,
    detail: String,
}

const WINDOWS_TASK_NAME: &str = "TW-Stock-Radar-Daily";

#[derive(Debug, Clone)]
enum EngineRuntime {
    /// Standalone PyInstaller sidecar bundled alongside the Tauri executable (no Python install needed).
    Sidecar { executable: PathBuf },
    /// Local development native Python interpreter running `backend/main.py`.
    NativePython {
        executable: String,
        extra_args: Vec<String>,
        script_path: PathBuf,
        backend_dir: PathBuf,
    },
}

struct WorkspacePaths {
    config_path: PathBuf,
    output_dir: PathBuf,
}

/// Apply CREATE_NO_WINDOW on Windows so spawning the engine never flashes a console window.
fn configure_hidden_window(cmd: &mut Command) {
    #[cfg(target_os = "windows")]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = cmd;
    }
}

/// Attempt to locate the Monorepo project root during local development (`cargo tauri dev`).
fn find_repo_root() -> Option<PathBuf> {
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("backend").join("main.py").is_file() {
            return Some(cwd);
        }
        if let Some(parent) = cwd.parent() {
            if parent.join("backend").join("main.py").is_file() {
                return Some(parent.to_path_buf());
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors() {
            if ancestor.join("backend").join("main.py").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
    }
    None
}

/// Resolve writable config & output paths:
/// - In local repo dev mode: `<repo>/backend/config.yaml` and `<repo>/output/`
/// - In packaged installed mode: `<app_data_dir>/config/config.yaml` and `<app_data_dir>/output/`
///   (Note: keeping config inside `config/` ensures YAML's default `../output` points to `<app_data_dir>/output/`.)
fn resolve_workspace_paths(app: &AppHandle) -> Result<WorkspacePaths, String> {
    if let Some(repo_root) = find_repo_root() {
        let config_path = repo_root.join("backend").join("config.yaml");
        let output_dir = repo_root.join("output");
        fs::create_dir_all(&output_dir)
            .map_err(|e| format!("建立輸出目錄失敗 ({}): {e}", output_dir.display()))?;
        return Ok(WorkspacePaths {
            config_path,
            output_dir,
        });
    }

    let app_data = app
        .path()
        .app_data_dir()
        .map_err(|e| format!("無法取得使用者資料目錄 (AppData): {e}"))?;
    let config_dir = app_data.join("config");
    let output_dir = app_data.join("output");
    fs::create_dir_all(&config_dir)
        .map_err(|e| format!("建立設定目錄失敗 ({}): {e}", config_dir.display()))?;
    fs::create_dir_all(&output_dir)
        .map_err(|e| format!("建立輸出目錄失敗 ({}): {e}", output_dir.display()))?;

    let config_path = config_dir.join("config.yaml");
    if !config_path.is_file() {
        fs::write(&config_path, DEFAULT_CONFIG_TEMPLATE)
            .map_err(|e| format!("初始化預設 config.yaml 失敗: {e}"))?;
    }

    Ok(WorkspacePaths {
        config_path,
        output_dir,
    })
}

/// Locate the bundled PyInstaller sidecar placed next to the Tauri binary.
fn find_bundled_sidecar() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let exe_dir = exe.parent()?;
    let bin_name = if cfg!(target_os = "windows") {
        "tw-stock-radar-engine.exe"
    } else {
        "tw-stock-radar-engine"
    };
    let direct = exe_dir.join(bin_name);
    if direct.is_file() {
        return Some(direct);
    }
    None
}

/// Verify that a native Python command executes Python 3 (filters out Windows Store stub aliases).
fn probe_native_python(executable: &str, extra_args: &[&str]) -> bool {
    let mut cmd = Command::new(executable);
    configure_hidden_window(&mut cmd);
    cmd.args(extra_args)
        .args(["-c", "import sys; print(sys.version_info[0])"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null());

    match cmd.output() {
        Ok(out) => out.status.success() && String::from_utf8_lossy(&out.stdout).trim() == "3",
        Err(_) => false,
    }
}

fn load_engine_override(app: &AppHandle) -> EngineOverride {
    if let Ok(paths) = resolve_workspace_paths(app) {
        let override_path = paths.output_dir.join("desktop_runtime.json");
        if let Ok(raw) = fs::read_to_string(&override_path) {
            if let Ok(parsed) = serde_json::from_str::<EngineOverride>(&raw) {
                return parsed;
            }
        }
    }
    EngineOverride::default()
}

/// Read user's optional custom Python executable & main.py script path.
#[tauri::command]
fn get_engine_override(app: AppHandle) -> Result<EngineOverride, String> {
    Ok(load_engine_override(&app))
}

/// Save user's optional custom Python executable & main.py script path.
#[tauri::command]
fn set_engine_override(
    app: AppHandle,
    python_exe: String,
    script_path: String,
) -> Result<PythonEnvInfo, String> {
    let paths = resolve_workspace_paths(&app)?;
    let override_path = paths.output_dir.join("desktop_runtime.json");
    let data = EngineOverride {
        python_exe: python_exe.trim().to_string(),
        script_path: script_path.trim().to_string(),
    };
    let text = serde_json::to_string_pretty(&data)
        .map_err(|e| format!("序列化自訂路徑失敗: {e}"))?;
    fs::write(&override_path, text).map_err(|e| format!("寫入自訂路徑失敗: {e}"))?;
    check_python_env(app)
}

/// Resolve engine runtime:
/// 1. User-specified custom Python & script path (if configured)
/// 2. Packaged PyInstaller Sidecar (zero Python dependency for end users)
/// 3. Local development native Python (`backend/.venv` -> system Python)
fn resolve_engine_runtime(app: &AppHandle) -> Result<EngineRuntime, String> {
    let ov = load_engine_override(app);
    if !ov.python_exe.is_empty() || !ov.script_path.is_empty() {
        let exe = if !ov.python_exe.is_empty() {
            ov.python_exe.clone()
        } else if cfg!(target_os = "windows") {
            "python".to_string()
        } else {
            "python3".to_string()
        };
        let script = if !ov.script_path.is_empty() {
            PathBuf::from(&ov.script_path)
        } else if let Some(root) = find_repo_root() {
            root.join("backend").join("main.py")
        } else {
            return Err("已指定自訂 Python，但尚未填寫 main.py 腳本路徑。".to_string());
        };
        if !script.is_file() {
            return Err(format!("找不到自訂腳本路徑: {}", script.display()));
        }
        let backend_dir = script
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| PathBuf::from("."));
        return Ok(EngineRuntime::NativePython {
            executable: exe,
            extra_args: vec![],
            script_path: script,
            backend_dir,
        });
    }

    if let Some(sidecar_path) = find_bundled_sidecar() {
        return Ok(EngineRuntime::Sidecar {
            executable: sidecar_path,
        });
    }

    let repo_root = find_repo_root().ok_or_else(|| {
        "找不到內建分析引擎執行檔 (tw-stock-radar-engine) 或專案 backend/main.py。".to_string()
    })?;
    let backend_dir = repo_root.join("backend");
    let script_path = backend_dir.join("main.py");

    let venv_candidates = [
        backend_dir.join(".venv").join("Scripts").join("python.exe"),
        backend_dir.join(".venv").join("bin").join("python"),
        backend_dir.join("venv").join("Scripts").join("python.exe"),
        backend_dir.join("venv").join("bin").join("python"),
    ];
    for candidate in venv_candidates {
        if candidate.is_file() {
            let exe = candidate.to_string_lossy().to_string();
            if probe_native_python(&exe, &[]) {
                return Ok(EngineRuntime::NativePython {
                    executable: exe,
                    extra_args: vec![],
                    script_path,
                    backend_dir,
                });
            }
        }
    }

    let system_candidates: &[(&str, &[&str])] = if cfg!(target_os = "windows") {
        &[("python", &[]), ("py", &["-3"]), ("python3", &[])]
    } else {
        &[("python3", &[]), ("python", &[])]
    };
    for (bin, extra) in system_candidates {
        if probe_native_python(bin, extra) {
            return Ok(EngineRuntime::NativePython {
                executable: (*bin).to_string(),
                extra_args: extra.iter().map(|s| (*s).to_string()).collect(),
                script_path,
                backend_dir,
            });
        }
    }

    Err("找不到可用的本機 Python 3 環境。請先安裝 Python 3.10+ 或使用打包版桌面安裝檔。".to_string())
}

/// Inspect active engine runtime (Custom / Bundled Sidecar / Native Python) for the UI status badge.
#[tauri::command]
fn check_python_env(app: AppHandle) -> Result<PythonEnvInfo, String> {
    let ov = load_engine_override(&app);
    let is_custom = !ov.python_exe.is_empty() || !ov.script_path.is_empty();
    match resolve_engine_runtime(&app) {
        Ok(EngineRuntime::Sidecar { executable }) => {
            let path_str = executable.to_string_lossy().to_string();
            Ok(PythonEnvInfo {
                available: true,
                runtime_type: "sidecar".to_string(),
                executable: path_str,
                label: "內建分析引擎（免裝 Python）".to_string(),
            })
        }
        Ok(EngineRuntime::NativePython {
            executable,
            extra_args,
            script_path,
            ..
        }) => {
            let cmd_label = if extra_args.is_empty() {
                executable.clone()
            } else {
                format!("{} {}", executable, extra_args.join(" "))
            };
            let label = if is_custom {
                format!("自訂腳本（{cmd_label} -> {}）", script_path.display())
            } else {
                format!("本機 Python（{cmd_label}）")
            };
            Ok(PythonEnvInfo {
                available: true,
                runtime_type: if is_custom { "custom" } else { "native" }.to_string(),
                executable: cmd_label,
                label,
            })
        }
        Err(msg) => Ok(PythonEnvInfo {
            available: false,
            runtime_type: "none".to_string(),
            executable: String::new(),
            label: msg,
        }),
    }
}

/// Read user's writable `config.yaml` (or default template on first launch).
#[tauri::command]
fn read_config_yaml(app: AppHandle) -> Result<String, String> {
    let paths = resolve_workspace_paths(&app)?;
    if paths.config_path.is_file() {
        fs::read_to_string(&paths.config_path)
            .map_err(|e| format!("讀取 config.yaml 失敗: {e}"))
    } else {
        Ok(DEFAULT_CONFIG_TEMPLATE.to_string())
    }
}

/// Write user-edited configuration to writable `config.yaml`.
#[tauri::command]
fn write_config_yaml(app: AppHandle, content: String) -> Result<String, String> {
    let paths = resolve_workspace_paths(&app)?;
    if let Some(parent) = paths.config_path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("建立設定目錄失敗: {e}"))?;
    }
    fs::write(&paths.config_path, content)
        .map_err(|e| format!("寫入 config.yaml 失敗: {e}"))?;
    Ok(paths.config_path.to_string_lossy().to_string())
}

/// Read locally exported `output/daily_report.json` without needing R2 or GAS.
#[tauri::command]
fn read_latest_report(app: AppHandle) -> Result<String, String> {
    let paths = resolve_workspace_paths(&app)?;
    let report_path = paths.output_dir.join("daily_report.json");
    if !report_path.is_file() {
        return Err(format!(
            "尚未產出本地報告 ({})，請先執行一次盤後選股或 Demo 試跑。",
            report_path.display()
        ));
    }
    fs::read_to_string(&report_path)
        .map_err(|e| format!("讀取 daily_report.json 失敗: {e}"))
}

/// Ensure config.yaml exists before spawning the backend engine so `--config` always resolves cleanly.
fn ensure_config_file(config_path: &Path) -> Result<(), String> {
    if !config_path.is_file() {
        if let Some(parent) = config_path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("建立設定目錄失敗: {e}"))?;
        }
        fs::write(config_path, DEFAULT_CONFIG_TEMPLATE)
            .map_err(|e| format!("建立預設 config.yaml 失敗: {e}"))?;
    }
    Ok(())
}

/// Spawn backend engine (`--mode <mode> --config <path> --json-progress [--demo]`)
/// and stream real-time progress events to the Tauri GUI.
#[tauri::command]
async fn run_python_pipeline(app: AppHandle, mode: String, demo: bool) -> Result<String, String> {
    let allowed_modes = ["daily", "sync", "backtest"];
    if !allowed_modes.contains(&mode.as_str()) {
        return Err(format!("不支援的執行模式: {mode}"));
    }

    let paths = resolve_workspace_paths(&app)?;
    ensure_config_file(&paths.config_path)?;
    let runtime = resolve_engine_runtime(&app)?;
    let config_path = paths.config_path;

    tauri::async_runtime::spawn_blocking(move || {
        let mut cmd = match &runtime {
            EngineRuntime::Sidecar { executable } => {
                let _ = app.emit(
                    "python-log",
                    format!("[Runtime] 使用內建獨立分析引擎: {}", executable.display()),
                );
                let mut c = Command::new(executable);
                configure_hidden_window(&mut c);
                c.arg("--mode")
                    .arg(&mode)
                    .arg("--config")
                    .arg(&config_path)
                    .arg("--json-progress");
                if demo {
                    c.arg("--demo");
                }
                c
            }
            EngineRuntime::NativePython {
                executable,
                extra_args,
                script_path,
                backend_dir,
            } => {
                let _ = app.emit(
                    "python-log",
                    format!("[Runtime] 使用本機 Python: {executable}"),
                );
                let mut c = Command::new(executable);
                configure_hidden_window(&mut c);
                c.current_dir(backend_dir)
                    .args(extra_args)
                    .arg(script_path)
                    .arg("--mode")
                    .arg(&mode)
                    .arg("--config")
                    .arg(&config_path)
                    .arg("--json-progress");
                if demo {
                    c.arg("--demo");
                }
                c
            }
        };

        cmd.env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("啟動分析引擎失敗: {e}"))?;

        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "無法擷取引擎標準輸出".to_string())?;
        let stderr = child.stderr.take();

        let stderr_handle = std::thread::spawn(move || {
            let mut collected = String::new();
            if let Some(err_stream) = stderr {
                let err_reader = BufReader::new(err_stream);
                for line in err_reader.lines().map_while(Result::ok) {
                    if !collected.is_empty() {
                        collected.push('\n');
                    }
                    collected.push_str(&line);
                }
            }
            collected
        });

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
            .map_err(|e| format!("等待引擎執行結束失敗: {e}"))?;
        let stderr_text = stderr_handle.join().unwrap_or_default();

        if status.success() {
            Ok(last_result_msg)
        } else if !stderr_text.trim().is_empty() {
            Err(format!(
                "分析引擎異常結束 (exit={status}): {last_result_msg}\n{stderr_text}"
            ))
        } else {
            Err(format!(
                "分析引擎異常結束 (exit={status}): {last_result_msg}"
            ))
        }
    })
    .await
    .map_err(|e| format!("背景任務錯誤: {e}"))?
}

/// Validate HH:MM 24-hour clock format (e.g. "16:35").
fn is_valid_hhmm(s: &str) -> bool {
    let parts: Vec<&str> = s.trim().split(':').collect();
    if parts.len() != 2 || parts[0].len() != 2 || parts[1].len() != 2 {
        return false;
    }
    match (parts[0].parse::<u32>(), parts[1].parse::<u32>()) {
        (Ok(h), Ok(m)) => h <= 23 && m <= 59,
        _ => false,
    }
}

/// Query Windows Task Scheduler status for `TW-Stock-Radar-Daily`.
#[tauri::command]
fn get_windows_schedule(app: AppHandle) -> Result<ScheduleStatus, String> {
    let paths = resolve_workspace_paths(&app)?;
    let log_path = paths
        .output_dir
        .join("scheduled_daily.log")
        .to_string_lossy()
        .to_string();

    #[cfg(not(target_os = "windows"))]
    {
        Ok(ScheduleStatus {
            supported: false,
            enabled: false,
            task_name: WINDOWS_TASK_NAME.to_string(),
            schedule_time: "16:35".to_string(),
            log_path,
            detail: "此快捷排程僅適用於 Windows（macOS / Linux 請參考教學頁使用 cron）".to_string(),
        })
    }

    #[cfg(target_os = "windows")]
    {
        let mut cmd = Command::new("schtasks.exe");
        configure_hidden_window(&mut cmd);
        cmd.args(["/Query", "/TN", WINDOWS_TASK_NAME, "/FO", "LIST"])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        match cmd.output() {
            Ok(out) if out.status.success() => {
                // Read saved schedule time hint if present
                let time_hint_path = paths.output_dir.join("schedule_time.txt");
                let saved_time = fs::read_to_string(&time_hint_path)
                    .ok()
                    .map(|s| s.trim().to_string())
                    .filter(|s| is_valid_hhmm(s))
                    .unwrap_or_else(|| "16:35".to_string());
                Ok(ScheduleStatus {
                    supported: true,
                    enabled: true,
                    task_name: WINDOWS_TASK_NAME.to_string(),
                    schedule_time: saved_time.clone(),
                    log_path,
                    detail: format!("已啟用 Windows 工作排程（週一至週五 {saved_time} 背景靜默執行）"),
                })
            }
            _ => Ok(ScheduleStatus {
                supported: true,
                enabled: false,
                task_name: WINDOWS_TASK_NAME.to_string(),
                schedule_time: "16:35".to_string(),
                log_path,
                detail: "尚未設定 Windows 自動排程".to_string(),
            }),
        }
    }
}

/// Register or update Windows Task Scheduler weekday job (runs silently in background with no CMD popup).
#[tauri::command]
fn setup_windows_schedule(app: AppHandle, time_hhmm: String) -> Result<ScheduleStatus, String> {
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (app, time_hhmm);
        return Err("Windows 工作排程僅支援於 Windows 系統使用。".to_string());
    }

    #[cfg(target_os = "windows")]
    {
        let clean_time = time_hhmm.trim().to_string();
        if !is_valid_hhmm(&clean_time) {
            return Err("時間格式錯誤，請輸入 24 小時制 HH:MM（例如 16:35）。".to_string());
        }

        let paths = resolve_workspace_paths(&app)?;
        ensure_config_file(&paths.config_path)?;
        let runtime = resolve_engine_runtime(&app)?;

        let log_file = paths.output_dir.join("scheduled_daily.log");
        let cmd_script = paths.output_dir.join("run_daily_scheduled.cmd");
        let vbs_script = paths.output_dir.join("run_daily_silent.vbs");
        let time_hint = paths.output_dir.join("schedule_time.txt");

        let exec_line = match runtime {
            EngineRuntime::Sidecar { executable } => format!(
                "\"{}\" --mode daily --config \"{}\"",
                executable.display(),
                paths.config_path.display()
            ),
            EngineRuntime::NativePython {
                executable,
                extra_args,
                script_path,
                ..
            } => {
                let extra = if extra_args.is_empty() {
                    String::new()
                } else {
                    format!(" {}", extra_args.join(" "))
                };
                format!(
                    "\"{}\"{extra} \"{}\" --mode daily --config \"{}\"",
                    executable,
                    script_path.display(),
                    paths.config_path.display()
                )
            }
        };

        let bat_content = format!(
            "@echo off\r\n\
             chcp 65001 >nul\r\n\
             set PYTHONUTF8=1\r\n\
             set PYTHONIOENCODING=utf-8\r\n\
             echo [%DATE% %TIME%] === TW-Stock-Radar Scheduled Daily Run === >> \"{}\"\r\n\
             {exec_line} >> \"{}\" 2>&1\r\n",
            log_file.display(),
            log_file.display()
        );
        fs::write(&cmd_script, bat_content)
            .map_err(|e| format!("寫入排程批次檔失敗: {e}"))?;

        let vbs_content = format!(
            "Set sh = CreateObject(\"Wscript.Shell\")\r\n\
             sh.Run \"\"\"{}\"\"\", 0, False\r\n",
            cmd_script.display()
        );
        fs::write(&vbs_script, vbs_content)
            .map_err(|e| format!("寫入靜默啟動腳本失敗: {e}"))?;

        let tr_arg = format!("wscript.exe //B \"{}\"", vbs_script.display());
        let mut cmd = Command::new("schtasks.exe");
        configure_hidden_window(&mut cmd);
        cmd.args([
            "/Create",
            "/SC",
            "WEEKLY",
            "/D",
            "MON,TUE,WED,THU,FRI",
            "/TN",
            WINDOWS_TASK_NAME,
            "/TR",
            &tr_arg,
            "/ST",
            &clean_time,
            "/F",
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

        let out = cmd
            .output()
            .map_err(|e| format!("呼叫 schtasks.exe 失敗: {e}"))?;
        if !out.status.success() {
            let err_txt = String::from_utf8_lossy(&out.stderr).trim().to_string();
            return Err(format!("建立 Windows 工作排程失敗: {err_txt}"));
        }

        let _ = fs::write(&time_hint, &clean_time);
        get_windows_schedule(app)
    }
}

/// Remove Windows Task Scheduler job `TW-Stock-Radar-Daily`.
#[tauri::command]
fn remove_windows_schedule(app: AppHandle) -> Result<ScheduleStatus, String> {
    #[cfg(not(target_os = "windows"))]
    {
        return get_windows_schedule(app);
    }

    #[cfg(target_os = "windows")]
    {
        let mut cmd = Command::new("schtasks.exe");
        configure_hidden_window(&mut cmd);
        cmd.args(["/Delete", "/TN", WINDOWS_TASK_NAME, "/F"])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let _ = cmd.output();
        get_windows_schedule(app)
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            check_python_env,
            get_engine_override,
            set_engine_override,
            read_config_yaml,
            write_config_yaml,
            read_latest_report,
            run_python_pipeline,
            get_windows_schedule,
            setup_windows_schedule,
            remove_windows_schedule
        ])
        .run(tauri::generate_context!())
        .expect("error while running TW-Stock-Radar Tauri desktop application");
}
