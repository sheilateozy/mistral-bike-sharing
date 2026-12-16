"""The scorer's results as the rows of `agent.evals`, the only place the activity page reads scores.

Pure functions, no database: each takes what the scorer already worked out and returns
`EvalRow`s with the spec's field names ("What's saved", "The score rows"). Moves are
scored over whole Paris days only: no decision gets a score of its own (spec, "How
long a move is scored for").
"""

import collections
import dataclasses
import datetime
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from velib.agent import tables
from velib.agent.evals import claude, report, score, stats
from velib.agent.evals.grounding import PROMPT_VERSION, Grounding
from velib.agent.evals.report import Row
from velib.agent.evals.saved_runs import SavedRun
from velib.agent.evals.trace_judge import PROMPT_VERSION as JUDGE_PROMPT_VERSION
from velib.agent.evals.trace_judge import Judgement
from velib.agent.job.run import RunSet

type Metric = Literal[
    "day_saves_so_far",
    "day_saves",
    "period_saves",
    "forecast_accuracy",
    "grounding",
    "trace_judge",
    "report_case",
    "report_held_up",
    "report_key",
]


@dataclasses.dataclass(frozen=True)
class EvalRow:
    """One row of `agent.evals`: a run's row has `agent_run_id`, a day's `paris_day`, an hour's `clock`.

    `judged_by` is the model that gave a judged row (grounding, trace_judge); None otherwise.
    """

    metric: Metric
    run_kind: str
    label: str | None
    value: float | None
    details: dict[str, Any] | None
    agent_run_id: uuid.UUID | None = None
    paris_day: datetime.date | None = None
    clock: datetime.datetime | None = None
    judged_by: str | None = None


def grounding(run: SavedRun, found: Grounding) -> EvalRow:
    """One run's grounding row: its share of supported claims (None with none); each claim; the version."""
    return EvalRow(
        "grounding",
        run.run_kind,
        run.label,
        found.value,
        {"claims": found.claims, "prompt_version": PROMPT_VERSION},
        agent_run_id=run.agent_run_id,
        clock=run.clock,
        judged_by=claude.HAIKU,
    )


def report_case(
    label: str | None,
    agent_run_id: uuid.UUID | None,
    clock: datetime.datetime,
    passed: bool,
    details: dict[str, Any],
) -> EvalRow:
    """One case run's report_case row: 1 or 0, with the case, what was expected and came, what failed."""
    return EvalRow(
        "report_case",
        tables.RunKind.REPLAY,
        label,
        1 if passed else 0,
        details,
        agent_run_id=agent_run_id,
        clock=clock,
    )


def report_held_up(
    agent_run_id: uuid.UUID | None,
    clock: datetime.datetime,
    value: int | None,
    reports: list[dict[str, Any]],
) -> EvalRow:
    """One live run's report_held_up row: 1 or 0 (None if none could be checked), each report's answer."""
    return EvalRow(
        "report_held_up",
        tables.RunKind.LIVE,
        None,
        value,
        {"reports": reports},
        agent_run_id=agent_run_id,
        clock=clock,
    )


# The series the page shows; `bikes_unclipped` is a development check only.
_SERIES = ("bikes", "pickups", "returns")


def forecast_accuracy(
    accuracy: Mapping[str, Any],
    run_set: RunSet,
    first_day: datetime.date,
    last_day: datetime.date,
) -> EvalRow:
    """The forecast accuracy row from `forecast_scores.accuracy`'s result, as JSON reads it.

    For each series and step: both average misses, and `more_accurate`, the baseline's
    average miss minus Timestral's divided by the baseline's, as a percentage (None with
    no case). No range (spec, "Accuracy"). `days` is the number of days with any
    forecast scored; `first_day` and `last_day` the Paris days asked for.
    """
    cells = {series: accuracy[series] for series in _SERIES}
    details: dict[str, Any] = {
        series: {
            step: {
                "timestral": cell["timestral"],
                "averages": cell["averages"],
                "more_accurate": _more_accurate(cell["timestral"], cell["averages"]),
            }
            for step, cell in steps.items()
        }
        for series, steps in cells.items()
    }
    details["days"] = max(
        (cell["days"] for steps in cells.values() for cell in steps.values()), default=0
    )
    details["first_day"] = first_day.isoformat()
    details["last_day"] = last_day.isoformat()
    return EvalRow("forecast_accuracy", run_set.run_kind, run_set.label, None, details)


def _more_accurate(timestral: float | None, averages: float | None) -> float | None:
    """How much smaller Timestral's average miss is than the baseline's, in percent."""
    if timestral is None or not averages:
        return None
    return (averages - timestral) / averages * 100


def trace_judge(run: SavedRun, found: Judgement) -> EvalRow:
    """One run's trace_judge row: 1 for sound, 0 for not sound; the verdict, reasons and prompt version."""
    return EvalRow(
        "trace_judge",
        run.run_kind,
        run.label,
        1 if found.verdict.verdict == "sound" else 0,
        {
            "verdict": found.verdict.verdict,
            "reasons": found.verdict.reasons,
            "judge_prompt_version": JUDGE_PROMPT_VERSION,
        },
        agent_run_id=run.agent_run_id,
        clock=run.clock,
        judged_by=claude.SONNET,
    )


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
    days: Sequence[Row],
    run_set: RunSet,
    hours: Mapping[str, int],
    names: Mapping[int, str] | None = None,
) -> list[EvalRow]:
    """For each day: the riders the agent's advice saved over the whole day, with code's beside it.

    `days` are the whole-day replay's rows (`whole_day.csv`); only the main estimate is
    read. Details: `code`, riders code alone saved; `no_move`, riders turned away with
    no move at all; `stations`, each station the day scored, by id, with its name
    (from `names`, None when unknown) and the riders the agent and code saved there,
    which add up to the value and to `code`; `hours`, the hours the set ran that day
    (code alone and the agent are both scored on those hours only, so a missed hour is
    filled on neither side); `unscored_hours`, the station-hours the replay left out.
    """
    left_out: dict[str, int] = collections.Counter()
    turned_away: dict[str, float] = collections.defaultdict(float)
    stations: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for row in days:
        if row["fill"] != _MAIN:
            continue
        paris_date = row["paris_date"]
        left_out[paris_date] += int(row["unscored_hours"])
        if not row["scored"]:
            continue
        no_move = float(row["no_move"])
        turned_away[paris_date] += no_move
        station_id = int(row["station_id"])
        stations[paris_date].append(
            {
                "station_id": station_id,
                "name": (names or {}).get(station_id),
                "agent": no_move - float(row["agent"]),
                "code": no_move - float(row["code"]),
            }
        )
    return [
        EvalRow(
            "day_saves",
            run_set.run_kind,
            run_set.label,
            agent,
            {
                "code": code,
                "no_move": turned_away[paris_date],
                "unscored_hours": left_out[paris_date],
                "hours": hours.get(paris_date, 0),
                "stations": sorted(stations[paris_date], key=lambda one: one["station_id"]),
            },
            paris_day=datetime.date.fromisoformat(paris_date),
        )
        for paris_date, (agent, code) in sorted(_by_day(days, _MAIN).items())
    ]


def period_saves(days: Sequence[Row], run_set: RunSet, *, hours: int) -> EvalRow:
    """The agent's total over the run set's days, with code's, the range and the days won.

    `hours` is the number of hours the set ran on those days, on which both are scored.

    Days are those the main estimate scored. `low` and `high` are the 95% range of the
    agent's total from resampling whole days (None under 5 days). `at_half` and
    `at_one_and_half` are the agent's total with the hidden-rider estimate halved and raised by half. Days won,
    lost and tied compare the agent with code, day by day.
    """
    main = _by_day(days, _MAIN)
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
            "low": span[0] if span else None,
            "high": span[1] if span else None,
            "at_half": at(_HALF),
            "at_one_and_half": at(_ONE_AND_HALF),
            "days": len(main),
            "days_won": signs[1],
            "days_lost": signs[-1],
            "days_tied": signs[0],
            "hours": hours,
        },
    )
