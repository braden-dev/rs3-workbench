"""The app shell: modules, search, travel, accounts, web hosting and request guards."""

import json
import re
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest

from rs3_workbench import __version__
from rs3_workbench.config import REPO_ROOT, Settings
from rs3_workbench.curated import read_gather_sources, read_teleports
from tests.fakes import Client, FakeUpstream, player_payload, serve_players


def test_health_and_modules(client: Client) -> None:
    health = client.get("/health")
    assert (health["status"], health["mode"], health["has_knowledge"]) == ("ok", "local", True)
    assert [m["module_id"] for m in client.get("/modules")] == [
        "quests",
        "skilling",
        "items",
        "routines",
    ]


def test_health_says_which_web_client_is_served(
    boot: Callable[..., Client], tmp_path: Path
) -> None:
    dist = tmp_path / "dist"
    assert boot(web_dist_dir=dist).get("/health")["web_build"] == "dev"

    dist.mkdir()
    page = dist / "index.html"
    page.write_text('<head><meta name="web-build" content="0123456789ab" /></head>')
    client = boot(web_dist_dir=dist)
    assert client.get("/health")["web_build"] == "0123456789ab"
    # One that isn't marked, or not with a hash, goes by its own. Replacing it is noticed.
    builds = []
    for text in ("<head></head>", '<meta name="web-build" content="%VITE_WEB_BUILD%" />'):
        page.write_text(text)
        builds += [client.get("/health")["web_build"] for _ in range(2)]
    assert builds[0] == builds[1] != builds[2] == builds[3]
    assert all(re.fullmatch("[0-9a-f]{12}", build) for build in builds)


def test_every_part_has_the_same_version() -> None:
    """The desktop app compares its version with a server's, and a release's with its own."""
    apps = REPO_ROOT / "apps"
    versions = {
        name: json.loads((apps / name).read_text("utf-8"))["version"]
        for name in (
            "web/package.json",
            "desktop/package.json",
            "desktop/src-tauri/tauri.conf.json",
        )
    }
    for name in ("api/pyproject.toml", "desktop/src-tauri/Cargo.toml"):
        project = tomllib.loads((apps / name).read_text("utf-8"))
        versions[name] = (project.get("project") or project.get("package"))["version"]
    assert set(versions.values()) == {__version__}, versions


def test_web_client_types_match_this_api(client: Client) -> None:
    """If this fails, run ``pnpm gen:api`` in apps/web."""
    contract = json.loads((REPO_ROOT / "apps" / "web" / "openapi.json").read_text("utf-8"))
    assert contract == client.http.app.openapi()  # type: ignore[attr-defined]


def test_local_defaults_are_private(make_settings: Callable[..., Settings]) -> None:
    settings = Settings(_env_file=None)
    assert (settings.host, settings.port, settings.data_dir) == ("127.0.0.1", 8000, Path("data"))
    assert settings.allow_local_cli_adapter is False
    assert settings.auto_sync_hours == 0
    assert settings.is_single_user_local is True
    assert "*" not in settings.effective_allowed_hosts
    assert make_settings(host="0.0.0.0").is_single_user_local is False


def test_allowed_hosts_keep_loopback_for_health_checks(
    make_settings: Callable[..., Settings],
) -> None:
    named = make_settings(mode="server", host="0.0.0.0", allowed_hosts="rs3.example, 192.0.2.7")
    assert {"127.0.0.1", "rs3.example", "192.0.2.7"} <= set(named.effective_allowed_hosts)
    assert "*" not in named.effective_allowed_hosts


def test_empty_environment_variables_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """docker-compose.yml passes every setting through, empty when the user didn't choose one."""
    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("RS3WB_ALLOWED_HOSTS", "")
    settings = Settings(_env_file=None)
    assert settings.model_fields_set == set()
    assert settings.llm_base_url.startswith("http://")


def test_curated_travel_data() -> None:
    teleports = read_teleports(REPO_ROOT / "docs" / "teleports.yaml")
    lodestones = [t for t in teleports if t.kind == "lodestone"]
    assert len(lodestones) >= 25
    assert len(teleports) - len(lodestones) >= 40
    assert all(t.areas and t.tags for t in teleports)
    assert read_gather_sources(REPO_ROOT / "docs" / "gathering.yaml")


def test_entity_search_goes_from_exact_to_fuzzy(client: Client) -> None:
    def first(query: str) -> tuple[str, str]:
        match = client.get("/search", q=query)[0]
        return match["ref"]["name"], match["match"]

    assert first("rune bar") == ("Rune bar", "exact")
    assert first("butter") == ("Pat of butter", "alias")
    assert first("cheesec") == ("Cheesecake", "search")
    for hostile in ('"', "a AND (", "NEAR/", "*", "'; DROP TABLE items;--", ""):
        client.get("/search", q=hostile)


def test_travel_keeps_unknown_apart_from_locked(client: Client, upstream: FakeUpstream) -> None:
    serve_players(upstream, {"Main A": player_payload({}, {"Plague's End": "NOT_STARTED"})})
    player = client.add_account("Main A")

    def prifddinas() -> dict[str, str]:
        options = player.get("/travel", q="Prifddinas")
        return {o["name"]: o["availability"] for o in options}

    assert set(prifddinas().values()) == {"unknown"}
    player.post(f"/accounts/{player.account_id}/sync")
    assert "locked" in prifddinas().values()


def test_manual_unlocks_have_three_states(client: Client) -> None:
    player = client.add_account("Main A")

    def falador() -> tuple[str, str]:
        option = next(
            o for o in player.get("/travel", q="Falador") if o["name"] == "Falador lodestone"
        )
        (key,) = [r["unlock_key"] for r in option["requirements"] if r["unlock_key"]]
        return key, option["availability"]

    key, availability = falador()
    assert availability == "unknown"
    for answer, expected in ((True, "available"), (False, "locked"), (None, "unknown")):
        player.put(f"/accounts/{player.account_id}/unlocks", **{key: answer})
        assert falador()[1] == expected


def test_many_unlocks_at_once_say_what_they_replaced(client: Client) -> None:
    player = client.add_account("Main A")
    path = f"/accounts/{player.account_id}/unlocks"
    a, b, c, other = (
        "lodestone:varrock",
        "lodestone:falador",
        "lodestone:ardougne",
        "lodestone:edgeville",
    )
    player.put(path, **{a: True, b: False, other: True})
    # Whatever the client took them for, these are the ones that were there.
    done = player.post(f"{path}/bulk", updates={a: None, b: True, c: True})
    assert done["previous"] == {a: True, b: False, c: None}
    assert (done["applied"], done["skipped"]) == (3, 0)
    assert done["account"]["unlocks"] == {b: True, c: True, other: True}
    assert done["account"] == client.get("/accounts")[0]


def test_undoing_leaves_alone_what_was_answered_since(client: Client) -> None:
    player = client.add_account("Main A")
    path = f"/accounts/{player.account_id}/unlocks"
    a, b, c = "lodestone:varrock", "lodestone:falador", "lodestone:ardougne"
    player.put(path, **{a: True, b: True, c: False})
    reset = {a: None, b: None, c: None}
    before = player.post(f"{path}/bulk", updates=reset)["previous"]
    player.put(path, **{b: False})  # in another tab
    done = player.post(f"{path}/bulk", updates=before, expected=reset)
    assert (done["applied"], done["skipped"]) == (2, 1)
    assert done["previous"] == {a: None, b: False, c: None}
    assert done["account"]["unlocks"] == {a: True, b: False, c: False}
    # Nor is there anything left for a second time.
    again = player.post(f"{path}/bulk", updates=before, expected=reset)
    assert (again["applied"], again["skipped"]) == (0, 3)
    assert again["account"]["unlocks"] == done["account"]["unlocks"]


@pytest.mark.parametrize(
    "expected",
    [
        {},
        {"lodestone:falador": None},
        {"lodestone:varrock": None, "lodestone:falador": None},
    ],
)
def test_what_is_expected_has_to_be_said_of_each(client: Client, expected: dict[str, None]) -> None:
    player = client.add_account("Main A")
    path = f"/accounts/{player.account_id}/unlocks/bulk"
    player.post(path, 422, updates={"lodestone:varrock": True}, expected=expected)
    assert client.get("/accounts")[0]["unlocks"] == {}


def test_unlocks_reject_unknown_keys_surrogates_and_non_booleans(client: Client) -> None:
    player = client.add_account("Main A")
    path = f"/accounts/{player.account_id}/unlocks"
    bulk = f"{path}/bulk"
    json_headers = {"Content-Type": "application/json"}
    bad_payloads: list[dict[str, object]] = [
        {"skilling:not-real": True},
        {"arbitrary": True},
        {"": True},
        {"lodestone:varrock": True, "skilling:not-real": False},
        {"x" * 100_000: True},
        {f"k{i}": True for i in range(20_000)},
        {"lodestone:varrock": "yes"},
    ]
    for payload in bad_payloads:
        player.put(path, 422, **payload)
        player.post(bulk, 422, updates=payload)
    player.request("PUT", path, 422, content='{"\\ud800": true}', headers=json_headers)
    player.request(
        "POST", bulk, 422, content='{"updates": {"\\ud800": true}}', headers=json_headers
    )
    assert client.get("/accounts")[0]["unlocks"] == {}
    # Valid travel and skilling unlock keys still save cleanly.
    saved = player.put(path, **{"lodestone:varrock": True, "skilling:slayer-helmet": True})
    assert saved["unlocks"] == {"lodestone:varrock": True, "skilling:slayer-helmet": True}


def test_account_sync_failures_keep_the_last_good_data(
    client: Client, upstream: FakeUpstream
) -> None:
    serve_players(upstream, {"Main A": player_payload({"hitpoints": 50, "runecraft": 60})})
    player = client.add_account("Main A")
    synced = player.post(f"/accounts/{player.account_id}/sync")
    assert synced["skills"]["Constitution"]["level"] == 50
    assert synced["skills"]["Runecrafting"]["level"] == 60
    upstream.handlers.clear()
    player.post(f"/accounts/{player.account_id}/sync", 502)
    assert client.get("/accounts")[0]["skills"] == synced["skills"]
    serve_players(upstream, {})
    error = player.post(f"/accounts/{player.account_id}/sync", 404)["error"]
    assert "No RuneScape character" in error["message"]


def test_account_validation(client: Client) -> None:
    client.add_account("Main A")
    duplicate = {"rsn": "main a", "account_mode": "main", "is_members": True}
    client.post("/accounts", 409, **duplicate)
    client.post("/accounts", 422, **{**duplicate, "rsn": "way too long a name"})
    client.post("/accounts", 422, **{**duplicate, "rsn": "../../etc"})


def test_deleting_an_account_removes_its_things(client: Client) -> None:
    player = client.add_account("Main A")
    run = player.post("/runs", 201, title="Plan", steps=["One"])
    player.post(f"/runs/{run['id']}/detours", 201, title="Side", expected_version=run["version"])
    player.post("/wishlist", 201, item_name="Rune bar")
    client.request("DELETE", f"/accounts/{player.account_id}", 204)
    assert client.get("/accounts") == []
    with client.http.app.state.services.workspace.read() as conn:
        for table in ("runs", "run_steps", "wishlist_items"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_other_sites_cannot_change_anything(boot: Callable[..., Client]) -> None:
    client = boot(cors_origins="https://desk.example")
    body = {"name": "G", "mode": "clan_party"}

    def post(origin: str | None) -> int:
        headers = {"origin": origin} if origin else {}
        return client.http.post("/api/groups", json=body, headers=headers).status_code

    assert post("https://evil.example") == 403
    assert post("null") == 403
    assert post("http://testserver") == 201
    assert post("https://desk.example") == 201
    assert post(None) == 201
    rebound = client.http.get("/api/accounts", headers={"host": "evil.example"})
    assert rebound.status_code == 400


def test_serves_the_built_web_client(boot: Callable[..., Client], tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<title>Workbench</title>")
    (dist / "assets" / "app-123.js").write_text("1")
    http = boot(web_dist_dir=dist).http
    for page in ("/", "/items", "/runs/abc"):
        response = http.get(page)
        assert "Workbench" in response.text
        assert response.headers["cache-control"] == "no-cache"
    assert "immutable" in http.get("/assets/app-123.js").headers["cache-control"]
    assert http.get("/assets/missing.js").status_code == 404
    assert http.get("/api/nonsense").status_code == 404
    assert http.get("/api/health").json()["status"] == "ok"
