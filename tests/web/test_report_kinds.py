"""The page's table of report kinds says what the agent's own instructions say."""

import pathlib
import re

import pytest

from velib.agent.station_agent.prompts import system_message
from velib.agent.station_agent.station_task import ANOMALY_REPORT_KINDS, REPORT_KINDS
from velib.web.hour_view.report_kinds import KINDS, heading, kind_of


def _prompt_text() -> str:
    """The agent's instructions, as they are written."""
    return (pathlib.Path(system_message.__file__).parent / "instructions.md").read_text("utf-8")


# Kinds the agent no longer offers. Old saved runs still hold them; the page shows them
# as plain text, like any kind it doesn't know.
RETIRED = {"faulty_bikes"}


def test_the_page_knows_every_kind_the_agent_can_report() -> None:
    assert set(KINDS) == {*REPORT_KINDS, *ANOMALY_REPORT_KINDS} - RETIRED
    assert not RETIRED & set(KINDS)


def test_what_the_operator_does_matches_the_agents_instructions() -> None:
    text = _prompt_text()
    for kind in KINDS.values():
        row = re.search(rf"\| `{kind.kind}`(?: \(anomaly\))? \|(.*)\|\s*$", text, re.MULTILINE)
        assert row, kind.kind
        assert row.group(1).rstrip().endswith(f"| {kind.operator_does}"), kind.kind


def test_only_the_anomaly_kinds_need_nothing_from_the_operator() -> None:
    needing_nothing = {kind.kind for kind in KINDS.values() if not kind.needs_action}
    assert needing_nothing == set(ANOMALY_REPORT_KINDS)


def test_each_kind_tells_the_operator_what_to_do_in_plain_words() -> None:
    todo = {kind.kind: kind.what_to_do for kind in KINDS.values()}
    assert todo == {
        "station_fault": "Send technician",
        "access_blocked": "Plan no moves here until it reopens",
        # The reason itself says what to do; a line that only says "read it" is filler.
        "other": None,
        # Nothing to do: the heading is the kind alone.
        "unusual_demand": None,
        "ordinary": None,
        "unexplained": None,
    }


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("station_fault", "Station fault \u2014 Send technician"),
        ("access_blocked", "Access blocked \u2014 Plan no moves here until it reopens"),
        ("other", "Needs a look"),
        ("unusual_demand", "Abnormal trips: Event found"),
        ("ordinary", "Abnormal trips: Nothing found"),
        ("unexplained", "Abnormal trips: Cause unknown"),
        # A kind the page doesn't know, such as one an old run holds, is plain text.
        ("faulty_bikes", "Faulty bikes"),
        ("made_up", "Made up"),
    ],
)
def test_a_reports_heading_names_the_kind_then_what_the_operator_does(
    kind: str, expected: str
) -> None:
    assert heading(kind_of(kind)) == expected


def test_a_what_to_do_line_only_ever_names_an_action() -> None:
    assert all(kind.needs_action for kind in KINDS.values() if kind.what_to_do)


def test_a_report_of_kind_other_reads_as_needing_a_look() -> None:
    assert KINDS["other"].title == "Needs a look"
