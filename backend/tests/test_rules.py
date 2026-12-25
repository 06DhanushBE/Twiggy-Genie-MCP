"""Unit tests for the rules that need no database: diet, allergens, tightening, "yes" detection, query parsing."""
import pytest

from app.commerce.guardrails import Refused, blocked, diet_problem, stricter_diet, tighten
from app.commerce.schemas import Constraints
from app.commerce.service import _parse_query
from app.genie.agent import is_yes

VEG = {"veg_type": "veg", "jain_friendly": False, "allergens": []}
JAIN = {"veg_type": "veg", "jain_friendly": True, "allergens": []}
EGG = {"veg_type": "egg", "jain_friendly": False, "allergens": []}
MEAT = {"veg_type": "nonveg", "jain_friendly": False, "allergens": []}


@pytest.mark.parametrize("diet,dish,ok", [
    ("jain", JAIN, True), ("jain", VEG, False), ("veg", VEG, True), ("veg", EGG, False), ("veg", MEAT, False),
    ("eggetarian", EGG, True), ("eggetarian", MEAT, False), ("nonveg", MEAT, True),
])
def test_diet_rules(diet, dish, ok):
    assert (diet_problem(diet, dish) is None) == ok


def test_allergen_blocks_dish():
    c = Constraints(diet="nonveg", allergens=["peanut"], max_total=None, budget=None)
    assert "peanut" in blocked({**MEAT, "allergens": ["peanut", "soy"]}, c)
    assert blocked({**MEAT, "allergens": ["soy"]}, c) is None


def test_constraints_only_tighten():
    c = tighten({}, ["Peanuts"], "veg", 300)
    c = tighten(c, [], "nonveg", 900)          # trying to loosen
    assert c["allergens"] == ["peanut"] and c["diet"] == "veg" and c["max_total"] == 300
    assert stricter_diet("veg", "jain") == "jain" and stricter_diet("jain", "veg") == "jain"
    with pytest.raises(Refused):
        tighten({}, [], "carnivore", None)


@pytest.mark.parametrize("text,yes", [
    ("yes", True), ("Yes please", True), ("haan", True), ("ok go ahead", True),
    ("no", False), ("yes but make it two", False), ("wait", False), ("change the dosa", False),
])
def test_yes_detection(text, yes):
    assert is_yes(text) == yes


def test_query_words_become_filters():
    assert _parse_query("something spicy under 300") == ([], {"min_spice": 3})
    assert _parse_query("less spicy paneer") == (["paneer"], {"max_spice": 2})
    assert _parse_query("veg biryani")[1] == {"veg_only": True}
