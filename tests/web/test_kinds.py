"""The page's table of report kinds says what the agent's own instructions say."""

import pathlib
import re

from velib.agent.review.station import prompt
from velib.agent.review.station.task import ANOMALY_REPORT_KINDS, REPORT_KINDS
from velib.web.kinds import KINDS


def _prompt_text() -> str:
    """The prompt module's text, with its line continuations joined back up."""
    return re.sub(r"\\\n", "", pathlib.Path(prompt.__file__).read_text())


def test_the_page_knows_every_kind_the_agent_can_report() -> None:
    assert set(KINDS) == {*REPORT_KINDS, *ANOMALY_REPORT_KINDS}


def test_what_the_operator_does_matches_the_agents_instructions() -> None:
    text = _prompt_text()
    for kind in KINDS.values():
        row = re.search(rf"\| `{kind.kind}` \|(.*)\|\s*$", text, re.MULTILINE)
        assert row, kind.kind
        assert row.group(1).rstrip().endswith(f"| {kind.operator_does}"), kind.kind


def test_only_the_anomaly_kinds_need_nothing_from_the_operator() -> None:
    needing_nothing = {kind.kind for kind in KINDS.values() if not kind.needs_action}
    assert needing_nothing == set(ANOMALY_REPORT_KINDS)


def test_each_kind_tells_the_operator_what_to_do_in_plain_words() -> None:
    todo = {kind.kind: kind.what_to_do for kind in KINDS.values()}
    assert todo == {
        "station_fault": "Send a technician.",
        "faulty_bikes": "Send a repair crew for these bikes.",
        "access_blocked": "Keep trucks away until it reopens.",
        # The reason itself says what to do; a line that only says "read it" is filler.
        "other": None,
        # Nothing to do: no "What to do" line at all.
        "unusual_demand": None,
        "ordinary": None,
        "unexplained": None,
    }


def test_a_what_to_do_line_only_ever_names_an_action() -> None:
    assert all(kind.needs_action for kind in KINDS.values() if kind.what_to_do)


def test_a_report_of_kind_other_reads_as_needing_a_look() -> None:
    assert KINDS["other"].title == "Needs a look"
