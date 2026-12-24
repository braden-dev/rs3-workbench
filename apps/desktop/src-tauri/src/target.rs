//! Where API requests go. The page never says: it gives a path, and only the constructors here
//! give an address, from the sidecar's port or the server address the player saved.

use url::Url;

use crate::error::{DesktopError, Result};

/// The key under which the page keeps what belongs to the local workbench.
pub const LOCAL_KEY: &str = "local";

#[derive(Clone, Debug, PartialEq)]
pub struct Target {
    /// Scheme, host and port, with nothing after them.
    base: Url,
}

impl Target {
    pub fn local(port: u16) -> Self {
        let mut base = Url::parse("http://127.0.0.1/").expect("a constant URL");
        base.set_port(Some(port)).expect("http URLs have ports");
        Self { base }
    }

    pub fn remote(address: &str) -> Result<Self> {
        let base = parse_http_url(address)?;
        if base.path() != "/" {
            return Err(DesktopError::invalid(
                "Enter only the server's address, with nothing after the name and port",
            ));
        }
        Ok(Self { base })
    }

    /// The normalised address. Two spellings of one server give the same origin, and different
    /// servers never do, so access tokens are kept by it.
    pub fn origin(&self) -> String {
        self.base.origin().ascii_serialization()
    }

    /// Host and port, for showing.
    pub fn label(&self) -> String {
        let origin = self.origin();
        origin.split_once("://").map_or(origin.clone(), |(_, host)| host.to_owned())
    }

    /// The URL of an API path, or an error for anything that isn't plainly one.
    pub fn api_url(&self, path_and_query: &str) -> Result<Url> {
        let refuse = || DesktopError::invalid("That is not an API path");
        let is_plain = path_and_query.bytes().all(|b| b.is_ascii_graphic() && b != b'\\' && b != b'#');
        // The page percent-encodes parameters, so none of these occurs in a real request.
        let has_authority = ["//", "@", "://"].iter().any(|part| path_and_query.contains(part));
        if !path_and_query.starts_with("/api/") || !is_plain || has_authority {
            return Err(refuse());
        }
        let (path, query) = match path_and_query.split_once('?') {
            Some((path, query)) => (path, Some(query)),
            None => (path_and_query, None),
        };
        // Dots that climb, however they are written. A proxy in front of the server might decode
        // and resolve what the parser below leaves alone. No id or name puts them in a real path.
        let lower = path.to_ascii_lowercase();
        if lower.contains("..") || lower.contains("%2e") {
            return Err(refuse());
        }
        // Set piece by piece, so that no input is ever read as a scheme or host.
        let mut url = self.base.clone();
        url.set_path(path);
        url.set_query(query);
        // The parser had something to clean up, so it wasn't what it looked like.
        if url.path() != path || url.origin() != self.base.origin() {
            return Err(refuse());
        }
        Ok(url)
    }
}

/// The model server for the local workbench. Unlike a workbench server it has a path, and empty
/// means that there is none.
pub fn normalize_llm_url(address: &str) -> Result<String> {
    if address.trim().is_empty() {
        return Ok(String::new());
    }
    let url = parse_http_url(address)?;
    Ok(url.as_str().trim_end_matches('/').to_owned())
}

fn parse_http_url(address: &str) -> Result<Url> {
    let address = address.trim();
    // The parser would drop tabs and newlines and read a backslash as a slash.
    if address.chars().any(|c| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err(DesktopError::invalid("That address has characters that don't belong in one"));
    }
    let start = "Start the address with http:// or https://";
    let url = Url::parse(address).map_err(|error| match error {
        url::ParseError::RelativeUrlWithoutBase => DesktopError::invalid(start),
        other => DesktopError::invalid(format!("That is not a valid address: {other}")),
    })?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err(DesktopError::invalid(start));
    }
    // An "@" counts even when nothing is before it.
    if address.contains('@') {
        return Err(DesktopError::invalid(
            "Leave names and passwords out of the address. You sign in with an access token.",
        ));
    }
    if url.query().is_some() || url.fragment().is_some() {
        return Err(DesktopError::invalid("Leave out everything from the ? or # on"));
    }
    Ok(url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_server_has_one_origin() {
        for (typed, origin, label) in [
            ("http://192.168.1.20:8000", "http://192.168.1.20:8000", "192.168.1.20:8000"),
            ("  http://192.168.1.20:8000/ ", "http://192.168.1.20:8000", "192.168.1.20:8000"),
            ("HTTPS://RS3.Tailnet.ts.net:443", "https://rs3.tailnet.ts.net", "rs3.tailnet.ts.net"),
            ("http://[::1]:8000", "http://[::1]:8000", "[::1]:8000"),
        ] {
            let target = Target::remote(typed).unwrap();
            assert_eq!((target.origin().as_str(), target.label().as_str()), (origin, label));
        }
    }

    #[test]
    fn different_servers_never_share_an_origin() {
        let addresses =
            ["http://rs3.example", "https://rs3.example", "http://rs3.example:8000", "http://rs3.example.net"];
        let mut origins: Vec<_> =
            addresses.iter().map(|a| Target::remote(a).unwrap().origin()).collect();
        origins.dedup();
        assert_eq!(origins.len(), addresses.len());
        assert!(!origins.iter().any(|origin| origin == LOCAL_KEY));
    }

    #[test]
    fn refuses_addresses_that_are_not_a_plain_http_origin() {
        for address in [
            "",
            "192.168.1.20:8000",
            "rs3.example",
            "rs3:8000",
            "//rs3.example",
            "http://",
            "ftp://rs3.example",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "tauri://localhost",
            "http://user@rs3.example",
            "http://user:secret@rs3.example",
            "http://@rs3.example",
            "http://rs3.example\\@evil.example",
            "http://rs3.example/workbench",
            "http://rs3.example/api/",
            "http://rs3.example?x=1",
            "http://rs3.example#x",
            "http://rs3.example\n.evil.example",
            "http://rs3 .example",
            "http://rs3.example:99999",
        ] {
            assert!(Target::remote(address).is_err(), "{address:?} was accepted");
        }
    }

    #[test]
    fn model_servers_keep_their_path() {
        let normal = |address| normalize_llm_url(address).unwrap();
        assert_eq!(normal(" http://127.0.0.1:8888/v1/ "), "http://127.0.0.1:8888/v1");
        assert_eq!(normal("https://llm.example"), "https://llm.example");
        assert_eq!(normal("  "), "");
        assert!(normalize_llm_url("http://key@llm.example/v1").is_err());
        assert!(normalize_llm_url("127.0.0.1:8888/v1").is_err());
    }

    #[test]
    fn api_paths_are_added_to_the_target_unchanged() {
        let server = Target::remote("https://rs3.example:8443").unwrap();
        for path in [
            "/api/health",
            "/api/runs?account_id=1&q=Pat%20of%20butter",
            "/api/travel/for-text?text=a%2F%2Fb%40c%3A%2F%2Fd",
            "/api/items/acquisition?ancestors=a&ancestors=b",
            "/api/runs/7f1c-22/steps/3",
        ] {
            let url = server.api_url(path).unwrap();
            assert_eq!(url.as_str(), format!("https://rs3.example:8443{path}"));
        }
        assert_eq!(
            Target::local(40123).api_url("/api/health").unwrap().as_str(),
            "http://127.0.0.1:40123/api/health"
        );
    }

    #[test]
    fn nothing_in_a_path_can_choose_another_host_or_leave_the_api() {
        let server = Target::remote("https://rs3.example").unwrap();
        for path in [
            "",
            "/",
            "/api",
            "api/health",
            "/apix/health",
            "/docs",
            "/openapi.json",
            "https://evil.example/api/health",
            "http:/api/health",
            "//evil.example/api/health",
            "/\\evil.example/api/health",
            "@evil.example/api/health",
            ":80@evil.example/api/health",
            ".evil.example/api/health",
            "/api//evil.example",
            "/api/@evil.example",
            "/api/x?next=https://evil.example",
            "/api/../docs",
            "/api/runs/../../docs",
            "/api/./health",
            "/api/%2e%2e/docs",
            "/api/%2E./docs",
            "/api/runs/..%2f..%2fdocs",
            "/api/runs/%2e%2e%2fsession",
            "/api/..",
            "/api/\\..\\docs",
            "/api/health#x",
            "/api/health\r\nHost: evil.example",
            "/api/he alth",
            "/api/health\0",
            "/api/caf\u{e9}",
            " /api/health",
        ] {
            assert!(server.api_url(path).is_err(), "{path:?} was accepted");
        }
    }
}
