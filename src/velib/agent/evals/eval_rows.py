"""The scorer's results as the rows of `agent.evals`, the only place the activity page reads scores.

Pure functions, no database: each takes what the scorer already worked out and returns
`EvalRow`s with the spec's field names ("What's saved", "The score rows"). A card's
score covers one decision over t to t+3; card scores are only ever averaged, never
summed (spec, "The scoring window").
"""

import collections
import dataclasses
import datetime
import statistics
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from velib.agent.evals import report, score, stats
from velib.agent.evals.report import Row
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
    the first real trouble in the 3 hours and `outcome_at` when it came (`score.trouble`).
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


def card(run: score.RunScore) -> Card:
    """A saved run's card from its score (`score.score_run_set`)."""
    one = run.decided
    if one.agent_run_id is None:
        raise ValueError(f"no saved run for the decision at {one.clock}, station {one.station_id}")
    outcome, outcome_at = run.trouble or (None, None)
    return Card(
        agent_run_id=one.agent_run_id,
        clock=one.clock,
        station_id=one.station_id,
        on_need_list=one.on_need_list,
        changed=one.kind == "change",
        score=Saved(*run.saved) if isinstance(run.saved, tuple) else unscored_reason(run.saved),
        outcome=outcome,
        outcome_at=outcome_at,
    )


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
                "outcome_at": (
                    card.outcome_at.astimezone(datetime.UTC).isoformat()
                    if card.outcome_at
                    else None
                ),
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


# The whole-day replay at the main estimate, and at half and one and a half times it.
_MAIN, _HALF, _ONE_AND_HALF = score.MAIN_FILL, "served_rate_x0.5", "served_rate_x1.5"


def day_saves_so_far(hours: Sequence[Row], run_set: RunSet) -> list[EvalRow]:
    """For each day and hour: the riders the agent's advice saved from the day's first hour to its end.

    `hours` are the whole-day replay's hour rows (`score`'s `day_hours`, main estimate),
    summed over the stations; an hour left out at a station adds nothing to the total.
    """
    saved: dict[tuple[str, str], float] = collections.defaultdict(float)
    for hour in hours:
        key = (hour["paris_date"], hour["clock"])
        saved[key] += float(hour["no_move"]) - float(hour["agent"]) if hour["scored"] else 0.0
    rows, total, day = [], 0.0, None
    for (paris_date, clock), value in sorted(saved.items(), key=lambda item: item[0][1]):
        total = (total if paris_date == day else 0.0) + value
        day = paris_date
        rows.append(
            EvalRow(
                "day_saves_so_far",
                run_set.run_kind,
                run_set.label,
                total,
                None,
                paris_day=datetime.date.fromisoformat(paris_date),
                clock=datetime.datetime.fromisoformat(clock),
            )
        )
    return rows


def _by_day(days: Sequence[Row], fill: str) -> dict[str, tuple[float, float]]:
    """Riders the agent and code saved against no move per day, at one estimate, over the stations scored."""
    found: dict[str, tuple[float, float]] = {}
    for row in days:
        if row["fill"] != fill or not row["scored"]:
            continue
        agent, code = found.get(row["paris_date"], (0.0, 0.0))
        no_move = float(row["no_move"])
        found[row["paris_date"]] = (
            agent + no_move - float(row["agent"]),
            code + no_move - float(row["code"]),
        )
    return found


def day_saves(
    days: Sequence[Row], hindsight: Mapping[datetime.date, float | None], run_set: RunSet
) -> list[EvalRow]:
    """For each day: the riders the agent's advice saved over the whole day, with code's beside it.

    `days` are the whole-day replay's rows (`whole_day.csv`); only the main estimate is
    read. `hindsight` is the day's ceiling, None (or missing) where it isn't worked out.
    `unscored_hours` counts the station-hours the replay left out that day.
    """
    left_out: dict[str, int] = collections.Counter()
    for row in days:
        if row["fill"] == _MAIN:
            left_out[row["paris_date"]] += int(row["unscored_hours"])
    return [
        EvalRow(
            "day_saves",
            run_set.run_kind,
            run_set.label,
            agent,
            {
                "code": code,
                "hindsight": hindsight.get(datetime.date.fromisoformat(paris_date)),
                "unscored_hours": left_out[paris_date],
            },
            paris_day=datetime.date.fromisoformat(paris_date),
        )
        for paris_date, (agent, code) in sorted(_by_day(days, _MAIN).items())
    ]


def period_saves(
    days: Sequence[Row], hindsight: Mapping[datetime.date, float | None], run_set: RunSet
) -> EvalRow:
    """The agent's total over the run set's days, with code's, the range and the days won.

    Days are those the main estimate scored. `low` and `high` are the 95% range of the
    agent's total from resampling whole days (None under 5 days). `hindsight` is the
    total ceiling, None unless every day has one. `at_half` and `at_one_and_half` are the
    agent's total with the hidden-rider estimate halved and raised by half. Days won,
    lost and tied compare the agent with code, day by day.
    """
    main = _by_day(days, _MAIN)
    ceilings = [
        ceiling
        for day in main
        if (ceiling := hindsight.get(datetime.date.fromisoformat(day))) is not None
    ]
    span = stats.resampled_range(
        [agent for agent, _ in main.values()], lambda picked: float(sum(picked))
    )
    signs = collections.Counter(report.sign(agent - code) for agent, code in main.values())
    # The other estimates play the same slices, so they score the same days as the main one.
    at = lambda fill: sum(agent for agent, _ in _by_day(days, fill).values())
    return EvalRow(
        "period_saves",
        run_set.run_kind,
        run_set.label,
        sum(agent for agent, _ in main.values()),
        {
            "code": sum(code for _, code in main.values()),
            "hindsight": sum(ceilings) if len(ceilings) == len(main) else None,
            "low": span[0] if span else None,
            "high": span[1] if span else None,
            "at_half": at(_HALF),
            "at_one_and_half": at(_ONE_AND_HALF),
            "days": len(main),
            "days_won": signs[1],
            "days_lost": signs[-1],
            "days_tied": signs[0],
        },
    )


def flags_in_time(deadline: Mapping[str, Any], run_set: RunSet) -> EvalRow:
    """The agent's troubles flagged before they came, from the summary's deadline for the agent.

    `deadline` is `report`'s deadline for the agent rung: each real trouble counted once.
    """
    keys = ("troubles", "flagged_before", "median_warning_hours", "flags", "flags_without_trouble")
    return EvalRow(
        "flags_in_time",
        run_set.run_kind,
        run_set.label,
        None,
        {key: deadline[key] for key in keys},
    )
