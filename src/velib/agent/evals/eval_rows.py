"""The scorer's results as the rows of `agent.evals`, the only place the activity page reads scores.

Pure functions, no database: each takes what the scorer already worked out and returns
`EvalRow`s with the spec's field names ("What's saved", "The score rows"). A card's
score covers one decision over t to t+3; card scores are only ever averaged, never
summed (spec, "The scoring window").
"""

import dataclasses
import datetime
import statistics
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from velib.agent.evals import report
from velib.agent.job.run import RunSet

type Metric = Literal[
    "move_saves",
    "code_saves",
    "day_saves_so_far",
    "day_saves",
    "period_saves",
    "per_decision",
    "flags_in_time",
    "forecast_accuracy",
    "forecast_chances",
]
type Unscored = Literal["few_flow_marks", "out_of_service"]
type Outcome = Literal["empty", "full"]


@dataclasses.dataclass(frozen=True)
class EvalRow:
    """One row of `agent.evals`: a run's row has `agent_run_id`, a day's `paris_day`, an hour's `clock`."""

    metric: Metric
    run_kind: str
    label: str | None
    value: float | None
    details: dict[str, Any] | None
    agent_run_id: uuid.UUID | None = None
    paris_day: datetime.date | None = None
    clock: datetime.datetime | None = None


@dataclasses.dataclass(frozen=True)
class Saved:
    """Riders saved against no move from t to t+3: by the agent's move, and by code's proposal."""

    agent: float
    code: float


@dataclasses.dataclass(frozen=True)
class Card:
    """One saved run's 3-hour score, at the main estimate, with the real trouble that came.

    `score` is what both moves saved, or why the 3 hours were left out: the agent's move
    and code's proposal are played on the same 3 hours, so both are scored or neither.
    Code's proposal is no move when the station wasn't on the need list. `outcome` is
    the first real trouble in the 3 hours and `outcome_at` the end of the hour it came in.
    """

    agent_run_id: uuid.UUID
    clock: datetime.datetime
    station_id: int
    on_need_list: bool
    changed: bool
    score: Saved | Unscored
    outcome: Outcome | None
    outcome_at: datetime.datetime | None


# The scorer's reasons a window is left out (`score._played`, `score._slices`), as the
# spec's two: an out-of-service mark, or flow marks (or the rows they come from) not there.
_UNSCORED: dict[str, Unscored] = {
    "out_of_service": "out_of_service",
    "missing_flows": "few_flow_marks",
    "missing_status": "few_flow_marks",
    "missing_hour": "few_flow_marks",
    "no_reading": "few_flow_marks",
    "missing_calendar": "few_flow_marks",
}


def unscored_reason(why: str) -> Unscored:
    """The spec's reason for a scorer's `why_not_scored`: out of service, or data not there."""
    if why not in _UNSCORED:
        raise ValueError(f"no reason in the spec for a window left out as {why}")
    return _UNSCORED[why]


def move_saves(cards: Sequence[Card], run_set: RunSet) -> list[EvalRow]:
    """One row per saved run: the agent's move's 3-hour score (0 for no move, None if left out)."""
    return [
        EvalRow(
            "move_saves",
            run_set.run_kind,
            run_set.label,
            card.score.agent if isinstance(card.score, Saved) else None,
            {
                "outcome": card.outcome,
                "outcome_at": card.outcome_at.isoformat() if card.outcome_at else None,
                "unscored": None if isinstance(card.score, Saved) else card.score,
            },
            agent_run_id=card.agent_run_id,
        )
        for card in cards
    ]


def code_saves(cards: Sequence[Card], run_set: RunSet) -> list[EvalRow]:
    """One row per run for a station on the need list: code's proposal's 3-hour score."""
    return [
        EvalRow(
            "code_saves",
            run_set.run_kind,
            run_set.label,
            card.score.code if isinstance(card.score, Saved) else None,
            None,
            agent_run_id=card.agent_run_id,
        )
        for card in cards
        if card.on_need_list
    ]


def per_decision(cards: Sequence[Card], run_set: RunSet) -> EvalRow:
    """The agent's and code's average card score, and the changed runs counted better, worse, same.

    It covers every saved run whose 3 hours were scored, at the main estimate: runs on
    the need list and runs sent for an anomaly alike (code's score is 0 for a station
    off the list, where code proposes no move), the agent's fallbacks to code included.
    A run left out (an unscored hour in its 3 hours) is in no average and no count.
    The page shows these figures as written and works out none itself.
    """
    scored = [(card.changed, card.score) for card in cards if isinstance(card.score, Saved)]
    signs = [report.sign(score.agent - score.code) for changed, score in scored if changed]
    return EvalRow(
        "per_decision",
        run_set.run_kind,
        run_set.label,
        statistics.fmean(score.agent for _, score in scored) if scored else None,
        {
            "code": statistics.fmean(score.code for _, score in scored) if scored else None,
            "decisions": len(scored),
            "changed": len(signs),
            "better": signs.count(1),
            "worse": signs.count(-1),
            "same": signs.count(0),
        },
    )


# The series the page shows; `bikes_unclipped` is a development check only.
_SERIES = ("bikes", "pickups", "returns")


def forecast_accuracy(accuracy: Mapping[str, Any], run_set: RunSet) -> EvalRow:
    """The forecast accuracy row from `forecast_scores.accuracy`'s result, as JSON reads it.

    For each series and step: both average misses and Timestral's lead with its 95%
    range (None under 5 days). `days` is the number of days with any forecast scored.
    """
    cells = {series: accuracy[series] for series in _SERIES}
    details: dict[str, Any] = {
        series: {
            step: {key: cell[key] for key in ("timestral", "averages", "lead", "low", "high")}
            for step, cell in steps.items()
        }
        for series, steps in cells.items()
    }
    details["days"] = max(
        (cell["days"] for steps in cells.values() for cell in steps.values()), default=0
    )
    return EvalRow("forecast_accuracy", run_set.run_kind, run_set.label, None, details)


def forecast_chances(honesty: Mapping[str, Any], run_set: RunSet) -> EvalRow:
    """The honest-chances row from `forecast_scores.honesty`'s result, as JSON reads it.

    The step chances pooled over the 3 steps, per side. Each band holds its middle in
    percent (`stated`), the percent that really happened, and its number of forecasts.
    """
    details = {
        side: [
            {
                "stated": int(band["band"].split("-")[0]) + 5,
                "happened": band["share"] * 100,
                "forecasts": band["cases"],
            }
            for band in honesty[side]["pooled"]["bands"]
        ]
        for side in ("full", "empty")
    }
    return EvalRow("forecast_chances", run_set.run_kind, run_set.label, None, details)
