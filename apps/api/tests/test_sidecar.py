"""Running as the desktop app's child process: finding bundled files, starting and stopping."""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from rs3_workbench import sidecar
from rs3_workbench.config import REPO_ROOT, Settings
from rs3_workbench.db.connection import open_workspace

TIMEOUT_S = 20


@contextmanager
def running(data_dir: Path, **variables: str) -> Iterator[subprocess.Popen[str]]:
    """The real command in a real process, with the pipes that the desktop app would hold."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RS3WB_", "LLM_"))}
    env |= {"RS3WB_SIDECAR_MODE": "1", "RS3WB_PORT": "0", "RS3WB_DATA_DIR": str(data_dir)}
    with subprocess.Popen(
        [sys.executable, "-m", "rs3_workbench.main"],
        env=env | variables,
        cwd=data_dir.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            yield process
        finally:
            process.kill()


def first_line(process: subprocess.Popen[str]) -> dict[str, Any]:
    assert process.stdout
    return json.loads(process.stdout.readline())


def test_frozen_builds_find_their_files_where_they_were_unpacked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert Settings(_env_file=None).docs_dir == REPO_ROOT / "docs"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "unpacked"), raising=False)
    frozen = Settings(_env_file=None)
    assert frozen.docs_dir == tmp_path / "unpacked" / "docs"
    assert not (frozen.web_dist_dir / "index.html").exists()  # the desktop app brings its own

    monkeypatch.setenv("RS3WB_DOCS_DIR", str(tmp_path / "mine"))
    assert Settings(_env_file=None).docs_dir == tmp_path / "mine"


def test_reports_the_port_it_really_has_then_stops_when_stdin_closes(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    with running(data_dir) as process:
        ready = first_line(process)
        assert ready == {"rs3wb_ready": True, "port": ready["port"]}
        assert ready["port"] > 0
        with httpx.Client(base_url=f"http://127.0.0.1:{ready['port']}/api") as http:
            assert http.get("/health").json()["status"] == "ok"
            assert http.get("/session").json()["is_admin"] is True
            assert http.get("/sync/status").json()["teleports"] >= 65

            # An idle keep-alive connection is still open here; it mustn't delay anything.
            stdout, stderr = process.communicate(timeout=TIMEOUT_S)
        assert process.returncode == 0, stderr
        assert stdout == "", "stdout is only for the one line"
        assert "Traceback" not in stderr
    # Closed properly: the log is folded in, and the next process gets the lock.
    assert not list(data_dir.glob("*.db-wal"))
    open_workspace(data_dir / "workspace.db").close()


def test_a_parent_that_dies_during_startup_leaves_no_orphan(tmp_path: Path) -> None:
    with running(tmp_path / "data") as process:
        assert process.stdin
        process.stdin.close()
        assert process.wait(TIMEOUT_S) == 0
    assert not list((tmp_path / "data").glob("*.db-wal"))


def test_being_terminated_is_clean_too(tmp_path: Path) -> None:
    """The thread that watches stdin is still blocked then, and mustn't abort the interpreter."""
    if sys.platform == "win32":
        pytest.skip("Windows has no SIGTERM to handle")
    with running(tmp_path / "data") as process:
        first_line(process)
        process.terminate()
        process.wait(TIMEOUT_S)
        assert process.stderr
        assert "Fatal Python error" not in process.stderr.read()
    assert not list((tmp_path / "data").glob("*.db-wal"))


def test_says_why_it_could_not_start(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    workspace = open_workspace(data_dir / "workspace.db")
    try:
        with running(data_dir) as process:
            answer = first_line(process)
            assert answer["rs3wb_ready"] is False
            assert "already open in another RS3 Workbench process" in answer["error"]
            assert process.wait(TIMEOUT_S) == 1
    finally:
        workspace.close()


def test_never_listens_beyond_this_machine(tmp_path: Path) -> None:
    # The principals file would otherwise make this address acceptable.
    principals = tmp_path / "principals.json"
    entry = {"id": "me", "is_admin": True, "token_sha256": "0" * 64}
    principals.write_text(json.dumps({"principals": [entry]}))
    with running(
        tmp_path / "data", RS3WB_HOST="0.0.0.0", RS3WB_PRINCIPALS_FILE=str(principals)
    ) as process:
        answer = first_line(process)
        assert answer["rs3wb_ready"] is False
        assert "must stay on this machine" in answer["error"]
    assert not (tmp_path / "data").exists()


def test_the_port_is_held_from_the_moment_it_is_chosen() -> None:
    listener = sidecar.bind("127.0.0.1", 0)
    with listener:
        port = listener.getsockname()[1]
        with pytest.raises(OSError):  # noqa: PT011 - the message differs between systems
            sidecar.bind("127.0.0.1", port)


def test_port_zero_works_without_the_desktop_app_too(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    assert make_settings(port=0).port == 0
    with running(tmp_path / "data", RS3WB_SIDECAR_MODE="0") as process:
        assert process.stderr
        deadline = time.monotonic() + TIMEOUT_S
        while "Uvicorn running on" not in (line := process.stderr.readline()):
            assert time.monotonic() < deadline
        port = line.rsplit(":", 1)[1].split()[0]
        assert httpx.get(f"http://127.0.0.1:{port}/api/health").json()["status"] == "ok"


class ModelServer(ThreadingHTTPServer):
    """A model server that notes which credentials it was sent."""

    def __init__(self) -> None:
        self.authorizations: list[str | None] = []
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.url = f"http://127.0.0.1:{self.server_port}/v1"


class ModelHandler(BaseHTTPRequestHandler):
    server: ModelServer

    def do_GET(self) -> None:
        self.server.authorizations.append(self.headers["Authorization"])
        body = json.dumps({"data": [{"id": "some-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def model_servers() -> Iterator[tuple[ModelServer, ModelServer]]:
    with ModelServer() as a, ModelServer() as b:
        for server in (a, b):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        yield a, b
        for server in (a, b):
            server.shutdown()


@pytest.mark.parametrize("choice", ["a", "b", "none"])
def test_the_key_in_the_env_file_only_goes_to_its_own_model_server(
    tmp_path: Path, model_servers: tuple[ModelServer, ModelServer], choice: str
) -> None:
    a, b = model_servers
    (tmp_path / ".env").write_text(f"LLM_BASE_URL={a.url}\nLLM_API_KEY=key-of-a\n")
    url = {"a": a.url, "b": b.url, "none": ""}[choice]
    with running(  # as `spawn` in sidecar.rs does
        tmp_path / "data",
        RS3WB_DESKTOP_LLM_URL=url,
        RS3WB_DESKTOP_LLM_DISABLED="0" if url else "1",
    ) as process:
        api = f"http://127.0.0.1:{first_line(process)['port']}/api"
        with httpx.Client(base_url=api, trust_env=False) as http:
            first = http.get("/llm/status").json()
            # Also when this profile was picked by hand, and for one that names no address.
            assert http.post("/llm/profiles/env/default").status_code == 200
            second = http.get("/llm/status").json()
            draft = {"name": "No address", "adapter_type": "openai_compat"}
            models = http.post("/llm/models", json=draft)
    is_on = choice != "none"
    assert [first["is_offline"], second["is_offline"]] == [not is_on, not is_on]
    assert models.status_code == (200 if is_on else 403)
    assert a.authorizations == (["Bearer key-of-a"] * 3 if choice == "a" else [])
    assert b.authorizations == ([None] * 3 if choice == "b" else [])
