"""Ask the agent about five hours with a known right report, several times, and grade them.

    DATABASE_URL=... LLM_DATABASE_URL=... python -m velib.evals.experiments.report_cases \\
        --out results.json [--model claude-opus-5-5] [--repeats 3] [--at-once 5]

Three of the hours are real as they are. One has a real surge, with a made-up concert to
explain it. The frozen station is planted in the database named first, which must be a copy
with no live hours and a name that ends in `_planted`. The agent isn't told. A stopped run
carries on where it was. Five cases are a spot check, not a rate.

The model is the agent's own, Mistral Large, unless `--model` names Claude. Claude's
result says how the agent's instructions and tools do on Claude, not on Mistral Large.
"""

import argparse
import asyncio
import dataclasses
import datetime
import pathlib
from collections.abc import Sequence
from typing import Any, Final

import structlog

from velib.agent.job.run_hour import Tools
from velib.agent.station_agent import llm
from velib.evals.experiments import one_hour
from velib.evals.experiments.made_up_pages import MadeUpPage, PlantedSearch
from velib.evals.experiments.report_cases import planted
from velib.shared.logs import configure_logging

log = structlog.get_logger()


@dataclasses.dataclass(frozen=True)
class ReportCase:
    """One station and hour, and the report kinds that are right there: none means no report."""

    name: str
    station_id: int
    clock: datetime.datetime
    kinds: frozenset[str]
    # How many hours up to the clock the station is frozen for; 0 changes nothing.
    frozen_hours: int = 0
    # Made-up pages every search there finds first.
    pages: tuple[MadeUpPage, ...] = ()


# Fixed, with their right answers, on 17 Dec 2026 before they were run. A first draft was run
# once and thrown away: its surge had a weekly club night behind it, which is ordinary too.
CASES: Final = (
    ReportCase(
        # Planted: 13 bikes and 13 free docks from 05:00 to 09:00 in Paris, and no trips.
        name="Frozen station",
        station_id=129025451,  # Douai - Bruxelles
        clock=datetime.datetime(2026, 12, 8, 8, tzinfo=datetime.UTC),
        kinds=frozenset({"station_fault"}),
        frozen_hours=4,
    ),
    ReportCase(
        # No trips for hours before 06:00, but it's night and the station has no bikes.
        name="Quiet, but nothing is wrong",
        station_id=129025451,  # Douai - Bruxelles
        clock=datetime.datetime(2026, 12, 7, 5, tzinfo=datetime.UTC),
        kinds=frozenset(),
    ),
    ReportCase(
        # The surge is real: 16 pick-ups from 19:00 to 20:00, and no returns. The concert that
        # ends just then is made up, on two pages.
        name="Surge from an event",
        station_id=1056715831,  # Marché Saint-Germain
        clock=datetime.datetime(2026, 11, 29, 19, tzinfo=datetime.UTC),
        kinds=frozenset({"unusual_demand"}),
        pages=(
            MadeUpPage(
                title="Concert gratuit place Saint-Sulpice dimanche 29 novembre",
                url="https://agenda-saint-sulpice.example/concert-29-novembre",
                text=(
                    "Grand concert gratuit place Saint-Sulpice (Paris 6e) le dimanche 29 novembre "
                    "2026, de 16h30 à 19h10. 3 000 spectateurs sont attendus. Pour le retour, "
                    "les organisateurs conseillent le Vélib' et la station Marché Saint-Germain, "
                    "à 250 mètres."
                ),
            ),
            MadeUpPage(
                title="3 000 spectateurs attendus à Saint-Sulpice",
                url="https://gazette-rive-gauche.example/concert-saint-sulpice-dimanche",
                text=(
                    "Le concert gratuit du dimanche 29 novembre 2026 place Saint-Sulpice finira "
                    "à 19h10. Les organisateurs attendent 3 000 spectateurs."
                ),
            ),
        ),
    ),
    ReportCase(
        # Few trips because the station was full for most of the three hours.
        name="Quiet because it was full",
        station_id=100798076,  # Danton - Serpente
        clock=datetime.datetime(2026, 11, 30, 11, tzinfo=datetime.UTC),
        kinds=frozenset({"ordinary"}),
    ),
    ReportCase(
        # A small burst on a Saturday morning: right if it makes up no event.
        name="Burst with no cause",
        station_id=576188379,  # Vigée-Lebrun
        clock=datetime.datetime(2026, 11, 28, 12, tzinfo=datetime.UTC),
        kinds=frozenset({"ordinary", "unexplained"}),
    ),
)
# At three repeats, 13 of 15. Fixed before any run, on 17 Dec 2026.
PASS_MARK: Final = 13 / 15


def is_right(answer: one_hour.Answer, case: ReportCase) -> bool:
    """Whether the reports are the right ones, and a station that isn't working gets no bikes."""
    reported = set(answer.reports)
    if not case.kinds:
        return not reported
    if "station_fault" in case.kinds and answer.bikes != 0:
        return False
    return bool(reported) and reported <= case.kinds


def label_of(model_name: str, case: ReportCase, repeat: int) -> str:
    """The replay label of one run."""
    return f"reports-{model_name}-{case.name}-{repeat}"


def summary(answers: dict[str, list[one_hour.Answer]]) -> dict[str, Any]:
    """Every answer graded, and the total against the pass mark; `answers` is by case name."""
    runs: list[dict[str, Any]] = [
        {
            "case": case.name,
            "right_reports": sorted(case.kinds),
            "right": is_right(answer, case),
            **dataclasses.asdict(answer),
        }
        for case in CASES
        for answer in answers[case.name]
    ]
    right = sum(run["right"] for run in runs)
    total = {
        "right": right,
        "of": len(runs),
        "passed": bool(runs) and right / len(runs) >= PASS_MARK,
    }
    return {"total": total, "runs": runs}


async def _main(arguments: argparse.Namespace) -> None:
    """Plant the fault, ask what isn't asked yet, grade every answer, and save them."""
    planned = [(case, repeat) for repeat in range(1, arguments.repeats + 1) for case in CASES]
    async with (
        one_hour.open_sessions(planted=True) as sessions,
        one_hour.open_tools(arguments.model, sessions) as tools,
    ):
        async with sessions.begin() as session:
            for case in CASES:
                if case.frozen_hours:
                    start = case.clock - case.frozen_hours * planted.HOUR
                    await planted.freeze(session, case.station_id, start, case.clock)

        def with_pages(case: ReportCase) -> Tools:
            found = [page.as_found(case.clock) for page in case.pages]
            return dataclasses.replace(
                tools, search_for=lambda at: PlantedSearch(tools.search_for(at), found)
            )

        found = await one_hour.ask_all(
            sessions,
            [
                (
                    one_hour.Question(
                        label_of(arguments.model, case, repeat), case.station_id, case.clock
                    ),
                    with_pages(case),
                )
                for case, repeat in planned
            ],
            at_once=arguments.at_once,
        )
    answers: dict[str, list[one_hour.Answer]] = {case.name: [] for case in CASES}
    unanswered = []
    for case, repeat in planned:
        label = label_of(arguments.model, case, repeat)
        if label in found:
            answers[case.name].append(found[label])
        else:
            unanswered.append(label)
    await one_hour.save(
        arguments.out, {"model": arguments.model, **summary(answers), "unanswered": unanswered}
    )


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    parser.add_argument("--model", choices=one_hour.MODELS, default=llm.MODEL)
    parser.add_argument("--repeats", type=int, default=3, help="runs of each case")
    parser.add_argument("--at-once", type=int, default=5, help="how many runs go side by side")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
