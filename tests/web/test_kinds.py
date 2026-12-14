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
