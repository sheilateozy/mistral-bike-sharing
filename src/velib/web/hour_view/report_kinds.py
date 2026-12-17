"""The kinds of report the agent can make, with what the operator does about each.

The wording is the table in the agent's own instructions
(`velib.agent.station_agent.prompts.system_message`), so the page tells the reader exactly what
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
            what_to_do="Send technician",
            needs_action=True,
        ),
        ReportKind(
            kind="access_blocked",
            title="Access blocked",
            meaning="The station works, but people can't get to it.",
            operator_does="Plans no moves here until it reopens.",
            what_to_do="Plan no moves here until it reopens",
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
            title="Abnormal trips: Event found",
            meaning="An outside event sent far more or fewer riders than usual.",
            operator_does="Nothing to fix. The move covers it.",
            what_to_do=None,
            needs_action=False,
        ),
        ReportKind(
            kind="ordinary",
            title="Abnormal trips: Nothing found",
            meaning="Nothing special caused the anomaly.",
            operator_does="Nothing.",
            what_to_do=None,
            needs_action=False,
        ),
        ReportKind(
            kind="unexplained",
            title="Abnormal trips: Cause unknown",
            meaning="The agent looked and couldn't find the cause.",
            operator_does="Nothing yet.",
            what_to_do=None,
            needs_action=False,
        ),
    )
}


def kind_of(name: str) -> ReportKind:
    """The kind called `name`. One the page doesn't know, such as a kind the agent no longer
    offers that an old run still holds, shows as plain text: "faulty_bikes" as "Faulty bikes".
    """
    return KINDS.get(name) or ReportKind(
        kind=name,
        title=name.replace("_", " ").capitalize(),
        meaning="",
        operator_does="Reads the reason.",
        what_to_do=None,
        needs_action=True,
    )


def heading(kind: ReportKind) -> str:
    """A report's heading: the kind, then what the operator does, or the kind alone.

    Such as "Station fault — Send technician".
    """
    return kind.title if kind.what_to_do is None else f"{kind.title} — {kind.what_to_do}"
