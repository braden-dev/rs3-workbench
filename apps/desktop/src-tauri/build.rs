fn main() {
    // Listing the commands puts them under the permission system: the page may call only what
    // capabilities/main.json grants it.
    let commands = tauri_build::AppManifest::new().commands(&[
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
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(commands))
        .expect("the Tauri build script failed (has the sidecar been built? see the README)");
}
