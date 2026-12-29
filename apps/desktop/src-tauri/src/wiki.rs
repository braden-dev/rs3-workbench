//! The live wiki, in a window of its own.
//!
//! What is in it comes from the internet, so it is treated like a stranger's browser tab: no
//! capability names this window, which leaves it without a single command, and it can neither be
//! led away from `https://runescape.wiki` nor open other windows. The page asks for it by
//! address, which is checked here.

use tauri::webview::{NewWindowResponse, WebviewWindow, WebviewWindowBuilder};
use tauri::{AppHandle, Manager, Runtime, WebviewUrl};
use url::Url;

use crate::error::{DesktopError, Result};
use crate::scrolling;

pub const WINDOW: &str = "wiki";
const HOST: &str = "runescape.wiki";

/// Links that ask for a new window open in this one, if they lead to the wiki. There are no others,
/// and the opener plugin, whose script is in every window, would otherwise take the click and be
/// refused.
const SAME_WINDOW: &str = r#"
addEventListener("click", (event) => {
  const link = event.target instanceof Element && event.target.closest("a[target]");
  if (link) link.removeAttribute("target");
}, true);
"#;

/// The address of a page on the RuneScape Wiki, or an error for any other.
pub fn page_url(address: &str) -> Result<Url> {
    let refuse = || DesktopError::invalid("That is not a page on the RuneScape Wiki");
    // The parser would drop control characters and read a backslash as a slash.
    if address.chars().any(|c| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err(refuse());
    }
    Url::parse(address).ok().filter(may_visit).ok_or_else(refuse)
}

/// Where the window may be, however it gets there: `navigation_guard` in main asks this again for
/// every link and every redirect. There are no exceptions, not even for what the wiki has under
/// other names. WebKitGTK also asks about frames without saying so, so those get none either.
pub fn may_visit(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some(HOST)
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

/// No page gets a window of its own, not even one on the wiki: it wouldn't be this one, with all
/// that is said about it here.
fn open_from_page<R: Runtime>(_: &Url) -> NewWindowResponse<R> {
    NewWindowResponse::Deny
}

/// Opens the window, or leads the one that is open to this page.
pub fn show<R: Runtime>(app: &AppHandle<R>, page: Url, on_top: bool) -> Result<()> {
    let show = || -> tauri::Result<()> {
        if let Some(window) = app.get_webview_window(WINDOW) {
            window.navigate(page)?;
            window.unminimize()?;
            return window.set_focus();
        }
        WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::External(page))
            .title("RuneScape Wiki")
            .inner_size(1000.0, 800.0)
            .min_inner_size(380.0, 480.0)
            .always_on_top(on_top)
            .initialization_script(SAME_WINDOW)
            .on_new_window(|url, _| open_from_page(&url))
            .build()
            .and_then(|window| {
                silence(&window)?;
                scrolling::keep_up_with_the_wheel(&window)
            })
    };
    show().map_err(|error| DesktopError::new("window", error.to_string()))
}

/// Sound and video off. In the AppImage they aren't just missing: it brings a GStreamer without
/// plugins, and WebKit gives up on the whole page when it finds none to play sound with.
#[cfg(target_os = "linux")]
fn silence<R: Runtime>(window: &WebviewWindow<R>) -> tauri::Result<()> {
    use webkit2gtk::{SettingsExt, WebViewExt};

    window.with_webview(|webview| {
        if let Some(settings) = webview.inner().settings() {
            settings.set_enable_media(false);
            settings.set_enable_webaudio(false);
        }
    })
}

#[cfg(not(target_os = "linux"))]
fn silence<R: Runtime>(_: &WebviewWindow<R>) -> tauri::Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::Path;

    use serde_json::{json, Value};
    use tauri::ipc::{CallbackFn, InvokeBody};
    use tauri::test::{get_ipc_response, mock_builder, MockRuntime, INVOKE_KEY};
    use tauri::webview::InvokeRequest;

    use super::*;

    #[test]
    fn opens_pages_on_the_wiki() {
        for address in [
            "https://runescape.wiki/w/Abyssal_whip",
            "https://runescape.wiki/w/Plague's_End/Quick_guide#Start",
            "https://runescape.wiki:443/w/Bank?action=history",
            "https://RuneScape.wiki/",
        ] {
            let url = page_url(address).unwrap();
            assert_eq!(url.origin().ascii_serialization(), "https://runescape.wiki", "{address}");
            assert!(may_visit(&url));
        }
    }

    #[test]
    fn opens_nothing_else() {
        for address in [
            "",
            "Abyssal whip",
            "/w/Bank",
            "//runescape.wiki/w/Bank",
            "http://runescape.wiki/w/Bank",
            "https://evil.example/w/Bank",
            "https://runescape.wiki.evil.example/w/Bank",
            "https://evilrunescape.wiki/w/Bank",
            "https://oldschool.runescape.wiki/w/Bank",
            "https://runescape.wiki./w/Bank",
            "https://user@runescape.wiki/w/Bank",
            "https://user:secret@runescape.wiki/w/Bank",
            "https://runescape.wiki@evil.example/w/Bank",
            "https://runescape.wiki:8443/w/Bank",
            "https://evil.example\\@runescape.wiki/w/Bank",
            " https://runescape.wiki/w/Bank",
            "https://runescape.wiki/w/Ba\nnk",
            "java\tscript:alert(1)",
            "https://localhost/w/Bank",
            "https://127.0.0.1/w/Bank",
            "https://[::1]/w/Bank",
            "https://192.168.1.20:8000/w/Bank",
            "http://localhost:5173/",
            "tauri://localhost/",
            "javascript:alert(1)//runescape.wiki",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "about:blank",
            "blob:https://runescape.wiki/x",
        ] {
            assert_eq!(page_url(address).unwrap_err().code, "invalid", "{address}");
        }
    }

    /// Also where a redirect leads, about which the same question is asked.
    #[test]
    fn stays_on_the_wiki() {
        let may = |address: &str| may_visit(&Url::parse(address).unwrap());
        for address in ["https://runescape.wiki/", "https://runescape.wiki/w/Bank?action=history#x"]
        {
            assert!(may(address), "{address}");
        }
        for address in [
            "https://prices.runescape.wiki/rs/item/4151",
            "https://oldschool.runescape.wiki/w/Bank",
            "https://www.runescape.wiki/",
            "https://challenges.cloudflare.com/turnstile",
            "about:blank",
            "about:srcdoc",
            "about:config",
            "http://runescape.wiki/w/Bank",
            "https://evilrunescape.wiki/",
            "https://runescape.wiki.evil.example/",
            "https://runescape.wiki./",
            "https://user@runescape.wiki/",
            "https://runescape.wiki:8443/",
            "https://evil.example/",
            "http://localhost:8000/",
            "http://tauri.localhost/",
            "tauri://localhost/",
            "ipc://localhost/get_desktop_state",
            "file:///etc/passwd",
            "data:text/html,x",
            "blob:https://runescape.wiki/x",
            "javascript:alert(1)",
        ] {
            assert!(!may(address), "{address}");
        }
    }

    #[test]
    fn opens_no_other_windows() {
        for address in ["https://runescape.wiki/w/Bank", "https://evil.example/", "about:blank"] {
            let response = open_from_page::<MockRuntime>(&address.parse().unwrap());
            assert!(matches!(response, NewWindowResponse::Deny), "{address}");
        }
    }

    /// Every permission there is, is granted to the main window alone and to no website.
    #[test]
    fn only_the_main_window_has_capabilities() {
        let folder = Path::new(env!("CARGO_MANIFEST_DIR"));
        let read = |file: &Path| -> Value {
            serde_json::from_str(&fs::read_to_string(file).unwrap()).unwrap()
        };
        let files: Vec<_> = fs::read_dir(folder.join("capabilities")).unwrap().collect();
        assert_eq!(files.len(), 1);
        let capability = read(&files[0].as_ref().unwrap().path());
        assert_eq!(capability["windows"], json!(["main"]));
        for key in ["webviews", "remote"] {
            assert!(capability.get(key).is_none(), "{key}");
        }
        let text = capability["permissions"].to_string();
        for plugin in ["updater:", "process:", "core:"] {
            assert!(!text.contains(plugin), "{plugin} is for Rust only");
        }
        let config = read(&folder.join("tauri.conf.json"));
        assert!(config["app"]["security"].get("capabilities").is_none());
        assert!(config["app"].get("withGlobalTauri").is_none());
    }

    /// Asks for commands the way a page does, with this build's real permissions.
    #[test]
    fn the_wiki_window_can_not_call_anything() {
        let app = mock_builder()
            .plugin(tauri_plugin_opener::init())
            .invoke_handler(|invoke| {
                invoke.resolver.resolve("reached");
                true
            })
            .build(tauri::generate_context!(test = true))
            .unwrap();
        // Those from the configuration come with the event loop, which isn't run here.
        WebviewWindowBuilder::new(&app, "main", WebviewUrl::default()).build().unwrap();
        show(app.handle(), page_url("https://runescape.wiki/w/Bank").unwrap(), false).unwrap();

        let call = |window: &str, from: &str, command: &str| {
            let window = app.get_webview_window(window).unwrap();
            let request = InvokeRequest {
                cmd: command.into(),
                callback: CallbackFn(0),
                error: CallbackFn(1),
                url: from.parse().unwrap(),
                body: InvokeBody::Json(json!({ "url": "https://runescape.wiki/" })),
                headers: Default::default(),
                invoke_key: INVOKE_KEY.into(),
            };
            get_ipc_response(&window, request)
        };
        let own = if cfg!(windows) { "http://tauri.localhost/" } else { "tauri://localhost/" };
        for command in [
            "cancel_desktop_api_stream",
            "check_for_update",
            "desktop_api_request",
            "desktop_api_stream",
            "get_desktop_state",
            "install_update_and_restart",
            "open_web_app",
            "open_wiki_window",
            "set_always_on_top",
            "set_connection_mode",
            "test_remote_server",
        ] {
            assert!(call("main", own, command).is_ok(), "{command}");
            assert!(call("main", "https://runescape.wiki/w/Bank", command).is_err(), "{command}");
            for from in ["https://runescape.wiki/w/Bank", own] {
                assert!(call(WINDOW, from, command).is_err(), "{command} from {from}");
            }
        }
        for command in ["plugin:opener|open_url", "plugin:app|version", "plugin:event|listen"] {
            assert!(call(WINDOW, "https://runescape.wiki/w/Bank", command).is_err(), "{command}");
        }
    }
}
