"""Stand-ins for the outside world, and the steps that several test modules share."""

import asyncio
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from rs3_workbench.adapters.wiki_bucket import BucketClient
from rs3_workbench.adapters.wiki_catalogues import CATALOGUES
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import WikiPages
from rs3_workbench.clock import iso
from rs3_workbench.db.connection import Database
from rs3_workbench.db.quest_order import quest_order_state
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.seed import seed_golden

START = datetime(2026, 12, 23, 10, 15, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeUpstream(httpx.AsyncBaseTransport):
    """Every outside service. Offline until a test registers a handler for a host."""

    def __init__(self) -> None:
        self.handlers: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        handler = self.handlers.get(request.url.host)
        if handler is None:
            raise httpx.ConnectError("offline in tests", request=request)
        return handler(request)


class Client:
    """One browser tab: it has its own selected character and sends it with every request."""

    def __init__(
        self, http: TestClient, account_id: str = "", headers: dict[str, str] | None = None
    ) -> None:
        self.http = http
        self.account_id = account_id
        self.headers = headers or {}

    def request(self, method: str, path: str, status: int = 200, **kwargs: Any) -> Any:
        params = {"account_id": self.account_id, **kwargs.pop("params", {})}
        headers = {**self.headers, **kwargs.pop("headers", {})}
        response = self.http.request(
            method, f"/api{path}", params=params, headers=headers, **kwargs
        )
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    def get(self, path: str, status: int = 200, **params: Any) -> Any:
        return self.request("GET", path, status, params=params)

    def post(self, path: str, status: int = 200, params: Any = None, **body: Any) -> Any:
        return self.request("POST", path, status, json=body, params=params or {})

    def put(self, path: str, status: int = 200, **body: Any) -> Any:
        return self.request("PUT", path, status, json=body)

    def as_account(self, account_id: str) -> "Client":
        return Client(self.http, account_id, self.headers)

    def with_token(self, token: str) -> "Client":
        """The same server, reached by whoever holds this access token."""
        return Client(self.http, self.account_id, {"Authorization": f"Bearer {token}"})

    def add_account(
        self, rsn: str, mode: str = "main", *, is_members: bool = True, group_id: str | None = None
    ) -> "Client":
        body = {
            "rsn": rsn,
            "account_mode": mode,
            "is_members": is_members,
            "group_id": group_id,
        }
        return self.as_account(self.post("/accounts", 201, **body)["id"])


class ScriptedModel(httpx.AsyncBaseTransport):
    """A model that answers with prepared turns, and records what it was sent."""

    def __init__(self) -> None:
        self.turns: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        # There are servers that send all of it at once, whatever they are asked for.
        self.can_stream = True

    def says(self, text: str) -> None:
        self.turns.append({"message": {"content": text}, "finish_reason": "stop"})

    def calls(self, *calls: tuple[str, dict[str, Any]]) -> None:
        wire = [
            {"id": f"c{i}", "function": {"name": name, "arguments": json.dumps(arguments)}}
            for i, (name, arguments) in enumerate(calls)
        ]
        self.turns.append(
            {"message": {"content": None, "tool_calls": wire}, "finish_reason": "tool_calls"}
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen"}]})
        self.requests.append(json.loads(request.content))
        # Keep repeating the last turn, to catch a loop that never ends.
        reply = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        if self.can_stream and self.requests[-1].get("stream") and "message" in reply:
            return httpx.Response(200, headers=EVENT_STREAM, content=_in_pieces(reply))
        return httpx.Response(200, json={"choices": [reply]})

    def tool_results(self) -> list[str]:
        return [m["content"] for m in self.requests[-1]["messages"] if m["role"] == "tool"]


EVENT_STREAM = {"Content-Type": "text/event-stream"}


def _in_pieces(reply: dict[str, Any]) -> bytes:
    """The same turn as a server streams it: a few characters at a time."""
    text, calls = reply["message"]["content"] or "", reply["message"].get("tool_calls", [])
    deltas: list[dict[str, Any]] = [
        {"content": text[start : start + 7]} for start in range(0, len(text), 7)
    ]
    for index, call in enumerate(calls):
        arguments = call["function"]["arguments"]
        name = {"name": call["function"]["name"], "arguments": ""}
        deltas.append({"tool_calls": [{"index": index, "id": call["id"], "function": name}]})
        for part in (arguments[:5], arguments[5:]):
            deltas.append({"tool_calls": [{"index": index, "function": {"arguments": part}}]})
    chunks: list[dict[str, Any]] = [{"choices": [{"delta": delta}]} for delta in deltas]
    chunks.append({"choices": [{"delta": {}, "finish_reason": reply["finish_reason"]}]})
    return b"".join(f"data: {json.dumps(chunk)}\n\n".encode() for chunk in chunks) + DONE


DONE = b"data: [DONE]\n\n"


class FakeWiki(httpx.AsyncBaseTransport):
    """Enough of the Action API and Bucket extension to drive a sync."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.changes: list[dict[str, Any]] = []
        self.pages: dict[str, tuple[int, str]] = {}
        # Title -> page id. A moved page keeps its id; see ``move``.
        self.ids: dict[str, int] = {}
        # Title -> where it leads.
        self.redirects: dict[str, str] = {}
        self.buckets: dict[str, list[dict[str, Any]]] = {}
        # What ``action=parse`` answers, by title; see ``render``.
        self.rendered: dict[str, dict[str, Any]] = {}
        # What ``list=search`` answers, by the words that are looked for.
        self.found: dict[str, list[dict[str, Any]]] = {}
        self.page_size = 500
        self.fail_when: str | None = None
        self.queries: list[dict[str, str]] = []

    def change(self, rcid: int, title: str, minutes_ago: float = 1, **extra: Any) -> None:
        stamp = iso(self.clock() - timedelta(minutes=minutes_ago))
        self.changes.append({"rcid": rcid, "title": title, "timestamp": stamp, "ns": 0, **extra})

    def id_of(self, title: str) -> int:
        return self.ids.setdefault(title, 1000 + len(self.ids))

    def move(self, rcid: int, old: str, new: str) -> None:
        """Rename a page without leaving a redirect."""
        self.change(
            rcid,
            old,
            type="log",
            logtype="move",
            pageid=self.id_of(old),
            logparams={"target_ns": 0, "target_title": new, "suppressredirect": True},
        )
        self.ids[new] = self.ids.pop(old)
        if old in self.pages:
            self.pages[new] = self.pages.pop(old)

    def render(self, title: str, html: str, revid: int = 1, **extra: Any) -> None:
        """Give a page its text as the wiki shows it."""
        self.rendered[title] = {
            "title": title,
            "pageid": self.id_of(title),
            "revid": revid,
            "displaytitle": title,
            "sections": [],
            "text": html,
            **extra,
        }

    def count(self, text: str) -> int:
        return sum(text in str(query) for query in self.queries)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return self.answer(request)

    def answer(self, request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        self.queries.append(query)
        if self.fail_when and self.fail_when in str(query):
            return httpx.Response(500)
        if query["action"] == "parse":
            if query["page"] not in self.rendered:
                error = {"code": "missingtitle", "info": "The page you specified doesn't exist."}
                return httpx.Response(200, json={"error": error})
            return httpx.Response(200, json={"parse": self.rendered[query["page"]]})
        if query["action"] == "bucket":
            return httpx.Response(200, json=self._bucket(query["query"]))
        if query.get("meta") == "siteinfo":
            return httpx.Response(200, json={"curtimestamp": iso(self.clock())})
        if query.get("list") == "search":
            hits = self.found.get(query["srsearch"], [])[: int(query["srlimit"])]
            return httpx.Response(200, json={"query": {"search": hits}})
        if query.get("list") == "recentchanges":
            return httpx.Response(200, json=self._recent_changes(query))
        if query.get("list") == "embeddedin":
            return httpx.Response(200, json=self._embedded_in(query))
        return httpx.Response(200, json=self._revisions(query))

    def _embedded_in(self, query: dict[str, str]) -> dict[str, Any]:
        template = "{{" + query["eititle"].removeprefix("Template:")
        found = sorted(title for title, (_, text) in self.pages.items() if template in text)
        start = int(query.get("eicontinue", 0))
        payload: dict[str, Any] = {
            "query": {
                "embeddedin": [{"ns": 0, "title": t} for t in found[start:][: self.page_size]]
            }
        }
        if start + self.page_size < len(found):
            payload["continue"] = {"eicontinue": str(start + self.page_size), "continue": "-||"}
        return payload

    def _recent_changes(self, query: dict[str, str]) -> dict[str, Any]:
        assert query["rcdir"] == "older"
        window = [c for c in self.changes if query["rcend"] <= c["timestamp"] <= query["rcstart"]]
        window.sort(key=lambda c: (c["timestamp"], c["rcid"]), reverse=True)
        start = int(query.get("rccontinue", 0))
        payload: dict[str, Any] = {
            "query": {"recentchanges": window[start : start + self.page_size]}
        }
        if start + self.page_size < len(window):
            payload["continue"] = {"rccontinue": str(start + self.page_size), "continue": "-||"}
        return payload

    def _revisions(self, query: dict[str, str]) -> dict[str, Any]:
        if "pageids" in query:
            titles_by_id = {page_id: title for title, page_id in self.ids.items()}
            return {
                "query": {
                    "pages": [
                        {"pageid": page_id, "title": titles_by_id[page_id]}
                        if page_id in titles_by_id
                        else {"pageid": page_id, "missing": True}
                        for page_id in map(int, query["pageids"].split("|"))
                    ]
                }
            }
        asked = query["titles"].split("|")
        assert len(asked) <= 50
        titles = dict.fromkeys(self.redirects.get(title, title) for title in asked)
        redirects = [{"from": t, "to": self.redirects[t]} for t in asked if t in self.redirects]
        pages = []
        for title in titles:
            if title not in self.pages:
                pages.append({"title": title, "missing": True})
                continue
            revid, text = self.pages[title]
            revision = {"revid": revid, "slots": {"main": {"content": text}}}
            pages.append({"title": title, "pageid": self.id_of(title), "revisions": [revision]})
        return {"query": {"redirects": redirects, "pages": pages}}

    def _bucket(self, query: str) -> dict[str, Any]:
        found = re.match(r"bucket\('(\w+)'\)", query)
        assert found
        if found[1] not in self.buckets:
            return {"error": f"Bucket {found[1]} does not exist."}
        rows = self.buckets[found[1]]
        if "bucket.Or(" in query:
            wanted = {
                (column, value.casefold())
                for column, value in re.findall(r"\{'(\w+)','((?:[^'\\]|\\.)*)'\}", query)
            }
            columns = {column for column, _ in wanted}
            rows = [
                r
                for r in rows
                if any((c, str(r[c]).replace("'", "\\'").casefold()) in wanted for c in columns)
            ]
        paging = re.search(r"\.orderBy\('page_name','asc'\)\.limit\((\d+)\)\.run\(\)$", query)
        assert paging
        if start := re.search(r"\{'page_name','>=','((?:[^'\\]|\\.)*)'\}", query):
            rows = [r for r in rows if r["page_name"] >= start[1].replace("\\'", "'")]
        return {"bucket": sorted(rows, key=lambda r: r["page_name"])[: int(paging[1])]}


def serve_catalogues(wiki: FakeWiki) -> None:
    """Something in each of the catalogues, which a download refuses to do without."""
    fixture = Path(__file__).parent / "fixtures" / "knowledge_graph.json"
    data = json.loads(fixture.read_text("utf-8"))
    for catalogue in CATALOGUES.values():
        wiki.buckets |= {bucket: data["buckets"][bucket] for bucket in catalogue.buckets}
    wiki.pages |= {title: (1, text) for title, text in data["pages"].items()}


class HeldWiki(FakeWiki):
    """Doesn't answer until told to."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.asked = asyncio.Event()
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.asked.set()
        await self.release.wait()
        return self.answer(request)


def sync_with(
    knowledge: Database,
    wiki: FakeWiki,
    clock: FakeClock,
    buckets: type[BucketClient] = BucketClient,
) -> WikiSync:
    client = PoliteClient(user_agent="tests", min_interval_s=0, max_retries=0, transport=wiki)
    return WikiSync(knowledge, client, buckets(client), WikiPages(client), clock)


def order_text(*first: str, total: int = 302) -> str:
    """The progression guide's table: these quests, then made-up ones to reach a real length."""
    names = [*first, *(f"Filler {n}" for n in range(len(first) + 1, total + 1))]
    rows = "".join(
        f'|- data-rowid="{name}"\n|{{{{QuestIcon|{name}}}}}\n|{{{{NA}}}}\n|Short\n'
        f"|{{{{Optimal Quest/qp|1}}}}\n|{{{{NA}}}}\n"
        for name in names
    )
    return f'{{| class="wikitable oqg-table"\n! Quest\n{rows}|}}'


def hold_guides(knowledge: Database, wiki: FakeWiki, clock: FakeClock) -> None:
    """Seed the bundled guides and quest order, with the wiki serving the very same revisions."""
    seed_golden(knowledge, clock=clock)
    with knowledge.read() as conn:
        order = quest_order_state(conn)
        assert order
        wiki.pages[order.page_name] = (order.revid, order_text())
        wiki.ids[order.page_name] = order.page_id
        for row in conn.execute("SELECT * FROM quest_quick_guides"):
            wiki.pages[row["guide_title"]] = (row["source_revid"], "unchanged")
            wiki.ids[row["guide_title"]] = row["source_page_id"]
            wiki.pages[row["quest_page"]] = (row["quest_revid"], "unchanged")


def propose(
    player: Client, model: ScriptedModel, kind: str, payload: dict[str, Any]
) -> dict[str, Any]:
    model.turns.clear()
    model.calls(("propose_action", {"proposal_type": kind, "payload": payload}))
    model.says("Shall I?")
    run_id = None
    if kind in ("add_pin", "set_step_checked", "push_detour"):
        (selected,) = player.get("/runs")
        run_id = selected["id"]
    answer = player.post("/ask", question="Please do it", run_id=run_id)
    assert len(answer["proposals"]) == 1, model.tool_results()
    return answer["proposals"][0]


def chat(player: Client, message: str, **body: Any) -> list[dict[str, Any]]:
    """Everything that is told while a question is answered."""
    response = player.http.post(
        "/api/chat/stream",
        params={"account_id": player.account_id},
        headers=player.headers,
        json={"message": message, **body},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for frame in response.text.split("\n\n")[:-1]:
        if frame.startswith(":"):
            continue
        name, data = frame.split("\n")
        events.append(json.loads(data.removeprefix("data: ")))
        assert name == f"event: {events[-1]['type']}"
    return events


def undo(player: Client, applied: dict[str, Any], status: int = 200) -> Any:
    """As the Ask bar does it: with the version it was told when applying."""
    return player.post(
        "/proposals/undo",
        status,
        proposal_id=applied["proposal_id"],
        post_apply_version=applied["post_apply_version"],
    )


def add_shared(player: Client, name: str) -> dict[str, Any]:
    """Put an item on the list of the group this player is in."""
    accounts = {a["id"]: a for a in player.get("/accounts")}
    group = accounts[player.account_id]["group_id"]
    return player.post("/wishlist", 201, item_name=name, owner_type="group", group_id=group)


def player_payload(
    skills: dict[str, int] | None = None, quests: dict[str, str] | None = None
) -> dict[str, Any]:
    """A Jagex Platform response in its real shape."""
    return {
        "name": "Test",
        "skills": {
            key: {"level": level, "fine_xp": level * 1000} for key, level in (skills or {}).items()
        },
        "quests": {
            str(number): {
                "title": title,
                "status": status,
                "eligible": status != "NOT_STARTED",
                "difficulty": 0,
                "members": True,
                "qp": 1,
            }
            for number, (title, status) in enumerate((quests or {}).items(), start=1)
        },
        "qp": 10,
        "qp_max": 400,
    }


def serve_players(upstream: FakeUpstream, players: dict[str, dict[str, Any]]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        rsn = request.url.path.rsplit("/", 1)[1]
        if rsn not in players:
            return httpx.Response(404, json={"error": "PLAYER_NOT_FOUND"})
        return httpx.Response(200, json=players[rsn])

    upstream.handlers["secure.runescape.com"] = handler


def serve_prices(upstream: FakeUpstream, prices: dict[int, dict[str, int | None]]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        stamp = int(START.timestamp()) - 60
        data = {
            str(item): {"highTime": stamp, "lowTime": stamp, **quote}
            for item, quote in prices.items()
        }
        return httpx.Response(200, json={"data": data})

    upstream.handlers["prices.runescape.wiki"] = handler
