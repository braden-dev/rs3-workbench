"""Shared fixtures: a real app on temporary databases, with every upstream faked."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rs3_workbench.adapters.wiki_bucket import BucketClient
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import WikiPages
from rs3_workbench.config import REPO_ROOT, Settings
from rs3_workbench.db.connection import Database, open_knowledge
from rs3_workbench.main import create_app
from rs3_workbench.services import build_services
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki, ScriptedModel

LLM_VARIABLES = (
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def make_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Settings]:
    for name in LLM_VARIABLES:
        monkeypatch.delenv(name, raising=False)

    def make(**overrides: Any) -> Settings:
        values = {
            "data_dir": tmp_path / "data",
            "docs_dir": REPO_ROOT / "docs",
            "web_dist_dir": tmp_path / "no-web-build",
            "player_sync_minutes": 0,
            "allowed_hosts": ["testserver"],
            "upstream_min_interval_s": 0,
            "upstream_max_retries": 0,
            **overrides,
        }
        return Settings(_env_file=None, **values)

    return make


@pytest.fixture
def boot(
    make_settings: Callable[..., Settings], clock: FakeClock, upstream: FakeUpstream
) -> Iterator[Callable[..., Client]]:
    """Start the app; calling it again restarts it on the same data directory."""
    running: list[TestClient] = []

    def stop() -> None:
        while running:
            running.pop().__exit__(None, None, None)

    def start(*, llm: httpx.AsyncBaseTransport | None = None, **settings: Any) -> Client:
        stop()
        app = create_app(
            make_settings(**settings),
            lambda s: build_services(
                s, clock=clock, upstream_transport=upstream, llm_transport=llm
            ),
        )
        http = TestClient(app, client=("127.0.0.1", 50000))
        http.__enter__()
        running.append(http)
        return Client(http)

    yield start
    stop()


@pytest.fixture
def client(boot: Callable[..., Client]) -> Client:
    """A running app with the golden fixtures loaded and no characters."""
    started = boot()
    started.post("/sync/seed-fixtures")
    return started


@pytest.fixture
def wiki(clock: FakeClock) -> FakeWiki:
    return FakeWiki(clock)


@pytest.fixture
def knowledge(tmp_path: Path, clock: FakeClock) -> Iterator[Database]:
    db = open_knowledge(tmp_path / "knowledge.db")
    yield db
    db.close()


@pytest.fixture
def sync(knowledge: Database, wiki: FakeWiki, clock: FakeClock) -> WikiSync:
    client = PoliteClient(user_agent="tests", min_interval_s=0, max_retries=0, transport=wiki)
    return WikiSync(knowledge, client, BucketClient(client, page_size=2), WikiPages(client), clock)


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


@pytest.fixture
def player(boot: Callable[..., Client], model: ScriptedModel) -> Client:
    client = boot(llm=model)
    client.post("/sync/seed-fixtures")
    client.post("/llm/profiles/env/default")
    return client.add_account("Iron A", "ironman")


@pytest.fixture
def team(client: Client) -> tuple[Client, Client]:
    group = client.post("/groups", 201, name="The Bois", mode="group_ironman")["id"]
    return (
        client.add_account("Player A", "group_ironman", group_id=group),
        client.add_account("Player B", "group_ironman", group_id=group),
    )
