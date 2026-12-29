//! Replacing this program with a newer release of itself.
//!
//! The page can only ask whether there is one, and for that one to be installed. Where to look
//! and whose signature to accept are part of the build (`plugins.updater` in `tauri.conf.json`),
//! also of one made at home. Only releases need the private key, to sign them.

use std::ffi::OsStr;
use std::fmt::{Display, Formatter};
use std::path::Path;
use std::time::{Duration, Instant};

use reqwest::ClientBuilder;
use serde::Serialize;
use tauri::utils::config::BundleType;
use tauri::utils::platform::bundle_type;
use tauri::{AppHandle, Manager};
use tauri_plugin_updater::{Error, Update, UpdaterBuilder, UpdaterExt};

use crate::error::{DesktopError, Result};
use crate::state::DesktopState;

const CHECK_TIMEOUT: Duration = Duration::from_secs(20);
/// About a hundred megabytes, perhaps over a phone.
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(30 * 60);

#[derive(Debug, Default, PartialEq, Serialize)]
pub struct UpdateInfo {
    available: bool,
    current_version: String,
    latest_version: Option<String>,
    notes: Option<String>,
    /// Whether this build knows whose updates to trust.
    configured: bool,
    /// Whether this copy can replace itself.
    supported: bool,
    /// Why not, or why there is nothing to say about newer versions.
    reason: Option<String>,
}

/// Held while an update is being installed, of which there is one at a time, and for good once one
/// has been.
#[derive(Default)]
pub struct Installing(tauri::async_runtime::Mutex<()>);

/// How far an update has got, for the page to show. `UpdateProgress` in `desktop/bridge.ts`.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "stage", rename_all = "snake_case")]
pub enum UpdateProgress {
    Checking,
    /// In bytes. Not every server says how many there will be.
    Downloading { downloaded: u64, total: Option<u64> },
    /// The signature is checked first.
    Installing,
    Restarting,
}

/// The least time between two reports of a download, unless it got another percent further.
const REPORT_INTERVAL: Duration = Duration::from_millis(80);

/// Counts what has been downloaded, and says when that is worth telling. A package comes in
/// thousands of pieces, and hardly any of them can be seen on a progress bar.
#[derive(Default)]
struct Download {
    downloaded: u64,
    /// When it was last told, and at which percent, if that was known.
    told: Option<(Instant, Option<u64>)>,
}

impl Download {
    fn add(&mut self, length: usize, total: Option<u64>, now: Instant) -> Option<UpdateProgress> {
        let downloaded = self.downloaded.saturating_add(length as u64);
        self.downloaded = downloaded;
        let total = total.filter(|total| *total > 0);
        let percent = total.map(|total| (downloaded as f64 / total as f64 * 100.0) as u64);
        let is_complete = total.is_some_and(|total| downloaded >= total);
        let is_worth_it = is_complete
            || self.told.is_none_or(|(at, before)| {
                percent > before || now.saturating_duration_since(at) >= REPORT_INTERVAL
            });
        is_worth_it.then(|| {
            self.told = Some((now, percent));
            UpdateProgress::Downloading { downloaded, total }
        })
    }
}

pub async fn check(app: &AppHandle) -> Result<UpdateInfo> {
    let mut info = UpdateInfo {
        current_version: app.package_info().version.to_string(),
        configured: is_configured(app),
        ..UpdateInfo::default()
    };
    let obstacle = obstacle();
    info.supported = obstacle.is_none();
    info.reason = obstacle.map(str::to_owned);
    if !info.configured {
        info.reason = Some("Updater signing key not configured in this local build".into());
        return Ok(info);
    }
    match find(app.updater_builder()).await {
        // Also for a copy that can't install it: it's still good to know.
        Ok(Some(update)) => {
            info.available = true;
            info.latest_version = Some(update.version);
            info.notes = update.body;
        }
        Ok(None) => {}
        Err(FindError::Updater(Error::ReleaseNotFound)) => {
            info.reason.get_or_insert("No release has been published yet".into());
        }
        // A release can be of fewer systems than there are copies on.
        Err(FindError::Updater(Error::TargetNotFound(_) | Error::TargetsNotFound(_))) => {
            info.reason.get_or_insert("The newest release isn't for this system".into());
        }
        Err(error) => return Err(failed("check for updates", error)),
    }
    Ok(info)
}

/// Looks for the newest release again, so the page has no say in what is installed. Returns once
/// the app is about to restart. On Windows the installer ends and restarts it instead.
///
/// `tell` is given each step as it is taken, and can't hold any of them up.
pub async fn install(app: &AppHandle, tell: impl Fn(UpdateProgress)) -> Result<()> {
    if !is_configured(app) {
        return Err(DesktopError::new("not_supported", "This build can't check for updates"));
    }
    if let Some(reason) = obstacle() {
        return Err(DesktopError::new("not_supported", reason));
    }
    let installing = app.state::<Installing>();
    let Ok(installing) = installing.0.try_lock() else {
        return Err(DesktopError::new("busy", "The update is already being installed"));
    };
    tell(UpdateProgress::Checking);
    let update = find(app.updater_builder())
        .await
        .map_err(|error| failed("get the update", error))?
        .ok_or_else(|| DesktopError::new("up_to_date", "This is the newest version"))?;
    let package = download(update.clone(), &tell)
        .await
        .map_err(|error| failed("download the update", error))?;
    // Only now that there is something to install. The signature is checked again there.
    app.state::<DesktopState>()
        .while_stopped(|| update.install(package).inspect_err(|_| show_windows(app)))
        .await
        .map_err(|error| failed("install the update", error))?;
    std::mem::forget(installing); // there won't be a next time
    tell(UpdateProgress::Restarting);
    app.request_restart();
    Ok(())
}

/// On Windows they are hidden to make way for the installer, before it is known whether that can
/// be started.
fn show_windows(app: &AppHandle) {
    for window in app.webview_windows().values() {
        let _ = window.show();
    }
}

#[derive(Debug)]
enum FindError {
    Updater(Error),
    /// Where the release says that its package is.
    NotHttps(String),
}

impl Display for FindError {
    fn fmt(&self, f: &mut Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Updater(error) => error.fmt(f),
            Self::NotHttps(url) => write!(f, "the release's package isn't on HTTPS: {url}"),
        }
    }
}

/// The newest release, if it is newer than this one and all of the way to it is encrypted.
async fn find(updater: UpdaterBuilder) -> std::result::Result<Option<Update>, FindError> {
    let updater = updater.timeout(CHECK_TIMEOUT).configure_client(https_only);
    let update = updater.build().map_err(FindError::Updater)?;
    let update = update.check().await.map_err(FindError::Updater)?;
    // The updater itself only logs a warning about this.
    match update {
        Some(update) if update.download_url.scheme() != "https" => {
            Err(FindError::NotHttps(update.download_url.into()))
        }
        update => Ok(update),
    }
}

/// Checks the signature too. It uses the client that `find` set up.
async fn download(
    mut update: Update,
    tell: impl Fn(UpdateProgress),
) -> tauri_plugin_updater::Result<Vec<u8>> {
    update.timeout = Some(DOWNLOAD_TIMEOUT);
    let mut so_far = Download::default();
    let on_chunk = |length, total| {
        if let Some(progress) = so_far.add(length, total, Instant::now()) {
            tell(progress);
        }
    };
    update.download(on_chunk, || tell(UpdateProgress::Installing)).await
}

/// For the release's description and its package, and for wherever either of them redirects to.
/// It holds whatever the configuration allows.
fn https_only(client: ClientBuilder) -> ClientBuilder {
    #[cfg(test)]
    let client = tests::trust_the_test_server(client);
    client.https_only(true)
}

fn is_configured(app: &AppHandle) -> bool {
    let updater = app.config().plugins.0.get("updater");
    let key = updater.and_then(|updater| updater.get("pubkey")).and_then(|key| key.as_str());
    key.is_some_and(|key| !key.trim().is_empty())
}

/// What keeps this copy from replacing itself, if anything does.
fn obstacle() -> Option<&'static str> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    let is_appimage = is_appimage(
        std::env::var_os("APPIMAGE").as_deref(),
        std::env::var_os("APPDIR").as_deref(),
        std::env::current_exe().ok().as_deref(),
    );
    if is_appimage {
        return None;
    }
    Some(match bundle_type() {
        Some(BundleType::Rpm) => {
            "Installed via RPM; get newer ones from github.com/braden-dev/rs3-workbench/releases, \
             or switch to the AppImage for in-place updates"
        }
        _ => "Only the AppImage can update itself on Linux",
    })
}

/// Whether this process is what an AppImage unpacked, and not just one started from it. Programs
/// inherit these variables: with `APPIMAGE` alone, an installed copy that was opened from another
/// app's AppImage would overwrite that one.
fn is_appimage(appimage: Option<&OsStr>, appdir: Option<&OsStr>, program: Option<&Path>) -> bool {
    let (Some(appimage), Some(appdir), Some(program)) = (appimage, appdir, program) else {
        return false;
    };
    let appdir = Path::new(appdir);
    let is_unpacked_there = appdir.is_absolute() && appdir != Path::new("/");
    is_unpacked_there && program.starts_with(appdir) && Path::new(appimage).is_file()
}

fn failed(what: &str, error: impl Display) -> DesktopError {
    DesktopError::new("update_failed", format!("Can't {what}: {error}"))
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;
    use std::collections::HashMap;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, LazyLock};
    use std::thread;

    use base64::prelude::{Engine, BASE64_STANDARD};
    use minisign_verify::PublicKey;
    use reqwest::Certificate;
    use rustls::pki_types::{PrivateKeyDer, PrivatePkcs8KeyDer};
    use rustls::{ServerConfig, ServerConnection, StreamOwned};
    use serde_json::{json, Value};
    use tauri::async_runtime::block_on;
    use tauri::test::{mock_builder, MockRuntime};
    use tauri::App;

    use super::*;

    /// Of a key pair that was thrown away, and what it made of `PACKAGE` for version 99.0.0.
    const PUBLIC_KEY: &str =
        "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDI4MEIxMjgzREI5QjE1QzIKUldUQ0ZadmJneElMS08vZ1Z1ckZHVCs1WnM5RHBJNTBMeXc0YUFhbXJmNE5SQW1uZFlpWDlCbVMK";
    const SIGNATURE: &str =
        "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVUQ0ZadmJneElMS0RPT2JzWHM4TmhrRDdFUnVQOUY2V3NWQUhuSnRaWTc2bHRRYnRJRVVmV3RyU05PY1VFcUhkeHh4VlByZHFwZ1I5N0tXeVgrSm1jOTg1K0VocFVaL1FjPQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxNzk4NDc3MTU3CWZpbGU6cGF5bG9hZAl2ZXJzaW9uOjk5LjAuMAptTjlHMUtZYjBtc1I5a2ovRHpQR3hmdXFOT0ZPRWZRL1FxK3IyS01Pamc0R1phczNMbGt0anQvYVFseG1tWnpWSWs1eHRwaXlkZTVlZnptbjdpY1pEQT09Cg==";
    const PACKAGE: &str = "the package";

    static CERTIFICATE: LazyLock<rcgen::CertifiedKey<rcgen::KeyPair>> =
        LazyLock::new(|| rcgen::generate_simple_self_signed(["localhost".into()]).unwrap());

    /// So that what is refused below isn't refused for its certificate.
    pub fn trust_the_test_server(client: ClientBuilder) -> ClientBuilder {
        client.add_root_certificate(Certificate::from_der(CERTIFICATE.cert.der()).unwrap())
    }

    /// What to answer, by path: a body, or the address to redirect to.
    type Pages = HashMap<&'static str, std::result::Result<String, String>>;

    struct Server {
        origin: String,
        visits: Arc<AtomicUsize>,
    }

    impl Server {
        /// `pages` gets the server's own origin.
        fn start(is_https: bool, pages: impl FnOnce(&str) -> Pages) -> Self {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let scheme = if is_https { "https" } else { "http" };
            let port = listener.local_addr().unwrap().port();
            let origin = format!("{scheme}://localhost:{port}");
            let (pages, visits) = (pages(&origin), Arc::new(AtomicUsize::new(0)));
            let counter = visits.clone();
            thread::spawn(move || {
                for stream in listener.incoming() {
                    let stream = stream.unwrap();
                    counter.fetch_add(1, Ordering::SeqCst);
                    if is_https {
                        let tls = ServerConnection::new(tls_config()).unwrap();
                        answer(StreamOwned::new(tls, stream), &pages);
                    } else {
                        answer(stream, &pages);
                    }
                }
            });
            Self { origin, visits }
        }

        fn visits(&self) -> usize {
            self.visits.load(Ordering::SeqCst)
        }
    }

    fn tls_config() -> Arc<ServerConfig> {
        let key = PrivatePkcs8KeyDer::from(CERTIFICATE.signing_key.serialize_der());
        let provider = Arc::new(rustls::crypto::aws_lc_rs::default_provider());
        let config = ServerConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .unwrap()
            .with_no_client_auth()
            .with_single_cert(vec![CERTIFICATE.cert.der().clone()], PrivateKeyDer::from(key));
        Arc::new(config.unwrap())
    }

    fn answer(mut stream: impl Read + Write, pages: &Pages) {
        let mut request = [0; 4096];
        let length = stream.read(&mut request).unwrap_or(0);
        let request = String::from_utf8_lossy(&request[..length]);
        let (status, extra, body) = match pages.get(request.split(' ').nth(1).unwrap_or("")) {
            Some(Ok(body)) => ("200 OK", String::new(), body.as_str()),
            Some(Err(to)) => ("302 Found", format!("location: {to}\r\n"), ""),
            None => ("404 Not Found", String::new(), ""),
        };
        let length = body.len();
        let _ = write!(
            stream,
            "HTTP/1.1 {status}\r\n{extra}content-length: {length}\r\nconnection: close\r\n\r\n{body}"
        );
        let _ = stream.flush();
    }

    fn release(package: &str) -> String {
        let platform = json!({ "url": package, "signature": SIGNATURE });
        json!({ "version": "99.0.0", "platforms": { "test": platform } }).to_string()
    }

    /// Nothing listens to it: it is only there to be the wrong place to go.
    fn plain() -> Server {
        Server::start(false, |origin| {
            let package = format!("{origin}/package");
            HashMap::from([
                ("/latest.json", Ok(release(&package))),
                ("/package", Ok(PACKAGE.into())),
            ])
        })
    }

    fn app() -> App<MockRuntime> {
        mock_builder()
            .plugin(tauri_plugin_updater::Builder::new().build())
            .build(tauri::generate_context!(test = true))
            .unwrap()
    }

    /// Looks for an update at an address, with nothing else different from the real thing.
    fn find_at(address: &str) -> std::result::Result<Option<Update>, FindError> {
        let app = app();
        let updater = app
            .updater_builder()
            .pubkey(PUBLIC_KEY)
            .target("test")
            .no_proxy()
            .endpoints(vec![address.parse().unwrap()])
            .unwrap();
        block_on(find(updater))
    }

    #[test]
    fn an_update_is_found_and_downloaded_over_https_redirects_and_all() {
        let server = Server::start(true, |origin| {
            HashMap::from([
                ("/latest.json", Err(format!("{origin}/v99/latest.json"))),
                ("/v99/latest.json", Ok(release(&format!("{origin}/package")))),
                ("/package", Err(format!("{origin}/elsewhere"))),
                ("/elsewhere", Ok(PACKAGE.into())),
            ])
        });
        let update = find_at(&format!("{}/latest.json", server.origin)).unwrap().unwrap();
        assert_eq!(update.version, "99.0.0");
        let told = RefCell::new(Vec::new());
        let package = block_on(download(update, |step| told.borrow_mut().push(step))).unwrap();
        assert_eq!(package, PACKAGE.as_bytes());
        let told = told.into_inner();
        let size = PACKAGE.len() as u64;
        let all = UpdateProgress::Downloading { downloaded: size, total: Some(size) };
        assert_eq!(told[told.len() - 2..], [all, UpdateProgress::Installing]);
        assert_eq!(server.visits(), 4);
    }

    #[test]
    fn a_package_that_is_not_on_https_is_not_offered() {
        let plain = plain();
        let package = format!("{}/package", plain.origin);
        let server = Server::start(true, |_| HashMap::from([("/latest.json", Ok(release(&package)))]));
        let error = find_at(&format!("{}/latest.json", server.origin)).err().unwrap();
        assert!(matches!(&error, FindError::NotHttps(url) if *url == package), "{error}");
        assert_eq!((server.visits(), plain.visits()), (1, 0));
    }

    #[test]
    fn neither_a_release_nor_its_package_is_fetched_from_where_https_does_not_reach() {
        let plain = plain();
        let server = Server::start(true, |origin| {
            HashMap::from([
                ("/downgraded.json", Err(format!("{}/latest.json", plain.origin))),
                ("/latest.json", Ok(release(&format!("{origin}/package")))),
                ("/package", Err(format!("{}/package", plain.origin))),
            ])
        });
        let error = find_at(&format!("{}/downgraded.json", server.origin)).err().unwrap();
        assert!(matches!(error, FindError::Updater(Error::Reqwest(_))), "{error}");

        let update = find_at(&format!("{}/latest.json", server.origin)).unwrap().unwrap();
        let never = |step| panic!("{step:?}, of nothing");
        let error = block_on(download(update.clone(), never)).unwrap_err();
        assert!(matches!(error, Error::Reqwest(_)), "{error}");
        // Not even if it had been let through until here.
        let mut update = update;
        update.download_url = format!("{}/package", plain.origin).parse().unwrap();
        assert!(matches!(block_on(download(update, never)).unwrap_err(), Error::Reqwest(_)));
        assert_eq!((server.visits(), plain.visits()), (3, 0));
    }

    /// What is told of pieces that come at these times, in milliseconds: how much there is by then.
    fn told(total: Option<u64>, pieces: impl IntoIterator<Item = (u64, usize)>) -> Vec<u64> {
        let (start, mut so_far) = (Instant::now(), Download::default());
        let told = pieces.into_iter().filter_map(|(at, length)| {
            match so_far.add(length, total, start + Duration::from_millis(at))? {
                UpdateProgress::Downloading { downloaded, total: known } => {
                    assert_eq!(known, total.filter(|total| *total > 0));
                    Some(downloaded)
                }
                other => panic!("{other:?}"),
            }
        });
        told.collect()
    }

    #[test]
    fn a_fast_download_is_told_once_for_each_percent() {
        let all = told(Some(1_000_000), (0..10_000).map(|_| (0, 100)));
        // The very first piece, and then from 1 % to 100 %.
        assert_eq!(all.len(), 101);
        assert_eq!(all[..3], [100, 10_000, 20_000]);
        assert_eq!(all.last(), Some(&1_000_000));
    }

    #[test]
    fn a_slow_download_is_told_by_the_clock() {
        let pieces = [(0, 1), (79, 1), (80, 1), (100, 1), (159, 1), (160, 1), (900, 1)];
        for total in [Some(1_000_000), None, Some(0)] {
            assert_eq!(told(total, pieces), [1, 3, 6, 7], "{total:?}");
        }
    }

    #[test]
    fn the_end_of_a_download_is_always_told() {
        // Neither a percent nor a moment after the one before it.
        assert_eq!(told(Some(1000), [(0, 995), (1, 2), (2, 3)]), [995, 1000]);
        assert_eq!(told(Some(10), [(0, 10)]), [10]);
        assert_eq!(told(Some(10), [(0, 10), (0, 5)]), [10, 15], "more than was announced");
        // There is no telling that it was the last one here. That it is being installed says so.
        assert_eq!(told(None, [(0, 995), (1, 5)]), [995]);
    }

    /// `desktop/bridge.ts` has these names too.
    #[test]
    fn progress_is_sent_as_the_page_expects_it() {
        let steps = [
            UpdateProgress::Checking,
            UpdateProgress::Downloading { downloaded: 5, total: Some(10) },
            UpdateProgress::Downloading { downloaded: 5, total: None },
            UpdateProgress::Installing,
            UpdateProgress::Restarting,
        ];
        let expected = json!([
            { "stage": "checking" },
            { "stage": "downloading", "downloaded": 5, "total": 10 },
            { "stage": "downloading", "downloaded": 5, "total": null },
            { "stage": "installing" },
            { "stage": "restarting" },
        ]);
        assert_eq!(json!(steps), expected);
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn only_a_running_appimage_replaces_itself() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("RS3 Workbench.AppImage");
        std::fs::write(&file, "").unwrap();
        let (image, mount) = (Some(file.as_os_str()), Some(OsStr::new("/tmp/.mount_RS3abc")));
        let inside = Some(Path::new("/tmp/.mount_RS3abc/usr/bin/rs3-workbench-desktop"));
        assert!(is_appimage(image, mount, inside));

        let installed = Some(Path::new("/usr/bin/rs3-workbench-desktop"));
        let other = Some(Path::new("/tmp/.mount_RS3abcdef/usr/bin/other"));
        assert!(!is_appimage(None, None, installed));
        assert!(!is_appimage(image, mount, installed), "started from another app's AppImage");
        assert!(!is_appimage(image, mount, other));
        assert!(!is_appimage(image, None, inside));
        assert!(!is_appimage(None, mount, inside));
        assert!(!is_appimage(image, Some(OsStr::new("/")), installed));
        assert!(!is_appimage(image, Some(OsStr::new("")), installed));
        let gone = Some(OsStr::new("/nowhere/RS3.AppImage"));
        assert!(!is_appimage(gone, mount, inside));
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn a_copy_that_is_not_an_appimage_says_why_it_can_not() {
        assert!(obstacle().unwrap().contains("AppImage"));
    }

    #[test]
    fn a_release_for_other_systems_only_is_told_apart_from_a_failure() {
        let server = Server::start(true, |origin| {
            let release = release(&format!("{origin}/package")).replace("\"test\"", "\"other\"");
            HashMap::from([("/latest.json", Ok(release))])
        });
        let error = find_at(&format!("{}/latest.json", server.origin)).err().unwrap();
        assert!(matches!(error, FindError::Updater(Error::TargetNotFound(_))), "{error}");
    }

    /// They know the public key, to look for releases. Nothing about them needs the private one.
    #[test]
    fn builds_made_at_home_need_no_key() {
        let config: Value = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let updater = &config["plugins"]["updater"];
        let key = BASE64_STANDARD.decode(updater["pubkey"].as_str().unwrap()).unwrap();
        PublicKey::decode(std::str::from_utf8(&key).unwrap()).unwrap();
        assert_ne!(updater["pubkey"], PUBLIC_KEY, "the one that was thrown away");
        assert_eq!(config["bundle"]["createUpdaterArtifacts"], false);
        // Or else an old release could be passed off as a new one: only packages are signed.
        assert_eq!(updater["requireSignedVersion"], true);
        let is_loosened = |name: &String| name.to_lowercase().contains("dangerous");
        assert!(!updater.as_object().unwrap().keys().any(is_loosened));
        // Of the newest release that is published, and neither a draft nor a pre-release.
        let latest =
            "https://github.com/braden-dev/rs3-workbench/releases/latest/download/latest.json";
        assert_eq!(updater["endpoints"], json!([latest]));
        serde_json::from_value::<tauri_plugin_updater::Config>(updater.clone()).unwrap();
    }
}
