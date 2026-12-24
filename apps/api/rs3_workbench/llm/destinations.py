"""Which model servers this workbench may contact.

Whoever configures a provider makes *the server* send requests, from inside the home network.
The addresses it accepts are therefore fixed by the environment, never over HTTP.
"""

import posixpath
from urllib.parse import unquote, urlsplit

from rs3_workbench.config import Settings
from rs3_workbench.errors import ForbiddenError

OFFICIAL_URLS = (
    "https://api.anthropic.com",
    "https://api.openai.com/v1",
    "https://openrouter.ai/api/v1",
)
_DEFAULT_PORTS = {"http": 80, "https": 443}


def check_url(url: str) -> str:
    """A plain http(s) base address, or a ``ValueError`` saying what is wrong with it."""
    parts = urlsplit(url)
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        raise ValueError("must be an http:// or https:// address")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not contain credentials; set API keys in the environment")
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise ValueError("must not contain a query or fragment")
    path = unquote(parts.path)
    if "\\" in url or "%" in path or posixpath.normpath(path or "/") != (path.rstrip("/") or "/"):
        raise ValueError("must have a plain path")
    if any(c.isspace() or not c.isprintable() for c in url):
        raise ValueError("must not contain spaces")
    _ = parts.port  # raises ValueError when it isn't a number
    return url.rstrip("/")


def origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or _DEFAULT_PORTS.get(parts.scheme)


class ApprovedDestinations:
    def __init__(self, settings: Settings) -> None:
        named = (settings.model_server_url, settings.llm_api_key_url)
        extra = [*settings.llm_allowed_urls, *(url for url in named if url)]
        try:
            configured = [check_url(url) for url in extra]
        except ValueError as exc:
            raise RuntimeError(f"LLM_BASE_URL and each of RS3WB_LLM_ALLOWED_URLS {exc}") from exc
        self.urls: list[str] = list(dict.fromkeys([*configured, *OFFICIAL_URLS]))

    def require(self, url: str) -> None:
        """Refuse anything but an approved address or a path below one."""
        try:
            check_url(url)
        except ValueError as exc:
            raise ForbiddenError(f"That address {exc}") from exc
        if not any(_is_within(url, approved) for approved in self.urls):
            raise ForbiddenError(
                "That model server is not approved for this workbench. Add its address to "
                "RS3WB_LLM_ALLOWED_URLS and restart.",
                approved=self.urls,
            )


def _is_within(url: str, approved: str) -> bool:
    path, base = (unquote(urlsplit(u).path).rstrip("/") for u in (url, approved))
    return origin(url) == origin(approved) and (path == base or path.startswith(base + "/"))
