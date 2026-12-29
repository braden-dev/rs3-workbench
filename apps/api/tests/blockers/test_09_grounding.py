"""P1: a figure reaches the screen only if the evidence it cites contains it."""

import json

import pytest

from rs3_workbench.llm.grounding import (
    FULLY_WITHHELD,
    PARTLY_WITHHELD,
    GroundedAnswer,
    find_claims,
    ground,
)
from rs3_workbench.llm.tool_registry import EvidenceCard, EvidenceKind
from tests.fakes import Client, ScriptedModel

CARDS = [
    EvidenceCard(
        id="E1",
        kind="item",
        title="Getting Rune bar",
        facts=["Exchange: 9,120 gp each", "Make: Smithing 50; 2 × Runite ore", "Shop: 14 gp"],
    ),
    EvidenceCard(
        id="E2",
        kind="item",
        title="Karl",
        facts=["Drops at 1/128", "Needs 75 Magic", "Boost of 25%"],
    ),
]


@pytest.mark.parametrize(
    "claim",
    [
        "Costs 998 GP [E99]",
        "Costs 998 GP [E1]",
        "Costs 998 GP",
        "Costs 9120 gp [E99]",  # right, but not shown to be
        "Costs 9,120 gp [E2]",  # on another card
        "Costs 9.2k gp [E1]",
        "Costs nine hundred and ninety-eight coins [E1]",
        "Costs a million coins [E1]",
        "Costs thousands [E1]",
        "Costs ９９８ gp [E1]",
        "Costs **9**98 gp [E1]",
        "Costs 50 gp [E1]",  # the number is there, as a level
        "Needs 14 Smithing [E1]",  # and the other way round
        "Needs 75 Smithing [E2]",
        "Drops at 1/12 [E2]",
        "Drops at 128% [E2]",
        "Bring 3 ore [E1]",
        "Costs 9,120 gp and needs level 99 [E1]",
        # Small numbers in words are numbers too.
        "Costs one GP [E99]",
        "Costs one GP. [E99]",
        "Costs one GP [E1]",
        "Costs one coin [E1]",
        "Costs a single coin [E1]",
        "Costs half a million gp [E1]",
        "Bring one ore [E1]",
        "Bring only one ore [E1]",
        "Bring the one ore it needs [E1]",
        "Costs just one [E1]",
        "Bring three bars [E1]",
        "Bring one more runite ore [E1]",
        "Drops one in twelve times [E2]",
        # The number is on the card, but it measures something else.
        "Bring 14 ore [E1]",
        "Bring fourteen ore [E1]",
        "Bring 14 [E1]",
        "Costs 2 gp [E1]",
        "Costs two coins [E1]",
        "Costs 2 [E1]",
        "Bring 2 bars [E1]",
        "Bring 2 runite bars [E1]",
        "Bring 2 mithril ore [E1]",
        "Bring 50 ore [E1]",
        "Bring 75 logs [E2]",
        "Needs level 14 [E1]",
        "Needs 50 Mining [E1]",
        "Boosts by 25 levels [E2]",
        # It doesn't take a figure to cite a card that isn't there.
        "Costs whatever the smith asks [E99]",
        "Costs 9,120 gp [E1, E99]",
    ],
)
def test_unsupported_figures_are_withheld(claim: str) -> None:
    answer = ground(claim, CARDS)
    assert (answer.text, answer.sentences_withheld) == ("", 1)
    kept = ground(f"Ask a smith [E1]. {claim}. Good luck.", CARDS)
    assert "Costs" not in kept.text
    assert kept.text.startswith("Ask a smith [E1].")
    assert "E99" not in kept.text


@pytest.mark.parametrize(
    "claim",
    [
        "Costs 9,120 gp [E1].",
        "Costs 9120 coins [E1].",
        "Costs about 9.1k gp [E1].",
        "You need 50 Smithing [E1].",
        "You need level 50 Smithing and two runite ore [E1].",
        "Bring two ore [E1].",
        "Bring 2 Runite ores with you [E1].",
        "Bring runite ore x 2 [E1].",
        "Bring 2 x runite ore [E1].",
        "Buy it for 14 [E1].",
        "Costs fourteen coins. [E1]",
        "Karl drops it one in 128 times [E2].",
        "The one in Varrock is closer [E1].",
        "One of them is one way to start [E1].",
        "Karl drops it at 1 in 128 [E2].",
        "It needs level 75 Magic [E2] and 14 gp [E1].",
        "Smith it yourself.",
    ],
)
def test_supported_figures_are_kept(claim: str) -> None:
    answer = ground(claim, CARDS)
    assert (answer.text, answer.sentences_withheld) == (claim, 0)


STATIONS = [
    EvidenceCard(
        id="E1",
        kind="wiki",
        title="Wiki: Canoe station (Havenhythe)",
        facts=[
            "There are a total of six canoe stations",
            "The three stations in Wendlewick must be repaired using 6 willow planks and 20 steel "
            "nails each (requires level 20 Construction)",
            "The station in Amberfell must be repaired using 6 maple planks and 20 steel nails "
            "(requires level 40 Construction)",
            "Therefore, restoring all canoe stations requires a total of 18 willow planks, 6 maple "
            "planks, 6 yew planks, 6 magic planks, and 120 steel nails.",
        ],
    ),
    EvidenceCard(
        id="E2",
        kind="wiki",
        title="Wiki: Canoe station (Havenhythe) — Locations",
        facts=["Key press: 1; Location: Wendlewick", "Key press: 4; Location: Amberfell"],
    ),
    EvidenceCard(
        id="E3",
        kind="quest",
        title="Quest: Secrets of Amberfell",
        facts=["Requirement (unmet): 32 Hunter (this character has 19 Hunter)"],
    ),
    EvidenceCard(
        id="E4",
        kind="wiki",
        title="Wiki: Ironman Mode/Guide/Farming — Training",
        facts=["Levels 17-28: Breed the rabbits", "Levels 28, 35, 49: Chickens, sheep and cows"],
    ),
]
ASKED = "How do I get to Amberfell? I can only select the #1 option right now?"


@pytest.mark.parametrize(
    "said",
    [
        # What isn't a figure at all.
        "You can only select #1 right now because the others aren't repaired.",
        "Option #1 is where you are, and option 1 is all there is for now.",
        "Take the bridge for the first time, and a canoe the second or the third time.",
        "The 1st time you have to walk.",
        "The one in Amberfell is on its eastern side.",
        "The one near Amberfell is one of the last.",
        "It is in the northern half, about halfway up.",
        "There are two ways to get there, and a couple of other options.",
        "There are 3 other options, and two things worth noting.",
        "One good way is on foot. One alternative is to sail.",
        # Choices that a card has.
        "Option 4 is Amberfell [E2].",
        "Press 4 for Amberfell [E2].",
        "Choose Amberfell (4) on the map [E2].",
        # The same figures in other words.
        "40 Construction, 6 maple planks, and 20 steel nails [E1].",
        "It takes 40 Construction, 6 maple planks, and 20 steel nails [E1].",
        "You need a Construction level of at least 40 [E1].",
        "The three Wendlewick stations take 20 Construction each [E1].",
        "The three canoe stations in Wendlewick take 6 willow planks each [E1].",
        "All six stations take 18 willow planks and 120 steel nails [E1].",
        "You need 40 Construction plus 6 maple planks [E1].",
        "Bring 6 maple planks alongside 20 steel nails [E1].",
        "You need 40 Construction alongside 6 maple planks, plus 20 steel nails [E1].",
        "Bring 6 maple planks together with 20 steel nails, besides 40 Construction [E1].",
        "You need 32 Hunter, but you only have 19 [E3].",
        "Your Hunter is 19, so you are short of the 32 it needs [E3].",
        "Get your Hunter from 19 to 32 first [E3].",
        "At Farming levels 17–28 you can breed rabbits [E4].",
        "Rabbits are for level 17 to 28 [E4].",
        "Cows come at 49 Farming [E4].",
    ],
)
def test_ordinary_prose_is_no_made_up_figure(said: str) -> None:
    answer = ground(said, STATIONS, ASKED)
    assert (answer.text, answer.sentences_withheld) == (said, 0)


@pytest.mark.parametrize(
    "said",
    [
        "You can only select #2 right now.",  # not what was asked about
        "Option 9 is Amberfell [E2].",
        "Option 1 costs 1 gp.",
        "Bring 1 plank.",  # a quantity, however often the player says "#1"
        "It takes 45 Construction [E1].",
        "It takes 40 Mining [E1].",
        "It takes 7 maple planks [E1].",
        "It takes 6 oak planks [E1].",
        "It takes 40 maple planks [E1].",
        "It takes 20 iron nails [E1].",
        "It takes 6 maple planks and 14 gp [E1].",
        "The three Amberfell mines are closed [E1].",
        "It costs half the price [E1].",
        "It costs half a million [E1].",
        "It costs a couple of coins [E1].",
        "The third one costs 500 gp [E1].",
        "A plank drops at 1/128, or 5% of the time [E1].",
        "It is 40 tiles away [E1].",
        "You need 32 Hunter, but you only have 25 [E3].",
        "Rabbits are for level 17 to 40 [E4].",
        "Cows come at 49 Hunter [E4].",
        "You need 45 Construction plus 6 maple planks [E1].",
        "Bring 6 maple planks alongside 25 steel nails [E1].",
        # Ways and options, but by what they take.
        "Use the 2 runite ore method.",
        "Pick the 6 maple planks option.",
        "Choose the 5 gp option.",
        "Choose the 5-gp option.",
        "There are 5 coin options.",
        "Try the two rune bar ways.",
        "Use the one runite ore method.",
        "Pick the 7 maple planks option [E1].",
        "There are 5 Magic options.",
        "Bring 5 choice maple planks.",
        "Bring one choice maple plank.",
    ],
)
def test_a_made_up_figure_among_it_still_is(said: str) -> None:
    answer = ground(said, STATIONS, ASKED)
    assert (answer.text, answer.sentences_withheld) == ("", 1)


def test_a_list_goes_by_what_is_cited_around_it() -> None:
    tight = "To repair it you need:\n- 40 Construction\n- 6 maple planks\n- 20 steel nails [E1]"
    loose = "To repair it you need [E1]:\n\n1. 40 Construction\n\n2. 6 maple planks"
    last = "To repair it you need:\n\n- 40 Construction\n\n- 6 maple planks [E1]"
    for text in (tight, loose, last):
        assert ground(text, STATIONS) == GroundedAnswer(text, ["E1"], 0)
    # But not by what the paragraph before it cites, nor by a card that isn't there.
    apart = "It is an old station [E1].\n\nIt takes 40 Construction."
    assert ground(apart, STATIONS).text == "It is an old station [E1]."
    made_up = "To repair it you need [E9]:\n\n- 40 Construction"
    assert ground(made_up, STATIONS).text == ""
    # And a wrong figure in a list goes by itself.
    wrong = "To repair it you need [E1]:\n\n- 40 Construction\n\n- 7 maple planks"
    kept = ground(wrong, STATIONS)
    assert (kept.text, kept.sentences_withheld) == (wrong.rpartition("\n\n")[0], 1)


@pytest.mark.parametrize("kind", ["item", "search", "travel"])
def test_what_the_model_asked_for_is_no_evidence(kind: EvidenceKind) -> None:
    card = EvidenceCard(id="E1", kind=kind, title="Wiki search: rune bar 998 gp", facts=["Bar"])
    assert ground("It costs 998 gp [E1].", [card]).text == ""


@pytest.mark.parametrize(
    ("asked_for", "says"),
    [
        ({"item": "14 gp"}, "It costs 14 gp [E1]."),
        ({"item": "75 Magic"}, "You need 75 Magic [E1]."),
        ({"item": "6 maple planks"}, "You need 6 maple planks [E1]."),
        ({"item": "Maple planks", "quantity": 6}, "You need 6 maple planks [E1]."),
        ({"item": "Rune bar", "quantity": 6}, "You need 6 rune bars [E1]."),
        ({"item": "Runite ore", "quantity": 2}, "You need 2 runite ore [E1]."),
    ],
)
def test_nor_can_it_look_up_an_item_to_quote_itself(
    player: Client, model: ScriptedModel, asked_for: dict[str, object], says: str
) -> None:
    model.calls(("get_item_sources", asked_for))
    model.says(says)
    answer = player.post("/ask", question="What do I need?")
    assert [card["kind"] for card in answer["evidence"]] == ["item"]
    assert (answer["text"], answer["error"]) == ("", FULLY_WITHHELD)


def test_what_the_database_has_on_an_item_still_counts(
    player: Client, model: ScriptedModel
) -> None:
    model.calls(("get_item_sources", {"item": "super restore (3)", "quantity": 2}))
    says = "Super restore (3) takes 63 Herblore [E1]."
    model.says(says)
    answer = player.post("/ask", question="How do I make it?")
    assert answer["text"] == says
    assert "Exact name: Super restore (3)" in answer["evidence"][0]["facts"]


def test_the_ids_of_steps_and_sections_are_no_figures() -> None:
    facts = ["West / Access [section #Access_2]", "Then: Talk to Edmond [step_id a:12]"]
    card = EvidenceCard(id="E1", kind="wiki", title="Page", facts=facts)
    for says in ("Bring 2 [E1].", "Press 12 [E1]."):
        assert ground(says, [card]).text == ""


def test_one_supports_only_what_is_counted_once() -> None:
    card = EvidenceCard(
        id="E1", kind="item", title="Rune bar", facts=["5 × Rune bar; needs 1 × Runite ore; 1 gp"]
    )
    for right in ("Bring one runite ore [E1].", "Costs one GP [E1].", "Makes five rune bars [E1]."):
        assert ground(right, [card]).text == right
    for wrong in ("Bring one bar [E1].", "Bring one rune [E1].", "Makes five runite ore [E1]."):
        assert ground(wrong, [card]).text == ""


@pytest.mark.parametrize(
    ("text", "kinds"),
    [
        ("14 gp", ["coins"]),
        ("14 tokkul", ["plain"]),
        ("14 ore", ["plain"]),
        ("14 Mining", ["level"]),
        ("14%", ["percent"]),
        ("1/14", ["odds"]),
        ("a couple of ore", ["vague"]),
        ("the one in Varrock, no one else", []),
    ],
)
def test_kinds_of_figure(text: str, kinds: list[str]) -> None:
    assert [claim.kind for claim in find_claims(text)] == kinds


@pytest.mark.parametrize(
    "text",
    [
        "Costs one GP [E99]",
        "Bring three ore [E1].",
        "Costs 998 GP [E99]",
        "Costs 998 GP [E1].",
        "It costs 998 GP.",
        "1. 998 GP [E99]",
    ],
)
def test_an_invented_price_never_reaches_the_client(
    player: Client, model: ScriptedModel, text: str
) -> None:
    model.says(text)
    answer = player.post("/ask", question="How do I get a rune bar?")
    assert "998" not in json.dumps(answer)
    # What replaces it are the cards, which come from the database.
    assert (answer["mode"], answer["text"], answer["cited"]) == ("deterministic", "", [])
    assert answer["error"] == FULLY_WITHHELD
    assert "Getting Rune bar" in [card["title"] for card in answer["evidence"]]


def test_the_rest_of_an_answer_survives_with_a_warning(
    player: Client, model: ScriptedModel
) -> None:
    model.says("You can smith it [E1]. It sells for 998 GP [E1].")
    answer = player.post("/ask", question="How do I get a rune bar?")
    assert answer["mode"] == "ai"
    assert answer["text"] == f"You can smith it [E1].\n\n{PARTLY_WITHHELD}"
    assert "998" not in json.dumps(answer)


def test_figures_from_a_tool_call_count_as_evidence(player: Client, model: ScriptedModel) -> None:
    model.calls(("get_item_sources", {"item": "Super restore (3)"}))
    model.says("It takes 63 Herblore [E1]. Not 64 Herblore [E1].")
    answer = player.post("/ask", question="Hello?")
    (card,) = answer["evidence"]
    assert any("63" in fact for fact in card["facts"])
    assert answer["text"] == f"It takes 63 Herblore [E1].\n\n{PARTLY_WITHHELD}"


@pytest.mark.parametrize(
    "said",
    [
        "Pick up five Dwellberry spawns in McGrubor's Wood [E1].",
        "It's a 57-tile walk west from the lodestone [E1].",
        "Walk 57 tiles directly west [E1].",
        "Your Farming is 20, below the required 36 [E1].",
        "At 20 Farming [E1], Rum Deal gives 7,000 Farming XP immediately [E3].",
        "Walk 57 tiles westward to the five spawns and do Rum Deal for 7,000 XP [E1, E3].",
    ],
)
def test_pickups_and_quest_rewards_together(said: str) -> None:
    assert ground(said, BERRIES).text == said


BERRIES = [
    EvidenceCard(
        id="E1",
        kind="item",
        title="Getting Dwellberries",
        subject="Dwellberries",
        facts=[
            "Pick up in McGrubor's Wood (5 spawns) — free, nearest: Seers' Village lodestone "
            "(walk 57 tiles W from there, teleport unlock unconfirmed)",
            "Grow Dwellberries (Farming): blocked — needs 36 Farming (you have 20)",
        ],
    ),
    EvidenceCard(
        id="E3",
        kind="quest",
        title="Quests that give Farming XP",
        facts=[
            "Rum Deal: 7,000 Farming XP; can start now",
            "Back to my Roots: 24,000 Farming XP; missing prerequisites",
        ],
    ),
]


@pytest.mark.parametrize(
    "said",
    [
        "Pick up five onion spawns [E1].",
        "Pick up six Dwellberry spawns [E1].",
        "It's a 57-tile walk east [E1].",
        "Walk 57 tiles directly southwest [E1].",
        "Your Farming is 20, below the required 35 [E1].",
        "At 20 Farming [E1], Rum Deal gives 24,000 Farming XP immediately [E3].",
        "Walk 57 tiles westward and do Rum Deal for 7,000 XP [E3].",
    ],
)
def test_another_count_direction_or_quest_still_fails(said: str) -> None:
    assert ground(said, BERRIES).text == ""


def test_tears_weekly_requirements_have_their_own_units() -> None:
    cards = [
        EvidenceCard(
            id="E1",
            kind="wiki",
            title="Tears of Guthix",
            facts=[
                "Gain 100,000 experience or one quest point since the last visit.",
            ],
        ),
        EvidenceCard(
            id="E4",
            kind="routine",
            title="Weekly routines",
            facts=[
                "Resets Wednesday, 30 December 2026 at 00:00 UTC (in 8 hours)",
            ],
        ),
    ]
    said = "Gain 100k XP or 1 QP [E1]. Reset is in 8 hours [E4]."
    assert ground(said, cards).text == said
    for wrong in ("Earn 100k quest points [E1].", "Earn 2 QP [E1].", "Reset is in 9 hours [E4]."):
        assert ground(wrong, cards).text == ""


@pytest.mark.parametrize(
    "said",
    [
        "Buy 43 quest point capes [E1].",
        "Get 43 quest point lamps [E1].",
        "It costs 43 qp coins [E1].",
        "Your Farming is 36, below the required 20 [E1].",
    ],
)
def test_quest_points_are_not_items_and_level_comparisons_have_direction(said: str) -> None:
    card = EvidenceCard(
        id="E1",
        kind="quest",
        title="Requirements",
        facts=["43 quest points", "Needs 36 Farming, you have 20"],
    )
    assert ground(said, [card]).text == ""
    assert ground("You need 43 QP [E1].", [card]).text


@pytest.mark.parametrize("marker", ["4.", "-", "*", "2)"])
@pytest.mark.parametrize("tail", ["Save it until later.", "Use it.", "It works.", "**They** do."])
def test_orphaned_advice_goes_with_a_withheld_list_lead(marker: str, tail: str) -> None:
    result = ground(
        f"{marker} Buy a net for 998 gp [E1]. {tail} Then go north.\n- Visit Varrock.", CARDS
    )
    assert result.text == "- Visit Varrock."
    assert result.sentences_withheld == 3


def test_independent_advice_and_supported_pronouns_survive() -> None:
    result = ground(
        "4. Bring 998 nets. Visit Varrock.\n5. Bring a net. Save it until later.", CARDS
    )
    assert result.text == "4. Visit Varrock.\n5. Bring a net. Save it until later."


def test_hunter_advice_with_no_remaining_subject_is_withheld() -> None:
    facts = [EvidenceCard(id="E1", kind="wiki", title="Hunter", facts=["Hunter level 50"])]
    text = "4. Buy 998 snares [E1]. Save it until Hunter is above 50 [E1]."
    result = ground(text, facts)
    assert result.text == ""
    assert result.sentences_withheld == 2


def test_leading_participles_and_multi_skill_lists_do_not_bypass_grounding() -> None:
    potion = EvidenceCard(id="E1", kind="quest", title="Prep", facts=["Item: Prayer potion (4)"])
    assert ground("Bring 4 healing items [E1].", [potion]).text == ""

    guide = EvidenceCard(
        id="E1",
        kind="wiki",
        title="Money making guide",
        facts=[
            "Skills requirement: 25, 20, 54, 46, 40 "
            "Fletching, Construction, Woodcutting, Crafting, Agility"
        ],
    )
    for wrong in (
        "You need 54 Fletching [E1].",
        "You need 20 Fletching [E1].",
        "You need 46 Fletching [E1].",
    ):
        assert ground(wrong, [guide]).text == ""
