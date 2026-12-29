//! RS3 Workbench as a desktop app: a window with the web client in it, talking either to a
//! workbench that this program runs, or to one on a server.
//!
//! The page can't reach the network. It hands its API requests to `desktop_api_request`, or to
//! `desktop_api_stream` for an answer that comes in pieces, and Rust alone decides where they go.
//! See `target` for that, `http` for how they are sent, `streams` for ending one early, `state`
//! for switching and `sidecar` for the local workbench. `wiki` is a second window, for the live wiki,
//! that can ask for nothing at all, and `updates` replaces the app with a newer one.

// No console window next to the app on Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod config;
mod error;
mod http;
mod scrolling;
mod sidecar;
mod state;
mod streams;
mod target;
mod updates;
mod wiki;

use std::collections::HashMap;

use tauri::ipc::Channel;
use tauri::plugin::TauriPlugin;
use tauri::{AppHandle, Manager, RunEvent, State, Url, WindowEvent, Wry};
use tauri_plugin_opener::OpenerExt;

use config::Mode;
use error::{DesktopError, Result};
use http::{ApiRequest, ApiResponse, ServerInfo, StreamChunk};
use sidecar::Launch;
use state::{Connection, DesktopState, StateView};
use updates::{Installing, UpdateInfo, UpdateProgress};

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

/// The same, for an answer that is passed on as it comes. It is complete with `StreamChunk::End`;
/// if it won't be, this fails. `stream_id` is for `cancel_desktop_api_stream`.
#[tauri::command]
#[allow(clippy::too_many_arguments)] // each is a field of what the page sends
async fn desktop_api_stream(
    state: State<'_, DesktopState>,
    expected_target: String,
    stream_id: String,
    method: String,
    path_and_query: String,
    headers: HashMap<String, String>,
    body: Option<String>,
    on_chunk: Channel<StreamChunk>,
) -> Result<()> {
    let request = ApiRequest { method, path_and_query, headers, body };
    // It can only fail if the page is gone, and nobody else wants to know.
    let pass_on = |chunk| on_chunk.send(chunk).map_err(|_| DesktopError::new("cancelled", "Stopped"));
    state.stream(&expected_target, stream_id, request, pass_on).await
}

#[tauri::command]
fn cancel_desktop_api_stream(state: State<'_, DesktopState>, stream_id: String) {
    state.cancel_stream(&stream_id);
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
    app: AppHandle,
    state: State<'_, DesktopState>,
    enabled: bool,
) -> Result<StateView> {
    // Both of them, or the one that isn't would vanish behind the one that is.
    for window in app.webview_windows().values() {
        window
            .set_always_on_top(enabled)
            .map_err(|error| DesktopError::new("window", error.to_string()))?;
    }
    state.set_always_on_top(enabled)?;
    Ok(state.view())
}

/// Not for the page's own articles, which it gets from the workbench: for the wiki as it is.
/// Async, because on Windows a command that holds up the main thread can't make a window.
#[tauri::command]
async fn open_wiki_window(
    app: AppHandle,
    state: State<'_, DesktopState>,
    url: String,
) -> Result<()> {
    wiki::show(&app, wiki::page_url(&url)?, state.view().always_on_top)
}

/// Opens the server in use in the browser. The page doesn't get to say which address that is.
#[tauri::command]
fn open_web_app(app: AppHandle, state: State<'_, DesktopState>) -> Result<()> {
    app.opener()
        .open_url(state.server_in_use()?, None::<&str>)
        .map_err(|error| DesktopError::new("browser", error.to_string()))
}

#[tauri::command]
async fn check_for_update(app: AppHandle) -> Result<UpdateInfo> {
    updates::check(&app).await
}

/// The page has no say in what is installed. It only gets to watch, and an update that is under way
/// goes on when nobody does.
#[tauri::command]
async fn install_update_and_restart(
    app: AppHandle,
    on_progress: Channel<UpdateProgress>,
) -> Result<()> {
    updates::install(&app, |progress| {
        let _ = on_progress.send(progress);
    })
    .await
}

/// Keeps each window on what it is for. A link that got past the page's own handling must not
/// replace the workbench with a website.
fn navigation_guard() -> TauriPlugin<Wry> {
    tauri::plugin::Builder::new("navigation-guard")
        .on_navigation(|webview, url| may_go(webview.label(), url, tauri::is_dev()))
        .build()
}

/// Asked before every page, and before each step of a redirect.
fn may_go(window: &str, url: &Url, is_dev: bool) -> bool {
    match window {
        wiki::WINDOW => wiki::may_visit(url),
        _ => is_own_page(url, is_dev),
    }
}

fn is_own_page(url: &Url, is_dev: bool) -> bool {
    match (url.scheme(), url.host_str()) {
        ("about", _) => url.as_str() == "about:blank", // what a window has before its page
        ("tauri", Some("localhost")) => true,
        ("http" | "https", Some("tauri.localhost")) => true,
        ("http", Some("localhost")) => is_dev, // Vite
        _ => false,
    }
}

fn main() {
    #[cfg(target_os = "linux")]
    choose_display_backend();

    tauri::Builder::default()
        // First, so that a second copy exits before it does anything. It couldn't open the
        // databases anyway.
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show_window(app)))
        .plugin(navigation_guard())
        .plugin(tauri_plugin_opener::init())
        // For Rust alone: the page has no permission for either.
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            cancel_desktop_api_stream,
            check_for_update,
            desktop_api_request,
            desktop_api_stream,
            get_desktop_state,
            install_update_and_restart,
            open_web_app,
            open_wiki_window,
            set_always_on_top,
            set_connection_mode,
            test_remote_server,
        ])
        .on_window_event(|window, event| {
            // The app ends with its last window, which mustn't be the wiki's.
            if window.label() == "main" && matches!(event, WindowEvent::Destroyed) {
                if let Some(wiki) = window.app_handle().get_webview_window(wiki::WINDOW) {
                    let _ = wiki.destroy();
                }
            }
        })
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
            if let Some(window) = app.get_webview_window("main") {
                scrolling::keep_up_with_the_wheel(&window)?;
                if state.view().always_on_top {
                    window.set_always_on_top(true)?;
                }
            }
            app.manage(state);
            app.manage(Installing::default());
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
    // X11 ("Failed to create GBM buffer"). The older way is fast enough for a page of text,
    // as long as nothing is blurred (see `--shadow` in the page's styles) and `scrolling` helps.
    if !is_set("WEBKIT_DISABLE_DMABUF_RENDERER") {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_main_window_shows_nothing_but_the_workbench() {
        let is_own = |url: &str, is_dev| may_go("main", &Url::parse(url).unwrap(), is_dev);
        for url in ["tauri://localhost/", "http://tauri.localhost/#x", "https://tauri.localhost/"] {
            assert!(is_own(url, false), "{url}");
        }
        assert!(is_own("http://localhost:5173/", true));
        for url in [
            "http://localhost:5173/",
            "https://runescape.wiki/w/Bank",
            "https://tauri.localhost.evil.example/",
            "http://192.168.1.20:8000/",
            "file:///etc/passwd",
            "data:text/html,x",
            "javascript:alert(1)",
            "about:srcdoc",
        ] {
            assert!(!is_own(url, false), "{url}");
        }
    }

    /// The first step of each is one that the window may take, and the next one isn't.
    #[test]
    fn a_redirect_can_not_lead_the_wiki_window_away() {
        for path in [
            ["https://runescape.wiki/w/osrs:Bank", "https://oldschool.runescape.wiki/w/Bank"],
            ["https://runescape.wiki/w/Bank", "http://runescape.wiki/w/Bank"],
            ["https://runescape.wiki/w/Bank", "https://challenges.cloudflare.com/x"],
            ["https://runescape.wiki/w/Bank", "https://evil.example/"],
            ["https://runescape.wiki/w/Bank", "about:blank"],
            ["https://runescape.wiki/w/Bank", "tauri://localhost/"],
            ["https://runescape.wiki/w/Bank", "http://tauri.localhost/"],
        ] {
            let may = path.map(|url| may_go(wiki::WINDOW, &Url::parse(url).unwrap(), true));
            assert_eq!(may, [true, false], "{path:?}");
        }
    }
}
