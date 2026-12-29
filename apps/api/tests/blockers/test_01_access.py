"""P0: naming a character isn't permission to use it, and only approved servers are contacted."""

import json
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rs3_workbench.api.auth import AccessConfigError
from rs3_workbench.config import REPO_ROOT, Settings
from rs3_workbench.main import create_app
from tests.fakes import Client, ScriptedModel

PROXY, STRANGER = "192.0.2.10", "192.0.2.99"
GATEWAY, NEIGHBOUR = "10.213.83.1", "10.213.83.7"  # the host and another container


def write_principals(path: Path, *entries: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"principals": list(entries)}))
    return path


def entry(name: str, *accounts: str, **extra: Any) -> dict[str, Any]:
    digest = sha256(f"{name}-token".encode()).hexdigest()
    return {"id": name, "accounts": list(accounts), "token_sha256": digest, **extra}


@pytest.fixture
def principals(tmp_path: Path) -> Path:
    return write_principals(
        tmp_path / "principals.json",
        entry("admin", is_admin=True),
        entry("alice", "Alice RS"),
        entry("bob", "bob rs"),
    )


@pytest.fixture
def server(boot: Callable[..., Client], principals: Path, model: ScriptedModel) -> Client:
    return boot(llm=model, mode="server", published_host="0.0.0.0", principals_file=principals)


class People:
    """An administrator and two players, each signed in as themselves."""

    def __init__(self, server: Client) -> None:
        self.admin = server.with_token("admin-token")
        self.admin.post("/sync/seed-fixtures")
        self.group = self.admin.post("/groups", 201, name="Bois", mode="group_ironman")["id"]
        alice_id = self.admin.add_account("Alice RS", "group_ironman").account_id
        bob_id = self.admin.add_account("Bob RS", "group_ironman").account_id
        self.alice = server.with_token("alice-token").as_account(alice_id)
        self.bob = server.with_token("bob-token").as_account(bob_id)


@pytest.fixture
def people(server: Client) -> People:
    return People(server)


# ------------------------------------------------------------------- who is asking


def test_nobody_gets_in_without_proving_who_they_are(server: Client) -> None:
    server.get("/health")  # the only thing that answers strangers
    for client in (server, server.with_token("guess"), server.with_token("")):
        for path in (
            "/accounts",
            "/session",
            "/llm/status",
            "/sync/status",
            "/runs",
            "/wiki/search",
        ):
            assert client.get(path, 401)["error"]["code"] == "unauthenticated"
        client.post("/accounts", 401, rsn="Mine", account_mode="main", is_members=True)
    # A header naming somebody means nothing unless that has been set up.
    response = server.http.get("/api/session", headers={"X-Forwarded-User": "admin"})
    assert response.status_code == 401


def test_every_route_needs_a_principal(server: Client) -> None:
    contract = server.http.app.openapi()
    checked = 0
    for path, operations in contract["paths"].items():
        for method in operations:
            if path == "/api/health":
                continue
            url = re.sub(r"\{\w+\}", "x", path)
            response = server.http.request(method.upper(), url, json={})
            assert response.status_code == 401, f"{method} {path}: {response.status_code}"
            checked += 1
    assert checked > 30


def test_each_principal_sees_only_their_own_characters(people: People) -> None:
    assert people.alice.get("/session") == {"principal_id": "alice", "is_admin": False}
    assert [a["rsn"] for a in people.alice.get("/accounts")] == ["Alice RS"]
    assert [a["rsn"] for a in people.bob.get("/accounts")] == ["Bob RS"]
    assert len(people.admin.get("/accounts")) == 2


def test_one_principal_cannot_read_as_another(people: People) -> None:
    run = people.bob.post("/runs", 201, title="Bob's secret plan")
    intruder = people.alice.as_account(people.bob.account_id)
    for path in ("/runs", f"/runs/{run['id']}", "/wishlist", "/quests", "/routines", "/pulse"):
        response = intruder.http.get(
            f"/api{path}", params={"account_id": intruder.account_id}, headers=intruder.headers
        )
        assert response.status_code == 404, path
        assert "Bob" not in response.text
    people.alice.get(f"/runs/{run['id']}", 404)
    intruder.get("/items/acquisition", 404, item="Rune bar")
    intruder.get("/places/resolve", 404, title="Bob")
    intruder.get("/travel/near", 404, x=3209, y=3495)
    intruder.get("/travel/unlocks", 404)
    intruder.get("/skilling/overview", 404)
    intruder.get("/skilling/Farming", 404)
    intruder.get("/skilling/history", 404)
    intruder.put("/skilling/Farming/goal", 404, target_type="level", target_value=80)
    intruder.request("DELETE", "/skilling/Farming/goal", 404)
    intruder.post("/ask", 404, question="What is Bob up to?", run_id=run["id"])


def test_one_principal_cannot_write_as_another(people: People) -> None:
    run = people.bob.post("/runs", 201, title="Bob's run", steps=["One"])
    item = people.bob.post("/wishlist", 201, item_name="Rune bar")
    intruder = people.alice.as_account(people.bob.account_id)
    step = run["steps"][0]["id"]
    for client in (intruder, people.alice):
        client.put(
            f"/runs/{run['id']}/steps/{step}", 404, checked=True, expected_version=run["version"]
        )
        client.post(f"/runs/{run['id']}/finish", 404, expected_version=run["version"])
        unlocks = f"/accounts/{people.bob.account_id}/unlocks"
        client.put(unlocks, 404, **{"lodestone:varrock": True})
        client.post(f"{unlocks}/bulk", 404, updates={"lodestone:varrock": True})
        client.request(
            "DELETE", f"/wishlist/{item['id']}", 404, params={"expected_version": item["version"]}
        )
    intruder.post("/runs", 404, title="Planted")
    intruder.post("/wishlist", 404, item_name="Planted")
    intruder.post("/quests/launch", 404, quest="Chef's Assistant")
    path = f"/accounts/{people.bob.account_id}"
    people.alice.request("PATCH", path, 404, json={"is_members": False})
    people.alice.post(f"{path}/sync", 404)
    # Nothing Alice tried left a trace.
    assert people.bob.get("/runs")[0]["version"] == run["version"]
    assert [i["item_name"] for i in people.bob.get("/wishlist")] == ["Rune bar"]
    assert people.bob.get("/accounts")[0]["is_members"] is True


def test_only_administrators_manage_characters_and_groups(people: People) -> None:
    new = {"account_mode": "main", "is_members": True}
    for account in (people.alice, people.bob):  # their own one included
        for target in (people.alice.account_id, people.bob.account_id):
            account.request("DELETE", f"/accounts/{target}", 403)
        account.post("/accounts", 403, rsn="Another", **new)
        account.post("/groups", 403, name="Mine", mode="clan_party")
    assert len(people.admin.get("/accounts")) == 2

    own = f"/accounts/{people.alice.account_id}"
    people.alice.request("PATCH", own, 403, json={"group_id": people.group})
    people.admin.request("PATCH", own, json={"group_id": people.group})
    assert [g["id"] for g in people.alice.get("/groups")] == [people.group]
    assert people.bob.get("/groups") == []  # not even its name
    people.alice.request("PATCH", own, json={"group_id": None})  # leaving is always allowed
    people.alice.request("PATCH", own, 403, json={"group_id": people.group})
    people.admin.request("DELETE", own, 204)


def test_only_administrators_configure_providers_and_syncs(
    people: People, model: ScriptedModel
) -> None:
    draft = {
        "name": "Mine",
        "adapter_type": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "model": "m",
    }
    for player in (people.alice, people.bob):
        player.get("/llm/profiles", 403)
        player.get("/llm/destinations", 403)
        player.post("/llm/profiles", 403, **draft)
        player.post("/llm/models", 403, **draft)
        player.request("PUT", "/llm/profiles/env", 403, json=draft)
        player.request("DELETE", "/llm/profiles/env", 403)
        player.post("/llm/profiles/env/default", 403)
        player.post("/sync/seed-fixtures", 403)
        player.post("/sync/incremental", 403)
        player.post("/sync/buckets", 403, buckets=[])
    assert model.requests == []

    people.admin.post("/llm/profiles/env/default")
    assert people.admin.get("/llm/status")["profile"]["base_url"]
    seen = people.alice.get("/llm/status")
    assert (seen["profile"]["base_url"], seen["health"]["detail"]) == (None, "")


# ------------------------------------------------------------------- how they prove it


def start(settings: Settings, peer: str) -> TestClient:
    return TestClient(create_app(settings), client=(peer, 1234))


def test_identity_header_is_believed_only_from_the_proxy(
    make_settings: Callable[..., Settings], principals: Path, tmp_path: Path
) -> None:
    def settings(name: str) -> Settings:
        return make_settings(
            data_dir=tmp_path / name,
            mode="server",
            published_host="0.0.0.0",
            principals_file=principals,
            identity_header="X-Auth-User",
            trusted_proxies=PROXY,
        )

    with start(settings("a"), PROXY) as proxied:
        session = proxied.get("/api/session", headers={"X-Auth-User": "alice"})
        assert session.json() == {"principal_id": "alice", "is_admin": False}
        for headers in (
            {},
            {"X-Auth-User": ""},
            {"X-Auth-User": "mallory"},
            [("X-Auth-User", "alice"), ("X-Auth-User", "admin")],  # smuggled past the proxy
        ):
            assert proxied.get("/api/session", headers=headers).status_code == 401
    with start(settings("b"), STRANGER) as direct:
        for headers in ({"X-Auth-User": "admin"}, {"X-Auth-User": "admin", "X-Real-IP": PROXY}):
            assert direct.get("/api/session", headers=headers).status_code == 401


IN_CONTAINER = {"mode": "server", "published_host": "127.0.0.1"}


@pytest.mark.parametrize(
    ("overrides", "complaint"),
    [
        ({"host": "0.0.0.0"}, "RS3WB_PRINCIPALS_FILE"),
        ({"mode": "server"}, "RS3WB_PRINCIPALS_FILE"),
        ({"mode": "server", "published_host": "0.0.0.0"}, "RS3WB_PRINCIPALS_FILE"),
        ({"mode": "server", "published_host": "192.168.1.20"}, "RS3WB_PRINCIPALS_FILE"),
        ({"principals_file": "nowhere.json"}, "Cannot read"),
        ({"principals": [{"id": "a", "token": "oops"}]}, "not a valid principals file"),
        ({"principals": [{"id": "a"}]}, "Nobody could sign in"),
        ({"principals": [{"id": "a"}], "identity_header": "X-User"}, "RS3WB_TRUSTED_PROXIES"),
        # Half of a sign-in proxy must never end up as "everyone is the administrator".
        ({"identity_header": "X-User"}, "RS3WB_TRUSTED_PROXIES, RS3WB_PRINCIPALS_FILE"),
        ({**IN_CONTAINER, "identity_header": "X-User"}, "RS3WB_PRINCIPALS_FILE"),
        ({**IN_CONTAINER, "identity_header": " "}, "RS3WB_PRINCIPALS_FILE"),
        ({**IN_CONTAINER, "trusted_proxies": PROXY}, "RS3WB_IDENTITY_HEADER"),
        (
            {
                **IN_CONTAINER,
                "identity_header": "X-User",
                "trusted_proxies": PROXY,
                "allowed_hosts": "rs3.example",
            },
            "RS3WB_PRINCIPALS_FILE",
        ),
        (
            {
                "principals": [{"id": "a"}],
                "identity_header": "X-User",
                "trusted_proxies": "0.0.0.0/0",
                "allowed_hosts": "rs3.example",
            },
            "every address",
        ),
        ({**IN_CONTAINER, "host_gateway": "10.213.83.0/24"}, "one IP address"),
    ],
)
def test_unsafe_access_settings_refuse_to_start(
    make_settings: Callable[..., Settings],
    tmp_path: Path,
    overrides: dict[str, Any],
    complaint: str,
) -> None:
    if entries := overrides.pop("principals", None):
        overrides["principals_file"] = write_principals(tmp_path / "p.json", *entries)
    with pytest.raises(AccessConfigError, match=complaint) as caught:
        create_app(make_settings(**overrides))
    assert "oops" not in str(caught.value)  # a token pasted by mistake isn't logged


def test_standalone_has_one_local_administrator(
    boot: Callable[..., Client], make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    for settings in ({}, {"mode": "server", "published_host": "127.0.0.1"}):
        client = boot(**settings)
        assert client.get("/session") == {"principal_id": "local", "is_admin": True}
        # Something passed the request on, so it needn't come from this machine.
        for header in ("X-Forwarded-For", "Forwarded", "Via"):
            response = client.http.get("/api/session", headers={header: "for=203.0.113.5"})
            assert response.status_code == 401
        rebound = client.http.get("/api/session", headers={"Host": "evil.example"})
        assert rebound.status_code == 400
    with start(make_settings(data_dir=tmp_path / "other"), STRANGER) as remote:
        assert remote.get("/api/session").status_code == 401


@pytest.mark.parametrize(
    ("overrides", "peer", "status"),
    [
        ({**IN_CONTAINER, "host_gateway": GATEWAY}, GATEWAY, 200),
        ({**IN_CONTAINER, "host_gateway": GATEWAY}, "127.0.0.1", 200),
        ({**IN_CONTAINER, "host_gateway": GATEWAY}, "::1", 200),
        ({**IN_CONTAINER, "host_gateway": GATEWAY}, NEIGHBOUR, 401),
        ({**IN_CONTAINER, "host_gateway": GATEWAY}, "not-an-address", 401),
        # Nothing says which peer is the host, so none of them is taken for it.
        (IN_CONTAINER, GATEWAY, 401),
        (IN_CONTAINER, NEIGHBOUR, 401),
        # Outside a container there is no gateway to trust.
        ({"host_gateway": GATEWAY}, GATEWAY, 401),
    ],
)
def test_only_this_machine_is_the_local_administrator(
    make_settings: Callable[..., Settings], overrides: dict[str, Any], peer: str, status: int
) -> None:
    with start(make_settings(**overrides), peer) as client:
        assert client.get("/api/session").status_code == status
        assert client.get("/api/accounts").status_code == status
        headers = {"X-Forwarded-For": "127.0.0.1"}
        assert client.get("/api/session", headers=headers).status_code == 401


def test_a_gateway_is_no_substitute_for_signing_in(
    make_settings: Callable[..., Settings], principals: Path
) -> None:
    shared = {**IN_CONTAINER, "host_gateway": GATEWAY, "principals_file": principals}
    with start(make_settings(**shared), GATEWAY) as client:
        assert client.get("/api/session").status_code == 401


def test_compose_publishes_on_loopback_unless_told_otherwise() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text()
    assert '- "${RS3WB_BIND:-127.0.0.1}:${RS3WB_PORT:-8000}:8000"' in compose
    # The app is told the same address, and won't start on any other without principals.
    assert "RS3WB_PUBLISHED_HOST: ${RS3WB_BIND:-127.0.0.1}" in compose
    # And the one address that this machine's own connections come from.
    assert "RS3WB_HOST_GATEWAY: ${RS3WB_HOST_GATEWAY:-10.213.83.1}" in compose
    assert "gateway: ${RS3WB_HOST_GATEWAY:-10.213.83.1}" in compose


# ------------------------------------------------------------------- where it may connect


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:22",
        "http://192.168.1.1",
        "http://gpu:8889/v1",  # another port
        "https://gpu:8888/v1",  # another scheme
        "http://gpu:8888/admin",  # outside the approved path
        "http://gpu:8888/v1/../admin",
        "http://gpu:8888/v1/%2e%2e/admin",
        "http://gpu:8888/v1evil",
        "http://gpu.evil.example:8888/v1",
        "http://api.openai.com/v1",
    ],
)
def test_unapproved_model_servers_are_never_contacted(
    boot: Callable[..., Client], url: str
) -> None:
    contacted: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        contacted.append(str(request.url))
        return httpx.Response(200, json={"data": []})

    client = boot(llm=httpx.MockTransport(record), llm_allowed_urls="http://gpu:8888/v1")
    draft = {"name": "X", "adapter_type": "openai_compat", "base_url": url, "model": "m"}
    for path in ("/llm/profiles", "/llm/models"):
        response = client.http.post(f"/api{path}", json=draft)
        assert response.status_code in (403, 422), response.text
    response = client.http.post("/api/llm/models", json={**draft, "adapter_type": "anthropic"})
    assert response.status_code in (403, 422)
    assert contacted == []
    client.post("/llm/models", **{**draft, "base_url": "http://gpu:8888/v1"})
    assert contacted == ["http://gpu:8888/v1/models"]


def test_an_approval_that_was_withdrawn_stops_a_saved_profile(boot: Callable[..., Client]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"contacted {request.url}")

    draft = {"name": "GPU", "adapter_type": "openai_compat", "model": "m"}
    client = boot(llm_allowed_urls="http://gpu:8888/v1")
    saved = client.post("/llm/profiles", 201, base_url="http://gpu:8888/v1", **draft)
    client.post(f"/llm/profiles/{saved['id']}/default")

    client = boot(llm=httpx.MockTransport(refuse))
    status = client.get("/llm/status")
    assert status["is_offline"] is True
    assert "not approved" in status["health"]["detail"]
    client.add_account("Main A").post("/ask", 403, question="Hello?")


def test_an_approved_server_cannot_redirect_elsewhere(boot: Callable[..., Client]) -> None:
    contacted: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        contacted.append(request.url.host)
        return httpx.Response(307, headers={"Location": "http://169.254.169.254/"})

    client = boot(llm=httpx.MockTransport(redirect), llm_allowed_urls="http://gpu:8888")
    for adapter in ("openai_compat", "anthropic"):
        draft = {"name": "X", "adapter_type": adapter, "base_url": "http://gpu:8888", "model": "m"}
        client.http.post("/api/llm/models", json=draft)
    assert set(contacted) <= {"gpu"}
