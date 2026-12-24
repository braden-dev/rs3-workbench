use serde::Serialize;

pub type Result<T> = std::result::Result<T, DesktopError>;

/// A failure as the page sees it: `code` for the program, `message` for the player.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct DesktopError {
    pub code: &'static str,
    pub message: String,
}

impl DesktopError {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self { code, message: message.into() }
    }

    /// Something the page or the player gave us is not acceptable.
    pub fn invalid(message: impl Into<String>) -> Self {
        Self::new("invalid", message)
    }
}
