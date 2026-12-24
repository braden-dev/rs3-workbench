//! Which workbench is in use, and switching between them.

use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard, PoisonError};

use reqwest::Client;
use serde::Serialize;
use tauri::async_runtime::{self, spawn_blocking};

use crate::config::{Config, Mode};
use crate::error::{DesktopError, Result};
use crate::http::{self, ApiRequest, ApiResponse, ServerInfo};
use crate::sidecar::{Launch, Sidecar};
use crate::target::{normalize_llm_url, Target, LOCAL_KEY};

pub struct DesktopState {
    config_file: PathBuf,
    launch: Launch,
    http: Client,
    /// Held for all of a switch, so that there is one at a time. Requests don't wait for it.
    switching: async_runtime::Mutex<()>,
    current: Mutex<Current>,
}

struct Current {
    config: Config,
    local: Local,
}

/// The local workbench. In remote mode it is never `Running`.
enum Local {
    Stopped,
    Starting,
    Running(Sidecar),
    Failed(String),
}

/// What the page is told.
#[derive(Debug, Serialize)]
pub struct StateView {
    mode: Mode,
    /// Names the workbench in use. The page keeps access tokens by it and sends it back with
    /// each request.
    target: String,
    target_label: String,
    remote_url: Option<String>,
    llm_base_url: String,
    pub always_on_top: bool,
    can_stay_on_top: bool,
    local_status: &'static str,
    local_error: Option<String>,
    data_dir: PathBuf,
}

/// What to switch to. Things left out stay as they are.
pub struct Connection {
    pub mode: Mode,
    pub remote_url: Option<String>,
    pub llm_base_url: Option<String>,
}

impl Current {
    fn target_key(&self) -> &str {
        match (self.config.mode, &self.config.remote_url) {
            (Mode::Remote, Some(origin)) => origin,
            _ => LOCAL_KEY,
        }
    }

    fn target(&mut self) -> Result<Target> {
        if let (Mode::Remote, Some(origin)) = (self.config.mode, &self.config.remote_url) {
            return Target::remote(origin);
        }
        self.notice_death();
        match &self.local {
            Local::Running(sidecar) => Ok(sidecar.target()),
            Local::Failed(reason) => Err(DesktopError::new("local_failed", reason)),
            Local::Starting | Local::Stopped => {
                Err(DesktopError::new("offline", "The local workbench is still starting"))
            }
        }
    }

    fn notice_death(&mut self) {
        if let Local::Running(sidecar) = &mut self.local {
            if !sidecar.is_running() {
                self.local = Local::Failed("The local workbench stopped unexpectedly".into());
            }
        }
    }
}

impl DesktopState {
    pub fn new(config_file: PathBuf, launch: Launch) -> Self {
        let config = Config::load(&config_file);
        // Not "stopped", which would look wrong until `resume` gets to it.
        let local = if config.mode == Mode::Local { Local::Starting } else { Local::Stopped };
        Self {
            config_file,
            launch,
            http: http::client(),
            switching: async_runtime::Mutex::new(()),
            current: Mutex::new(Current { config, local }),
        }
    }

    pub fn view(&self) -> StateView {
        let mut current = self.current();
        current.notice_death();
        let (local_status, local_error) = match &current.local {
            Local::Stopped => ("stopped", None),
            Local::Starting => ("starting", None),
            Local::Running(_) => ("running", None),
            Local::Failed(reason) => ("failed", Some(reason.clone())),
        };
        let config = &current.config;
        let target = current.target_key().to_owned();
        StateView {
            mode: config.mode,
            target_label: Target::remote(&target).map_or("Local".into(), |t| t.label()),
            target,
            remote_url: config.remote_url.clone(),
            llm_base_url: config.llm_base_url.clone(),
            always_on_top: config.always_on_top,
            can_stay_on_top: can_stay_on_top(),
            local_status,
            local_error,
            data_dir: self.launch.data_dir.clone(),
        }
    }

    /// Starts whatever was in use last time.
    pub async fn resume(&self) -> Result<()> {
        let mode = self.current().config.mode;
        self.switch(Connection { mode, remote_url: None, llm_base_url: None }).await
    }

    /// Either all of it happens, or an error says why not. After an error the settings are as they
    /// were, and a server that was in use still is.
    pub async fn switch(&self, to: Connection) -> Result<()> {
        let _switching = self.switching.lock().await;
        let mut next = self.current().config.clone();
        next.mode = to.mode;
        if let Some(url) = to.llm_base_url {
            next.llm_base_url = normalize_llm_url(&url)?;
        }
        if let Some(url) = to.remote_url {
            next.remote_url = Some(Target::remote(&url)?.origin());
        }
        match next.mode {
            Mode::Remote if next.remote_url.is_none() => {
                Err(DesktopError::invalid("Enter the server's address"))
            }
            Mode::Remote => {
                self.save_connection(&mut self.current(), next)?;
                self.replace_local(Local::Stopped).await;
                Ok(())
            }
            Mode::Local => self.switch_to_local(next).await,
        }
    }

    async fn switch_to_local(&self, next: Config) -> Result<()> {
        {
            let mut current = self.current();
            current.notice_death();
            if matches!(&current.local, Local::Running(s) if s.llm_base_url == next.llm_base_url) {
                return self.save_connection(&mut current, next);
            }
        }
        // The old one goes first: only one process can have the databases open.
        self.replace_local(Local::Starting).await;
        let (launch, llm_base_url) = (self.launch.clone(), next.llm_base_url.clone());
        let started = spawn_blocking(move || Sidecar::start(&launch, &llm_base_url))
            .await
            .unwrap_or_else(|error| Err(DesktopError::new("local_failed", error.to_string())));
        let outcome = match started {
            // Now that there is something to switch to. If this fails, it is stopped again.
            Ok(sidecar) => self.commit(next, sidecar).await,
            Err(error) => Err(error),
        };
        if let Err(error) = &outcome {
            let is_in_use = self.current().config.mode == Mode::Local;
            let local =
                if is_in_use { Local::Failed(error.message.clone()) } else { Local::Stopped };
            self.replace_local(local).await;
        }
        outcome
    }

    async fn commit(&self, next: Config, sidecar: Sidecar) -> Result<()> {
        let error = {
            // Both at once: no request can see the new mode with the old process.
            let mut current = self.current();
            match self.save_connection(&mut current, next) {
                Ok(()) => {
                    current.local = Local::Running(sidecar);
                    return Ok(());
                }
                Err(error) => error,
            }
        };
        let _ = spawn_blocking(move || drop(sidecar)).await;
        Err(error)
    }

    pub fn set_always_on_top(&self, enabled: bool) -> Result<()> {
        let mut current = self.current();
        let next = Config { always_on_top: enabled, ..current.config.clone() };
        self.save(&mut current, next)
    }

    /// Sends a request to the workbench in use, if that is still the one the page means. Its
    /// access token is in the headers, and mustn't go anywhere else if a switch got in between.
    pub async fn request(&self, expected: &str, request: ApiRequest) -> Result<ApiResponse> {
        let target = {
            let mut current = self.current();
            if current.target_key() != expected {
                return Err(DesktopError::new(
                    "target_changed",
                    "The workbench was switched before this was sent",
                ));
            }
            current.target()?
        };
        http::send(&self.http, &target, request).await
    }

    pub async fn check_server(&self, address: &str) -> Result<ServerInfo> {
        http::check_server(&self.http, &Target::remote(address)?).await
    }

    /// For when the app exits.
    pub fn stop(&self) {
        let local = std::mem::replace(&mut self.current().local, Local::Stopped);
        drop(local);
    }

    /// A switch can take seconds. Whatever else was changed in the meantime is kept.
    fn save_connection(&self, current: &mut Current, next: Config) -> Result<()> {
        let next = Config { always_on_top: current.config.always_on_top, ..next };
        self.save(current, next)
    }

    fn save(&self, current: &mut Current, next: Config) -> Result<()> {
        if next != current.config {
            next.save(&self.config_file)?;
            current.config = next;
        }
        Ok(())
    }

    /// Waits until the previous one is gone, without holding up requests or the interface.
    async fn replace_local(&self, local: Local) {
        let previous = std::mem::replace(&mut self.current().local, local);
        let _ = spawn_blocking(move || drop(previous)).await;
    }

    fn current(&self) -> MutexGuard<'_, Current> {
        self.current.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Wayland leaves stacking to the player and gives apps no way to ask. See
/// `choose_display_backend` in main.
fn can_stay_on_top() -> bool {
    !cfg!(target_os = "linux")
        || std::env::var("GDK_BACKEND").map_or_else(
            |_| std::env::var_os("WAYLAND_DISPLAY").is_none(),
            |backend| backend.starts_with("x11"),
        )
}

#[cfg(all(test, unix))]
mod tests {
    use std::collections::HashMap;
    use std::fs;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::path::Path;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use std::thread;

    use super::*;
    use crate::sidecar::fake::{launch, READY};

    /// Notes each start and clean stop in the data folder.
    fn recording() -> String {
        format!("echo \"start $RS3WB_DESKTOP_LLM_DISABLED $RS3WB_DESKTOP_LLM_URL\" >> log\n{READY}\ncat\necho stop >> log")
    }

    fn state(folder: &Path, script: &str) -> DesktopState {
        DesktopState::new(folder.join("desktop-config.json"), launch(folder, script))
    }

    fn log(folder: &Path) -> Vec<String> {
        let text = fs::read_to_string(folder.join("data/log")).unwrap_or_default();
        text.lines().map(str::to_owned).collect()
    }

    fn block_on<T>(future: impl std::future::Future<Output = T>) -> T {
        async_runtime::block_on(future)
    }

    fn local(llm: Option<&str>) -> Connection {
        Connection { mode: Mode::Local, remote_url: None, llm_base_url: llm.map(str::to_owned) }
    }

    fn remote(url: &str) -> Connection {
        Connection { mode: Mode::Remote, remote_url: Some(url.into()), llm_base_url: None }
    }

    fn request() -> ApiRequest {
        ApiRequest {
            method: "GET".into(),
            path_and_query: "/api/session".into(),
            headers: HashMap::from([("authorization".into(), "Bearer secret".into())]),
            body: None,
        }
    }

    /// A server that counts its visitors.
    fn server() -> (String, Arc<AtomicUsize>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let count = Arc::new(AtomicUsize::new(0));
        let counter = count.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                counter.fetch_add(1, Ordering::SeqCst);
                let _ = stream.read(&mut [0; 4096]);
                let _ = stream
                    .write_all(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\n{}");
            }
        });
        (address, count)
    }

    #[test]
    fn switching_starts_and_stops_the_local_workbench() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        assert_eq!(state.view().local_status, "starting");
        block_on(state.resume()).unwrap();
        let view = state.view();
        assert_eq!((view.mode, view.target.as_str()), (Mode::Local, LOCAL_KEY));
        assert_eq!((view.local_status, view.target_label.as_str()), ("running", "Local"));

        block_on(state.switch(remote("http://192.168.1.20:8000/"))).unwrap();
        let view = state.view();
        assert_eq!(view.target, "http://192.168.1.20:8000");
        assert_eq!((view.local_status, view.target_label.as_str()), ("stopped", "192.168.1.20:8000"));
        assert_eq!(log(folder.path()), ["start 0 http://127.0.0.1:8888/v1", "stop"]);

        block_on(state.switch(local(Some("http://127.0.0.1:9999/v1")))).unwrap();
        assert_eq!(state.view().remote_url.as_deref(), Some("http://192.168.1.20:8000"));
        block_on(state.switch(local(None))).unwrap(); // already so: nothing restarts
        block_on(state.switch(local(Some("")))).unwrap();
        state.stop();
        assert_eq!(
            log(folder.path())[2..],
            ["start 0 http://127.0.0.1:9999/v1", "stop", "start 1 ", "stop"]
        );
    }

    #[test]
    fn the_choice_survives_a_restart() {
        let folder = tempfile::tempdir().unwrap();
        let first = state(folder.path(), &recording());
        block_on(first.switch(remote("https://rs3.example"))).unwrap();
        first.set_always_on_top(true).unwrap();
        drop(first);

        let second = state(folder.path(), &recording());
        block_on(second.resume()).unwrap();
        let view = second.view();
        assert_eq!((view.target.as_str(), view.always_on_top), ("https://rs3.example", true));
        assert!(log(folder.path()).is_empty(), "nothing runs here in remote mode");
    }

    #[test]
    fn a_token_never_goes_to_a_target_it_was_not_meant_for() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        let (a, visits_a) = server();
        let (b, visits_b) = server();
        block_on(state.switch(remote(&a))).unwrap();
        block_on(state.request(&a, request())).unwrap();
        block_on(state.switch(remote(&b))).unwrap();

        // Sent by the page just before it heard of the switch.
        for stale in [a.as_str(), LOCAL_KEY, "", "null"] {
            let error = block_on(state.request(stale, request())).unwrap_err();
            assert_eq!(error.code, "target_changed");
        }
        let visits = (visits_a.load(Ordering::SeqCst), visits_b.load(Ordering::SeqCst));
        assert_eq!(visits, (1, 0));
        block_on(state.request(&b, request())).unwrap();

        block_on(state.switch(local(None))).unwrap();
        assert_eq!(block_on(state.request(&b, request())).unwrap_err().code, "target_changed");
        assert_eq!(visits_b.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn failing_to_start_locally_leaves_the_server_in_use() {
        let folder = tempfile::tempdir().unwrap();
        let script = r#"echo '{"rs3wb_ready": false, "error": "already open"}'"#;
        let state = state(folder.path(), script);
        // From local mode there is nothing to fall back on, so the page has to say what's wrong.
        assert!(block_on(state.resume()).unwrap_err().message.contains("already open"));
        let view = state.view();
        assert_eq!(view.local_status, "failed");
        assert!(view.local_error.unwrap().contains("already open"));
        assert_eq!(block_on(state.request(LOCAL_KEY, request())).unwrap_err().code, "local_failed");

        block_on(state.switch(remote("https://rs3.example"))).unwrap();
        block_on(state.switch(local(None))).unwrap_err();
        let view = state.view();
        assert_eq!((view.target.as_str(), view.local_status), ("https://rs3.example", "stopped"));
    }

    #[test]
    fn a_local_workbench_that_dies_is_noticed_and_can_be_started_again() {
        let folder = tempfile::tempdir().unwrap();
        // Dies the first time, stays the second.
        let script = format!("{READY}\n[ -e once ] && exec cat\ntouch once");
        let state = state(folder.path(), &script);
        block_on(state.resume()).unwrap();
        while state.view().local_status == "running" {
            thread::sleep(std::time::Duration::from_millis(10));
        }
        assert_eq!(state.view().local_status, "failed");
        block_on(state.switch(local(None))).unwrap();
        assert_eq!(state.view().local_status, "running");
    }

    #[test]
    fn pinning_the_window_during_a_switch_is_not_undone_by_it() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &format!("sleep 0.3\n{READY}\ncat"));
        thread::scope(|scope| {
            let switch = scope.spawn(|| block_on(state.switch(local(Some("")))));
            thread::sleep(std::time::Duration::from_millis(100));
            state.set_always_on_top(true).unwrap();
            assert_eq!(state.view().local_status, "starting", "it was too quick to tell");
            switch.join().unwrap().unwrap();
        });
        let saved = Config::load(&folder.path().join("desktop-config.json"));
        assert_eq!((saved.always_on_top, saved.llm_base_url.as_str()), (true, ""));
    }

    #[test]
    fn settings_that_cannot_be_saved_change_nothing() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        block_on(state.resume()).unwrap();
        fs::create_dir(folder.path().join("desktop-config.json")).unwrap(); // in the way
        let error = block_on(state.switch(remote("https://rs3.example"))).unwrap_err();
        assert_eq!(error.code, "not_saved");
        let view = state.view();
        assert_eq!((view.target.as_str(), view.local_status), (LOCAL_KEY, "running"));
        // Here the old one is gone by the time that the new one's settings can't be saved.
        block_on(state.switch(local(Some("")))).unwrap_err();
        assert_eq!(state.view().local_status, "failed");
        assert_eq!(log(folder.path()).iter().filter(|line| *line == "stop").count(), 2);
    }

    #[test]
    fn bad_addresses_change_nothing() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        block_on(state.resume()).unwrap();
        let no_url = Connection { mode: Mode::Remote, remote_url: None, llm_base_url: None };
        for bad in [remote("file:///etc/passwd"), remote(""), no_url, local(Some("nonsense"))] {
            assert_eq!(block_on(state.switch(bad)).unwrap_err().code, "invalid");
        }
        let view = state.view();
        assert_eq!((view.target.as_str(), view.local_status), (LOCAL_KEY, "running"));
        assert_eq!(log(folder.path()).len(), 1);
        assert!(!folder.path().join("desktop-config.json").exists());
    }
}
