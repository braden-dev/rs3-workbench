"""Runtime settings for both deployment modes.

``local``  - run directly on the player's machine, bound to loopback, data in ``./data``.
``server`` - home server/Docker. The container listens on all of *its* interfaces;
``published_host`` says which address of the host machine that is published on.

Either is *standalone* (one person, no sign-in) while only its own machine can reach it.
Everything else needs ``principals_file``; see ``api/auth.py``.
"""

from enum import StrEnum
from functools import cached_property
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[2]


class DeploymentMode(StrEnum):
    LOCAL = "local"
    SERVER = "server"


def is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RS3WB_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    mode: DeploymentMode = DeploymentMode.LOCAL
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = Path("data")
    docs_dir: Path = REPO_ROOT / "docs"
    web_dist_dir: Path = REPO_ROOT / "apps" / "web" / "dist"

    # Who may use a workbench that other machines can reach.
    principals_file: Path | None = None
    # A header naming the signed-in person, believed only from these proxies (IPs or CIDRs).
    identity_header: str = ""
    trusted_proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # The host address a container's port is published on. Unknown counts as "not loopback".
    published_host: str = ""
    # The one address that connections from the container's own host come from.
    host_gateway: str = ""

    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Upstream etiquette. Set the contact to something the wiki can reach you on.
    upstream_contact: str = ""
    upstream_min_interval_s: float = 1.0
    upstream_max_retries: int = 3
    upstream_timeout_s: float = 30.0

    # LLM. Keys are only ever read from the environment and never stored or echoed.
    llm_base_url: str = Field("http://127.0.0.1:8888/v1", validation_alias="LLM_BASE_URL")
    llm_model: str = Field("", validation_alias="LLM_MODEL")
    llm_api_key: SecretStr | None = Field(None, validation_alias="LLM_API_KEY")
    openai_api_key: SecretStr | None = Field(None, validation_alias="OPENAI_API_KEY")
    openrouter_api_key: SecretStr | None = Field(None, validation_alias="OPENROUTER_API_KEY")
    anthropic_api_key: SecretStr | None = Field(None, validation_alias="ANTHROPIC_API_KEY")
    llm_deadline_s: float = 90.0
    # Model servers that saved profiles may point at, besides LLM_BASE_URL and the official
    # APIs. The server makes these requests, so the list is set here and not over HTTP.
    llm_allowed_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Shelling out to a personal `claude` login is off unless explicitly enabled,
    # and is additionally refused outside single-user loopback mode.
    allow_local_cli_adapter: bool = False

    @field_validator(
        "cors_origins", "allowed_hosts", "trusted_proxies", "llm_allowed_urls", mode="before"
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @cached_property
    def knowledge_db_path(self) -> Path:
        return self.data_dir / "knowledge.db"

    @cached_property
    def workspace_db_path(self) -> Path:
        return self.data_dir / "workspace.db"

    @property
    def is_standalone(self) -> bool:
        """One person on the machine it runs on, with nobody else able to connect."""
        exposed_on = self.host if self.mode is DeploymentMode.LOCAL else self.published_host
        # Any sign-in setting, even a lone one, says that other people were meant to connect.
        is_shared = self.principals_file or self.identity_header or self.trusted_proxies
        return not is_shared and is_loopback_host(exposed_on)

    @property
    def is_single_user_local(self) -> bool:
        return self.is_standalone and self.mode is DeploymentMode.LOCAL

    @property
    def effective_allowed_hosts(self) -> list[str]:
        """Host allowlist: the guard against DNS rebinding."""
        # Loopback names are always fine: rebinding needs a name the attacker controls.
        if self.allowed_hosts or self.is_standalone:
            return ["127.0.0.1", "localhost", "[::1]", *self.allowed_hosts]
        return ["*"]

    @property
    def user_agent(self) -> str:
        contact = f"; {self.upstream_contact}" if self.upstream_contact else ""
        return f"rs3-workbench/0.1 (self-hosted RuneScape 3 companion{contact})"
