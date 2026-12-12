#![cfg_attr(windows, windows_subsystem = "windows")]

use std::borrow::Cow;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Icon, ResizeDirection, Window, WindowBuilder};
use wry::http::{header::CONTENT_TYPE, Response};
use wry::{NewWindowResponse, WebContext, WebView, WebViewBuilder};

#[cfg(windows)]
use windows_sys::Win32::{
    Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS},
    System::Threading::CreateMutexW,
    UI::WindowsAndMessaging::{
        BringWindowToTop, FindWindowW, IsIconic, MessageBoxW, SetForegroundWindow, ShowWindow,
        MB_ICONERROR, MB_OK, SW_RESTORE,
    },
};

const APP_TITLE: &str = "NBSS67 Launcher";
const PAYLOAD: &[u8] = include_bytes!("../assets/payload.zip");
const PAYLOAD_HASH: &str = include_str!("../assets/payload_hash.txt");
const UI_HTML: &str = include_str!("../assets/ui.html");
const UI_PROTOCOL: &str = "nbss";
const ICON_RGBA: &[u8] = include_bytes!("../assets/icon.rgba");
const ICON_SIZE: u32 = 256;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const MIN_WIDTH: u32 = 960;
const MIN_HEIGHT: u32 = 620;

enum UserEvent {
    Ipc(String),
    RuntimeProgress { percent: f64, message: String },
    RuntimeReady { python: PathBuf, runtime: PathBuf },
    RuntimeError(String),
    CoreLine { generation: u64, line: String },
    CoreExit { generation: u64, code: i32 },
}

enum IpcAction {
    None,
    Close,
    Restart,
    UiReady,
}

struct Core {
    stdin: ChildStdin,
    pid: u32,
    alive: Arc<AtomicBool>,
}

impl Core {
    fn send(&mut self, line: &str) -> io::Result<()> {
        self.stdin.write_all(line.as_bytes())?;
        self.stdin.write_all(b"\n")?;
        self.stdin.flush()
    }
}

fn main() {
    if let Err(err) = run() {
        let data = choose_data_dir();
        log_line(
            &data.join("logs").join("shell.log"),
            &format!("FATAL: {err}"),
        );
        fatal_dialog(&format!("NBSS67 Launcher 无法启动：\n\n{err}"));
    }
}

fn run() -> Result<(), String> {
    let data_dir = choose_data_dir();
    let logs_dir = data_dir.join("logs");
    fs::create_dir_all(&logs_dir).map_err(|err| format!("无法创建日志目录：{err}"))?;
    let shell_log = logs_dir.join("shell.log");
    let exe = std::env::current_exe().unwrap_or_default();
    log_line(
        &shell_log,
        &format!(
            "=== NBSS67 Launcher shell {} ===\nexe={}\ndata={}",
            env!("CARGO_PKG_VERSION"),
            exe.display(),
            data_dir.display()
        ),
    );

    let _instance = acquire_single_instance();
    if _instance.is_none() {
        focus_existing();
        return Ok(());
    }

    let (width, height, maximized) = load_window_state(&data_dir);

    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();

    let icon = Icon::from_rgba(ICON_RGBA.to_vec(), ICON_SIZE, ICON_SIZE).ok();
    let window = WindowBuilder::new()
        .with_title(APP_TITLE)
        .with_inner_size(LogicalSize::new(width, height))
        .with_min_inner_size(LogicalSize::new(MIN_WIDTH, MIN_HEIGHT))
        .with_decorations(false)
        .with_resizable(true)
        .with_window_icon(icon)
        .build(&event_loop)
        .map_err(|err| format!("无法创建窗口：{err}"))?;
    if maximized {
        window.set_maximized(true);
    }

    let mut web_context = WebContext::new(Some(data_dir.join("webview2")));
    let nav_log = shell_log.clone();
    let mut webview_builder = WebViewBuilder::new_with_web_context(&mut web_context)
        .with_custom_protocol(UI_PROTOCOL.to_string(), move |_webview_id, request| {
            let path = request.uri().path();
            let (status, body): (u16, Cow<'static, [u8]>) = if path == "/" || path == "/index.html" {
                (200, Cow::Borrowed(UI_HTML.as_bytes()))
            } else {
                (404, Cow::Borrowed(b"not found".as_slice()))
            };
            Response::builder()
                .status(status)
                .header(CONTENT_TYPE, "text/html; charset=utf-8")
                .header("Cache-Control", "no-store, max-age=0")
                .header("X-Content-Type-Options", "nosniff")
                .header("Referrer-Policy", "no-referrer")
                .header(
                    "Content-Security-Policy",
                    "base-uri 'none'; object-src 'none'; frame-ancestors 'none'",
                )
                .body(body)
                .expect("valid UI response")
        })
        .with_navigation_handler(move |url| {
            // WebView2 rewrites nbss://localhost/... to http://nbss.localhost/...
            // before invoking this handler, so both forms must be allowed.
            let allowed = matches!(
                url.as_str(),
                "nbss://localhost/index.html"
                    | "nbss://localhost/"
                    | "http://nbss.localhost/index.html"
                    | "http://nbss.localhost/"
            ) || url.starts_with("nbss://localhost/index.html#")
                || url.starts_with("http://nbss.localhost/index.html#");
            if !allowed {
                log_line(&nav_log, &format!("blocked navigation: {url}"));
            }
            allowed
        })
        .with_new_window_req_handler(|_url, _features| NewWindowResponse::Deny)
        .with_url(format!("{UI_PROTOCOL}://localhost/index.html"))
        .with_background_color((7, 9, 18, 255))
        .with_devtools(cfg!(debug_assertions))
        .with_ipc_handler({
            let proxy = proxy.clone();
            move |request| {
                let _ = proxy.send_event(UserEvent::Ipc(request.body().clone()));
            }
        });

    #[cfg(windows)]
    if let Ok(port) = std::env::var("NBSS67_REMOTE_DEBUG_PORT") {
        use wry::WebViewBuilderExtWindows;
        webview_builder = webview_builder.with_additional_browser_args(format!(
            "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --remote-debugging-port={port}"
        ));
    }

    let webview = webview_builder
        .build(&window)
        .map_err(|err| {
            format!(
                "无法创建 WebView2 界面：{err}\n请确认系统已安装 Microsoft Edge WebView2 Runtime。"
            )
        })?;

    let mut core: Option<Core> = None;
    let mut core_generation: u64 = 0;
    let mut pending: Vec<String> = Vec::new();
    let mut runtime_paths: Option<(PathBuf, PathBuf)> = None;
    let mut extracting = true;
    let mut shutting_down = false;
    let mut window_size = (width, height);
    let mut ui_ready = false;
    let mut queued_events: Vec<Value> = Vec::new();

    log_line(&shell_log, "extracting runtime payload…");
    spawn_extractor(data_dir.clone(), proxy.clone());

    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        let mut should_exit = false;

        match event {
            Event::WindowEvent { event, .. } => match event {
                WindowEvent::CloseRequested => should_exit = true,
                WindowEvent::Resized(size) => {
                    if !window.is_maximized() && size.width >= MIN_WIDTH && size.height >= MIN_HEIGHT {
                        window_size = (size.width, size.height);
                    }
                }
                _ => {}
            },
            Event::UserEvent(user_event) => match user_event {
                UserEvent::Ipc(body) => match handle_ipc(
                    &body,
                    &window,
                    &webview,
                    &mut core,
                    &mut pending,
                ) {
                    IpcAction::Close => should_exit = true,
                    IpcAction::Restart => {
                        if let Some(old) = core.take() {
                            if old.alive.load(Ordering::SeqCst) {
                                kill_tree(old.pid);
                            }
                        }
                        pending.clear();
                        if let Some((python, runtime)) = runtime_paths.clone() {
                            core_generation += 1;
                            match spawn_core(
                                &python,
                                &data_dir,
                                &runtime,
                                proxy.clone(),
                                core_generation,
                            ) {
                                Ok(started) => {
                                    log_line(
                                        &shell_log,
                                        &format!("core restarted (pid {})", started.pid),
                                    );
                                    core = Some(started);
                                    flush_pending(&mut core, &mut pending);
                                }
                                Err(err) => {
                                    dispatch_event(
                                        &webview,
                                        ui_ready,
                                        &mut queued_events,
                                        json!({"event":"runtime_error","message":format!("无法启动核心运行时：{err}")}),
                                    );
                                }
                            }
                        } else if !extracting {
                            extracting = true;
                            spawn_extractor(data_dir.clone(), proxy.clone());
                        }
                    }
                    IpcAction::UiReady => {
                        log_line(&shell_log, "ui ready");
                        ui_ready = true;
                        for value in queued_events.drain(..) {
                            eval_event(&webview, &value);
                        }
                    }
                    IpcAction::None => {}
                },
                UserEvent::RuntimeProgress { percent, message } => {
                    dispatch_event(
                        &webview,
                        ui_ready,
                        &mut queued_events,
                        json!({"event":"runtime","percent":percent,"message":message}),
                    );
                }
                UserEvent::RuntimeReady { python, runtime } => {
                    extracting = false;
                    runtime_paths = Some((python.clone(), runtime.clone()));
                    if core.is_none() && !shutting_down {
                        core_generation += 1;
                        match spawn_core(
                            &python,
                            &data_dir,
                            &runtime,
                            proxy.clone(),
                            core_generation,
                        ) {
                            Ok(started) => {
                                log_line(
                                    &shell_log,
                                    &format!(
                                        "core started (pid {}) from {}",
                                        started.pid,
                                        python.display()
                                    ),
                                );
                                core = Some(started);
                                flush_pending(&mut core, &mut pending);
                            }
                            Err(err) => {
                                dispatch_event(
                                    &webview,
                                    ui_ready,
                                    &mut queued_events,
                                    json!({"event":"runtime_error","message":format!("无法启动核心运行时：{err}")}),
                                );
                            }
                        }
                    }
                }
                UserEvent::RuntimeError(message) => {
                    extracting = false;
                    log_line(&shell_log, &format!("runtime error: {message}"));
                    dispatch_event(
                        &webview,
                        ui_ready,
                        &mut queued_events,
                        json!({"event":"runtime_error","message":message}),
                    );
                }
                UserEvent::CoreLine { generation, line } => {
                    if generation == core_generation {
                        if let Ok(value) = serde_json::from_str::<Value>(&line) {
                            dispatch_event(&webview, ui_ready, &mut queued_events, value);
                        }
                    }
                }
                UserEvent::CoreExit { generation, code } => {
                    if generation == core_generation {
                        core = None;
                        pending.clear();
                        log_line(&shell_log, &format!("core exited with code {code}"));
                        if !shutting_down {
                            dispatch_event(
                                &webview,
                                ui_ready,
                                &mut queued_events,
                                json!({"event":"core_exit","code":code}),
                            );
                        }
                    }
                }
            },
            _ => {}
        }

        if should_exit {
            let maximized = window.is_maximized();
            save_window_state(&data_dir, window_size.0, window_size.1, maximized);
            shutting_down = true;
            shutdown_core(&mut core);
            *control_flow = ControlFlow::Exit;
        }
    });
}

fn handle_ipc(
    body: &str,
    window: &Window,
    webview: &WebView,
    core: &mut Option<Core>,
    pending: &mut Vec<String>,
) -> IpcAction {
    let value: Value = match serde_json::from_str(body) {
        Ok(value) => value,
        Err(_) => return IpcAction::None,
    };
    match value.get("type").and_then(Value::as_str).unwrap_or("") {
        "rpc" => {
            if let Some(started) = core.as_mut() {
                if started.send(body).is_err() {
                    pending.push(body.to_string());
                }
            } else {
                pending.push(body.to_string());
            }
            IpcAction::None
        }
        "window" => match value.get("action").and_then(Value::as_str).unwrap_or("") {
            "minimize" => {
                window.set_minimized(true);
                IpcAction::None
            }
            "maximize" => {
                window.set_maximized(!window.is_maximized());
                IpcAction::None
            }
            "drag" => {
                let _ = window.drag_window();
                IpcAction::None
            }
            "resize" => {
                if let Some(direction) =
                    resize_direction(value.get("dir").and_then(Value::as_str).unwrap_or(""))
                {
                    let _ = window.drag_resize_window(direction);
                }
                IpcAction::None
            }
            "close" => IpcAction::Close,
            _ => IpcAction::None,
        },
        "pick" => {
            let id = value.get("id").and_then(Value::as_str).unwrap_or("").to_string();
            let kind = value.get("kind").and_then(Value::as_str).unwrap_or("file");
            let title = value.get("title").and_then(Value::as_str).unwrap_or("");
            let mut dialog = rfd::FileDialog::new();
            if !title.is_empty() {
                dialog = dialog.set_title(title);
            }
            let picked = if kind == "folder" {
                dialog.pick_folder()
            } else {
                dialog.add_filter("程序", &["exe"]).pick_file()
            };
            let payload = match picked {
                Some(path) => json!({
                    "event": "pick_result",
                    "id": id,
                    "path": path.to_string_lossy(),
                    "cancelled": false,
                }),
                None => json!({
                    "event": "pick_result",
                    "id": id,
                    "path": "",
                    "cancelled": true,
                }),
            };
            eval_event(webview, &payload);
            IpcAction::None
        }
        "restart_core" => IpcAction::Restart,
        "ui_ready" => IpcAction::UiReady,
        _ => IpcAction::None,
    }
}

fn resize_direction(name: &str) -> Option<ResizeDirection> {
    Some(match name {
        "North" => ResizeDirection::North,
        "South" => ResizeDirection::South,
        "East" => ResizeDirection::East,
        "West" => ResizeDirection::West,
        "NorthEast" => ResizeDirection::NorthEast,
        "NorthWest" => ResizeDirection::NorthWest,
        "SouthEast" => ResizeDirection::SouthEast,
        "SouthWest" => ResizeDirection::SouthWest,
        _ => return None,
    })
}

fn eval_event(webview: &WebView, value: &Value) {
    if let Ok(text) = serde_json::to_string(value) {
        let script = format!("window.__nbss && window.__nbss({text});");
        let _ = webview.evaluate_script(&script);
    }
}

fn dispatch_event(webview: &WebView, ui_ready: bool, queued: &mut Vec<Value>, value: Value) {
    if ui_ready {
        eval_event(webview, &value);
        return;
    }
    if queued.len() < 2000 {
        queued.push(value);
    }
}

fn flush_pending(core: &mut Option<Core>, pending: &mut Vec<String>) {
    if let Some(started) = core.as_mut() {
        for line in pending.drain(..) {
            if started.send(&line).is_err() {
                break;
            }
        }
    }
}

fn shutdown_core(core: &mut Option<Core>) {
    if let Some(mut started) = core.take() {
        let _ = started.send(
            "{\"id\":\"__shell_shutdown__\",\"method\":\"shutdown\",\"params\":{}}",
        );
        let deadline = Instant::now() + Duration::from_millis(2800);
        while Instant::now() < deadline {
            if !started.alive.load(Ordering::SeqCst) {
                break;
            }
            thread::sleep(Duration::from_millis(40));
        }
        if started.alive.load(Ordering::SeqCst) {
            kill_tree(started.pid);
        }
    }
}

fn spawn_extractor(data_dir: PathBuf, proxy: EventLoopProxy<UserEvent>) {
    thread::spawn(move || {
        if let Err(err) = extract_payload(&data_dir, &proxy) {
            let _ = proxy.send_event(UserEvent::RuntimeError(err));
        }
    });
}

fn extract_payload(
    data_dir: &Path,
    proxy: &EventLoopProxy<UserEvent>,
) -> Result<(PathBuf, PathBuf), String> {
    let runtime = runtime_dir(data_dir);
    let marker = runtime.join(".payload-ok");
    let python = runtime.join("python").join("nbss-core.exe");
    let marker_ok = fs::read_to_string(&marker)
        .map(|text| text.trim() == payload_hash())
        .unwrap_or(false);
    if marker_ok && python.is_file() {
        let _ = proxy.send_event(UserEvent::RuntimeReady {
            python: python.clone(),
            runtime: runtime.clone(),
        });
        return Ok((python, runtime));
    }

    log_line(
        &data_dir.join("logs").join("shell.log"),
        &format!("extracting payload into {}", runtime.display()),
    );
    if runtime.exists() {
        fs::remove_dir_all(&runtime).map_err(|err| {
            format!(
                "无法清理旧的运行时目录：{err}\n请关闭可能占用该目录的程序后重试。\n{}",
                runtime.display()
            )
        })?;
    }
    fs::create_dir_all(&runtime).map_err(|err| format!("无法创建运行时目录：{err}"))?;

    let mut archive = zip::ZipArchive::new(io::Cursor::new(PAYLOAD))
        .map_err(|err| format!("运行时压缩包损坏：{err}"))?;
    let total = archive.len().max(1);
    for index in 0..archive.len() {
        let mut entry = archive
            .by_index(index)
            .map_err(|err| format!("读取运行时压缩包失败：{err}"))?;
        let Some(relative) = entry.enclosed_name() else {
            continue;
        };
        let target = runtime.join(&relative);
        if entry.is_dir() {
            fs::create_dir_all(&target).map_err(|err| {
                format!("无法创建运行时目录 {}：{err}", target.display())
            })?;
            continue;
        }
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent)
                .map_err(|err| format!("无法创建运行时目录 {}：{err}", parent.display()))?;
        }
        let mut output = File::create(&target)
            .map_err(|err| format!("无法写入运行时文件 {}：{err}", target.display()))?;
        io::copy(&mut entry, &mut output)
            .map_err(|err| format!("释放运行时文件失败 {}：{err}", target.display()))?;
        if index % 25 == 0 || index + 1 == total {
            let percent = ((index + 1) as f64 / total as f64) * 100.0;
            let _ = proxy.send_event(UserEvent::RuntimeProgress {
                percent,
                message: format!("正在释放运行时组件 {}/{}…", index + 1, total),
            });
        }
    }

    if !python.is_file() {
        return Err("运行时包不完整：缺少 Python 核心程序".to_string());
    }
    fs::write(&marker, payload_hash())
        .map_err(|err| format!("无法写入运行时标记：{err}"))?;
    let _ = proxy.send_event(UserEvent::RuntimeProgress {
        percent: 100.0,
        message: "运行时已就绪，正在启动核心服务…".to_string(),
    });
    let _ = proxy.send_event(UserEvent::RuntimeReady {
        python: python.clone(),
        runtime: runtime.clone(),
    });
    Ok((python, runtime))
}

fn payload_hash() -> &'static str {
    PAYLOAD_HASH.trim()
}

fn runtime_dir(data_dir: &Path) -> PathBuf {
    let hash = payload_hash();
    let short = if hash.len() >= 16 { &hash[..16] } else { hash };
    data_dir.join("runtime").join(short)
}

fn spawn_core(
    python: &Path,
    data_dir: &Path,
    runtime: &Path,
    proxy: EventLoopProxy<UserEvent>,
    generation: u64,
) -> io::Result<Core> {
    let mut command = Command::new(python);
    command
        .arg("--data-dir")
        .arg(data_dir)
        .arg("--runtime-dir")
        .arg(runtime)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8");
    hide_window(&mut command);

    let mut child = command.spawn()?;
    let pid = child.id();
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| io::Error::new(io::ErrorKind::Other, "core stdin unavailable"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::new(io::ErrorKind::Other, "core stdout unavailable"))?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| io::Error::new(io::ErrorKind::Other, "core stderr unavailable"))?;

    let alive = Arc::new(AtomicBool::new(true));

    let out_proxy = proxy.clone();
    thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            match line {
                Ok(line) => {
                    if !line.trim().is_empty() {
                        let _ = out_proxy.send_event(UserEvent::CoreLine { generation, line });
                    }
                }
                Err(_) => break,
            }
        }
    });

    let stderr_log = data_dir.join("logs").join("core-stderr.log");
    thread::spawn(move || {
        let mut log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&stderr_log)
            .ok();
        for line in BufReader::new(stderr).lines() {
            match line {
                Ok(line) => {
                    if let Some(file) = log.as_mut() {
                        if writeln!(file, "{line}").is_err() {
                            log = None;
                        }
                    }
                }
                Err(_) => break,
            }
        }
    });

    let exit_proxy = proxy;
    let exit_alive = alive.clone();
    thread::spawn(move || {
        let code = child
            .wait()
            .map(|status| status.code().unwrap_or(-1))
            .unwrap_or(-2);
        exit_alive.store(false, Ordering::SeqCst);
        let _ = exit_proxy.send_event(UserEvent::CoreExit { generation, code });
    });

    Ok(Core { stdin, pid, alive })
}

fn hide_window(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
}

fn kill_tree(pid: u32) {
    let pid_text = pid.to_string();
    let mut command = Command::new("taskkill");
    command
        .args(["/F", "/T", "/PID", pid_text.as_str()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    hide_window(&mut command);
    let _ = command.status();
}

fn choose_data_dir() -> PathBuf {
    if let Ok(raw) = std::env::var("NBSS67_DATA_DIR") {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            let path = PathBuf::from(trimmed);
            if ensure_writable(&path) {
                return path;
            }
        }
    }
    let portable = exe_dir().join("data");
    if ensure_writable(&portable) {
        return portable;
    }
    let local = std::env::var("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(".").join("AppData").join("Local"));
    let fallback = local.join("NBSS67Launcher");
    let _ = fs::create_dir_all(&fallback);
    fallback
}

fn exe_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn ensure_writable(dir: &Path) -> bool {
    if fs::create_dir_all(dir).is_err() {
        return false;
    }
    let probe = dir.join(".write-test");
    match fs::write(&probe, b"ok") {
        Ok(_) => {
            let _ = fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

fn load_window_state(data_dir: &Path) -> (u32, u32, bool) {
    let path = data_dir.join("window.json");
    let raw = fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    let width = raw
        .as_ref()
        .and_then(|value| value.get("width"))
        .and_then(Value::as_u64)
        .unwrap_or(1180)
        .clamp(MIN_WIDTH as u64, 3840) as u32;
    let height = raw
        .as_ref()
        .and_then(|value| value.get("height"))
        .and_then(Value::as_u64)
        .unwrap_or(760)
        .clamp(MIN_HEIGHT as u64, 2160) as u32;
    let maximized = raw
        .as_ref()
        .and_then(|value| value.get("maximized"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    (width, height, maximized)
}

fn save_window_state(data_dir: &Path, width: u32, height: u32, maximized: bool) {
    let payload = json!({
        "width": width.clamp(MIN_WIDTH, 3840),
        "height": height.clamp(MIN_HEIGHT, 2160),
        "maximized": maximized,
    });
    let path = data_dir.join("window.json");
    let _ = fs::write(
        &path,
        serde_json::to_vec_pretty(&payload).unwrap_or_default(),
    );
}

fn log_line(path: &Path, text: &str) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{text}");
    }
}

#[cfg(windows)]
fn acquire_single_instance() -> Option<isize> {
    let name: Vec<u16> = "Local\\NBSS67Launcher-SingleInstance\0"
        .encode_utf16()
        .collect();
    let handle = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
    if handle.is_null() {
        return None;
    }
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        unsafe {
            CloseHandle(handle);
        }
        return None;
    }
    Some(handle as isize)
}

#[cfg(not(windows))]
fn acquire_single_instance() -> Option<isize> {
    Some(0)
}

#[cfg(windows)]
fn focus_existing() -> bool {
    let title: Vec<u16> = format!("{APP_TITLE}\0").encode_utf16().collect();
    unsafe {
        let hwnd = FindWindowW(std::ptr::null(), title.as_ptr());
        if hwnd.is_null() {
            return false;
        }
        if IsIconic(hwnd) != 0 {
            ShowWindow(hwnd, SW_RESTORE);
        }
        SetForegroundWindow(hwnd);
        BringWindowToTop(hwnd);
        true
    }
}

#[cfg(not(windows))]
fn focus_existing() -> bool {
    false
}

#[cfg(windows)]
fn fatal_dialog(message: &str) {
    let text: Vec<u16> = format!("{message}\0").encode_utf16().collect();
    let caption: Vec<u16> = format!("{APP_TITLE}\0").encode_utf16().collect();
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            text.as_ptr(),
            caption.as_ptr(),
            MB_ICONERROR | MB_OK,
        );
    }
}

#[cfg(not(windows))]
fn fatal_dialog(message: &str) {
    eprintln!("{message}");
}
