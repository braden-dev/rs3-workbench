//! Scrolling without a delay where WebKitGTK draws without the graphics card.
//!
//! It lets each turn of the wheel glide to a stop, for about a fifth of a second. Drawn the older
//! way, which `choose_display_backend` in main picks on Linux, that isn't a glide but a page that
//! trails behind the wheel. Without it, the page is where it was scrolled to with the next frame.

use tauri::webview::WebviewWindow;
use tauri::Runtime;

#[cfg(target_os = "linux")]
pub fn keep_up_with_the_wheel<R: Runtime>(window: &WebviewWindow<R>) -> tauri::Result<()> {
    use webkit2gtk::{SettingsExt, WebViewExt};

    if !draws_the_older_way(std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").as_deref()) {
        return Ok(());
    }
    window.with_webview(|webview| {
        if let Some(settings) = webview.inner().settings() {
            settings.set_enable_smooth_scrolling(false);
        }
    })
}

#[cfg(not(target_os = "linux"))]
pub fn keep_up_with_the_wheel<R: Runtime>(_: &WebviewWindow<R>) -> tauri::Result<()> {
    Ok(())
}

/// Reads `WEBKIT_DISABLE_DMABUF_RENDERER` the way WebKit does, for which "0" is a no.
#[cfg(target_os = "linux")]
fn draws_the_older_way(disabled: Option<&std::ffi::OsStr>) -> bool {
    disabled.is_some_and(|value| value != "0")
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;

    #[test]
    fn leaves_scrolling_alone_where_the_graphics_card_draws() {
        for (value, older_way) in [(Some("1"), true), (Some("0"), false), (None, false)] {
            assert_eq!(draws_the_older_way(value.map(AsRef::as_ref)), older_way, "{value:?}");
        }
    }
}
