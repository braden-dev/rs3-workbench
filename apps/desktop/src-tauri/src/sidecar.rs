//! The local workbench: the frozen API (`apps/api`), run as a child process.
//!
//! The contract with it is described in `apps/api/rs3_workbench/sidecar.py`: it answers with one
//! JSON line on stdout once it is ready, and shuts down cleanly when its stdin closes. We hold the
//! only other end of that pipe, so it ends with us even if we crash.

use std::fs::{self, File};
use std::io::{self, BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::error::{DesktopError, Result};
use crate::target::Target;

/// The first start unpacks the program, and a virus scanner may want to read all of it.
const START_TIMEOUT: Duration = Duration::from_secs(60);
/// It gives running requests 5 seconds, then closes its databases.
const STOP_TIMEOUT: Duration = Duration::from_secs(10);

/// What to run, and where it keeps its things.
#[derive(Clone, Debug)]
pub struct Launch {
    pub program: PathBuf,
    pub data_dir: PathBuf,
    pub log_file: PathBuf,
}

/// A running local workbench. Dropping it stops it, and waits until it has.
#[derive(Debug)]
pub struct Sidecar {
    child: Child,
    port: u16,
    pub llm_base_url: String,
}

#[derive(Deserialize)]
struct Answer {
    rs3wb_ready: bool,
    port: Option<u16>,
    error: Option<String>,
}

impl Sidecar {
    /// Blocks until it answers requests.
    pub fn start(launch: &Launch, llm_base_url: &str) -> Result<Self> {
        Self::start_within(launch, llm_base_url, START_TIMEOUT)
    }

    fn start_within(launch: &Launch, llm_base_url: &str, timeout: Duration) -> Result<Self> {
        let child = spawn(launch, llm_base_url).map_err(|error| {
            failed(format!("The local workbench can't be started: {error}"))
        })?;
        // From here on, any way out stops the process.
        let mut sidecar = Self { child, port: 0, llm_base_url: llm_base_url.to_owned() };
        let stdout = sidecar.child.stdout.take().expect("stdout is piped");
        let (sender, line) = mpsc::channel();
        thread::spawn(move || {
            let mut stdout = BufReader::new(stdout);
            let mut line = String::new();
            let _ = stdout.read_line(&mut line);
            let _ = sender.send(line);
            // Nothing more is expected. But if nobody read it, a full pipe would block the process.
            let _ = io::copy(&mut stdout, &mut io::sink());
        });
        let log = launch.log_file.display();
        let line = line.recv_timeout(timeout).map_err(|_| {
            failed(format!("The local workbench didn't start in time. Its log is {log}"))
        })?;
        match serde_json::from_str(&line) {
            Ok(Answer { rs3wb_ready: true, port: Some(port), .. }) if port != 0 => {
                sidecar.port = port;
                Ok(sidecar)
            }
            Ok(Answer { error: Some(error), .. }) => {
                Err(failed(format!("The local workbench can't start: {error}")))
            }
            _ => Err(failed(format!("The local workbench stopped while starting. Its log is {log}"))),
        }
    }

    pub fn target(&self) -> Target {
        Target::local(self.port)
    }

    pub fn is_running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        drop(self.child.stdin.take()); // the request to shut down
        let deadline = Instant::now() + STOP_TIMEOUT;
        while self.is_running() {
            if Instant::now() >= deadline {
                eprintln!("The local workbench didn't stop when asked; killing it");
                kill_tree(&mut self.child);
                let _ = self.child.wait();
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
    }
}

fn failed(message: String) -> DesktopError {
    DesktopError::new("local_failed", message)
}

fn spawn(launch: &Launch, llm_base_url: &str) -> io::Result<Child> {
    fs::create_dir_all(&launch.data_dir)?;
    if let Some(folder) = launch.log_file.parent() {
        fs::create_dir_all(folder)?;
    }
    let mut command = Command::new(&launch.program);
    // Settings meant for a workbench server on this machine, such as who may sign in to it, are
    // not for this one. Its own can go in a .env file in the data folder, where it starts.
    for (name, _) in std::env::vars_os() {
        if name.to_string_lossy().starts_with("RS3WB_") {
            command.env_remove(name);
        }
    }
    command
        .current_dir(&launch.data_dir)
        .env("RS3WB_SIDECAR_MODE", "1")
        .env("RS3WB_MODE", "local")
        .env("RS3WB_HOST", "127.0.0.1")
        .env("RS3WB_PORT", "0")
        .env("RS3WB_DATA_DIR", &launch.data_dir)
        // Not LLM_BASE_URL: that says whose key LLM_API_KEY is, and this may be another server.
        // Both are always set, so that nothing in the .env file can speak for the app.
        .env("RS3WB_DESKTOP_LLM_URL", llm_base_url)
        .env("RS3WB_DESKTOP_LLM_DISABLED", if llm_base_url.is_empty() { "1" } else { "0" })
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(File::create(&launch.log_file)?);
    isolate(&mut command);
    command.spawn()
}

/// The program next to ours, where the bundler puts it.
pub fn bundled_program() -> io::Result<PathBuf> {
    let ours = std::env::current_exe()?;
    let name = format!("rs3-workbench-api{}", std::env::consts::EXE_SUFFIX);
    Ok(ours.parent().unwrap_or(Path::new("")).join(name))
}

// A one-file program unpacks itself and runs the real one as its own child. Killing only the
// first would leave the second, so these deal with both.

#[cfg(unix)]
fn isolate(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    command.process_group(0);
}

#[cfg(unix)]
fn kill_tree(child: &mut Child) {
    // SAFETY: kill() has no memory effects. The process hasn't been waited for, so its id, which
    // is also its group's, can't have been reused.
    unsafe { libc::kill(-(child.id() as libc::pid_t), libc::SIGKILL) };
}

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
fn isolate(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    command.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(windows)]
fn kill_tree(child: &mut Child) {
    use std::os::windows::process::CommandExt;
    let _ = Command::new("taskkill")
        .args(["/T", "/F", "/PID", &child.id().to_string()])
        .creation_flags(CREATE_NO_WINDOW)
        .status();
    let _ = child.kill();
}

/// Programs that behave like the sidecar, or fail to, for tests here and in `state`.
#[cfg(all(test, unix))]
pub mod fake {
    use std::os::unix::fs::PermissionsExt;

    use super::*;

    pub const READY: &str = r#"echo '{"rs3wb_ready": true, "port": 40123}'"#;

    /// A shell script to launch, in `folder`. It can write to `$RS3WB_DATA_DIR`.
    pub fn launch(folder: &Path, script: &str) -> Launch {
        let program = folder.join("sidecar.sh");
        // Written elsewhere and moved, so that no concurrent fork holds it open for writing.
        let draft = folder.join("sidecar.sh.new");
        fs::write(&draft, format!("#!/bin/sh\n{script}\n")).unwrap();
        fs::set_permissions(&draft, fs::Permissions::from_mode(0o755)).unwrap();
        fs::rename(&draft, &program).unwrap();
        Launch { program, data_dir: folder.join("data"), log_file: folder.join("logs/sidecar.log") }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::fake::{launch, READY};
    use super::*;

    fn exists(pid: u32) -> bool {
        // SAFETY: signal 0 only asks whether the process exists.
        unsafe { libc::kill(pid as libc::pid_t, 0) == 0 }
    }

    #[test]
    fn starts_and_is_stopped_by_closing_its_stdin() {
        let folder = tempfile::tempdir().unwrap();
        let script = format!(
            "echo \"$RS3WB_SIDECAR_MODE $RS3WB_HOST $RS3WB_PORT $PWD\" > env\n\
             echo \"$RS3WB_DESKTOP_LLM_DISABLED $RS3WB_DESKTOP_LLM_URL ${{LLM_BASE_URL-unset}}\" > model\n\
             {READY}\ncat\necho clean > stopped"
        );
        let launch = launch(folder.path(), &script);
        let mut sidecar = Sidecar::start(&launch, "http://127.0.0.1:8888/v1").unwrap();
        assert_eq!(sidecar.target().origin(), "http://127.0.0.1:40123");
        assert!(sidecar.is_running());
        assert_eq!(
            fs::read_to_string(launch.data_dir.join("env")).unwrap().trim(),
            format!("1 127.0.0.1 0 {}", launch.data_dir.display())
        );
        // LLM_BASE_URL is not the app's to set: it says whose key LLM_API_KEY is.
        let inherited = std::env::var("LLM_BASE_URL").unwrap_or("unset".into());
        assert_eq!(
            fs::read_to_string(launch.data_dir.join("model")).unwrap().trim(),
            format!("0 http://127.0.0.1:8888/v1 {inherited}")
        );
        let started = Instant::now();
        drop(sidecar);
        assert!(started.elapsed() < STOP_TIMEOUT, "it had to be killed");
        assert_eq!(fs::read_to_string(launch.data_dir.join("stopped")).unwrap(), "clean\n");
    }

    #[test]
    fn says_why_it_could_not_start() {
        let folder = tempfile::tempdir().unwrap();
        for (script, reason) in [
            (r#"echo '{"rs3wb_ready": false, "error": "already open"}'; exit 1"#, "already open"),
            ("echo oops >&2; exit 1", "sidecar.log"),
            ("echo INFO not json; cat", "sidecar.log"),
            (r#"echo '{"rs3wb_ready": true}'; cat"#, "sidecar.log"),
            (r#"echo '{"rs3wb_ready": true, "port": 0}'; cat"#, "sidecar.log"),
            ("cat", "in time"),
        ] {
            let launch = launch(folder.path(), script);
            let error =
                Sidecar::start_within(&launch, "", Duration::from_millis(300)).unwrap_err();
            assert_eq!(error.code, "local_failed");
            assert!(error.message.contains(reason), "{script}: {}", error.message);
        }
        let missing = Launch { program: "/nonexistent".into(), ..launch(folder.path(), "") };
        assert!(Sidecar::start(&missing, "").is_err());
    }

    #[test]
    fn killing_it_also_kills_what_it_unpacked() {
        let folder = tempfile::tempdir().unwrap();
        // Like a one-file program: the real one is a child, and neither listens to us.
        let script = format!("sleep 60 & echo $! > child\n{READY}\nwait");
        let launch = launch(folder.path(), &script);
        let mut sidecar = Sidecar::start(&launch, "").unwrap();
        let child = fs::read_to_string(launch.data_dir.join("child")).unwrap();
        let child = child.trim().parse().unwrap();
        assert!(exists(child));
        kill_tree(&mut sidecar.child);
        drop(sidecar);
        let deadline = Instant::now() + Duration::from_secs(5);
        while exists(child) {
            assert!(Instant::now() < deadline, "the child was left running");
            thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn notices_that_it_died() {
        let folder = tempfile::tempdir().unwrap();
        let mut sidecar =
            Sidecar::start(&launch(folder.path(), &format!("{READY}\nexit 3")), "").unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while sidecar.is_running() {
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(20));
        }
    }
}
