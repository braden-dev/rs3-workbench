"""A single workspace snapshot, with lazily loaded game data shared by all its plans."""

import sqlite3
from functools import cached_property

from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import quest_key
from rs3_workbench.modules.notes.models import (
    InlineLink,
    LiveLink,
    LiveStep,
    Note,
    Reference,
    Summary,
    Target,
    inline,
)
from rs3_workbench.modules.notes.store import require
from rs3_workbench.modules.quests.catalogue import QuestSummary, load_catalogue
from rs3_workbench.modules.skilling.experience import thresholds
from rs3_workbench.modules.skilling.progress import quests_by_name


class Live:
    def __init__(self, conn: sqlite3.Connection, knowledge: Database, ctx: AccountContext):
        self.conn = conn
        self.knowledge = knowledge
        self.ctx = ctx
        self.account = ctx.account.id
        self.titles = dict(
            conn.execute("SELECT id,title FROM notes WHERE account_id=?", (self.account,))
        )
        self.cache: dict[str, list[LiveStep]] = {}
        self.visiting: set[str] = set()

    @cached_property
    def quests(self) -> dict[str, QuestSummary]:
        with self.knowledge.read() as db:
            return quests_by_name(load_catalogue(db, self.ctx, separate_prerequisites=True))

    @cached_property
    def tracked(self) -> dict[str, tuple[int, int]]:
        return {
            quest_key(page): (done, total)
            for page, done, total in self.conn.execute(
                """
            SELECT r.target_entity,sum(s.checked),count(*) FROM runs r
            JOIN run_steps s ON s.run_id=r.id WHERE r.owner_type='account' AND r.owner_id=?
            AND r.module_id='quests' AND r.status IN ('active','paused')
            AND r.target_entity IS NOT NULL
            GROUP BY r.id ORDER BY r.updated_at""",
                (self.account,),
            )
        }

    @cached_property
    def wishlist(self) -> dict[str, int]:
        return dict(
            self.conn.execute(
                "SELECT id,completed FROM wishlist_items WHERE owner_type='account' AND owner_id=?",
                (self.account,),
            )
        )

    def resolve(self, target: Target, row: sqlite3.Row | None = None) -> LiveLink:
        link = LiveLink(**target.model_dump())
        key = target.target_key
        if target.kind == "quest":
            q = self.quests.get(quest_key(key))
            tracked = self.tracked.get(quest_key(q.page if q else key))
            if tracked:
                link.guide_done, link.guide_total = tracked
            if q and q.progress == "COMPLETED":
                link.status = "completed"
            elif tracked or (q and q.progress == "STARTED"):
                link.status = "in_progress"
            elif not q or not q.progress:
                link.status = "unknown"
            elif q.eligible is False:
                link.status = "locked"
                link.reasons = q.locked_reasons
            else:
                link.status = "ready" if q.eligible else "unknown"
            if q:
                link.target_key = q.page
        elif target.kind == "skill":
            skill = canonical_skill(key)
            current = (self.ctx.account.skills or {}).get(skill)
            link.status = "unknown"
            if current:
                link.current_level = current.level
                link.current_xp = current.xp
                link.status = "ready"
                if row:
                    level = row["target_level"]
                    goal = row["target_xp"] or thresholds(skill)[level - 1]
                    met = current.xp >= goal or (level and current.level >= level)
                    link.status = "completed" if met else "in_progress"
                    link.remaining_xp = 0 if met else round(goal - current.xp, 1)
                    link.percent = 100 if met else round(100 * current.xp / goal, 2)
            if skill:
                link.target_key = skill
        elif target.kind == "note":
            link.label = self.titles.get(key, "Unavailable note")
            if key not in self.titles or key in self.visiting or len(self.visiting) >= 64:
                link.status = "unknown"
            elif children := self.steps(key):
                done = sum(s.status == "completed" for s in children)
                link.percent = round(done * 100 / len(children), 2)
                link.status = (
                    "completed"
                    if done == len(children)
                    else (
                        "unknown" if any(s.status == "unknown" for s in children) else "in_progress"
                    )
                )
            else:
                link.manual = True
        elif target.kind == "item" and row and row["wishlist_item_id"] in self.wishlist:
            link.status = "completed" if self.wishlist[row["wishlist_item_id"]] else "in_progress"
        else:
            link.manual = True
        if link.manual and row and row["checked"]:
            link.status = "completed"
        return link

    def steps(self, nid: str) -> list[LiveStep]:
        if nid not in self.cache:
            self.visiting.add(nid)
            result = []
            for row in self.conn.execute(
                "SELECT * FROM note_steps WHERE note_id=? ORDER BY position", (nid,)
            ):
                target = Target(kind=row["kind"], target_key=row["target_key"], label=row["label"])
                link = self.resolve(target, row)
                result.append(
                    LiveStep(
                        **link.model_dump(),
                        id=row["id"],
                        position=row["position"],
                        checked=row["checked"],
                        target_level=row["target_level"],
                        target_xp=row["target_xp"],
                        wishlist_item_id=row["wishlist_item_id"] if not link.manual else None,
                    )
                )
            self.visiting.remove(nid)
            self.cache[nid] = result
        return self.cache[nid]

    def backlinks(self, nid: str) -> list[Reference]:
        return [
            Reference(id=i, title=t)
            for i, t in self.conn.execute(
                """
          SELECT n.id,n.title FROM note_links l JOIN notes n ON n.id=l.source_note_id
          WHERE l.target_kind='note' AND l.target_key=? AND n.account_id=? AND n.id<>?
          ORDER BY n.updated_at DESC""",
                (nid, self.account, nid),
            )
        ]

    def summary(self, row: sqlite3.Row) -> Summary:
        steps = self.steps(row["id"])
        return Summary(
            **dict(row),
            done_count=sum(s.status == "completed" for s in steps),
            unknown_count=sum(s.status == "unknown" for s in steps),
            total_count=len(steps),
            do_next=next((s for s in steps if s.status not in ("completed", "locked")), None),
            backlink_count=len(self.backlinks(row["id"])),
        )

    def read(self, nid: str) -> Note:
        row = require(self.conn, self.account, nid)
        return Note(
            **self.summary(row).model_dump(),
            steps=self.steps(nid),
            body_md=row["body_md"],
            links=[
                InlineLink(token=token, **self.resolve(t).model_dump())
                for token, t in inline(row["body_md"])
            ],
            backlinks=self.backlinks(nid),
        )

    def library(self, include_archived: bool = False, q: str = "") -> list[Summary]:
        rows = self.conn.execute(
            """
            SELECT id,account_id,title,pinned,archived,version,created_at,updated_at FROM notes n
            WHERE account_id=? AND (? OR NOT archived) AND (?='' OR instr(lower(title),lower(?))
            OR instr(lower(body_md),lower(?)) OR EXISTS(
                SELECT 1 FROM note_steps s WHERE s.note_id=n.id AND
                (instr(lower(s.label),lower(?)) OR instr(lower(s.target_key),lower(?)))))
            ORDER BY pinned DESC,updated_at DESC,rowid DESC""",
            (self.account, include_archived, q, q, q, q, q),
        )
        return [self.summary(r) for r in rows]
