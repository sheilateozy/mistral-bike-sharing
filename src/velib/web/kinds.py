"""The kinds of report the agent can make, with what the operator does about each.

The wording is the table in the agent's own instructions
(`velib.agent.review.station.prompt`), so the page tells the reader exactly what
the agent was told a report sets in motion. A test holds the two together.
"""

from typing import Final

from velib.web.schemas import ReportKind

KINDS: Final = {
    kind.kind: kind
    for kind in (
        ReportKind(
            kind="station_fault",
            title="Station fault",
            meaning="The station itself isn't working.",
            operator_does="Sends a technician.",
            needs_action=True,
        ),
        ReportKind(
            kind="faulty_bikes",
            title="Faulty bikes",
            meaning="The station shows bikes, but riders don't take them. Likely broken bikes.",
            operator_does="Sends a repair crew for about that many bikes.",
            needs_action=True,
        ),
        ReportKind(
            kind="access_blocked",
            title="Access blocked",
            meaning="The station works, but people can't get to it.",
            operator_does="Keeps trucks away until it reopens.",
            needs_action=True,
        ),
        ReportKind(
            kind="other",
            title="Other",
            meaning="Something the operator should know that fits no other kind.",
            operator_does="Reads the reason.",
            needs_action=True,
        ),
        ReportKind(
            kind="unusual_demand",
            title="Unusual demand",
            meaning="An outside event sent far more or fewer riders than usual.",
            operator_does="Nothing to fix. The move covers it.",
            needs_action=False,
        ),
        ReportKind(
            kind="ordinary",
            title="Ordinary",
            meaning="Nothing special caused the anomaly.",
            operator_does="Nothing.",
            needs_action=False,
        ),
        ReportKind(
            kind="unexplained",
            title="Unexplained",
            meaning="The agent looked and couldn't find the cause.",
            operator_does="Nothing yet.",
            needs_action=False,
        ),
    )
}


def kind_of(name: str) -> ReportKind:
    """The kind called `name`; a kind the page doesn't know is shown as itself, for a person."""
    return KINDS.get(name) or ReportKind(
        kind=name, title=name, meaning="", operator_does="Reads the reason.", needs_action=True
    )
