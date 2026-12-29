"""Reports cross character boundaries only for their author and the administrator."""

import base64
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from rs3_workbench.core.feedback import MAX_IMAGE
from tests.blockers.test_01_access import People, entry, write_principals
from tests.fakes import Client


def data_url(raw: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


PNG = b"\x89PNG\r\n\x1a\n" + bytes(12)


def test_feedback_inbox(boot: Callable[..., Client], tmp_path: Path) -> None:
    principals = write_principals(
        tmp_path / "test.json",
        entry("admin", is_admin=True),
        entry("alice", "Alice RS"),
        entry("bob", "Bob RS"),
    )
    server = boot(mode="server", published_host="0.0.0.0", principals_file=principals)
    people = People(server)
    alice, bob, admin = people.alice, people.bob, people.admin
    json_headers = {"Content-Type": "application/json"}
    for field in ({"context": {"tab": "\ud800"}}, {"message": "\ud800"}, {"account_id": "\ud800"}):
        body = {"kind": "bug", "message": "hi", **field}
        err = alice.request(
            "POST", "/feedback", 422, content=json.dumps(body), headers=json_headers
        )
        assert "Report text must be valid UTF-8" in json.dumps(err)
        assert admin.get("/feedback") == {"open_count": 0, "reports": []}
    draft = dict(
        kind="bug",
        message="  My map disappeared.  ",
        screenshot_data_url=data_url(PNG),
        context={
            "tab": "run",
            "token": "private",
            "Cookie": "private",
            "nested": {"auth": "private"},
        },
    )
    alice.post("/feedback", 404, account_id=bob.account_id, **draft)
    report = alice.post("/feedback", 201, account_id=alice.account_id, **draft)
    assert report["principal_id"] == "alice"
    assert report["rsn"] == "Alice RS"
    assert report["message"] == "My map disappeared."
    assert report["context"] == {"tab": "run"}
    assert "screenshot_path" not in report
    assert list((tmp_path / "data" / "feedback").iterdir()) == [
        tmp_path / "data" / "feedback" / f"{report['id']}.png"
    ]
    path = "/feedback/" + report["id"]
    image = path + "/screenshot"
    assert bob.get("/feedback") == {"open_count": 0, "reports": []}
    bob.get(image, 404, format="data_url")
    bob.get(image, 404)
    for person in (alice, admin):
        assert person.get(image, format="data_url") == {
            "data_url": data_url(PNG),
            "mime_type": "image/png",
        }
        raw = person.http.get("/api" + image, headers=person.headers)
        assert raw.content == PNG
        assert raw.headers["X-Content-Type-Options"] == "nosniff"
        assert raw.headers["Content-Type"] == "image/png"
    bob_report = bob.post("/feedback", 201, kind="feedback", message="New idea")
    admin.get(f"/feedback/{bob_report['id']}/screenshot", 404)
    assert admin.get("/feedback")["reports"][0]["id"] == bob_report["id"]
    assert len(admin.get("/feedback", kind="bug")["reports"]) == 1
    err = admin.request(
        "PATCH",
        path,
        422,
        content=json.dumps({"status": "open", "admin_note": "\ud800"}),
        headers=json_headers,
    )
    assert "Report text must be valid UTF-8" in json.dumps(err)
    change = {"status": "resolved", "admin_note": "checked"}
    alice.request("PATCH", path, 403, json=change)
    admin.request("PATCH", path, 422, json={"status": "wrong"})
    admin.request("PATCH", path, json=change)
    assert admin.request("PATCH", path, json={"status": "dismissed"})["admin_note"] == "checked"
    assert admin.get("/feedback")["open_count"] == 1
    own = alice.get("/feedback")
    assert own["open_count"] == 0
    assert own["reports"][0]["admin_note"] is None
    assert own["reports"][0]["status"] == "dismissed"
    assert admin.request("GET", "/feedback", params={"status": "resolved"})["reports"] == []


@pytest.mark.parametrize(
    "invalid",
    [
        {"message": "   "},
        {"message": "\u001c"},
        {"message": "a" * 4001},
        {"kind": "other"},
        {"context": {"tab": "x" * 5000}},
        {"screenshot_data_url": data_url(PNG, "image/jpeg")},
        {"screenshot_data_url": "data:image/png;base64,%%%"},
        {"screenshot_data_url": data_url(b"<svg/>", "image/svg+xml")},
        {"screenshot_data_url": data_url(b"RIFF1234oops", "image/webp")},
        {"screenshot_data_url": data_url(PNG + bytes(MAX_IMAGE + 1 - len(PNG)))},
    ],
)
def test_feedback_validation(client: Client, invalid: dict[str, object]) -> None:
    client.post("/feedback", 422, **{"message": "Bug", "kind": "bug", **invalid})
    assert client.get("/feedback")["reports"] == []


@pytest.mark.parametrize(
    ("raw", "mime"),
    [
        (PNG + bytes(MAX_IMAGE - len(PNG)), "image/png"),
        (b"\xff\xd8\xff\xe0", "image/jpeg"),
        (b"RIFF1234WEBPVP8 ", "image/webp"),
    ],
    ids=["limit", "jpeg", "webp"],
)
def test_attachment_round_trip(client: Client, raw: bytes, mime: str) -> None:
    image = data_url(raw, mime)
    report = client.post(
        "/feedback", 201, kind="feedback", message="Idea", screenshot_data_url=image
    )
    assert (
        client.get(f"/feedback/{report['id']}/screenshot", format="data_url")["data_url"] == image
    )


def test_oversized_screenshot_does_not_echo_upload(client: Client) -> None:
    error = client.post(
        "/feedback",
        422,
        kind="bug",
        message="hi",
        screenshot_data_url=data_url(PNG + bytes(MAX_IMAGE)),
    )
    assert len(json.dumps(error)) < 500
