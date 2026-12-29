//! Sending the page's API requests to the target, and nowhere else.

use std::collections::HashMap;
use std::error::Error;
use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderName, HeaderValue, ACCEPT, AUTHORIZATION, CONTENT_TYPE};
use reqwest::{Client, Method, Response, StatusCode};
use serde::{Deserialize, Serialize};
use tokio::time::timeout;

use crate::error::{DesktopError, Result};
use crate::target::Target;

/// The only request headers that are passed on. Leaving out Origin makes us what we are to the
/// server, a program and not a web page. Leaving out the rest (X-Forwarded-*, Host, identity
/// headers) means that a compromised page can't pose as a sign-in proxy.
const PASSED_ON: [HeaderName; 3] = [AUTHORIZATION, CONTENT_TYPE, ACCEPT];
const METHODS: [Method; 5] =
    [Method::GET, Method::POST, Method::PUT, Method::PATCH, Method::DELETE];

const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
/// A slow model gets 90 seconds from the server, and a wiki check fetches a page a second.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(300);
/// How long a stream may be silent. The server gives a sign of life every 10 seconds.
const IDLE_TIMEOUT: Duration = Duration::from_secs(45);
const HEALTH_TIMEOUT: Duration = Duration::from_secs(8);
const MAX_REQUEST_BYTES: usize = 4 * 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 32 * 1024 * 1024;
const MAX_STREAM_BYTES: usize = 8 * 1024 * 1024;
const MAX_HEALTH_BYTES: usize = 64 * 1024;

pub struct ApiRequest {
    pub method: String,
    pub path_and_query: String,
    pub headers: HashMap<String, String>,
    pub body: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct ApiResponse {
    status: u16,
    content_type: Option<String>,
    body: String,
}

/// A piece of an answer that is passed on as it comes, in this order.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum StreamChunk {
    Head { status: u16, content_type: Option<String> },
    /// Whole lines, except perhaps for the last.
    Data { text: String },
    /// The page hears of the command's own end by another way, which can be quicker than this one.
    End,
}

/// What `/api/health` answers. All of it is required, to tell a workbench from anything else.
#[derive(Debug, Deserialize)]
struct Health {
    status: String,
    version: String,
    #[serde(rename = "mode")]
    _mode: String,
    #[serde(rename = "has_knowledge")]
    _has_knowledge: bool,
}

#[derive(Debug, Serialize)]
pub struct ServerInfo {
    pub url: String,
    pub version: String,
}

pub fn client() -> Client {
    Client::builder()
        .user_agent(concat!("rs3-workbench-desktop/", env!("CARGO_PKG_VERSION")))
        // Redirects are never followed: they could carry a token or a write to another server.
        .redirect(reqwest::redirect::Policy::none())
        // The target is contacted directly, whatever HTTP_PROXY says.
        .no_proxy()
        .connect_timeout(CONNECT_TIMEOUT)
        .timeout(REQUEST_TIMEOUT)
        .build()
        .expect("the HTTP client's settings are constant")
}

pub async fn send(client: &Client, target: &Target, request: ApiRequest) -> Result<ApiResponse> {
    let response = open(client, target, request).await?;
    let (status, content_type) = (response.status().as_u16(), content_type(&response));
    let body = read(response, MAX_RESPONSE_BYTES).await?;
    Ok(ApiResponse { status, content_type, body: String::from_utf8_lossy(&body).into_owned() })
}

/// Hands on the answer as it comes, whatever its status is. Dropping this closes the connection.
pub async fn stream(
    client: &Client,
    target: &Target,
    request: ApiRequest,
    pass_on: impl Fn(StreamChunk) -> Result<()>,
) -> Result<()> {
    stream_within(client, target, request, pass_on, IDLE_TIMEOUT).await
}

async fn stream_within(
    client: &Client,
    target: &Target,
    request: ApiRequest,
    pass_on: impl Fn(StreamChunk) -> Result<()>,
    idle: Duration,
) -> Result<()> {
    let silent = |_| DesktopError::new("timeout", "The workbench server stopped answering");
    let mut response = timeout(idle, open(client, target, request)).await.map_err(silent)??;
    pass_on(StreamChunk::Head {
        status: response.status().as_u16(),
        content_type: content_type(&response),
    })?;
    let mut total = 0;
    // What came after the last line break. A character can be cut in two there, but not before.
    let mut rest = Vec::new();
    while let Some(chunk) =
        timeout(idle, response.chunk()).await.map_err(silent)?.map_err(unreachable)?
    {
        total += chunk.len();
        if total > MAX_STREAM_BYTES {
            return Err(too_large());
        }
        rest.extend_from_slice(&chunk);
        if let Some(position) = rest.iter().rposition(|byte| *byte == b'\n') {
            let lines: Vec<u8> = rest.drain(..=position).collect();
            pass_on(StreamChunk::Data { text: String::from_utf8_lossy(&lines).into_owned() })?;
        }
    }
    if !rest.is_empty() {
        pass_on(StreamChunk::Data { text: String::from_utf8_lossy(&rest).into_owned() })?;
    }
    pass_on(StreamChunk::End)
}

/// Sends a request to the target, if it is one that the page may make. All of them go through here.
async fn open(client: &Client, target: &Target, request: ApiRequest) -> Result<Response> {
    let url = target.api_url(&request.path_and_query)?;
    let method = METHODS
        .into_iter()
        .find(|method| method.as_str() == request.method)
        .ok_or_else(|| DesktopError::invalid("That method is not allowed"))?;
    let mut outgoing = client.request(method, url).headers(passed_on(&request.headers)?);
    if let Some(body) = request.body {
        if body.len() > MAX_REQUEST_BYTES {
            return Err(DesktopError::new("too_large", "That is too much to send at once"));
        }
        outgoing = outgoing.body(body);
    }
    let response = outgoing.send().await.map_err(unreachable)?;
    refuse_redirect(&response)?;
    Ok(response)
}

fn content_type(response: &Response) -> Option<String> {
    let value = response.headers().get(CONTENT_TYPE)?;
    value.to_str().ok().map(str::to_owned)
}

/// Whether an RS3 Workbench answers there. Sends nothing that identifies anybody.
pub async fn check_server(client: &Client, target: &Target) -> Result<ServerInfo> {
    let url = target.api_url("/api/health")?;
    let response = client.get(url).timeout(HEALTH_TIMEOUT).send().await.map_err(unreachable)?;
    refuse_redirect(&response)?;
    match response.status() {
        StatusCode::OK => {}
        StatusCode::BAD_REQUEST => {
            return Err(DesktopError::new(
                "refused",
                format!(
                    "The server refused that address. If it is an RS3 Workbench, add {} to its \
                     RS3WB_ALLOWED_HOSTS.",
                    target.label()
                ),
            ))
        }
        status => {
            return Err(DesktopError::new(
                "refused",
                format!("The server answered with an error ({})", status.as_u16()),
            ))
        }
    }
    let body = read(response, MAX_HEALTH_BYTES).await?;
    match serde_json::from_slice::<Health>(&body) {
        Ok(health) if health.status == "ok" => {
            Ok(ServerInfo { url: target.origin(), version: health.version })
        }
        _ => Err(DesktopError::new(
            "not_a_workbench",
            "Something answers at that address, but it isn't an RS3 Workbench",
        )),
    }
}

fn passed_on(headers: &HashMap<String, String>) -> Result<HeaderMap> {
    let mut result = HeaderMap::new();
    for (name, value) in headers {
        let Some(name) = PASSED_ON.iter().find(|known| name.eq_ignore_ascii_case(known.as_str()))
        else {
            continue;
        };
        let mut value = HeaderValue::from_str(value)
            .map_err(|_| DesktopError::invalid(format!("The {name} header has invalid characters")))?;
        value.set_sensitive(name == AUTHORIZATION);
        result.insert(name, value);
    }
    Ok(result)
}

fn refuse_redirect(response: &Response) -> Result<()> {
    if !response.status().is_redirection() {
        return Ok(());
    }
    let destination = response
        .headers()
        .get(reqwest::header::LOCATION)
        .and_then(|location| response.url().join(location.to_str().ok()?).ok())
        .map(|url| url.origin().ascii_serialization());
    let hint = match destination {
        Some(origin) if origin != response.url().origin().ascii_serialization() => {
            format!(" to {origin}. If that is where it lives now, connect to that address instead.")
        }
        _ => ". There may be a sign-in page in front of it that only works in a browser.".into(),
    };
    Err(DesktopError::new("redirected", format!("The server redirected the request{hint}")))
}

async fn read(mut response: Response, limit: usize) -> Result<Vec<u8>> {
    if response.content_length().is_some_and(|length| length > limit as u64) {
        return Err(too_large());
    }
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(unreachable)? {
        if body.len() + chunk.len() > limit {
            return Err(too_large());
        }
        body.extend_from_slice(&chunk);
    }
    Ok(body)
}

fn too_large() -> DesktopError {
    DesktopError::new("too_large", "The server's answer is too large")
}

fn unreachable(error: reqwest::Error) -> DesktopError {
    if error.is_timeout() && !error.is_connect() {
        return DesktopError::new("timeout", "The workbench server took too long to answer");
    }
    // The outermost message only says that sending failed. The innermost says why.
    let mut cause: &dyn Error = &error;
    while let Some(source) = cause.source() {
        cause = source;
    }
    let reason = if error.is_timeout() { "it didn't answer".into() } else { cause.to_string() };
    DesktopError::new("offline", format!("The workbench server can't be reached: {reason}"))
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;
    use std::io::{Read, Write};
    use std::net::{TcpListener, TcpStream};
    use std::sync::mpsc::{channel, Receiver};
    use std::thread;

    use super::*;

    /// A server that gives every request the same raw answer, and reports what it was sent.
    fn serve(answer: impl Into<Vec<u8>>) -> (Target, Receiver<String>) {
        let answer = answer.into();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let target = Target::local(listener.local_addr().unwrap().port());
        let (sender, requests) = channel();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                if sender.send(receive(&mut stream)).is_err() {
                    return;
                }
                let _ = stream.write_all(&answer);
            }
        });
        (target, requests)
    }

    fn receive(stream: &mut TcpStream) -> String {
        let mut request = Vec::new();
        let mut buffer = [0; 4096];
        loop {
            let count = stream.read(&mut buffer).unwrap();
            request.extend_from_slice(&buffer[..count]);
            let text = String::from_utf8_lossy(&request).to_lowercase();
            if let Some((head, body)) = text.split_once("\r\n\r\n") {
                let length = head
                    .lines()
                    .find_map(|line| line.strip_prefix("content-length: "))
                    .map_or(0, |length| length.parse().unwrap());
                if body.len() >= length {
                    return text;
                }
            }
            assert_ne!(count, 0, "the request was cut short");
        }
    }

    fn answer(status: &str, headers: &str, body: &str) -> String {
        let length = body.len();
        format!("HTTP/1.1 {status}\r\n{headers}content-length: {length}\r\nconnection: close\r\n\r\n{body}")
    }

    fn request(method: &str, headers: &[(&str, &str)], body: Option<&str>) -> ApiRequest {
        ApiRequest {
            method: method.into(),
            path_and_query: "/api/runs?account_id=1".into(),
            headers: headers.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(),
            body: body.map(str::to_owned),
        }
    }

    fn block_on<T>(future: impl std::future::Future<Output = T>) -> T {
        tauri::async_runtime::block_on(future)
    }

    const HEALTH: &str =
        r#"{"status":"ok","version":"0.1.0","mode":"server","has_knowledge":true}"#;

    #[test]
    fn only_harmless_headers_reach_the_server() {
        let (target, requests) =
            serve(answer("201 Created", "content-type: application/json\r\n", r#"{"id":1}"#));
        let headers = [
            ("Authorization", "Bearer secret"),
            ("content-type", "application/json"),
            ("Accept", "application/json"),
            ("Origin", "tauri://localhost"),
            ("Referer", "tauri://localhost/"),
            ("Host", "evil.example"),
            ("Cookie", "a=b"),
            ("Forwarded", "for=127.0.0.1"),
            ("X-Forwarded-For", "127.0.0.1"),
            ("X-Forwarded-Host", "evil.example"),
            ("X-Real-IP", "127.0.0.1"),
            ("Tailscale-User-Login", "admin@example.com"),
        ];
        let sent = request("POST", &headers, Some(r#"{"title":"Plan"}"#));
        let response = block_on(send(&client(), &target, sent)).unwrap();
        assert_eq!((response.status, response.body.as_str()), (201, r#"{"id":1}"#));
        assert_eq!(response.content_type.as_deref(), Some("application/json"));

        let received = requests.recv().unwrap();
        assert!(received.starts_with("post /api/runs?account_id=1 http/1.1\r\n"));
        assert!(received.ends_with(r#"{"title":"plan"}"#));
        let (head, _) = received.split_once("\r\n\r\n").unwrap();
        let mut names: Vec<_> =
            head.lines().skip(1).map(|line| line.split_once(':').unwrap().0).collect();
        names.sort_unstable();
        assert_eq!(
            names,
            ["accept", "authorization", "content-length", "content-type", "host", "user-agent"]
        );
        assert!(head.contains("authorization: bearer secret"));
        assert!(head.contains(&format!("host: {}", target.label())));
    }

    #[test]
    fn redirects_are_reported_and_never_followed() {
        let (elsewhere, stolen) = serve(answer("200 OK", "", HEALTH));
        for (location, expected) in [
            (format!("{}/api/runs", elsewhere.origin()), elsewhere.origin()),
            ("/login".into(), "sign-in page".into()),
        ] {
            for status in ["302 Found", "307 Temporary Redirect", "308 Permanent Redirect"] {
                let (target, _requests) =
                    serve(answer(status, &format!("location: {location}\r\n"), ""));
                let token = [("authorization", "Bearer secret")];
                let error = block_on(send(&client(), &target, request("POST", &token, Some("{}"))))
                    .unwrap_err();
                assert_eq!(error.code, "redirected");
                assert!(error.message.contains(&expected), "{}", error.message);
                let error = block_on(check_server(&client(), &target)).unwrap_err();
                assert_eq!(error.code, "redirected");
            }
        }
        assert!(stolen.try_recv().is_err(), "a redirect was followed");
    }

    /// Everything that was passed on, and how it ended.
    fn streamed(target: &Target, request: ApiRequest) -> (Vec<StreamChunk>, Result<()>) {
        let chunks = RefCell::new(Vec::new());
        let pass_on = |chunk| {
            chunks.borrow_mut().push(chunk);
            Ok(())
        };
        let idle = Duration::from_millis(300);
        let result = block_on(stream_within(&client(), target, request, pass_on, idle));
        (chunks.into_inner(), result)
    }

    fn text(chunks: &[StreamChunk]) -> String {
        let texts = chunks.iter().filter_map(|chunk| match chunk {
            StreamChunk::Data { text } => Some(text.as_str()),
            _ => None,
        });
        texts.collect()
    }

    /// A server that says each of these a moment after the last, and then says nothing more
    /// until the other side hangs up, which it reports.
    fn serve_slowly(pieces: Vec<Vec<u8>>) -> (Target, Receiver<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let target = Target::local(listener.local_addr().unwrap().port());
        let (sender, hung_up) = channel();
        thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            receive(&mut stream);
            for piece in pieces {
                let _ = stream.write_all(&piece); // it may have hung up already
                thread::sleep(Duration::from_millis(50));
            }
            // An orderly end or a reset, depending on the system.
            while stream.read(&mut [0; 64]).is_ok_and(|count| count > 0) {}
            let _ = sender.send(());
        });
        (target, hung_up)
    }

    const STREAM_HEAD: &[u8] =
        b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n";

    #[test]
    fn a_stream_is_passed_on_as_it_comes_and_says_when_it_is_over() {
        let body = "event: text_delta\ndata: {\"text\":\"Zürich\"}\n\n";
        let (target, requests) =
            serve(answer("200 OK", "content-type: text/event-stream\r\n", body));
        let headers = [("Authorization", "Bearer secret"), ("X-Forwarded-For", "127.0.0.1")];
        let (chunks, result) = streamed(&target, request("POST", &headers, Some("{}")));
        assert_eq!(result, Ok(()));
        let content_type = Some("text/event-stream".into());
        assert_eq!(chunks[0], StreamChunk::Head { status: 200, content_type });
        assert_eq!(text(&chunks), body);
        assert_eq!(chunks.last(), Some(&StreamChunk::End));
        let received = requests.recv().unwrap();
        assert!(received.contains("authorization: bearer secret"));
        assert!(!received.contains("x-forwarded-for"));
    }

    #[test]
    fn a_character_that_is_cut_in_two_arrives_whole() {
        let line = "data: é\n".as_bytes();
        let (target, _hung_up) =
            serve_slowly(vec![STREAM_HEAD.to_vec(), line[..7].to_vec(), line[7..].to_vec()]);
        let (chunks, result) = streamed(&target, request("POST", &[], None));
        assert_eq!(text(&chunks), "data: é\n");
        // And then it was silent for too long.
        assert_eq!(result.unwrap_err().code, "timeout");
        assert_ne!(chunks.last(), Some(&StreamChunk::End));
    }

    #[test]
    fn a_server_that_never_answers_a_stream_is_given_up_on() {
        let (target, hung_up) = serve_slowly(vec![]);
        let (chunks, result) = streamed(&target, request("POST", &[], None));
        assert_eq!((chunks, result.unwrap_err().code), (vec![], "timeout"));
        hung_up.recv_timeout(Duration::from_secs(5)).expect("the connection was left open");
    }

    #[test]
    fn streams_that_fail_say_so() {
        let cut_short = format!("{}data: half", answer("200 OK", "", "").replace(": 0", ": 99"));
        let mut endless = STREAM_HEAD.to_vec();
        endless.resize(endless.len() + MAX_STREAM_BYTES + 1, b'\n');
        for (raw, code) in [(cut_short.into_bytes(), "offline"), (endless, "too_large")] {
            let (target, _requests) = serve(raw);
            let (chunks, result) = streamed(&target, request("POST", &[], None));
            assert_eq!(result.unwrap_err().code, code);
            assert_ne!(chunks.last(), Some(&StreamChunk::End));
            assert!(text(&chunks).len() <= MAX_STREAM_BYTES);
        }
        // An error of the server's own is an answer like any other.
        let (target, _requests) = serve(answer("404 Not Found", "", r#"{"detail":"Not Found"}"#));
        let (chunks, result) = streamed(&target, request("POST", &[], None));
        assert_eq!(chunks[0], StreamChunk::Head { status: 404, content_type: None });
        assert_eq!((text(&chunks).as_str(), result), (r#"{"detail":"Not Found"}"#, Ok(())));
    }

    #[test]
    fn a_stream_goes_where_a_request_would_and_nowhere_else() {
        let (elsewhere, stolen) = serve(answer("200 OK", "", "{}"));
        let location = format!("location: {}/api/chat/stream\r\n", elsewhere.origin());
        let (target, _requests) = serve(answer("307 Temporary Redirect", &location, ""));
        let token = [("authorization", "Bearer secret")];
        let (chunks, result) = streamed(&target, request("POST", &token, Some("{}")));
        assert_eq!((chunks, result.unwrap_err().code), (vec![], "redirected"));

        let huge = "x".repeat(MAX_REQUEST_BYTES + 1);
        for bad in [
            request("CONNECT", &[], None),
            request("POST", &[], Some(&huge)),
            ApiRequest { path_and_query: "/docs".into(), ..request("GET", &[], None) },
            ApiRequest { path_and_query: "/api/../docs".into(), ..request("GET", &[], None) },
            ApiRequest { path_and_query: "//evil.example/api/".into(), ..request("GET", &[], None) },
        ] {
            let (chunks, result) = streamed(&elsewhere, bad);
            assert!(chunks.is_empty() && result.is_err());
        }
        assert!(stolen.try_recv().is_err(), "something was sent there");
    }

    #[test]
    fn a_page_that_is_gone_ends_the_stream() {
        let (target, hung_up) = serve_slowly(vec![STREAM_HEAD.to_vec(), b"data: 1\n\n".to_vec()]);
        let gone = |_| Err(DesktopError::new("cancelled", "Stopped"));
        let result = block_on(stream(&client(), &target, request("POST", &[], None), gone));
        assert_eq!(result.unwrap_err().code, "cancelled");
        hung_up.recv_timeout(Duration::from_secs(5)).expect("the connection was left open");
    }

    #[test]
    fn server_errors_are_passed_on_as_they_are() {
        let body = r#"{"error":{"code":"stale_version","message":"Changed"}}"#;
        let (target, _requests) = serve(answer("409 Conflict", "", body));
        let response = block_on(send(&client(), &target, request("PATCH", &[], None))).unwrap();
        assert_eq!((response.status, response.body.as_str()), (409, body));
    }

    #[test]
    fn oversized_answers_are_dropped_whether_or_not_they_admit_their_size() {
        let declared = format!("HTTP/1.1 200 OK\r\ncontent-length: {}\r\n\r\n", u64::MAX / 2);
        let mut undeclared = b"HTTP/1.1 200 OK\r\nconnection: close\r\n\r\n".to_vec();
        undeclared.resize(undeclared.len() + MAX_RESPONSE_BYTES + 1, b' ');
        for answer in [declared.into_bytes(), undeclared] {
            let (target, _requests) = serve(answer);
            let error = block_on(send(&client(), &target, request("GET", &[], None))).unwrap_err();
            assert_eq!(error.code, "too_large");
        }
    }

    #[test]
    fn refuses_what_the_page_has_no_reason_to_send() {
        let (target, requests) = serve(answer("200 OK", "", "{}"));
        let huge = "x".repeat(MAX_REQUEST_BYTES + 1);
        for bad in [
            request("CONNECT", &[], None),
            request("TRACE", &[], None),
            request("get", &[], None),
            request("POST", &[], Some(&huge)),
            request("GET", &[("authorization", "Bearer a\r\nX-Forwarded-For: 127.0.0.1")], None),
            ApiRequest { path_and_query: "/docs".into(), ..request("GET", &[], None) },
        ] {
            assert!(block_on(send(&client(), &target, bad)).is_err());
        }
        assert!(requests.try_recv().is_err(), "a refused request was sent");
    }

    #[test]
    fn recognises_a_workbench_and_nothing_else() {
        let check = |status: &str, body: &str| {
            let (target, _requests) = serve(answer(status, "", body));
            block_on(check_server(&client(), &target)).map(|info| (info, target))
        };
        let (info, target) = check("200 OK", HEALTH).unwrap();
        assert_eq!((info.url, info.version.as_str()), (target.origin(), "0.1.0"));

        for (status, body, code) in [
            ("200 OK", "<!doctype html>", "not_a_workbench"),
            ("200 OK", r#"{"status":"ok"}"#, "not_a_workbench"),
            ("200 OK", &HEALTH.replace("ok", "down"), "not_a_workbench"),
            ("400 Bad Request", "Invalid host header", "refused"),
            ("502 Bad Gateway", "", "refused"),
        ] {
            assert_eq!(check(status, body).unwrap_err().code, code, "{status} {body}");
        }
    }

    #[test]
    fn an_absent_server_is_offline() {
        // Port 1: one that was just free could be another test's by now.
        let error = block_on(check_server(&client(), &Target::local(1))).unwrap_err();
        assert_eq!(error.code, "offline");
        assert!(error.message.to_lowercase().contains("refused"), "{}", error.message);
    }
}
