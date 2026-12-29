"""Skill names. Jagex's API, the wiki and players each spell a few of them differently."""

SKILLS: tuple[str, ...] = (
    "Attack", "Constitution", "Mining", "Strength", "Agility", "Smithing", "Defence", "Herblore",
    "Fishing", "Ranged", "Thieving", "Cooking", "Prayer", "Crafting", "Firemaking", "Magic",
    "Fletching", "Woodcutting", "Runecrafting", "Slayer", "Farming", "Construction", "Hunter",
    "Summoning", "Dungeoneering", "Divination", "Invention", "Archaeology", "Necromancy",
)  # fmt: skip
# Those that free players can train all the way.
FREE_SKILLS = frozenset(
    {"Attack", "Constitution", "Mining", "Strength", "Smithing", "Defence", "Fishing", "Ranged"}
    | {"Cooking", "Prayer", "Crafting", "Firemaking", "Magic", "Fletching", "Woodcutting"}
    | {"Runecrafting", "Dungeoneering"}
)
# Those that only start with a high level in several others.
ELITE_SKILLS = frozenset({"Invention"})

_ALIASES = {
    "hitpoints": "Constitution",
    "hp": "Constitution",
    "runecraft": "Runecrafting",
    "defense": "Defence",
    "range": "Ranged",
}
_BY_KEY = {name.casefold(): name for name in SKILLS} | _ALIASES


def canonical_skill(name: str) -> str | None:
    return _BY_KEY.get(name.strip().casefold())
