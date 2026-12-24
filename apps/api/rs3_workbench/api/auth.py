"""Turning a request into a ``Principal``.

A standalone workbench, reachable only from its own machine, has one principal: whoever is
sitting there. Anything else needs a principals file, and each request must prove who it is
from, by bearer token or by an identity header set by a trusted reverse proxy.
"""

import hmac
import logging
from hashlib import sha256
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)
from pathlib import Path

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from rs3_workbench.api.security import is_forwarded
from rs3_workbench.config import DeploymentMode, Settings, is_loopback_host
from rs3_workbench.core.principal import LOCAL_ADMIN, Principal
from rs3_workbench.errors import UnauthenticatedError

log = logging.getLogger(__name__)

_Address = IPv4Address | IPv6Address


class AccessConfigError(RuntimeError):
    """The access settings are missing or contradictory. The app refuses to start."""


class _PrincipalEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    is_admin: bool = False
    accounts: list[str] = Field(default_factory=list)
    # SHA-256 of a long random token, so that reading the file doesn't give access.
    token_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class _PrincipalsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principals: list[_PrincipalEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _are_distinct(self) -> "_PrincipalsFile":
        tokens = [entry.token_sha256 for entry in self.principals if entry.token_sha256]
        for values in ([entry.id for entry in self.principals], tokens):
            if len(set(values)) != len(values):
                raise ValueError("every principal needs its own id and its own token")
        return self


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self._by_id: dict[str, Principal] = {}
        self._by_token: list[tuple[str, Principal]] = []
        self._identity_header = settings.identity_header.strip()
        # Checked before anything can settle for the local administrator.
        self._proxies = _trusted_proxies(settings)
        self._host_gateway = _host_gateway(settings)
        self._is_standalone = settings.is_standalone
        if self._is_standalone:
            return
        if settings.principals_file is None:
            raise AccessConfigError(
                "This workbench would be reachable from other machines, but nothing says who may "
                "use it. Set RS3WB_PRINCIPALS_FILE, or bind to 127.0.0.1. See 'Who can reach it' "
                "in the README."
            )
        for entry in _read(settings.principals_file):
            principal = Principal(entry.id, entry.is_admin, frozenset(entry.accounts))
            self._by_id[entry.id] = principal
            if entry.token_sha256:
                self._by_token.append((entry.token_sha256, principal))
        if not self._identity_header and not self._by_token:
            raise AccessConfigError(
                "Nobody could sign in: give the principals a token_sha256, or set "
                "RS3WB_IDENTITY_HEADER"
            )

    def authenticate(self, request: Request) -> Principal:
        if self._is_standalone:
            return self._local_admin(request)
        if authorization := request.headers.get("authorization"):
            return self._from_token(authorization)
        if self._identity_header:
            return self._from_proxy(request)
        raise UnauthenticatedError("Sign in to use this workbench")

    def _local_admin(self, request: Request) -> Principal:
        if is_forwarded(request) or not self._is_this_machine(_peer(request)):
            log.warning(
                "Refused a request from %s, which is not known to be this machine. In a container, "
                "RS3WB_HOST_GATEWAY says which address the host connects from.",
                request.client.host if request.client else "an unknown address",
            )
            raise UnauthenticatedError(
                "This workbench is set up for one person on its own machine. To reach it through "
                "a proxy, set RS3WB_PRINCIPALS_FILE."
            )
        return LOCAL_ADMIN

    def _from_token(self, authorization: str) -> Principal:
        scheme, _, token = authorization.partition(" ")
        digest = sha256(token.strip().encode()).hexdigest()
        found = None
        for known, principal in self._by_token:  # no early exit: timing reveals nothing
            if hmac.compare_digest(known, digest):
                found = principal
        if scheme.lower() != "bearer" or found is None:
            raise UnauthenticatedError("That access token is not valid")
        return found

    def _from_proxy(self, request: Request) -> Principal:
        values = request.headers.getlist(self._identity_header)
        if not values or not self._is_trusted_peer(request):
            raise UnauthenticatedError("Sign in to use this workbench")
        principal = self._by_id.get(values[0].strip()) if len(values) == 1 else None
        if principal is None:
            raise UnauthenticatedError("You don't have access to this workbench")
        return principal

    def _is_this_machine(self, peer: _Address | None) -> bool:
        """Loopback, or the container's own host. Any other peer on a container network could be
        anything, so it has to sign in."""
        return peer is not None and (is_loopback_host(str(peer)) or peer == self._host_gateway)

    def _is_trusted_peer(self, request: Request) -> bool:
        peer = _peer(request)
        return peer is not None and any(peer in network for network in self._proxies)


def _peer(request: Request) -> _Address | None:
    """Where the connection itself comes from, whatever its headers say."""
    try:
        return ip_address(request.client.host) if request.client else None
    except ValueError:
        return None


def _trusted_proxies(settings: Settings) -> list[IPv4Network | IPv6Network]:
    """The proxies that may name a person, once everything they depend on is in place."""
    header, proxies = settings.identity_header, settings.trusted_proxies
    if not header and not proxies:
        return []
    needed = {
        "RS3WB_IDENTITY_HEADER": header.strip(),
        # Without this, anyone could send the header themselves.
        "RS3WB_TRUSTED_PROXIES": proxies,
        "RS3WB_PRINCIPALS_FILE": settings.principals_file,
        # Without this, a hostile page could rebind its own name here and ride on the visitor's
        # identity.
        "RS3WB_ALLOWED_HOSTS": settings.allowed_hosts,
    }
    if missing := [name for name, value in needed.items() if not value]:
        raise AccessConfigError(
            f"Signing in through a proxy also needs {', '.join(missing)}. "
            "See 'Who can reach it' in the README."
        )
    try:
        networks = [ip_network(proxy) for proxy in proxies]
    except ValueError as exc:
        raise AccessConfigError(f"RS3WB_TRUSTED_PROXIES: {exc}") from exc
    if any(network.prefixlen == 0 for network in networks):
        raise AccessConfigError("RS3WB_TRUSTED_PROXIES must not cover every address")
    return networks


def _host_gateway(settings: Settings) -> _Address | None:
    if settings.mode is not DeploymentMode.SERVER or not settings.host_gateway:
        return None
    try:
        return ip_address(settings.host_gateway)
    except ValueError as exc:
        raise AccessConfigError(f"RS3WB_HOST_GATEWAY must be one IP address: {exc}") from exc


def _read(path: Path) -> list[_PrincipalEntry]:
    try:
        return _PrincipalsFile.model_validate_json(path.read_bytes()).principals
    except OSError as exc:
        raise AccessConfigError(f"Cannot read RS3WB_PRINCIPALS_FILE: {exc}") from exc
    except ValidationError as exc:
        # Only where and why: the rejected values could include a token.
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'file'}: {error['msg']}"
            for error in exc.errors(include_input=False)
        )
        raise AccessConfigError(f"{path} is not a valid principals file: {problems}") from exc
