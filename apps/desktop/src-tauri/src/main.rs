//! RS3 Workbench as a desktop app: a window with the web client in it, talking either to a
//! workbench that this program runs, or to one on a server.
//!
//! The page can't reach the network. It hands its API requests to `desktop_api_request`, and Rust
//! alone decides where they go. See `target` for that, `http` for how they are sent, `state` for
//! switching and `sidecar` for the local workbench.

// No console window next to the app on Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod config;
mod error;
mod http;
mod sidecar;
mod state;
mod target;

use std::collections::HashMap;

use tauri::{AppHandle, Manager, RunEvent, State, WebviewWindow};

use config::Mode;
use error::{DesktopError, Result};
use http::{ApiRequest, ApiResponse, ServerInfo};
use sidecar::Launch;
use state::{Connection, DesktopState, StateView};

/// `expected_target` is only compared with the target in use. It never becomes an address.
#[tauri::command]
async fn desktop_api_request(
    state: State<'_, DesktopState>,
    expected_target: String,
    method: String,
    path_and_query: String,
    headers: HashMap<String, String>,
    body: Option<String>,
) -> Result<ApiResponse> {
    state.request(&expected_target, ApiRequest { method, path_and_query, headers, body }).await
}

#[tauri::command]
fn get_desktop_state(state: State<'_, DesktopState>) -> StateView {
    state.view()
}

#[tauri::command]
async fn set_connection_mode(
    state: State<'_, DesktopState>,
    mode: Mode,
    remote_url: Option<String>,
    llm_base_url: Option<String>,
) -> Result<StateView> {
    state.switch(Connection { mode, remote_url, llm_base_url }).await?;
    Ok(state.view())
}

#[tauri::command]
async fn test_remote_server(state: State<'_, DesktopState>, url: String) -> Result<ServerInfo> {
    state.check_server(&url).await
}

#[tauri::command]
fn set_always_on_top(
    state: State<'_, DesktopState>,
    window: WebviewWindow,
    enabled: bool,
) -> Result<StateView> {
    window
        .set_always_on_top(enabled)
        .map_err(|error| DesktopError::new("window", error.to_string()))?;
    state.set_always_on_top(enabled)?;
    Ok(state.view())
}

fn main() {
    #[cfg(target_os = "linux")]
    choose_display_backend();

    tauri::Builder::default()
        // First, so that a second copy exits before it does anything. It couldn't open the
        // databases anyway.
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show_window(app)))
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            desktop_api_request,
            get_desktop_state,
            set_always_on_top,
            set_connection_mode,
            test_remote_server,
        ])
        .setup(|app| {
            let paths = app.path();
            let state = DesktopState::new(
                paths.app_config_dir()?.join("desktop-config.json"),
                Launch {
                    program: sidecar::bundled_program()?,
                    data_dir: paths.data_dir()?.join("rs3-workbench"),
                    log_file: paths.app_log_dir()?.join("local-workbench.log"),
                },
            );
            if state.view().always_on_top {
                if let Some(window) = app.get_webview_window("main") {
                    window.set_always_on_top(true)?;
                }
            }
            app.manage(state);
            let app = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                // The page finds out from the state, and shows it with ways to go on.
                if let Err(error) = app.state::<DesktopState>().resume().await {
                    eprintln!("{}", error.message);
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("the app could not be set up")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                app.state::<DesktopState>().stop();
            }
        });
}

fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// Two defaults for the libraries underneath, which the environment can still override.
#[cfg(target_os = "linux")]
fn choose_display_backend() {
    let is_set = |name| std::env::var_os(name).is_some_and(|value| !value.is_empty());
    // Wayland has no way for an app to keep its window on top, which this one is meant to do
    // beside the game. XWayland does.
    if is_set("DISPLAY") && is_set("WAYLAND_DISPLAY") && !is_set("GDK_BACKEND") {
        std::env::set_var("GDK_BACKEND", "x11");
    }
    // With NVIDIA's driver, WebKitGTK's usual way to share buffers can leave the window blank on
    // X11 ("Failed to create GBM buffer"). The older way is fast enough for a page of text.
    if !is_set("WEBKIT_DISABLE_DMABUF_RENDERER") {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
}
