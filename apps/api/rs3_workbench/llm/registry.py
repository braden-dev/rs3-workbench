"""Saved provider profiles, and turning one into an adapter."""

import sqlite3
from typing import Any, Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.config import Settings
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import ForbiddenError, NotFoundError, ValidationFailedError
from rs3_workbench.llm.adapters.anthropic_api import DEFAULT_BASE_URL, AnthropicAPIAdapter
from rs3_workbench.llm.adapters.cli_subscription import CLISubscriptionAdapter
from rs3_workbench.llm.adapters.null_provider import NullLLMAdapter
from rs3_workbench.llm.adapters.openai_compat import OpenAICompatibleAdapter
from rs3_workbench.llm.destinations import ApprovedDestinations, check_url, origin
from rs3_workbench.llm.ports import LLMPort
from rs3_workbench.llm.schemas import AdapterType

ENV_PROFILE_ID = "env"
OFF_PROFILE_ID = "off"
_BUILTIN_IDS = (ENV_PROFILE_ID, OFF_PROFILE_ID)
_OPENAI_ORIGIN = ("https", "api.openai.com", 443)


class ProfileOptions(BaseModel):
    """Adapter-specific extras (``extra_config_json``)."""

    model_config = {"extra": "forbid"}

    # None = send it to everything except OpenAI itself, which rejects unknown fields.
    send_thinking_flag: bool | None = None
    cli: Literal["claude", "codex"] = "claude"


class ProfileDraft(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    adapter_type: AdapterType
    base_url: str | None = None
    model: str = ""
    enable_thinking: bool = False
    options: ProfileOptions = Field(default_factory=ProfileOptions)

    @field_validator("base_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        return check_url(value) if value else None


class LlmProfile(ProfileDraft):
    id: str
    is_default: bool = False
    # Built-in profiles come from the environment and can't be edited.
    is_builtin: bool = False


class ProviderRegistry:
    def __init__(
        self,
        workspace: Database,
        settings: Settings,
        clock: Clock = utcnow,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._db = workspace
        self._settings = settings
        self._clock = clock
        self._transport = transport
        self.destinations = ApprovedDestinations(settings)

    # -- profiles

    def profiles(self) -> list[LlmProfile]:
        """Saved profiles plus the built-ins, with exactly one marked as the default."""
        settings = self._settings
        env = LlmProfile(
            id=ENV_PROFILE_ID,
            name="Server default",
            adapter_type="openai_compat" if settings.model_server_url else "null",
            base_url=settings.model_server_url,
            model=settings.llm_model,
            is_builtin=True,
        )
        off = LlmProfile(id=OFF_PROFILE_ID, name="AI off", adapter_type="null", is_builtin=True)
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM llm_profiles ORDER BY name COLLATE NOCASE"
            ).fetchall()
        is_configured = settings.model_server_url and (
            {"desktop_llm_url", "llm_base_url", "llm_model"} & settings.model_fields_set
        )
        default_id = next(
            (row["id"] for row in rows if row["is_default"]),
            ENV_PROFILE_ID if is_configured else OFF_PROFILE_ID,
        )
        saved = [_profile(row) for row in rows if row["id"] not in _BUILTIN_IDS]
        return [
            profile.model_copy(update={"is_default": profile.id == default_id})
            for profile in (*saved, env, off)
        ]

    def profile(self, profile_id: str | None = None) -> LlmProfile:
        """One profile, or the default when no id is given."""
        for profile in self.profiles():
            if profile.id == profile_id or (profile_id is None and profile.is_default):
                return profile
        raise NotFoundError("Unknown AI profile", profile_id=profile_id)

    def save(self, draft: ProfileDraft, profile_id: str | None = None) -> LlmProfile:
        if profile_id in _BUILTIN_IDS:
            raise ValidationFailedError("Built-in profiles are set through the environment")
        if draft.base_url:
            self.destinations.require(draft.base_url)
        values = (
            draft.name,
            draft.adapter_type,
            draft.base_url,
            draft.model,
            draft.enable_thinking,
            draft.options.model_dump_json(),
        )
        with self._db.write() as conn:
            if profile_id is None:
                profile_id = str(uuid4())
                conn.execute(
                    "INSERT INTO llm_profiles (name, adapter_type, base_url, model,"
                    " enable_thinking, extra_config_json, id, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, profile_id, iso(self._clock())),
                )
            else:
                changed = conn.execute(
                    "UPDATE llm_profiles SET name = ?, adapter_type = ?, base_url = ?, model = ?,"
                    " enable_thinking = ?, extra_config_json = ? WHERE id = ?",
                    (*values, profile_id),
                ).rowcount
                if not changed:
                    raise NotFoundError("Unknown AI profile", profile_id=profile_id)
        return self.profile(profile_id)

    def make_default(self, profile_id: str) -> LlmProfile:
        self.profile(profile_id)  # 404s on unknown ids
        with self._db.write() as conn:
            conn.execute("UPDATE llm_profiles SET is_default = 0")
            if profile_id in _BUILTIN_IDS:
                # Only a marker for the choice; the real values still come from the settings.
                conn.execute(
                    "INSERT OR IGNORE INTO llm_profiles (id, name, adapter_type, created_at)"
                    " VALUES (?, ?, 'null', ?)",
                    (profile_id, profile_id, iso(self._clock())),
                )
            conn.execute("UPDATE llm_profiles SET is_default = 1 WHERE id = ?", (profile_id,))
        return self.profile()

    def delete(self, profile_id: str) -> None:
        with self._db.write() as conn:
            if not conn.execute("DELETE FROM llm_profiles WHERE id = ?", (profile_id,)).rowcount:
                raise NotFoundError("Unknown AI profile", profile_id=profile_id)

    # -- adapters

    def adapter(self, profile: ProfileDraft) -> LLMPort:
        """Checks the address again: the approved list may be shorter than when it was saved."""
        match profile.adapter_type:
            case "openai_compat":
                base_url = profile.base_url or self._settings.model_server_url
                if not base_url:
                    raise ForbiddenError("No model server is set in the desktop app")
                self.destinations.require(base_url)
                is_openai = origin(base_url) == _OPENAI_ORIGIN
                wants_flag = profile.options.send_thinking_flag
                return OpenAICompatibleAdapter(
                    base_url=base_url,
                    api_key=self._key_for(base_url),
                    send_thinking_flag=not is_openai if wants_flag is None else wants_flag,
                    token_limit_field="max_completion_tokens" if is_openai else "max_tokens",
                    transport=self._transport,
                )
            case "anthropic":
                base_url = profile.base_url or DEFAULT_BASE_URL
                self.destinations.require(base_url)
                return AnthropicAPIAdapter(api_key=self._key_for(base_url), base_url=base_url)
            case "cli_subscription":
                return CLISubscriptionAdapter(
                    cli=profile.options.cli,
                    is_allowed=self._settings.allow_local_cli_adapter
                    and self._settings.is_single_user_local,
                )
            case "null":
                return NullLLMAdapter()

    def _key_for(self, base_url: str) -> str | None:
        """Keys are tied to the service they belong to.

        An approved server is trusted with questions, not with another service's credentials.
        """
        settings = self._settings
        owners: list[tuple[str | None, SecretStr | None]] = [
            (settings.llm_api_key_url, settings.llm_api_key),
            (DEFAULT_BASE_URL, settings.anthropic_api_key),
            ("https://api.openai.com", settings.openai_api_key),
            ("https://openrouter.ai", settings.openrouter_api_key),
        ]
        for url, key in owners:
            if url and key and key.get_secret_value() and origin(url) == origin(base_url):
                return key.get_secret_value()
        return None


def _profile(row: sqlite3.Row) -> LlmProfile:
    fields: dict[str, Any] = {
        key: row[key]
        for key in ("id", "name", "adapter_type", "base_url", "model", "enable_thinking")
    }
    options = ProfileOptions.model_validate_json(row["extra_config_json"])
    return LlmProfile(**fields, options=options)
