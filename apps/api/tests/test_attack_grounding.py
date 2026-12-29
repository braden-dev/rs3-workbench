"""Attack training answers, including amounts next to one another on the same card."""

import pytest

from rs3_workbench.llm.grounding import PARTLY_WITHHELD, ground
from rs3_workbench.llm.tool_registry import EvidenceCard
from tests.fakes import Client, ScriptedModel, chat
from tests.test_chat import answer_of, shown

CARDS = [
    EvidenceCard(id="E1", kind="quest", title="Progress", facts=["43 quest points", "65 items"]),
    EvidenceCard(
        id="E2",
        kind="quest",
        title="Quests that give Attack XP",
        facts=[
            "This character has 43 Attack",
            "The Fremennik Trials: 2,812.4 Attack XP (lamp); can start now",
            "Dimension of Disaster: 30,000 XP (lamp; wiki: 30,000 combat XP lamp) + "
            "15,000 XP (lamp; wiki: 15,000 combat XP lamp); can start now",
            "The World Wakes: 50,000 XP (lamp; wiki: 3 static lamps granting 50,000 combat "
            "experience each in any combat skill at or above level 65); can start now",
        ],
    ),
    EvidenceCard(
        id="E8",
        kind="wiki",
        title="Melee training",
        facts=["Levels 40-70: Abyss", "Levels 70-90: Elsewhere", "130, 137.5, or 142.5 XP"],
    ),
]


@pytest.mark.parametrize(
    "text",
    [
        "The World Wakes gives 3 lamps [E2].",
        "Use 3 static lamps granting 50,000 combat experience each [E2].",
        "The Fremennik Trials: 2,812.4 Attack XP lamp [E2].",
        "The Fremennik Trials gives 2,812.4 XP [E2].",
        "Dimension of Disaster gives 30,000 and 15,000 combat XP lamps [E2].",
        "Dimension of Disaster gives 30,000/15,000 combat experience [E2].",
        "You gain 130, 137.5, or 142.5 XP [E8].",
        "You gain 130/137.5/142.5 XP [E8].",
        "Move to the Abyss for 40-70 [E1][E8].",
        "Train at 40–70 [E8].",
        "The lamps are usable at level 65+ Attack [E2].",
        "You need 65 Attack [E2].",
    ],
)
def test_supported_training_claims_survive(text: str) -> None:
    assert ground(text, CARDS).text == text


@pytest.mark.parametrize(
    "text",
    [
        "Buy 43 quest point lamps [E1].",
        "The World Wakes gives 3 XP lamps [E2].",
        "The Fremennik Trials gives 3 lamps [E2].",
        "The World Wakes gives 3 static capes granting 50,000 XP [E2].",
        "The Fremennik Trials: 2,812.4 Mining XP lamp [E2].",
        "The World Wakes gives 2,812.4 Attack XP lamps [E2].",
        "The Fremennik Trials gives 30,000 and 15,000 combat XP lamps [E2].",
        "Dimension of Disaster gives 30,001 and 15,000 combat XP lamps [E2].",
        "Dimension of Disaster gives 2,812.4 and 15,000 combat XP lamps [E2].",
        "Dimension of Disaster gives 45,000 combat XP [E2].",
        "You gain 130, 137, or 142.5 XP [E8].",
        "Move to the Abyss for 40-90 [E8].",
        "Move to the Abyss for 70-40 [E8].",
        "Move to the Abyss for 40-70 gp [E8].",
        "You need 65 Mining [E2].",
        "The Fremennik Trials gives 2,812.4 XP lamps for mining [E2].",
        "Train at level 40-70 XP [E8].",
        "You need 65 Attack [E1].",
        "You need 65 Attack [E9].",
    ],
)
def test_similar_figures_are_not_evidence(text: str) -> None:
    assert not ground(text, CARDS).text


@pytest.mark.parametrize("between", ["\n", "\n\n"])
def test_only_an_empty_list_loses_its_introduction(between: str) -> None:
    intro = "Start with quests you can begin now:"
    bad = "- Get 998 gp [E2]."
    good = "- The Fremennik Trials gives 2,812.4 Attack XP [E2]."
    assert (
        ground(between.join([intro, bad, bad, "Save the lamps."]), CARDS).text == "Save the lamps."
    )
    assert ground(between.join([intro, bad, good]), CARDS).text == between.join([intro, good])


def test_private_rewrite_is_checked_before_display(player: Client, model: ScriptedModel) -> None:
    model.calls(("get_character_profile", {}))
    model.says("Try this:\n- Get 998 gp [E1].\n- Get 997 gp [E1].\n- Get 996 gp [E1].\n\nWait.")
    model.says("Smith the rune bar yourself [E1]. It costs 999 gp [E1].")
    events = chat(player, "How do I get a rune bar?")
    assert len(model.requests) == 3
    retry = model.requests[-1]
    assert not retry.get("tools")
    assert not retry.get("stream")
    assert all(m["role"] in {"system", "user"} for m in retry["messages"])
    prompt = retry["messages"][-1]["content"]
    assert "<facts>" in prompt
    assert "[E2]" in prompt
    assert "998 gp" not in prompt
    assert "999 gp" not in str(events)
    assert (
        shown(events)
        == answer_of(events)["content"]
        == (f"Smith the rune bar yourself [E1].\n\n{PARTLY_WITHHELD}")
    )


def test_empty_rewrite_has_no_third_try(player: Client, model: ScriptedModel) -> None:
    model.says("It costs 998 gp [E1].")
    model.says("It costs 999 gp [E1].")
    events = chat(player, "How do I get a rune bar?")
    assert len(model.requests) == 2
    assert not shown(events)
    assert not answer_of(events)["content"]
    assert "999 gp" not in str(events)


def test_worse_rewrite_does_not_replace_the_original(player: Client, model: ScriptedModel) -> None:
    model.says("Smith it yourself [E1]. " + "It costs 998 gp [E1]. " * 3)
    model.says("Ok [E1].")
    events = chat(player, "How do I get a rune bar?")
    assert len(model.requests) == 2
    assert shown(events) == f"Smith it yourself [E1].\n\n{PARTLY_WITHHELD}"
