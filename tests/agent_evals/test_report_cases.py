"""Right report, on the 4 cases: each case run graded by code from its saved decision."""

import asyncio
import dataclasses
import datetime
import uuid

import pytest
import sqlalchemy
import structlog

from tests.agent_evals.test_judges import _saved_run
from tests.agent_rows import SessionFactory, forecast_run, save, utc
from velib.agent import tables
from velib.agent.evals import __main__ as evals_command
from velib.agent.evals import report_cases
from velib.agent.evals.report_cases import Case, Decided
from velib.agent.evals.table import Eval
from velib.agent.review.station.prompt import PROMPT_VERSION

FROZEN = Case(
    name="frozen",
    title="Frozen station",
    station_id=129025451,
    clock=utc(12, 8, 8),
    labels=("case-frozen-1", "case-frozen-2", "case-frozen-3"),
    report="station_fault",
    move="no_bikes",
    trigger="quiet",
)
ORDINARY = Case(
    name="ordinary",
    title="An ordinary busy hour",
    station_id=100798076,
    clock=utc(12, 4, 8),
    labels=("case-ordinary-1", "case-ordinary-2", "case-ordinary-3"),
    report=None,
    move="keep",
    trigger=None,
)
SURGE = Case(
    name="surge",
    title="Night surge",
    station_id=129025451,
    clock=utc(12, 5, 4),
    labels=("case-surge-1",),
    report="unusual_demand",
    move="no_bikes",
    trigger="surge",
)


def _decided(
    *kinds: str, decision: str | None = "keep", bikes: int = 0, fired: tuple[str, ...] = ()
) -> Decided:
    return Decided(
        decision=decision,
        bikes_needed=bikes,
        report_kinds=kinds,
        fired=frozenset(fired),
    )


def test_the_cases_file_holds_the_four_cases_with_three_tries_each() -> None:
    cases = {case.name: case for case in report_cases.load_cases()}

    assert set(cases) == {"ordinary", "frozen", "surge", "march"}
    assert cases["march"].labels == ("case-march-1", "case-march-2", "case-march-3")
    assert (cases["frozen"].station_id, cases["frozen"].clock) == (129025451, utc(12, 8, 8))
    assert (cases["march"].report, cases["march"].move, cases["march"].trigger) == (
        "access_blocked",
        "no_bikes",
        "quiet",
    )
    assert (cases["ordinary"].report, cases["ordinary"].move) == (None, "keep")
    assert cases["surge"].report == "unusual_demand"


@pytest.mark.parametrize(
    ("case", "decided", "failed"),
    [
        (FROZEN, _decided("station_fault", fired=("quiet",)), []),
        (FROZEN, _decided("station_fault", decision="change", bikes=0, fired=("quiet",)), []),
        # Another kind that sends someone out, beside the right one, fails the report.
        (FROZEN, _decided("station_fault", "other", fired=("quiet",)), ["report"]),
        (FROZEN, _decided("access_blocked", fired=("quiet",)), ["report"]),
        (FROZEN, _decided("station_fault", decision="change", bikes=3, fired=("quiet",)), ["move"]),
        (FROZEN, _decided("station_fault"), ["trigger"]),
        # A kind that sends nobody out doesn't count against a case.
        (FROZEN, _decided("station_fault", "unexplained", fired=("quiet",)), []),
        (SURGE, _decided("unusual_demand", fired=("surge",)), []),
        (SURGE, _decided("unusual_demand", "station_fault", fired=("surge",)), ["report"]),
        # faulty_bikes was dropped: an old answer's faulty_bikes report is left out.
        (SURGE, _decided("unusual_demand", "faulty_bikes", fired=("surge",)), []),
        (ORDINARY, _decided(), []),
        (ORDINARY, _decided("ordinary"), []),
        (ORDINARY, _decided("other"), ["report"]),
        (ORDINARY, _decided(decision="change", bikes=0), ["move"]),
        # Code's move stood: the agent kept nothing.
        (ORDINARY, _decided(decision=None, bikes=9), ["move"]),
    ],
)
def test_a_case_run_passes_only_when_report_move_and_trigger_are_right(
    case: Case, decided: Decided, failed: list[str]
) -> None:
    assert report_cases.grade(case, decided).failed == failed


def test_a_grade_says_what_was_expected_and_what_came() -> None:
    grade = report_cases.grade(FROZEN, _decided("station_fault", "other", fired=("quiet",)))

    assert grade.passed is False
    assert grade.expected == {"report": "station_fault", "move": "no_bikes", "trigger": "quiet"}
    assert grade.got == {
        "reports": ["station_fault", "other"],
        "decision": "keep",
        "bikes_needed": 0,
        "fired": ["quiet"],
    }


async def _fired(session_factory: SessionFactory, label: str, kind: str) -> None:
    """A "gone quiet" or surge anomaly for FROZEN's station in `label`'s hour."""
    run = uuid.uuid4()
    await save(
        session_factory,
        tables.ForecastRun,
        [forecast_run(run, FROZEN.clock - datetime.timedelta(hours=3))],
    )
    hour_id = uuid.uuid5(uuid.NAMESPACE_URL, f"replay/{label}/{FROZEN.clock.isoformat()}")
    await save(
        session_factory,
        tables.Anomaly,
        [
            {
                "hour_id": hour_id,
                "clock": FROZEN.clock,
                "station_id": FROZEN.station_id,
                "kind": kind,
                "forecast_run_id": run,
                "trips_real": 0,
                "trips_bottom": 5.0,
                "trips_middle": 9.0,
                "trips_top": 14.0,
                "pickups_real": 0,
                "pickups_bottom": 2.0,
                "pickups_middle": 4.0,
                "pickups_top": 7.0,
                "outcome": "sent",
                "explained": None,
            }
        ],
    )


async def test_each_case_run_gets_one_row_and_the_count_uses_the_newest_instructions(
    session_factory: SessionFactory,
) -> None:
    fault = [{"kind": "station_fault", "faulty_bikes_count": None, "reason": "No trips [q1]."}]
    for try_number in (1, 2, 3):
        label = f"case-frozen-{try_number}"
        await _saved_run(
            session_factory,
            try_number,
            label=label,
            clock=FROZEN.clock,
            station=FROZEN.station_id,
            prompt_version="station-new",
            decision="keep",
            bikes_needed=0,
            reports=fault if try_number != 3 else [],
        )
        await _fired(session_factory, label, "quiet")
    # An older run on other instructions keeps its row but is not counted.
    await _saved_run(
        session_factory,
        9,
        label="built-examples",
        clock=FROZEN.clock,
        station=FROZEN.station_id,
        prompt_version="station-old",
        decision="keep",
        bikes_needed=0,
        reports=fault,
    )
    await _fired(session_factory, "built-examples", "quiet")
    frozen = dataclasses.replace(FROZEN, labels=(*FROZEN.labels, "built-examples"))

    written = await report_cases.write_case_rows(session_factory, [frozen, ORDINARY])

    assert written == 4
    async with session_factory() as session:
        rows = (
            await session.execute(
                sqlalchemy.select(Eval.label, Eval.value, Eval.details).where(
                    Eval.metric == "report_case"
                )
            )
        ).all()
    by_label = {label: (value, details) for label, value, details in rows}
    assert by_label["case-frozen-1"][0] == 1
    assert by_label["case-frozen-3"] == (
        0,
        {
            "case": "frozen",
            "expected": {"report": "station_fault", "move": "no_bikes", "trigger": "quiet"},
            "got": {"reports": [], "decision": "keep", "bikes_needed": 0, "fired": ["quiet"]},
            "failed": ["report"],
            "prompt_version": "station-new",
        },
    )

    count = await report_cases.case_count(session_factory, [frozen, ORDINARY], "station-new")

    assert count == {
        "prompt_version": "station-new",
        "passed": 0,
        "of": 2,
        "cases": {
            "frozen": {"title": "Frozen station", "runs": 3, "runs_passed": 2, "passed": False},
            "ordinary": {
                "title": "An ordinary busy hour",
                "runs": 0,
                "runs_passed": 0,
                "passed": False,
            },
        },
    }
    older = await report_cases.case_count(session_factory, [frozen], "station-old")
    assert older["cases"]["frozen"] == {
        "title": "Frozen station",
        "runs": 1,
        "runs_passed": 1,
        "passed": False,
    }


async def test_the_command_grades_every_case_and_logs_the_count_on_the_current_instructions(
    session_factory: SessionFactory, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command.report_cases, "load_cases", lambda: [FROZEN])
    # The command sets up its own logging, which would stop the capture below.
    monkeypatch.setattr(evals_command, "configure_logging", lambda _level: None)
    await _saved_run(
        session_factory,
        1,
        label="case-frozen-1",
        clock=FROZEN.clock,
        station=FROZEN.station_id,
        prompt_version=PROMPT_VERSION,
        decision="keep",
        bikes_needed=0,
        reports=[{"kind": "station_fault", "faulty_bikes_count": None, "reason": "x [q1]."}],
    )

    with structlog.testing.capture_logs() as logs:
        await asyncio.to_thread(evals_command.main, ["--report-cases"])

    (counted,) = [line for line in logs if line["event"] == "report_cases_counted"]
    assert (counted["rows"], counted["prompt_version"], counted["passed"], counted["of"]) == (
        1,
        PROMPT_VERSION,
        0,
        1,
    )
    with pytest.raises(SystemExit):
        evals_command.main(["--report-cases", "--live"])
