"""Running as a child of the desktop app (``apps/desktop``).

The contract with the parent, whose side of it is ``src-tauri/src/sidecar.rs``:

- Exactly one JSON line goes to stdout: ``{"rs3wb_ready": true, "port": 40123}`` once requests
  are answered, or ``{"rs3wb_ready": false, "error": "..."}``. Logs go to stderr.
- The parent holds our stdin open. End of file means that it wants us gone or has died, so either
  way the databases are closed and their locks released. No orphan can keep them.
"""

import contextlib
import json
import logging
import os
import socket
import sys
import threading
from collections.abc import Callable

import uvicorn
from fastapi import FastAPI

from rs3_workbench.config import Settings, is_loopback_host

log = logging.getLogger(__name__)

STDIN = 0
# A model can take a minute to answer. Nobody is waiting for it any more.
GRACEFUL_SHUTDOWN_S = 5


def serve(settings: Settings, create_app: Callable[[Settings], FastAPI]) -> None:
    try:
        listener = bind(settings.host, settings.port)
        app = create_app(settings)
    except Exception as exc:
        log.exception("Could not start")
        _tell_parent(rs3wb_ready=False, error=str(exc) or type(exc).__name__)
        raise SystemExit(1) from exc
    config = uvicorn.Config(
        app,
        proxy_headers=False,
        log_config=None,  # uvicorn's own would write to stdout
        access_log=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )
    SidecarServer(config, listener.getsockname()[1]).run(sockets=[listener])


def bind(host: str, port: int) -> socket.socket:
    """Claim the port. The same socket is served from, so nothing can take it in between."""
    if not is_loopback_host(host):
        raise ValueError(f"The desktop app's own server must stay on this machine, not {host}")
    family, kind, protocol, _, address = socket.getaddrinfo(
        host.strip("[]"), port, type=socket.SOCK_STREAM
    )[0]
    listener = socket.socket(family, kind, protocol)
    try:
        if sys.platform == "win32":
            # Windows would otherwise let another program bind over it.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(address)
    except BaseException:
        listener.close()
        raise
    return listener


class SidecarServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, port: int) -> None:
        super().__init__(config)
        self._port = port

    async def main_loop(self) -> None:
        # Not earlier: uvicorn skips its clean shutdown if told to exit before it gets here.
        # A parent that died during startup is noticed now, since its end of file is still there.
        threading.Thread(target=self._exit_with_parent, name="parent-watch", daemon=True).start()
        _tell_parent(rs3wb_ready=True, port=self._port)
        await super().main_loop()

    def _exit_with_parent(self) -> None:
        # Straight from the descriptor: a daemon thread inside sys.stdin.read() holds a lock that
        # aborts the interpreter if it exits for any other reason.
        with contextlib.suppress(OSError):
            while os.read(STDIN, 1024):
                pass
        log.info("The desktop app closed our stdin; shutting down")
        self.should_exit = True


def _tell_parent(**message: object) -> None:
    with contextlib.suppress(OSError):  # it is gone; the closed stdin says so too
        print(json.dumps(message), flush=True)
