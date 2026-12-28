"""Jagex Platform player data: skills and quest progress for one character."""

from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ValidationError

from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.errors import NotFoundError, UpstreamError

PLAYER_DATA_URL = "https://secure.runescape.com/m=adventurers-log/api/v1/playerData/{rsn}"


class SkillLevel(BaseModel):
    level: int
    xp: float


class QuestProgress(BaseModel):
    quest_id: int
    title: str
    status: Literal["COMPLETED", "STARTED", "NOT_STARTED"]
    # Jagex's own verdict on whether every prerequisite is met.
    eligible: bool | None = None
    qp: int = 0


class PlayerData(BaseModel):
    name: str
    skills: dict[str, SkillLevel]
    # By id: a quest that was removed can have the same title as the one that replaced it.
    quests: dict[str, QuestProgress]
    qp: int | None = None
    qp_max: int | None = None


def parse_player_data(payload: Any) -> PlayerData:
    if not isinstance(payload, dict):
        raise UpstreamError("Jagex returned an unexpected player payload")
    if "error" in payload:
        raise _player_error(str(payload["error"]))
    try:
        skills = {
            # Unrecognised skills are kept under their raw name rather than dropped.
            canonical_skill(key) or key: SkillLevel(
                level=value["level"],
                xp=value["fine_xp"] / 10,  # fine_xp counts tenths
            )
            for key, value in payload["skills"].items()
        }
        quests = {
            str(int(quest_id)): QuestProgress(
                quest_id=int(quest_id),
                title=value["title"],
                status=value["status"],
                eligible=value.get("eligible"),
                qp=value.get("qp") or 0,
            )
            for quest_id, value in payload["quests"].items()
        }
        return PlayerData(
            name=payload.get("name", ""),
            skills=skills,
            quests=quests,
            qp=payload.get("qp"),
            qp_max=payload.get("qp_max"),
        )
    except (KeyError, TypeError, ValueError, AttributeError, ValidationError) as exc:
        raise UpstreamError(f"Jagex player data had an unexpected shape ({exc!r})") from exc


def _player_error(code: str) -> NotFoundError | UpstreamError:
    if code == "PLAYER_NOT_FOUND":
        return NotFoundError("No RuneScape character with that name was found", jagex_code=code)
    hint = " (is the RuneMetrics profile private?)" if "PRIVATE" in code else ""
    return UpstreamError(f"Jagex could not provide player data: {code}{hint}", jagex_code=code)


class JagexPlatformClient:
    def __init__(self, client: PoliteClient) -> None:
        self._client = client

    async def fetch_player(self, rsn: str) -> PlayerData:
        url = PLAYER_DATA_URL.format(rsn=quote(rsn, safe=""))
        try:
            payload = await self._client.get_json(
                url, {"includeSkills": "true", "includeQuests": "true"}
            )
        except UpstreamError as exc:
            body = exc.details.get("body")
            if isinstance(body, dict) and "error" in body:
                raise _player_error(str(body["error"])) from exc
            raise
        return parse_player_data(payload)
