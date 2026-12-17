"""The station run's answer, and the move the job saves from it or from code alone.

`DecisionAnswer` is the shape of `submit_decision`'s arguments; the task builds a
stricter copy of it for each run (see `task.py`). The job turns an accepted
answer into a `Move` with `final_move`, or uses `fallback_move` when the run
gave no valid answer.
"""

import datetime
import re
from typing import Any, Final, Literal

import pydantic

from velib.agent.review import checks
from velib.agent.review.station.facts import Direction, StationFacts
from velib.agent.review.tools.specs import Arguments

type Decision = Literal["keep", "change"]

# What `by_when` holds for a move that must be done straight away.
NOW: Final = "now"

# One label, or a range of them ("q2-4"); then what may join two labels in a list: a
# comma, semicolon, slash, ampersand or dash, "and" or "to", or a space.
_ITEM: Final = rf"{checks.LABEL}(?:\s*[-\u2013\u2014]\s*\d+)?"
_JOIN: Final = r"(?:\s*[,;/&\-\u2013\u2014]\s*(?:and\s+)?|\s+(?:and|to)\s+|\s+)"
# One bracket of citation labels only, with the spaces before it: " [q1]", " [context, w2]",
# " [Q2 and w1]". A bracket with any other word in it stays.
_CITATION: Final = re.compile(rf"\s*\[\s*{_ITEM}(?:{_JOIN}{_ITEM})*\s*[,;]?\s*\]", re.IGNORECASE)


class ReportAnswer(Arguments):
    """One thing the operator should know about the station."""

    kind: str
    reason: str = pydantic.Field(min_length=1)


class MoveAnswer(Arguments):
    """The agent's move: keep code's proposal, or change it."""

    decision: Decision
    direction: Direction | None
    bikes_needed: int | None = pydantic.Field(ge=0)
    by_when: str | None
    reason: str = pydantic.Field(min_length=1)


class DecisionAnswer(Arguments):
    """The arguments of `submit_decision`: the move, the reports, and a note for the next run."""

    move: MoveAnswer
    reports: list[ReportAnswer]
    note_for_next_run: str | None


class Move(pydantic.BaseModel):
    """The move saved for one station and hour, with the reports and who gave it.

    `decision` is None for a fallback. With "keep" the move is code's proposal.
    `direction` and `by_when` are None whenever `bikes_needed` is 0.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    decision: Decision | None
    direction: Direction | None
    bikes_needed: int
    by_when: str | None
    reason: str | None
    reports: list[ReportAnswer]
    note_for_next_run: str | None
    source: Literal["agent", "fallback"]


def final_move(facts: StationFacts, answer: DecisionAnswer) -> Move:
    """The move to save from an accepted answer.

    With "keep", code's proposal fills in direction, bikes_needed and by_when;
    with "change", the answer's own. Raises ValueError for a change with no
    bikes_needed, which the checks never accept.
    """
    move = answer.move
    if move.decision == "keep":
        proposal = facts.proposal
        direction, bikes_needed, by_when = (
            proposal.direction,
            proposal.bikes_needed,
            proposal.by_when,
        )
    elif move.bikes_needed is None:
        raise ValueError("a change with no bikes_needed did not pass the checks")
    else:
        direction, bikes_needed, by_when = move.direction, move.bikes_needed, move.by_when
    return _move(
        decision=move.decision,
        direction=direction,
        bikes_needed=bikes_needed,
        by_when=by_when,
        reason=move.reason,
        reports=answer.reports,
        # The note holds no labels; any that slipped in point at nothing in the next run.
        note_for_next_run=strip_citations(answer.note_for_next_run or "") or None,
        source="agent",
    )


def fallback_move(facts: StationFacts) -> Move:
    """The move to save when the run gave no valid answer: code's proposal, no reports."""
    proposal = facts.proposal
    return _move(
        decision=None,
        direction=proposal.direction,
        bikes_needed=proposal.bikes_needed,
        by_when=proposal.by_when,
        reason=None,
        reports=[],
        note_for_next_run=None,
        source="fallback",
    )


def _move(**fields: Any) -> Move:
    """A `Move`, with direction and by_when None when no bike moves, as the spec saves it."""
    if fields["bikes_needed"] == 0:
        fields |= {"direction": None, "by_when": None}
    return Move(**fields)


def deadline_of(facts: StationFacts, by_when: str | None) -> datetime.datetime | None:
    """The UTC moment `by_when` names: "now" is the clock t, the i-th choice is t + i hours.

    None stays None. Raises ValueError for a value that is not one of this run's choices.
    """
    if by_when is None:
        return None
    if by_when == NOW:
        return facts.clock
    if by_when not in facts.by_when_choices:
        raise ValueError(f"{by_when} is not one of this run's choices")
    return facts.clock + datetime.timedelta(hours=facts.by_when_choices.index(by_when))


def strip_citations(text: str) -> str:
    """`text` with every bracket of citation labels taken out, such as [q2] or [q1, w3].

    Used on a note before it is saved, and on earlier answers before a new run reads
    them, because a label points at nothing outside its own run. Brackets that hold
    anything else stay.
    """
    stripped = _CITATION.sub(" ", text)
    stripped = re.sub(r"[ \t]{2,}", " ", stripped)
    return re.sub(r"\s+([.,;:!?])", r"\1", stripped).strip()
