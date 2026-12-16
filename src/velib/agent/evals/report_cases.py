"""Right report, on the 4 cases: was each case run's report right? (spec, "How a case run is graded")

Graded by code, from the saved decision, against the right answers written down in
`report_cases.toml` before the agent ran. A case run passes when all of these hold:

- report: the case's kind was filed, and no other kind that sends someone out (with
  "none", no kind that sends someone out at all). The kinds that send someone out are
  the agent's own `REPORT_KINDS`, so a kind taken out of the agent leaves here too;
  a kind dropped from the evals (`DROPPED_KINDS`) is left out of every case.
- move: "keep", code's proposal kept; "no_bikes", the move that stands moves 0 bikes.
- trigger: the case's anomaly ("quiet", "surge") fired in the run's hour.

Each case run gets one report_case row, value 1 or 0, with what was expected, what came
and the parts that failed. A case passes only if all 3 of its runs on the same
instructions pass; `case_count` counts the cases passed on one prompt version, and runs
on other versions keep their rows but are never mixed in.
"""

import dataclasses
import datetime
import importlib.resources
import tomllib
from collections.abc import Sequence
from typing import Any, Final, Literal

import pydantic
import sqlalchemy

from velib.agent import tables
from velib.agent.evals import eval_rows, store
from velib.agent.evals.answer_key import DROPPED_KINDS
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.score import SessionFactory
from velib.agent.evals.table import Eval
from velib.agent.review.station.task import REPORT_KINDS

CASES_FILE: Final = "report_cases.toml"
TRIES: Final = 3
# The kinds of report that send someone out to the station.
SENDS_OUT: Final = frozenset(REPORT_KINDS) - DROPPED_KINDS
NONE: Final = "none"

type Move = Literal["keep", "no_bikes"]


class _CaseEntry(pydantic.BaseModel):
    """One `[[case]]` of the cases file, as written."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")

    name: str
    title: str
    station_id: int
    clock: datetime.datetime
    tries: str
    earlier: list[str]
    report: str
    move: Move
    trigger: Literal["quiet", "surge", "none"]


@dataclasses.dataclass(frozen=True)
class Case:
    """One report case: where and when, the labels of its runs, and its right answer.

    `report` and `trigger` are None when no report that sends someone out may be
    filed, and when the trigger is not checked.
    """

    name: str
    title: str
    station_id: int
    clock: datetime.datetime
    labels: tuple[str, ...]
    report: str | None
    move: Move
    trigger: str | None


@dataclasses.dataclass(frozen=True)
class Decided:
    """What one case run decided: the agent's keep or change, the bikes, the report kinds, what fired."""

    decision: str | None
    bikes_needed: int
    report_kinds: tuple[str, ...]
    fired: frozenset[str]


@dataclasses.dataclass(frozen=True)
class Grade:
    """One case run's grade: passed, what was expected, what came, and the parts that failed."""

    passed: bool
    expected: dict[str, Any]
    got: dict[str, Any]
    failed: list[str]


def load_cases() -> list[Case]:
    """The cases file, checked: the 4 cases in their order, each with its labels."""
    text = importlib.resources.files("velib.agent.evals").joinpath(CASES_FILE).read_text("utf-8")
    entries = [_CaseEntry.model_validate(entry) for entry in tomllib.loads(text)["case"]]
    return [
        Case(
            name=entry.name,
            title=entry.title,
            station_id=entry.station_id,
            clock=entry.clock,
            labels=(
                *(
                    entry.tries.replace("{try}", str(try_number))
                    for try_number in range(1, TRIES + 1)
                ),
                *entry.earlier,
            ),
            report=None if entry.report == NONE else entry.report,
            move=entry.move,
            trigger=None if entry.trigger == NONE else entry.trigger,
        )
        for entry in entries
    ]


def grade(case: Case, decided: Decided) -> Grade:
    """Grade one case run by the case's right answer."""
    kinds = set(decided.report_kinds) - DROPPED_KINDS
    sent = kinds & SENDS_OUT
    if case.report is None:
        report_right = not sent
    else:
        report_right = case.report in kinds and sent <= {case.report}
    if case.move == "keep":
        move_right = decided.decision == tables.Decision.KEEP
    else:
        move_right = decided.bikes_needed == 0
    trigger_right = case.trigger is None or case.trigger in decided.fired
    failed = [
        part
        for part, right in (
            ("report", report_right),
            ("move", move_right),
            ("trigger", trigger_right),
        )
        if not right
    ]
    return Grade(
        passed=not failed,
        expected={"report": case.report, "move": case.move, "trigger": case.trigger},
        got={
            "reports": list(decided.report_kinds),
            "decision": decided.decision,
            "bikes_needed": decided.bikes_needed,
            "fired": sorted(decided.fired),
        },
        failed=failed,
    )


async def write_case_rows(session_factory: SessionFactory, cases: Sequence[Case]) -> int:
    """Grade every saved run of every case's labels and write one report_case row each.

    Only runs saved with their own run (`agent_run_id`) get a row. Gives how many rows
    were written.
    """
    rows: list[EvalRow] = []
    decision, run, anomaly = tables.StationDecision, tables.AgentRun, tables.Anomaly
    async with session_factory() as session:
        for case in cases:
            found = await session.execute(
                sqlalchemy.select(decision, run.prompt_version, run.label)
                .join(run, run.agent_run_id == decision.agent_run_id)
                .where(
                    run.run_kind == tables.RunKind.REPLAY,
                    run.label.in_(case.labels),
                    decision.station_id == case.station_id,
                    decision.clock == case.clock,
                )
            )
            for made, prompt_version, label in found:
                fired = await session.scalars(
                    sqlalchemy.select(anomaly.kind).where(
                        anomaly.hour_id == made.hour_id, anomaly.station_id == case.station_id
                    )
                )
                decided = Decided(
                    decision=made.decision,
                    bikes_needed=made.bikes_needed,
                    report_kinds=tuple(report["kind"] for report in made.reports),
                    fired=frozenset(fired),
                )
                graded = grade(case, decided)
                details = {
                    "case": case.name,
                    "expected": graded.expected,
                    "got": graded.got,
                    "failed": graded.failed,
                    "prompt_version": prompt_version,
                }
                rows.append(
                    eval_rows.report_case(
                        label, made.agent_run_id, made.clock, graded.passed, details
                    )
                )
    if rows:
        await store.save_rows(session_factory, rows)
    return len(rows)


async def case_count(
    session_factory: SessionFactory, cases: Sequence[Case], prompt_version: str
) -> dict[str, Any]:
    """How many cases passed on `prompt_version`, with each case by name.

    A case passes only with at least `TRIES` runs on that version, all passed. Runs on
    other versions are left out.
    """
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(Eval.value, Eval.details).where(
                Eval.metric == "report_case",
                Eval.details["prompt_version"].astext == prompt_version,
            )
        )
        rows = found.all()
    shown = {}
    for case in cases:
        values = [value for value, details in rows if details and details["case"] == case.name]
        passed = sum(1 for value in values if value == 1)
        shown[case.name] = {
            "title": case.title,
            "runs": len(values),
            "runs_passed": passed,
            "passed": len(values) >= TRIES and passed == len(values),
        }
    return {
        "prompt_version": prompt_version,
        "passed": sum(1 for case in shown.values() if case["passed"]),
        "of": len(cases),
        "cases": shown,
    }
