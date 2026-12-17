"""The station run's answer, and the move the job saves from it.

`DecisionAnswer` is the shape of `submit_decision`'s arguments; the task builds a
stricter copy of it for each run (see `task.py`). The job turns an accepted
answer into a `Move` with `final_move`. A run that gave no valid answer moves no
bikes: `FAILED_MOVE`.
"""

import datetime
import re
from typing import Final, Literal

import pydantic

from velib.agent.review import checks
from velib.agent.review.station.facts import Direction, StationFacts
from velib.agent.review.tools.specs import Arguments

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
    """The move the agent chose; 0 bikes is no move."""

    direction: Direction | None
    bikes_needed: int = pydantic.Field(ge=0)
    by_when: str | None
    reason: str = pydantic.Field(min_length=1)


class DecisionAnswer(Arguments):
    """The arguments of `submit_decision`: the move, the reports, and a note for the next run."""

    move: MoveAnswer
    reports: list[ReportAnswer]
    note_for_next_run: str | None


class Move(pydantic.BaseModel):
    """The move saved for one station and hour, with the reports and who gave it.

    `direction` and `by_when` are None whenever `bikes_needed` is 0.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    direction: Direction | None
    bikes_needed: int
    by_when: str | None
    reason: str | None
    reports: list[ReportAnswer]
    note_for_next_run: str | None
    source: Literal["agent", "failed"]


# A run that gave no valid answer, after its retries: no bikes move, and nothing is reported.
FAILED_MOVE: Final = Move(
    direction=None,
    bikes_needed=0,
    by_when=None,
    reason=None,
    reports=[],
    note_for_next_run=None,
    source="failed",
)


def final_move(answer: DecisionAnswer) -> Move:
    """The move to save from an accepted answer."""
    move = answer.move
    moves_bikes = move.bikes_needed > 0
    return Move(
        direction=move.direction if moves_bikes else None,
        bikes_needed=move.bikes_needed,
        by_when=move.by_when if moves_bikes else None,
        reason=move.reason,
        reports=answer.reports,
        # The note holds no labels; any that slipped in point at nothing in the next run.
        note_for_next_run=strip_citations(answer.note_for_next_run or "") or None,
        source="agent",
    )


def deadline_of(facts: StationFacts, by_when: str | None) -> datetime.datetime | None:
    """The UTC moment `by_when` names: "now" is the clock t, the first choice t+1, the second t+2.

    None stays None. Raises ValueError for a value that is not one of this run's choices.
    """
    if by_when is None:
        return None
    if by_when == NOW:
        return facts.clock
    if by_when not in facts.by_when_choices:
        raise ValueError(f"{by_when} is not one of this run's choices")
    return facts.clock + datetime.timedelta(hours=facts.by_when_choices.index(by_when) + 1)


def strip_citations(text: str) -> str:
    """`text` with every bracket of citation labels taken out, such as [q2] or [q1, w3].

    Used on a note before it is saved, and on earlier answers before a new run reads
    them, because a label points at nothing outside its own run. Brackets that hold
    anything else stay.
    """
    stripped = _CITATION.sub(" ", text)
    stripped = re.sub(r"[ \t]{2,}", " ", stripped)
    return re.sub(r"\s+([.,;:!?])", r"\1", stripped).strip()
