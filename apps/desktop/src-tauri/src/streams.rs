//! The answers that are being streamed to the page, and how to end one before it is over.

use std::collections::{HashMap, VecDeque};
use std::future::Future;
use std::sync::{Mutex, MutexGuard, PoisonError};

use tokio::sync::oneshot::{self, Receiver, Sender};

use crate::error::{DesktopError, Result};

/// Enough for any the page makes up, which are UUIDs.
const MAX_ID_LENGTH: usize = 64;
const MAX_CANCELLED: usize = 32;

#[derive(Default)]
pub struct Streams {
    known: Mutex<Known>,
}

#[derive(Default)]
struct Known {
    running: HashMap<String, Sender<DesktopError>>,
    /// Those that were cancelled when they weren't running: over by then, or not yet begun.
    /// Commands don't always arrive in the order that the page sent them in.
    cancelled: VecDeque<String>,
}

/// One that is running. It no longer is once this is dropped.
pub struct Running<'s> {
    streams: &'s Streams,
    id: String,
    stop: Receiver<DesktopError>,
}

impl Streams {
    /// The page picks the id, to be able to cancel it at any time from then on.
    pub fn start(&self, id: String) -> Result<Running<'_>> {
        if id.is_empty() || id.len() > MAX_ID_LENGTH {
            return Err(DesktopError::invalid("That can't be the id of a stream"));
        }
        let mut known = self.known();
        if let Some(position) = known.cancelled.iter().position(|cancelled| *cancelled == id) {
            known.cancelled.remove(position);
            return Err(cancelled());
        }
        if known.running.contains_key(&id) {
            return Err(DesktopError::invalid("There already is a stream with that id"));
        }
        let (sender, stop) = oneshot::channel();
        known.running.insert(id.clone(), sender);
        Ok(Running { streams: self, id, stop })
    }

    pub fn cancel(&self, id: &str) {
        let mut known = self.known();
        if let Some(stop) = known.running.remove(id) {
            let _ = stop.send(cancelled());
        } else if id.len() <= MAX_ID_LENGTH {
            if known.cancelled.len() == MAX_CANCELLED {
                known.cancelled.pop_front();
            }
            known.cancelled.push_back(id.to_owned());
        }
    }

    /// Ends all of them, each with this error.
    pub fn stop_all(&self, reason: &DesktopError) {
        for (_, stop) in self.known().running.drain() {
            let _ = stop.send(reason.clone());
        }
    }

    fn known(&self) -> MutexGuard<'_, Known> {
        self.known.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Running<'_> {
    /// Does the work, unless it is ended first. What was under way is dropped then, and with it
    /// the connection, which is how the server finds out.
    pub async fn run(mut self, work: impl Future<Output = Result<()>>) -> Result<()> {
        tokio::select! {
            biased;
            reason = &mut self.stop => Err(reason.unwrap_or_else(|_| cancelled())),
            result = work => result,
        }
    }
}

impl Drop for Running<'_> {
    fn drop(&mut self) {
        self.streams.known().running.remove(&self.id);
    }
}

fn cancelled() -> DesktopError {
    DesktopError::new("cancelled", "Stopped")
}

#[cfg(test)]
mod tests {
    use std::future::{pending, ready};

    use super::*;

    fn block_on<T>(future: impl Future<Output = T>) -> T {
        tauri::async_runtime::block_on(future)
    }

    #[test]
    fn a_cancelled_stream_ends_and_the_others_go_on() {
        let streams = Streams::default();
        let first = streams.start("a".into()).unwrap();
        let second = streams.start("b".into()).unwrap();
        streams.cancel("a");
        assert_eq!(block_on(first.run(pending())).unwrap_err().code, "cancelled");
        assert_eq!(block_on(second.run(ready(Ok(())))), Ok(()));
        assert!(streams.known().running.is_empty());
    }

    #[test]
    fn cancelling_can_overtake_the_start() {
        let streams = Streams::default();
        streams.cancel("a");
        assert_eq!(streams.start("a".into()).err().unwrap().code, "cancelled");
        assert!(streams.start("a".into()).is_ok(), "only the one that was meant");
    }

    #[test]
    fn cancelling_what_is_long_over_does_not_pile_up() {
        let streams = Streams::default();
        for number in 0..100 {
            streams.cancel(&number.to_string());
        }
        streams.cancel(&"x".repeat(1000));
        assert_eq!(streams.known().cancelled.len(), MAX_CANCELLED);
        assert!(streams.start("99".into()).is_err());
        assert!(streams.start("0".into()).is_ok());
    }

    #[test]
    fn each_has_an_id_of_its_own() {
        let streams = Streams::default();
        let running = streams.start("a".into()).unwrap();
        for bad in ["a", "", &"x".repeat(MAX_ID_LENGTH + 1)] {
            assert_eq!(streams.start(bad.into()).err().unwrap().code, "invalid");
        }
        drop(running);
        assert!(streams.start("a".into()).is_ok());
    }
}
