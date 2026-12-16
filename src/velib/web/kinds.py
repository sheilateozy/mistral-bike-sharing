"""The kinds of report the agent can make, with what the operator does about each.

The wording is the table in the agent's own instructions
(`velib.agent.review.station.prompt`), so the page tells the reader exactly what
the agent was told a report sets in motion. A test holds the two together.
`what_to_do` says the same thing to the operator, as an instruction; it is None when
there is nothing to do, or when the reason itself must say it. `title` names the kind
in the operator's words. A report's heading joins the two (`heading`), so the card
says what to do in code's words and leaves describing the problem to the agent.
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
            what_to_do="Send a technician",
            needs_action=True,
        ),
        ReportKind(
            kind="faulty_bikes",
            title="Faulty bikes",
            meaning="The station shows bikes, but riders don't take them. Likely broken bikes.",
            operator_does="Sends a repair crew for about that many bikes.",
            what_to_do="Send a repair crew",
            needs_action=True,
        ),
        ReportKind(
            kind="access_blocked",
            title="Access blocked",
            meaning="The station works, but people can't get to it.",
            operator_does="Keeps trucks away until it reopens.",
            what_to_do="Keep trucks away until it reopens",
            needs_action=True,
        ),
        ReportKind(
            kind="other",
            title="Needs a look",
            meaning="Something the operator should act on that fits no other kind.",
            operator_does="Reads the reason and decides what to do.",
            what_to_do=None,
            needs_action=True,
        ),
        ReportKind(
            kind="unusual_demand",
            title="Unusual trips: event found",
            meaning="An outside event sent far more or fewer riders than usual.",
            operator_does="Nothing to fix. The move covers it.",
            what_to_do=None,
            needs_action=False,
        ),
        ReportKind(
            kind="ordinary",
            title="Unusual trips: nothing special",
            meaning="Nothing special caused the anomaly.",
            operator_does="Nothing.",
            what_to_do=None,
            needs_action=False,
        ),
        ReportKind(
            kind="unexplained",
            title="Unusual trips: no cause found",
            meaning="The agent looked and couldn't find the cause.",
            operator_does="Nothing yet.",
            what_to_do=None,
            needs_action=False,
        ),
    )
}


def kind_of(name: str) -> ReportKind:
    """The kind called `name`; a kind the page doesn't know is shown as itself, for a person."""
    return KINDS.get(name) or ReportKind(
        kind=name,
        title=name,
        meaning="",
        operator_does="Reads the reason.",
        what_to_do=None,
        needs_action=True,
    )


def to_do(kind: ReportKind, faulty_bikes_count: int | None) -> str | None:
    """What the operator does about one report, or None when the reason says it all.

    A faulty-bikes report names how many bikes the crew is for, when the agent counted
    them: "Send a repair crew for about 3 bikes".
    """
    if kind.what_to_do is None:
        return None
    if kind.kind == "faulty_bikes" and faulty_bikes_count is not None:
        bikes = "bike" if faulty_bikes_count == 1 else "bikes"
        return f"{kind.what_to_do} for about {faulty_bikes_count} {bikes}"
    return kind.what_to_do


def heading(kind: ReportKind, faulty_bikes_count: int | None) -> str:
    """A report's heading: the kind, then what the operator does, or the kind alone.

    Such as "Station fault — Send a technician".
    """
    todo = to_do(kind, faulty_bikes_count)
    return kind.title if todo is None else f"{kind.title} — {todo}"
