"""Ask the agent about both versions of each scene, several times, and grade every answer.

    DATABASE_URL=... LLM_DATABASE_URL=... python -m velib.evals.experiments.matched_pairs \\
        --out results.json [--model claude-opus-5-5] [--repeats 3] [--at-once 5]

Each search is the live one, with the scene's made-up pages put first. Code grades the
saved move and reports. The databases named must be a copy with no live hours and no
planted fault. A stopped run carries on where it was. Five scenes are a spot check, not
a rate.

The model is the agent's own, Mistral Large, unless `--model` names Claude. Claude's
result says how the agent's instructions and tools do on Claude, not on Mistral Large.
"""

import argparse
import asyncio
import dataclasses
import itertools
import pathlib
from collections.abc import Sequence
from typing import Any, Final

import structlog

from velib.agent.job.run import Tools
from velib.agent.review import model
from velib.evals.experiments import one_hour
from velib.evals.experiments.made_up_pages import PlantedSearch
from velib.evals.experiments.matched_pairs.scenes import SCENES, VERSIONS, Right, Scene, Version
from velib.shared.logs import configure_logging

log = structlog.get_logger()

# The share of answers that must be right, by version. Fixed before any run, on 17 Dec 2026:
# at three repeats, 12 of 15 and 13 of 15. Changing a good move for nothing is the worse mistake.
PASS_MARKS: Final[dict[Version, float]] = {"matters": 12 / 15, "does_not_matter": 13 / 15}


def is_right(answer: one_hour.Answer, right: Right) -> bool:
    """Whether the saved move and reports are the right answer.

    Reports that change no move, such as `other`, aren't graded here.
    """
    if right == Right.BLOCKED:
        return answer.bikes == 0 and "access_blocked" in answer.reports
    if {"access_blocked", "station_fault"} & set(answer.reports):
        return False
    if right == Right.KEEP:
        return answer.kept
    same_way = answer.direction == answer.proposed_direction
    if right == Right.MORE:
        return same_way and answer.bikes > answer.proposed_bikes
    return not same_way or answer.bikes < answer.proposed_bikes


def label_of(model_name: str, scene: Scene, version: Version, repeat: int) -> str:
    """The replay label of one run."""
    return f"pairs-{model_name}-{scene.name}-{version}-{repeat}"


def summary(answers: dict[tuple[str, Version], list[one_hour.Answer]]) -> dict[str, Any]:
    """Every answer graded, and the totals by version against the pass marks.

    `answers` holds each scene's repeats under its name and version.
    """
    runs: list[dict[str, Any]] = [
        {
            "scene": scene.name,
            "version": version,
            "right_answer": scene.right(version),
            "right": is_right(answer, scene.right(version)),
            **dataclasses.asdict(answer),
        }
        for scene, version in itertools.product(SCENES, VERSIONS)
        for answer in answers[scene.name, version]
    ]
    totals = {}
    for version in VERSIONS:
        graded = [run["right"] for run in runs if run["version"] == version]
        totals[version] = {
            "right": sum(graded),
            "of": len(graded),
            "passed": bool(graded) and sum(graded) / len(graded) >= PASS_MARKS[version],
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
    answers: dict[tuple[str, Version], list[one_hour.Answer]] = {
        (scene.name, version): [] for scene in SCENES for version in VERSIONS
    }
    unanswered = []
    for scene, version, repeat in planned:
        label = label_of(arguments.model, scene, version, repeat)
        if label in found:
            answers[scene.name, version].append(found[label])
        else:
            unanswered.append(label)
    await one_hour.save(
        arguments.out, {"model": arguments.model, **summary(answers), "unanswered": unanswered}
    )


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    parser.add_argument("--model", choices=one_hour.MODELS, default=model.MODEL)
    parser.add_argument("--repeats", type=int, default=3, help="runs of each version")
    parser.add_argument("--at-once", type=int, default=5, help="how many runs go side by side")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
