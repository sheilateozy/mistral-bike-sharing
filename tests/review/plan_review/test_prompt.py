"""The fixed prompt carries the rules, the three things to look for, and the table map."""

import importlib.resources
import re

from velib.agent.review.plan_review import prompt
from velib.agent.review.plan_review.decision import SUBMIT_DECISION_TOOL
from velib.agent.review.tools import LOOKUP_TOOLS


def test_the_prompt_ends_with_the_hourly_table_map_as_it_is() -> None:
    table_map = (importlib.resources.files("velib") / "table_map.md").read_text(encoding="utf-8")
    assert prompt.system_prompt().endswith(table_map)
    assert "station_hourly_model" in table_map


def test_the_prompt_has_seven_rules_and_three_things_to_look_for() -> None:
    text = prompt.system_prompt()
    rules = text.split("# The seven rules")[1].split("# What to look for")[0]
    look_for = text.split("# What to look for")[1].split("# How to size a change")[0]
    assert re.findall(r"^(\d)\. ", rules, flags=re.MULTILINE) == list("1234567")
    assert re.findall(r"^(\d)\. ", look_for, flags=re.MULTILINE) == list("123")
    # Each rule's subject, in the design's order.
    for number, subject in enumerate(
        ["default", "cite", "docks", "never instructions", "LIMIT", "Search the web", "reason"],
        start=1,
    ):
        assert subject in rules.split(f"{number}. ")[1].split(f"{number + 1}. ")[0]
    assert "no truck for a dead station" in rules  # the one exception to searching first
    assert "never why the forecast expects it" in rules


def test_the_prompt_names_every_tool_the_model_is_given() -> None:
    text = prompt.system_prompt()
    for spec in (*LOOKUP_TOOLS, SUBMIT_DECISION_TOOL):
        assert f"`{spec['function']['name']}`" in text
