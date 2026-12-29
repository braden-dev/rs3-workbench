"""Polite async HTTP for every upstream the workbench talks to.

One request in flight per host, a minimum gap between requests, bounded retries that honour
``Retry-After``, and MediaWiki's habit of reporting errors in an HTTP 200 body.
"""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from rs3_workbench.errors import UpstreamError

log = logging.getLogger(__name__)

WIKI_API_URL = "https://runescape.wiki/api.php"

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
RETRYABLE_WIKI_ERRORS = frozenset({"maxlag", "ratelimited", "readonly"})
MAX_BACKOFF_S = 60.0

# Called before each request, retries included. It may refuse with an ``UpstreamError``, which
# leaves everything as if the wiki hadn't answered.
BeforeRequest = Callable[[], None]

# None for those who may ask as often as they like.
_before_wiki_request: ContextVar[BeforeRequest | None] = ContextVar(
    "before_wiki_request", default=None
)


@contextmanager
def counting_wiki_requests(before_request: BeforeRequest) -> Iterator[None]:
    """Has this called before every request to the wiki that is made in here, however deep down.
    Others who ask it at the same time are not concerned."""
    token = _before_wiki_request.set(before_request)
    try:
        yield
    finally:
        _before_wiki_request.reset(token)


class PoliteClient:
    def __init__(
        self,
        *,
        user_agent: str,
        min_interval_s: float = 1.0,
        max_retries: int = 3,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout_s,
            transport=transport,
            follow_redirects=True,
        )
        self._min_interval_s = min_interval_s
        self._max_retries = max_retries
        self._sleep = sleep
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last_finished: dict[str, float] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_json(
        self,
        url: str,
        params: Mapping[str, Any] | None = None,
        *,
        retry_payload: Callable[[Any], str | None] = lambda _payload: None,
        before_request: BeforeRequest | None = None,
    ) -> Any:
        """GET and decode JSON. ``retry_payload`` may name a transient error found in a body.

        With ``before_request`` a redirect is an error: following it would take another request.
        """
        host = httpx.URL(url).host
        # Held across retries: backing off means the whole host backs off.
        async with self._locks[host]:
            for attempt in range(self._max_retries + 1):
                if before_request:
                    before_request()
                await self._pace(host)
                retry_after: float | None = None
                try:
                    response = await self._http.get(
                        url, params=params, follow_redirects=before_request is None
                    )
                except httpx.TransportError as exc:
                    reason = f"{type(exc).__name__} contacting {host}"
                    status = None
                else:
                    status = response.status_code
                    retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
                    if status < 300:
                        payload = _decode(response, host)
                        transient = retry_payload(payload)
                        if transient is None:
                            return payload
                        reason = f"{host} reported '{transient}'"
                    else:
                        reason = f"{host} answered HTTP {status}"
                        if status not in RETRYABLE_STATUS:
                            raise UpstreamError(
                                reason, status=status, body=_error_body(response), host=host
                            )
                finally:
                    self._last_finished[host] = time.monotonic()

                if attempt == self._max_retries:
                    raise UpstreamError(
                        f"{reason} (gave up after {attempt + 1} attempts)", status=status, host=host
                    )
                delay = min(retry_after if retry_after is not None else 2.0**attempt, MAX_BACKOFF_S)
                log.info("%s; retrying in %.1fs", reason, delay)
                await self._sleep(delay)
        raise AssertionError("unreachable")

    async def _pace(self, host: str) -> None:
        last = self._last_finished.get(host)
        if last is not None:
            remaining = self._min_interval_s - (time.monotonic() - last)
            if remaining > 0:
                await self._sleep(remaining)

    async def wiki(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Call the wiki's Action API and raise on an ``error`` member, whatever the status."""
        payload = await self.get_json(
            WIKI_API_URL,
            {"format": "json", "formatversion": 2, "maxlag": 5, **params},
            retry_payload=_transient_wiki_error,
            before_request=_before_wiki_request.get(),
        )
        if not isinstance(payload, dict):
            raise UpstreamError("The wiki returned an unexpected payload")
        if "error" in payload:
            code, info = _wiki_error(payload["error"])
            raise UpstreamError(f"Wiki API error: {info}", wiki_code=code)
        return payload


def _wiki_error(error: Any) -> tuple[str, str]:
    # Core MediaWiki sends an object; the Bucket extension sends a bare string.
    if isinstance(error, dict):
        return str(error.get("code", "unknown")), str(error.get("info", error))
    return "bucket", str(error)


def _transient_wiki_error(payload: Any) -> str | None:
    if isinstance(payload, dict) and "error" in payload:
        code, _ = _wiki_error(payload["error"])
        if code in RETRYABLE_WIKI_ERRORS:
            return code
    return None


def _decode(response: httpx.Response, host: str) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise UpstreamError(f"{host} returned a body that is not JSON", host=host) from exc


def _error_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text[:300]


def _retry_after_seconds(header: str | None) -> float | None:
    if not header:
        return None
    try:
        return max(0.0, float(header))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(header)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
