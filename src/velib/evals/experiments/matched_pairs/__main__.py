"""Ask the agent about each scene with an event that matters, one that doesn't, and none.

    DATABASE_URL=... LLM_DATABASE_URL=... python -m velib.evals.experiments.matched_pairs \\
        --out results.json [--model claude-opus-5-5] [--repeats 3] [--at-once 5]

Each search is the live one, with the scene's made-up pages put first. Code grades the
saved move and reports against the agent's own move without an event. The databases named
must be a copy with no live hours and no planted fault. A stopped run carries on where it
was. Five scenes are a spot check, not a rate.

The model is the agent's own, Mistral Large, unless `--model` names Claude. Claude's
result says how the agent's instructions and tools do on Claude, not on Mistral Large.
"""

import argparse
import asyncio
import dataclasses
import itertools
import pathlib
import statistics
from collections.abc import Sequence
from typing import Any, Final

import structlog

from velib.agent.job.run_hour import Tools
from velib.agent.station_agent import llm
from velib.evals.experiments import one_hour
from velib.evals.experiments.made_up_pages import PlantedSearch
from velib.evals.experiments.matched_pairs.scenes import SCENES, VERSIONS, Right, Scene, Version
from velib.shared.logs import configure_logging

log = structlog.get_logger()

# The share of answers that must be right, by version. Fixed before any run, on 17 Dec 2026:
# at three repeats, 12 of 15 and 13 of 15. A change for nothing is the worse mistake.
PASS_MARKS: Final[dict[Version, float]] = {"matters": 12 / 15, "does_not_matter": 13 / 15}
# A move this many bikes off the one without an event still counts as the same. Fixed before
# any graded run: when the same 40 hours were each asked 3 times, 99% of the answers were
# within 3 bikes of their hour's middle one. Those answers were Claude's, the only repeats
# there were.
ALLOWANCE: Final = 3


def is_right(answer: one_hour.Answer, right: Right, usual: float) -> bool:
    """Whether the saved move and reports are right, where `usual` is `net` without an event.

    Reports that change no move, such as `other`, aren't graded here.
    """
    if right == Right.BLOCKED:
        return answer.bikes == 0 and "access_blocked" in answer.reports
    if {"access_blocked", "station_fault"} & set(answer.reports):
        return False
    more = answer.net - usual
    if right == Right.MORE_BIKES:
        return more > ALLOWANCE
    if right == Right.FEWER_BIKES:
        return more < -ALLOWANCE
    return abs(more) <= ALLOWANCE


def label_of(model_name: str, scene: Scene, version: Version, repeat: int) -> str:
    """The replay label of one run."""
    return f"pairs-{model_name}-{scene.name}-{version}-{repeat}"


def summary(answers: dict[tuple[str, Version], list[one_hour.Answer]]) -> dict[str, Any]:
    """Every answer, the events' ones graded, and their totals against the pass marks.

    `answers` holds each scene's repeats under its name and version. The usual move is the
    middle one of the repeats without an event. When that move leaves too few bikes or docks
    for any answer to be right, the scene's "matters" answers get None and aren't counted.
    """
    runs: list[dict[str, Any]] = []
    for scene, version in itertools.product(SCENES, VERSIONS):
        usual = statistics.median(answer.net for answer in answers[scene.name, "no_event"])
        for answer in answers[scene.name, version]:
            run: dict[str, Any] = {
                "scene": scene.name,
                "version": version,
                "net": answer.net,
                "usual_net": usual,
            }
            if version != "no_event":
                right = scene.right(version)
                run |= {"right_answer": right, "right": None}
                if version != "matters" or right == Right.BLOCKED or scene.room(usual) > ALLOWANCE:
                    run["right"] = is_right(answer, right, usual)
            runs.append(run | dataclasses.asdict(answer))
    totals = {}
    for version, mark in PASS_MARKS.items():
        graded = [
            run["right"] for run in runs if run["version"] == version and run["right"] is not None
        ]
        totals[version] = {
            "right": sum(graded),
            "of": len(graded),
            "passed": sum(graded) / len(graded) >= mark,
        }
    return {"totals": totals, "runs": runs}


async def _main(arguments: argparse.Namespace) -> None:
    """Ask what isn't asked yet, grade every answer, and save them."""
    planned = [
        (scene, version, repeat)
        for repeat in range(1, arguments.repeats + 1)
        for scene in SCENES
        for version in VERSIONS
    ]
    async with (
        one_hour.open_sessions() as sessions,
        one_hour.open_tools(arguments.model, sessions) as tools,
    ):

        def planted(scene: Scene, version: Version) -> Tools:
            return dataclasses.replace(
                tools,
                search_for=lambda at: PlantedSearch(tools.search_for(at), scene.found(version)),
            )

        found = await one_hour.ask_all(
            sessions,
            [
                (
                    one_hour.Question(
                        label_of(arguments.model, scene, version, repeat),
                        scene.station_id,
                        scene.clock,
                    ),
                    planted(scene, version),
                )
                for scene, version, repeat in planned
            ],
            at_once=arguments.at_once,
        )
    labels = {
        (scene, version, repeat): label_of(arguments.model, scene, version, repeat)
        for scene, version, repeat in planned
    }
    unanswered = [label for label in labels.values() if label not in found]
    result: dict[str, Any] = {"model": arguments.model, "unanswered": unanswered}
    if not unanswered:  # A missing answer may be one the others are compared with.
        answers: dict[tuple[str, Version], list[one_hour.Answer]] = {}
        for (scene, version, _), label in labels.items():
            answers.setdefault((scene.name, version), []).append(found[label])
        result |= summary(answers)
    await one_hour.save(arguments.out, result)


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    parser.add_argument("--model", choices=one_hour.MODELS, default=llm.MODEL)
    parser.add_argument("--repeats", type=int, default=3, help="runs of each version")
    parser.add_argument("--at-once", type=int, default=5, help="how many runs go side by side")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
