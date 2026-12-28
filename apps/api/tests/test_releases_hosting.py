"""Handing out the desktop app's releases: to anyone, and nothing else from the same folder."""

import asyncio
import json
import os
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from rs3_workbench.api.routes.releases import find_release_file
from tests.fakes import Client

TAG = "v0.2.0"
APPIMAGE = f"{TAG}/RS3-Workbench_0.2.0_amd64.AppImage"
PACKAGES = (
    APPIMAGE,
    f"{APPIMAGE}.sig",
    f"{TAG}/RS3-Workbench-0.2.0-1.x86_64.rpm",
    f"{TAG}/RS3-Workbench_0.2.0_x64-setup.exe",
    f"{TAG}/RS3-Workbench_0.2.0_x64_en-US.msi",
    "v1.0.0-rc.1/a.rpm",
)
SECRET = "nobody's business"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "releases"
    for name in PACKAGES:
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"the bytes of {name}")
    (folder / "latest.json").write_text('{"version": "0.2.0"}')
    return folder


@pytest.fixture
def http(boot: Callable[..., Client], folder: Path, tmp_path: Path) -> TestClient:
    """A server that others can reach, where a stranger gets nothing but this and its health."""
    principals = tmp_path / "principals.json"
    digest = sha256(b"token").hexdigest()
    principals.write_text(json.dumps({"principals": [{"id": "a", "token_sha256": digest}]}))
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<title>Workbench</title>")
    client = boot(
        mode="server",
        published_host="0.0.0.0",
        principals_file=principals,
        web_dist_dir=dist,
        releases_dir=folder,
    )
    client.get("/session", 401)
    return client.http


def put(folder: Path, name: str) -> None:
    file = folder / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(SECRET)


def is_refused(response: httpx.Response) -> bool:
    """As if it didn't exist, in the same words whatever is wrong with it."""
    assert response.json()["error"] == {
        "code": "not_found",
        "message": "There is no such release",
        "details": {},
    }
    assert response.headers["cache-control"] == "no-store"
    return response.status_code == 404


def ask(http: TestClient, target: str) -> httpx.Response:
    """What an address gets exactly as it is sent. A client would tidy it up first."""
    raw = f"/releases/{target}".encode("ascii")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": unquote(raw.decode("ascii")),  # by the server, before the app sees it
        "raw_path": raw,
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("192.0.2.1", 50000),
        "server": ("testserver", 80),
    }
    sent: list[Any] = []
    received = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive() -> dict[str, Any]:
        if not received:
            await asyncio.Event().wait()  # it stays connected until it has everything
        return received.pop()

    async def send(message: Any) -> None:
        sent.append(message)

    asyncio.run(http.app(scope, receive, send))  # type: ignore[arg-type]
    body = b"".join(message.get("body", b"") for message in sent[1:])
    return httpx.Response(sent[0]["status"], headers=sent[0]["headers"], content=body)


def test_an_address_is_taken_as_it_is_sent(http: TestClient) -> None:
    assert ask(http, "latest.json").json() == {"version": "0.2.0"}
    assert ask(http, APPIMAGE.replace("_", "%5F")).status_code == 200


def test_the_manifest_is_for_anyone_and_never_kept(http: TestClient) -> None:
    response = http.get("/releases/latest.json")
    assert (response.status_code, response.json()) == (200, {"version": "0.2.0"})
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store, must-revalidate"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "content-disposition" not in response.headers


@pytest.mark.parametrize("name", PACKAGES)
def test_a_package_is_for_anyone_and_can_be_kept(http: TestClient, name: str) -> None:
    response = http.get(f"/releases/{name}")
    assert (response.status_code, response.text) == (200, f"the bytes of {name}")
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"
    file = name.rpartition("/")[2]
    assert response.headers["content-disposition"] == f'attachment; filename="{file}"'


@pytest.mark.parametrize("name", ["latest.json", APPIMAGE])
def test_head_says_the_same_without_the_contents(http: TestClient, name: str) -> None:
    whole, head = http.get(f"/releases/{name}"), http.head(f"/releases/{name}")
    assert (head.status_code, head.content) == (200, b"")
    assert head.headers == whole.headers
    assert int(head.headers["content-length"]) == len(whole.content)


def test_a_download_can_be_resumed(http: TestClient) -> None:
    response = http.get(f"/releases/{APPIMAGE}", headers={"range": "bytes=4-8"})
    assert (response.status_code, response.text) == (206, "bytes")


def test_a_token_makes_no_difference(http: TestClient) -> None:
    for token in ("token", "wrong"):
        headers = {"authorization": f"Bearer {token}"}
        for name in ("latest.json", APPIMAGE):
            assert http.get(f"/releases/{name}", headers=headers).status_code == 200
        assert is_refused(http.get("/releases/nothing.json", headers=headers))


def test_it_can_only_be_read(http: TestClient, folder: Path) -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for name in ("latest.json", APPIMAGE, f"{TAG}/new.exe"):
            assert http.request(method, f"/releases/{name}").status_code == 405
    assert not (folder / TAG / "new.exe").exists()
    assert (folder / APPIMAGE).exists()


@pytest.mark.parametrize("releases_dir", [None, "nowhere"])
def test_without_a_folder_there_are_no_releases(
    boot: Callable[..., Client], tmp_path: Path, releases_dir: str | None
) -> None:
    http = boot(releases_dir=releases_dir and tmp_path / releases_dir).http
    for name in ("latest.json", APPIMAGE, "", "../data/workspace.db"):
        assert is_refused(ask(http, name))
        assert http.head(f"/releases/{name}").status_code == 404


def test_the_web_client_does_not_answer_for_a_release(http: TestClient) -> None:
    assert "Workbench" in http.get("/runs/abc").text
    for path in ("/releases", "/releases/", "/releases/v9.9.9", "/releases/abc/def"):
        assert is_refused(http.get(path))
    # A line break is where the route's own pattern ends.
    for target in ("%0A", "a%0Ab", "latest.json%0A", f"{APPIMAGE}%0A", "/latest.json%0A"):
        response = ask(http, target)
        assert (response.status_code, "Workbench" in response.text) == (404, False)


# All of these exist, so that it isn't for want of a file that they are refused.
@pytest.mark.parametrize(
    "name",
    [
        "index.html",
        "workspace.db",
        ".env",
        "other.json",
        "loose.AppImage",
        f"{TAG}/index.html",
        f"{TAG}/app.js",
        f"{TAG}/app.css",
        f"{TAG}/icon.svg",
        f"{TAG}/workspace.db",
        f"{TAG}/.env",
        f"{TAG}/.hidden.rpm",
        f"{TAG}/.rpm",
        f"{TAG}/latest.json",
        f"{TAG}/a.rpm.html",
        f"{TAG}/a.RPM",
        f"{TAG}/a b.rpm",
        f"{TAG}/é.rpm",
        f"{TAG}/deeper/a.rpm",
        f"{TAG}.staging/a.rpm",
        "0.2.0/a.rpm",
        "v0.2/a.rpm",
        "v0.2.0.1/a.rpm",
        "v0.2.0-/a.rpm",
        "v٣.2.0/a.rpm",
        "latest/a.rpm",
        ".hidden/a.rpm",
    ],
)
def test_whatever_else_is_in_the_folder_stays_there(
    http: TestClient, folder: Path, name: str
) -> None:
    put(folder, name)
    assert is_refused(ask(http, quote(name)))
    assert find_release_file(folder, name) is None


@pytest.mark.parametrize(
    "path",
    [
        "../secret.rpm",
        "%2e%2e/secret.rpm",
        "%2E%2E%2Fsecret.rpm",
        "%252e%252e/secret.rpm",
        "..%5csecret.rpm",
        f"{TAG}/../latest.json",
        f"{TAG}/%2e%2e/latest.json",
        f"{TAG}/%2e%2e/%2e%2e/secret.rpm",
        f"{TAG}/..%2f..%2fsecret.rpm",
        f"{TAG}%5ca.rpm",
        f"%2e/{APPIMAGE}",
        f"{TAG}/%2e/a.rpm",
        "./latest.json",
        "/latest.json",
        "%2flatest.json",
        "latest.json/",
        "latest.json%00",
        "latest.json%00.rpm",
        f"/{APPIMAGE}",
        f"{APPIMAGE}/",
        f"{APPIMAGE}%00",
        f"{TAG}//RS3-Workbench_0.2.0_amd64.AppImage",
        "%2fetc%2fpasswd",
    ],
)
def test_no_address_leads_out_of_the_folder_or_has_a_second_spelling(
    http: TestClient, folder: Path, path: str
) -> None:
    put(folder.parent, "secret.rpm")
    put(folder, "..\\secret.rpm")
    put(folder, f"{TAG}\\a.rpm")
    put(folder, f"{TAG}/a.rpm")
    assert is_refused(ask(http, path))


def test_a_link_leads_nowhere(http: TestClient, folder: Path) -> None:
    outside = folder.parent / "outside"
    put(outside, "a.rpm")
    put(folder, "private.db")
    links = {
        f"{TAG}/outside.rpm": outside / "a.rpm",
        f"{TAG}/inside.rpm": folder / "private.db",
        f"{TAG}/broken.rpm": folder / "nowhere",
        "v3.0.0": outside,
        "v4.0.0": folder / TAG,
    }
    for name, target in links.items():
        (folder / name).symlink_to(target)
    (folder / TAG / "loop.rpm").symlink_to(folder / TAG / "loop.rpm")
    (folder / "latest.json").unlink()
    (folder / "latest.json").symlink_to(folder / "private.db")
    for name in (*links, "v3.0.0/a.rpm", f"v4.0.0/{APPIMAGE}", f"{TAG}/loop.rpm", "latest.json"):
        assert is_refused(http.get(f"/releases/{name}"))


def test_the_folder_itself_can_be_a_link(http: TestClient, folder: Path) -> None:
    folder.rename(folder.parent / "elsewhere")
    folder.symlink_to(folder.parent / "elsewhere")
    assert http.get(f"/releases/{APPIMAGE}").status_code == 200


def test_only_files_are_handed_out(http: TestClient, folder: Path) -> None:
    (folder / TAG / "folder.rpm").mkdir()
    os.mkfifo(folder / TAG / "pipe.rpm")  # reading it would never end
    unreadable = folder / TAG / "unreadable.rpm"
    unreadable.write_text(SECRET)
    unreadable.chmod(0)
    names = ["folder.rpm", "pipe.rpm", "x" * 300 + ".rpm"]
    if os.geteuid():  # root may read anything
        names.append("unreadable.rpm")
    for name in names:
        assert is_refused(http.get(f"/releases/{TAG}/{name}"))


def test_it_never_gives_away_the_data(boot: Callable[..., Client], tmp_path: Path) -> None:
    """Not even if it is told to look for releases there."""
    http = boot(releases_dir=tmp_path / "data").http
    for name in ("workspace.db", "knowledge.db", "principals.json", "backups/workspace.db"):
        assert is_refused(http.get(f"/releases/{name}"))


def test_it_is_not_part_of_the_api(http: TestClient) -> None:
    assert not any("releases" in path for path in http.get("/openapi.json").json()["paths"])
