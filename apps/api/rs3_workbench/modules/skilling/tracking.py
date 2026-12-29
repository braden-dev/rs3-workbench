"""Character goals and UTC history. An unchanged sync is an implicit flat interval."""

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rs3_workbench.clock import Clock, iso, parse_iso
from rs3_workbench.core.accounts import Account, get_account
from rs3_workbench.core.skills import SKILLS, canonical_skill
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import ValidationFailedError
from rs3_workbench.modules.skilling.experience import thresholds

Window = Literal["24h", "3d", "7d", "30d", "90d", "1y", "all"]
_DAYS = {"24h": 1, "3d": 3, "7d": 7, "30d": 30, "90d": 90, "1y": 365}


def require_skill(value: str) -> str:
    if name := canonical_skill(value):
        return name
    raise ValidationFailedError("Unknown skill")


class GoalDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: Literal["level", "xp"]
    target_value: int = Field(strict=True, ge=1, le=200_000_000)
    note: str = Field("", max_length=120)


class SkillGoal(GoalDraft):
    skill: str
    created_at: str
    updated_at: str
    current_xp: float | None
    target_xp: int
    xp_remaining: float | None
    progress_pct: float | None
    is_complete: bool
    eta_hours: float | None


class HistoryPoint(View):
    label: str
    bucket_start: str
    xp_gained: float
    cumulative_xp: float
    total_xp: float
    levels_gained: int


class SkillGain(View):
    skill: str
    xp_gained: float
    levels_gained: int


class SkillHistory(View):
    points: list[HistoryPoint]
    total_xp_gained: float
    levels_gained: int
    avg_xp_per_bucket: float
    snapshot_count: int
    last_captured_at: str | None
    by_skill: list[SkillGain]


def _prior(conn: sqlite3.Connection, account_id: str, start: datetime) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM skill_snapshots WHERE account_id = ? AND captured_at < ?"
        " ORDER BY captured_at DESC, rowid DESC LIMIT 1",
        (account_id, iso(start)),
    ).fetchone()


def _goals(conn: sqlite3.Connection, account: Account, now: datetime) -> list[SkillGoal]:
    rows = conn.execute(
        "SELECT skill, target_type, target_value, note, created_at, updated_at FROM skill_goals"
        " WHERE account_id = ? ORDER BY updated_at DESC, rowid DESC",
        (account.id,),
    ).fetchall()
    if not rows:
        return []
    start = now - timedelta(days=7)
    prior = conn.execute(
        "SELECT * FROM skill_snapshots WHERE account_id = ? AND captured_at <= ?"
        " ORDER BY captured_at DESC, rowid DESC LIMIT 1",
        (account.id, iso(start)),
    ).fetchone()
    baseline = (
        prior
        or conn.execute(
            "SELECT * FROM skill_snapshots WHERE account_id=? ORDER BY captured_at, rowid LIMIT 1",
            (account.id,),
        ).fetchone()
    )
    before = json.loads(baseline["skills_json"]) if baseline else {}
    if prior is not None:
        # Unchanged syncs advance last_seen_at; infrequent syncs span back to last_seen_at.
        since = min(start, parse_iso(prior["last_seen_at"]))
    elif baseline is not None:
        since = parse_iso(baseline["captured_at"])
    else:
        since = now
    hours = max(0.0, (now - since).total_seconds() / 3600)
    result = []
    for row in rows:
        skill, target = row["skill"], row["target_value"]
        if row["target_type"] == "level":
            target = thresholds(skill)[target - 1]
        stats = (account.skills or {}).get(skill)
        xp = stats.xp if stats else None
        left = max(0, round(target - xp, 1)) if xp is not None else None
        progress = None if xp is None else min(100, xp * 100 / target) if target else 100
        gained = xp - before[skill]["xp"] if skill in before and xp is not None else 0
        result.append(
            SkillGoal(
                **dict(row),
                current_xp=xp,
                target_xp=target,
                xp_remaining=left,
                progress_pct=progress,
                is_complete=left == 0,
                eta_hours=left * hours / gained if left and hours > 0 and gained > 0 else None,
            )
        )
    return result


def _bucket(at: datetime, window: Window) -> datetime:
    day = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if window == "24h":
        return day.replace(hour=at.hour)
    if window == "3d":
        return day.replace(hour=12 if at.hour >= 12 else 0)
    if window == "90d":
        return day - timedelta(days=day.weekday())
    if window in ("1y", "all"):
        return day.replace(day=1)
    return day


def _advance(at: datetime, window: Window) -> datetime:
    if window in ("1y", "all"):
        return (at + timedelta(days=32)).replace(day=1)
    return at + timedelta(hours={"24h": 1, "3d": 12, "90d": 168}.get(window, 24))


def _values(
    row: sqlite3.Row, skill: str, fallback: tuple[float, int] | None = None
) -> tuple[float, int]:
    if skill == "all":
        return row["total_xp"], row["total_level"]
    stat = json.loads(row["skills_json"]).get(skill)
    if stat:
        return stat["xp"], stat["level"]
    return fallback if fallback is not None else (0, 0)


def _history(
    conn: sqlite3.Connection, account_id: str, window: Window, skill: str, now: datetime
) -> SkillHistory:
    start = now - timedelta(days=_DAYS[window]) if window != "all" else None
    prior = _prior(conn, account_id, start) if start else None
    baseline = latest = prior
    # Keep only the closing observation of each bucket, even for years of hourly syncs.
    closes = {}
    count = 0
    for row in conn.execute(
        "SELECT * FROM skill_snapshots WHERE account_id = ? AND captured_at BETWEEN ? AND ?"
        " ORDER BY captured_at, rowid",
        (account_id, iso(start) if start else "", iso(now)),
    ):
        baseline = baseline or row
        latest = row
        closes[_bucket(parse_iso(row["captured_at"]), window)] = row
        count += 1
    points = []
    gains = []
    cumulative = levels = 0
    if baseline and latest:
        first = json.loads(baseline["skills_json"])
        last = json.loads(latest["skills_json"])
        for name in SKILLS:
            if name in first and name in last and last[name]["xp"] > first[name]["xp"]:
                gains.append(
                    SkillGain(
                        skill=name,
                        xp_gained=round(last[name]["xp"] - first[name]["xp"], 1),
                        levels_gained=last[name]["level"] - first[name]["level"],
                    )
                )
        gains.sort(key=lambda gain: -gain.xp_gained)
        # Don't imply that we knew the character's XP before its first observation.
        at = _bucket(start if prior and start else parse_iso(baseline["captured_at"]), window)
        xp, level = _values(baseline, skill)
        label = {"24h": "%H:%M", "3d": "%d %b %H:%M", "all": "%b %Y", "1y": "%b %Y"}.get(
            window, "%d %b"
        )
        while at <= now:
            end_xp, end_level = (
                _values(closes[at], skill, (xp, level)) if at in closes else (xp, level)
            )
            delta = round(end_xp - xp, 1)
            cumulative = round(cumulative + delta, 1)
            levels += end_level - level
            points.append(
                HistoryPoint(
                    label=at.strftime(label),
                    bucket_start=iso(at),
                    xp_gained=delta,
                    cumulative_xp=cumulative,
                    total_xp=end_xp,
                    levels_gained=end_level - level,
                )
            )
            xp, level = end_xp, end_level
            at = _advance(at, window)
    return SkillHistory(
        points=points,
        total_xp_gained=cumulative,
        levels_gained=levels,
        avg_xp_per_bucket=cumulative / len(points) if points else 0,
        snapshot_count=count,
        last_captured_at=latest["captured_at"] if latest else None,
        by_skill=gains,
    )


class SkillTracking:
    def __init__(self, workspace: Database, clock: Clock):
        self.db = workspace
        self.clock = clock

    def goals(self, account: Account) -> list[SkillGoal]:
        with self.db.read() as conn:
            return _goals(conn, account, self.clock())

    def put(self, account_id: str, skill: str, draft: GoalDraft) -> SkillGoal:
        if draft.target_type == "level" and draft.target_value > len(thresholds(skill)):
            raise ValidationFailedError("Level exceeds this skill's maximum")
        with self.db.write() as conn:
            account = get_account(conn, account_id)
            now = self.clock()
            conn.execute(
                "INSERT INTO skill_goals (account_id, skill, target_type, target_value, note,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(account_id, skill)"
                " DO UPDATE SET target_type=excluded.target_type,"
                " target_value=excluded.target_value,"
                " note=excluded.note, updated_at=excluded.updated_at",
                (
                    account_id,
                    skill,
                    draft.target_type,
                    draft.target_value,
                    draft.note,
                    iso(now),
                    iso(now),
                ),
            )
            return next(goal for goal in _goals(conn, account, now) if goal.skill == skill)

    def clear(self, account_id: str, skill: str) -> None:
        with self.db.write() as conn:
            get_account(conn, account_id)
            conn.execute(
                "DELETE FROM skill_goals WHERE account_id=? AND skill=?", (account_id, skill)
            )

    def history(self, account_id: str, window: Window, skill: str) -> SkillHistory:
        name = "all" if skill == "all" else require_skill(skill)
        with self.db.read() as conn:
            return _history(conn, account_id, window, name, self.clock())
