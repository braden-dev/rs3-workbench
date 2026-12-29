"""Local suggestions and starters. Never fetch a page as a side effect of typing."""

import sqlite3

from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.skills import SKILLS
from rs3_workbench.curated import SkillingUnlock
from rs3_workbench.db.guides import load_guide
from rs3_workbench.db.knowledge import quest_key
from rs3_workbench.db.quest_prerequisites import Prerequisites
from rs3_workbench.errors import NotFoundError
from rs3_workbench.modules.notes.models import Generate, NoteDraft, StepDraft, Target
from rs3_workbench.modules.quests.catalogue import load_catalogue
from rs3_workbench.modules.quests.eligibility import skill_checks
from rs3_workbench.modules.skilling.progress import quests_by_name


def starter(
    db: sqlite3.Connection, ctx: AccountContext, unlocks: list[SkillingUnlock], body: Generate
) -> NoteDraft:
    title = body.target_key
    quests = []
    levels = {}
    final = []
    details = []
    if body.kind == "quest":
        graph = Prerequisites(db)
        quest = quests_by_name(load_catalogue(db, ctx)).get(quest_key(title))
        if not quest:
            raise NotFoundError("Unknown quest")
        title = graph.page(quest.page)
        quests = [r.target for r in graph.direct(title) if r.kind == "quest"]
        details.extend(r.text for r in graph.direct(title) if r.kind != "quest" and r.text)
        if found := load_guide(db, title):
            checks, _ = skill_checks(ctx, found[0].requirements)
            for req in checks:
                if req.skill and req.level and req.label != f"{req.level} {req.skill}":
                    # The guide offers an alternative. Keep that choice in plain language.
                    details.append(req.label)
                elif req.skill and req.level:
                    levels[req.skill] = max(levels.get(req.skill, 0), req.level)
        final = [StepDraft(kind="quest", target_key=title, label=title)]
    else:
        unlock = next(
            (u for u in unlocks if u.title == title and (not body.skill or body.skill == u.skill)),
            None,
        )
        if not unlock:
            raise NotFoundError("Unknown milestone")
        quests = unlock.quest_req
        levels = dict(unlock.skills)
        if unlock.level_req:
            levels[unlock.skill] = unlock.level_req
        final = [StepDraft(kind="text", label=r) for r in unlock.other_req]
        final.append(StepDraft(kind="wiki", label=title, target_key=unlock.wiki_page))
    steps = [StepDraft(kind="quest", target_key=q, label=q) for q in dict.fromkeys(quests)]
    steps.extend(
        StepDraft(kind="skill", label=f"{name} {level}", target_key=name, target_level=level)
        for name, level in levels.items()
    )
    return NoteDraft(title=title, body_md="\n".join(f"- {d}" for d in details), steps=steps + final)


def targets(
    conn: sqlite3.Connection, db: sqlite3.Connection, ctx: AccountContext, q: str
) -> list[Target]:
    result = []
    query = q.strip().casefold()
    for nid, title in conn.execute(
        "SELECT id,title FROM notes WHERE account_id=? ORDER BY pinned DESC,updated_at DESC",
        (ctx.account.id,),
    ):
        if query in title.casefold():
            result.append(Target(kind="note", target_key=nid, label=title))
    result = result[:12]
    result.extend(
        Target(kind="skill", target_key=s, label=s) for s in SKILLS if query in s.casefold()
    )
    # Match the page first, then fall back to RuneMetrics when the wiki cache is empty.
    seen = set()
    for key, name in db.execute(
        "SELECT page_name,name FROM quests WHERE removal_date IS NULL "
        "UNION SELECT quest_page,quest_page FROM quest_quick_guides"
    ):
        if query in key.casefold() or query in name.casefold():
            seen.add(quest_key(key))
            result.append(Target(kind="quest", target_key=key, label=name))
    for quest in (ctx.account.quests or {}).values():
        if quest_key(quest.title) not in seen and query in quest.title.casefold():
            result.append(Target(kind="quest", target_key=quest.title, label=quest.title))
    for kind, table, column in (
        ("item", "items", "item_name"),
        ("item", "disassembly_materials", "material"),
        ("place", "locations", "location_name"),
        ("place", "place_cards", "page_name"),
    ):
        for (name,) in db.execute(
            f"SELECT DISTINCT {column} FROM {table} WHERE "
            f"instr(lower({column}),?) AND {column}<>'' LIMIT 12",
            (query,),
        ):
            result.append(Target(kind=kind, target_key=name, label=name))
    # Curated destinations are available even before the first wiki sync.
    for (name,) in db.execute(
        "SELECT DISTINCT area.value FROM teleports t, json_each(t.payload_json,'$.areas') area "
        "WHERE instr(lower(area.value),?) LIMIT 12",
        (query,),
    ):
        result.append(Target(kind="place", target_key=name, label=name))
    return list({(t.kind, t.target_key): t for t in result}.values())
