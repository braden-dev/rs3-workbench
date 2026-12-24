"""P1: a figure reaches the screen only if the evidence it cites contains it."""

import json

import pytest

from rs3_workbench.llm.grounding import FULLY_WITHHELD, PARTLY_WITHHELD, find_claims, ground
from rs3_workbench.llm.tool_registry import EvidenceCard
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


def test_one_supports_only_what_is_counted_once() -> None:
    card = EvidenceCard(
        id="E1", kind="item", title="Getting Rune bar × 5", facts=["Needs 1 × Runite ore; 1 gp"]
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
