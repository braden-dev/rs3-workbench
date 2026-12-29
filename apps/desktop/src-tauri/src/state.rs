//! Which workbench is in use, and switching between them.

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError};

use reqwest::Client;
use serde::Serialize;
use tauri::async_runtime::{self, spawn_blocking};

use crate::config::{Config, Mode};
use crate::error::{DesktopError, Result};
use crate::http::{self, ApiRequest, ApiResponse, ServerInfo, StreamChunk};
use crate::sidecar::{Launch, Sidecar};
use crate::streams::Streams;
use crate::target::{normalize_llm_url, Target, LOCAL_KEY};

pub struct DesktopState {
    config_file: PathBuf,
    launch: Launch,
    http: Client,
    /// None outlives the workbench that it comes from: see `replace_local` and `commit`.
    streams: Streams,
    /// Held for all of a switch, so that there is one at a time. Requests don't wait for it.
    switching: async_runtime::Mutex<()>,
    /// Set while the app is being replaced. From then on no local workbench may start.
    is_updating: AtomicBool,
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
            Local::Starting => {
                Err(DesktopError::new("offline", "The local workbench is still starting"))
            }
            // Only for the moment between that and the end of the app.
            Local::Stopped => {
                Err(DesktopError::new("offline", "The local workbench was stopped for an update"))
            }
        }
    }

    /// Where to send something that the page meant for the workbench of this name.
    fn target_if(&mut self, expected: &str) -> Result<Target> {
        if self.target_key() != expected {
            return Err(switched());
        }
        self.target()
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
            streams: Streams::default(),
            switching: async_runtime::Mutex::new(()),
            is_updating: AtomicBool::new(false),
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
        // Checked while holding that, so that an update either sees this switch or stops it.
        if self.is_updating.load(Ordering::SeqCst) {
            return Err(DesktopError::new("updating", "The app is being updated"));
        }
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

    /// Replaces the app with `install`, when no local workbench is running, starting or stopping.
    /// One that is could still have the databases open, or its own program, when the next version
    /// wants them. If it works, none can start again before the app ends. If not, everything is
    /// put back as it was.
    pub async fn while_stopped<T, E>(
        &self,
        install: impl FnOnce() -> std::result::Result<T, E>,
    ) -> std::result::Result<T, E> {
        // First, so that those who are waiting for the lock give up when they get it.
        self.is_updating.store(true, Ordering::SeqCst);
        {
            // A switch holds it until what it started is in `current`, and what it stopped is gone.
            let _switching = self.switching.lock().await;
            self.replace_local(Local::Stopped).await;
        }
        let result = install();
        if result.is_err() {
            self.is_updating.store(false, Ordering::SeqCst);
            // If this fails, the page finds out from the state.
            let _ = self.resume().await;
        }
        result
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
                    self.streams.stop_all(&switched());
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
        let target = self.current().target_if(expected)?;
        http::send(&self.http, &target, request).await
    }

    /// The same, for an answer that is passed on as it comes. A switch ends it.
    pub async fn stream(
        &self,
        expected: &str,
        id: String,
        request: ApiRequest,
        pass_on: impl Fn(StreamChunk) -> Result<()>,
    ) -> Result<()> {
        let (target, running) = {
            // Together, so that no switch gets in between and misses this one.
            let mut current = self.current();
            (current.target_if(expected)?, self.streams.start(id)?)
        };
        running.run(http::stream(&self.http, &target, request, pass_on)).await
    }

    pub fn cancel_stream(&self, id: &str) {
        self.streams.cancel(id);
    }

    pub async fn check_server(&self, address: &str) -> Result<ServerInfo> {
        http::check_server(&self.http, &Target::remote(address)?).await
    }

    /// The address of the server that is connected to.
    pub fn server_in_use(&self) -> Result<String> {
        let current = self.current();
        match (current.config.mode, &current.config.remote_url) {
            (Mode::Remote, Some(origin)) => Ok(origin.clone()),
            _ => Err(DesktopError::invalid("There is no server to open")),
        }
    }

    /// For when the app exits.
    pub fn stop(&self) {
        self.streams.stop_all(&switched());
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
        let previous = {
            let mut current = self.current();
            // It would wait for them before it stops. With a server in use, they come from the
            // one that was in use until now.
            self.streams.stop_all(&switched());
            std::mem::replace(&mut current.local, local)
        };
        let _ = spawn_blocking(move || drop(previous)).await;
    }

    fn current(&self) -> MutexGuard<'_, Current> {
        self.current.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

fn switched() -> DesktopError {
    DesktopError::new("target_changed", "The workbench was switched before this was done")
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
    use std::sync::atomic::AtomicUsize;
    use std::sync::mpsc::{channel, Receiver};
    use std::sync::Arc;
    use std::thread;
    use std::time::{Duration, Instant};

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

    /// A server that begins to answer and never gets to the end. Reports when it is hung up on.
    fn talkative_server() -> (String, Receiver<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let (sender, hung_up) = channel();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let (mut stream, sender) = (stream.unwrap(), sender.clone());
                thread::spawn(move || {
                    let _ = stream.read(&mut [0; 4096]);
                    let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nconnection: close\r\n\r\nhi\n");
                    while stream.read(&mut [0; 64]).is_ok_and(|count| count > 0) {}
                    let _ = sender.send(());
                });
            }
        });
        (address, hung_up)
    }

    /// Streams from `target` and does something else as soon as the first words are there.
    fn stream_until(
        state: &DesktopState,
        target: &str,
        id: &str,
        interrupt: impl FnOnce(),
    ) -> DesktopError {
        let (sender, chunks) = channel();
        thread::scope(|scope| {
            let stream = scope.spawn(move || {
                let pass_on = |chunk| {
                    let _ = sender.send(chunk);
                    Ok(())
                };
                block_on(state.stream(target, id.into(), request(), pass_on))
            });
            while chunks.recv().unwrap() != (StreamChunk::Data { text: "hi\n".into() }) {}
            interrupt();
            stream.join().unwrap().unwrap_err()
        })
    }

    const SOON: Duration = Duration::from_secs(5);

    #[test]
    fn a_stream_is_only_opened_to_the_target_it_was_meant_for() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        let (a, visits) = server();
        block_on(state.switch(remote(&a))).unwrap();
        for stale in ["http://192.168.1.20:8000", LOCAL_KEY, "", "null"] {
            let refused = state.stream(stale, "x".into(), request(), |_| panic!("it was sent"));
            assert_eq!(block_on(refused).unwrap_err().code, "target_changed");
        }
        assert_eq!(visits.load(Ordering::SeqCst), 0);
        block_on(state.stream(&a, "x".into(), request(), |_| Ok(()))).unwrap();
        assert_eq!(visits.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn cancelling_a_stream_hangs_up_on_the_server() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        let (address, hung_up) = talkative_server();
        block_on(state.switch(remote(&address))).unwrap();
        let error = stream_until(&state, &address, "a", || {
            state.cancel_stream("another");
            assert!(hung_up.recv_timeout(Duration::from_millis(100)).is_err());
            state.cancel_stream("a");
        });
        assert_eq!(error.code, "cancelled");
        hung_up.recv_timeout(SOON).expect("the connection was left open");
    }

    #[test]
    fn a_switch_ends_the_streams_of_the_workbench_before_it() {
        let folder = tempfile::tempdir().unwrap();
        let state = state(folder.path(), &recording());
        let (address, hung_up) = talkative_server();
        for next in [remote("https://rs3.example"), local(None)] {
            block_on(state.switch(remote(&address))).unwrap();
            let error = stream_until(&state, &address, "a", || {
                block_on(state.switch(next)).unwrap();
            });
            assert_eq!(error.code, "target_changed");
            hung_up.recv_timeout(SOON).expect("the connection was left open");
        }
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
            thread::sleep(Duration::from_millis(10));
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
            thread::sleep(Duration::from_millis(100));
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

    /// Runs `switch` in the background, until its script has written `line` to the log.
    fn meanwhile<'s>(
        scope: &'s thread::Scope<'s, '_>,
        state: &'s DesktopState,
        folder: &Path,
        to: Connection,
        line: &str,
    ) -> thread::ScopedJoinHandle<'s, Result<()>> {
        let switch = scope.spawn(move || block_on(state.switch(to)));
        let deadline = Instant::now() + Duration::from_secs(5);
        while log(folder).last().is_none_or(|last| last != line) {
            assert!(Instant::now() < deadline, "it never got to {line}");
            thread::sleep(Duration::from_millis(5));
        }
        switch
    }

    fn installs() -> std::result::Result<(), &'static str> {
        Ok(())
    }

    #[test]
    fn an_update_waits_for_a_workbench_that_is_starting_and_stops_it() {
        let folder = tempfile::tempdir().unwrap();
        let script = format!("echo starting >> log\nsleep 0.4\n{READY}\ncat\nsleep 0.2\necho gone >> log");
        let state = state(folder.path(), &script);
        thread::scope(|scope| {
            let switch = meanwhile(scope, &state, folder.path(), local(None), "starting");
            // This one is still waiting for its turn when the update comes.
            let waiting = scope.spawn(|| block_on(state.switch(local(Some("")))));
            thread::sleep(Duration::from_millis(50));
            block_on(state.while_stopped(|| {
                assert_eq!(log(folder.path()), ["starting", "gone"]);
                assert_eq!(state.view().local_status, "stopped");
                installs()
            }))
            .unwrap();
            switch.join().unwrap().unwrap();
            assert_eq!(waiting.join().unwrap().unwrap_err().code, "updating");
        });
        // Nor does anything start between then and the end of the app.
        for to in [local(None), local(Some("http://127.0.0.1:1/v1")), remote("https://rs3.example")] {
            assert_eq!(block_on(state.switch(to)).unwrap_err().code, "updating");
        }
        assert_eq!(block_on(state.resume()).unwrap_err().code, "updating");
        assert_eq!(block_on(state.request(LOCAL_KEY, request())).unwrap_err().code, "offline");
        state.stop();
        assert_eq!(log(folder.path()), ["starting", "gone"]);
    }

    #[test]
    fn an_update_waits_for_a_workbench_that_is_stopping() {
        let folder = tempfile::tempdir().unwrap();
        let script = format!("{READY}\ncat\necho stopping >> log\nsleep 0.4\necho gone >> log");
        let state = state(folder.path(), &script);
        block_on(state.resume()).unwrap();
        thread::scope(|scope| {
            let to = remote("https://rs3.example");
            let switch = meanwhile(scope, &state, folder.path(), to, "stopping");
            // The state says so already, though the process is still there.
            assert_eq!(state.view().local_status, "stopped");
            block_on(state.while_stopped(|| {
                assert_eq!(log(folder.path()), ["stopping", "gone"]);
                installs()
            }))
            .unwrap();
            switch.join().unwrap().unwrap();
        });
    }

    #[test]
    fn an_update_that_fails_puts_the_workbench_back() {
        let folder = tempfile::tempdir().unwrap();
        let script = format!("echo starting >> log\nsleep 0.3\n{READY}\ncat\nsleep 0.2\necho gone >> log");
        let state = state(folder.path(), &script);
        thread::scope(|scope| {
            let to = local(Some("http://127.0.0.1:9999/v1"));
            let switch = meanwhile(scope, &state, folder.path(), to, "starting");
            let failed = block_on(state.while_stopped(|| {
                assert_eq!(log(folder.path()), ["starting", "gone"]);
                Err::<(), _>("no room")
            }));
            assert_eq!(failed, Err("no room"));
            switch.join().unwrap().unwrap();
        });
        let view = state.view();
        assert_eq!((view.mode, view.local_status), (Mode::Local, "running"));
        assert_eq!(view.llm_base_url, "http://127.0.0.1:9999/v1", "the switch before it counts");
        block_on(state.switch(remote("https://rs3.example"))).unwrap();
        assert_eq!(log(folder.path()), ["starting", "gone", "starting", "gone"]);

        // With a server in use there is nothing to start again.
        block_on(state.while_stopped(|| Err::<(), _>("no room"))).unwrap_err();
        let view = state.view();
        assert_eq!((view.target.as_str(), view.local_status), ("https://rs3.example", "stopped"));
        assert_eq!(log(folder.path()).len(), 4);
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
