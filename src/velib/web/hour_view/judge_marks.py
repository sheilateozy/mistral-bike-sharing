"""The judges' marks on one run, for its card and its trace: Sound, and each fact's source.

Sound comes from the run's trace_judge row (see `velib.web.hour_view.judge_verdict`). Grounded comes
from its grounding row: the facts the run's reasons state, each with the labels code
gave it and whether its source backed it. A fact belongs to one citation bracket of
one reason. The eval finds that bracket from the fact's text and its place in the
reason (`labels_of` in `velib.evals.judges.groundedness`); `bracket_of` follows the same
rule, so a badge colours with the facts that rest on it, never by label alone.
"""

import dataclasses
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.station_agent.answer_checks import LABEL
from velib.web import schemas
from velib.web.hour_view import day_total, judge_verdict

type Session = sqlalchemy.ext.asyncio.AsyncSession

logger = logging.getLogger(__name__)

# The end of a sentence, as the eval reads it.
_SENTENCE_END: Final = re.compile(r"[.!?](?=\s|$)")
_BRACKET: Final = re.compile(r"\[([^\[\]]*)\]")
_LABEL: Final = re.compile(LABEL)


def _brackets(text: str) -> list[tuple[int, list[str]]]:
    """Each well-formed citation bracket of `text`: where it starts, and its labels, in order.

    The same as the agent's own check (`brackets` in `velib.agent.station_agent.answer_checks`): a
    bracket holding anything but labels is not a citation.
    """
    found = []
    for match in _BRACKET.finditer(text):
        labels = [part.strip() for part in match.group(1).split(",")]
        if all(_LABEL.fullmatch(label) for label in labels):
            found.append((match.start(), labels))
    return found


@dataclasses.dataclass(frozen=True)
class Claim:
    """One fact as the grounding row saved it."""

    text: str
    labels: list[str]
    supported: bool
    why: str | None


@dataclasses.dataclass(frozen=True)
class Marks:
    """One run's marks: each verdict (None when not judged or an older row) and its facts."""

    move: schemas.Verdict | None = None
    reports: schemas.Verdict | None = None
    claims: list[Claim] | None = None


@dataclasses.dataclass
class Placed:
    """One reason's facts by where they go: on a bracket, by where it starts in the text,
    or, for a failed fact with no label, just after the fact, by where it ends."""

    on: dict[int, list[schemas.Fact]] = dataclasses.field(default_factory=dict)
    unsourced: dict[int, list[schemas.Fact]] = dataclasses.field(default_factory=dict)


def bracket_of(claim: str, reason: str) -> int | None:
    """Where the bracket `claim` rests on starts in `reason`: the next one in its own
    sentence; with none after it there, the one before it; with none at all, None."""
    at = reason.find(claim)
    if at < 0:
        return None
    ends = [match.end() for match in _SENTENCE_END.finditer(reason)]
    start = max((end for end in ends if end <= at), default=0)
    stop = min((end for end in ends if end >= at + len(claim)), default=len(reason))
    own = [where for where, _ in _brackets(reason) if start <= where < stop]
    after = [where for where in own if where >= at]
    before = [where for where in own if where < at]
    return after[0] if after else before[-1] if before else None


def _spot(claim: Claim, reason: str) -> tuple[str, int] | None:
    """Where `claim` goes in `reason`: ("on", a bracket's start) when its labels are that
    bracket's, ("after", where its text ends) for a failed fact that cites nothing, or
    None when it doesn't fit this reason."""
    if not claim.text or claim.text not in reason:
        return None
    where = bracket_of(claim.text, reason)
    if where is None:
        if claim.labels or claim.supported:
            return None
        return "after", reason.find(claim.text) + len(claim.text)
    return ("on", where) if dict(_brackets(reason))[where] == claim.labels else None


def place(reasons: Sequence[str | None], claims: Sequence[Claim]) -> list[Placed]:
    """Each reason's facts, placed. A fact that fits no reason is left out, not guessed at.

    The claims come in the reasons' order (the move's, then each report's) and, within a
    reason, in the order they come in its text. So a fact goes to the reason the last one
    went to while it comes after that one there. A fact found at or before it belongs to
    a later reason, such as a report repeating a phrase the move cited, if one fits.
    """
    placed = [Placed() for _ in reasons]
    last = [-1] * len(reasons)
    current = 0
    for claim in claims:
        texts = [reason or "" for reason in reasons]
        fits = {i: spot for i in range(current, len(texts)) if (spot := _spot(claim, texts[i]))}
        at = {i: texts[i].find(claim.text) for i in fits}
        later = [i for i in fits if i > current]
        if current in fits and (at[current] > last[current] or not later):
            index = current
        elif later:
            index = later[0]
        else:
            continue
        current = index
        last[index] = max(last[index], at[index])
        fact = schemas.Fact(text=claim.text, supported=claim.supported, why=claim.why)
        where, spot_at = fits[index]
        target = placed[index].on if where == "on" else placed[index].unsourced
        target.setdefault(spot_at, []).append(fact)
    return placed


class _OddClaims(ValueError):
    """A grounding row whose details aren't a list of claims."""


def _claims(details: Any) -> list[Claim]:
    """A grounding row's claims."""
    found = details.get("claims") if isinstance(details, Mapping) else None
    if not isinstance(found, list):
        raise _OddClaims(f"no list of claims: {details!r}")
    claims = []
    for claim in found:
        if not isinstance(claim, Mapping):
            raise _OddClaims(f"not a claim: {claim!r}")
        text, labels = claim.get("text"), claim.get("labels")
        supported, why = claim.get("supported"), claim.get("why")
        if (
            not isinstance(text, str)
            or not isinstance(labels, list)
            or not all(isinstance(label, str) for label in labels)
            or not isinstance(supported, bool)
            or not (why is None or isinstance(why, str))
        ):
            raise _OddClaims(f"not a claim: {claim!r}")
        claims.append(Claim(text=text, labels=list(labels), supported=supported, why=why))
    return claims


async def of_runs(session: Session, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Marks]:
    """Each run's marks, for the runs any judge has read; a row of another shape is left out."""
    if not run_ids or not await day_total.present(session):
        return {}
    table = day_total.EVALS
    rows = await session.execute(
        sqlalchemy.select(table.c.metric, table.c.agent_run_id, table.c.details)
        .where(
            table.c.metric.in_(("trace_judge", "grounding")),
            table.c.agent_run_id.in_(run_ids),
        )
        .order_by(table.c.created_at)
    )
    marks: dict[uuid.UUID, Marks] = {}
    for metric, run_id, details in rows:
        before = marks.get(run_id, Marks())
        try:
            if metric == "trace_judge":
                move, reports = judge_verdict.judgement(details)
                marks[run_id] = dataclasses.replace(before, move=move, reports=reports)
            else:
                marks[run_id] = dataclasses.replace(before, claims=_claims(details))
        except (judge_verdict.OddVerdict, _OddClaims) as error:
            logger.warning("Left out a %s row of another shape: %s", metric, error)
    return marks
