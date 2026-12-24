//! What the player chose, in `desktop-config.json` in the system's place for app settings.

use std::fs;
use std::io::{ErrorKind, Write};
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{DesktopError, Result};
use crate::target::{normalize_llm_url, Target};

pub const DEFAULT_LLM_URL: &str = "http://127.0.0.1:8888/v1";

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// The workbench runs here, as a child process with its data in this user's folder.
    Local,
    /// It runs on a server, and nothing runs here.
    Remote,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    pub mode: Mode,
    /// The server last connected to. Kept in local mode, to be offered again.
    pub remote_url: Option<String>,
    /// The local workbench's model server. Empty means none.
    pub llm_base_url: String,
    pub always_on_top: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            mode: Mode::Local,
            remote_url: None,
            llm_base_url: DEFAULT_LLM_URL.into(),
            always_on_top: false,
        }
    }
}

impl Config {
    /// Settings that can't be used are replaced by the defaults, which always work. The file may
    /// have been edited, so its addresses are checked like typed ones.
    pub fn load(file: &Path) -> Self {
        let text = match fs::read_to_string(file) {
            Ok(text) => text,
            Err(error) => {
                if error.kind() != ErrorKind::NotFound {
                    eprintln!("Ignoring {}: {error}", file.display());
                }
                return Self::default();
            }
        };
        serde_json::from_str::<Self>(&text)
            .map_err(|error| error.to_string())
            .and_then(|config| config.checked().map_err(|error| error.message))
            .unwrap_or_else(|problem| {
                eprintln!("Ignoring {}: {problem}", file.display());
                Self::default()
            })
    }

    fn checked(mut self) -> Result<Self> {
        self.llm_base_url = normalize_llm_url(&self.llm_base_url)?;
        self.remote_url =
            self.remote_url.map(|url| Target::remote(&url)).transpose()?.map(|t| t.origin());
        if self.mode == Mode::Remote && self.remote_url.is_none() {
            return Err(DesktopError::invalid("remote mode without a server"));
        }
        Ok(self)
    }

    /// Replaces the file in one step, so that a crash can't leave half of it.
    pub fn save(&self, file: &Path) -> Result<()> {
        let write = || -> std::io::Result<()> {
            let folder = file.parent().unwrap_or(Path::new("."));
            fs::create_dir_all(folder)?;
            let temporary = file.with_extension("json.new");
            let mut output = fs::File::create(&temporary)?;
            output.write_all(&serde_json::to_vec_pretty(self)?)?;
            output.sync_all()?;
            fs::rename(&temporary, file)
        };
        write().map_err(|error| {
            DesktopError::new("not_saved", format!("Can't save {}: {error}", file.display()))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn starts_locally_until_told_otherwise() {
        let folder = tempfile::tempdir().unwrap();
        let config = Config::load(&folder.path().join("missing.json"));
        assert_eq!(config, Config::default());
        assert_eq!((config.mode, config.llm_base_url.as_str()), (Mode::Local, DEFAULT_LLM_URL));
    }

    #[test]
    fn comes_back_as_it_was_saved() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("new folder/desktop-config.json");
        let config = Config {
            mode: Mode::Remote,
            remote_url: Some("https://rs3.example".into()),
            llm_base_url: String::new(),
            always_on_top: true,
        };
        config.save(&file).unwrap();
        config.save(&file).unwrap(); // over an existing one, too
        assert_eq!(Config::load(&file), config);
    }

    #[test]
    fn unusable_files_fall_back_to_local() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("desktop-config.json");
        for text in [
            "",
            "{",
            r#"{"mode":"elsewhere"}"#,
            r#"{"mode":"remote"}"#,
            r#"{"mode":"remote","remote_url":"file:///etc/passwd"}"#,
            r#"{"mode":"remote","remote_url":"https://user:secret@rs3.example"}"#,
            r#"{"mode":"local","llm_base_url":"nonsense"}"#,
        ] {
            fs::write(&file, text).unwrap();
            assert_eq!(Config::load(&file), Config::default(), "{text}");
        }
        fs::write(&file, r#"{"always_on_top":true}"#).unwrap();
        assert!(Config::load(&file).always_on_top, "missing settings have defaults");
    }
}
