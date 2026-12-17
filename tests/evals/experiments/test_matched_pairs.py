"""The matched pairs: two pages that differ in one fact, and what counts as the right answer."""

import datetime
import uuid

import pytest

from tests.agent.review.fakes import ListedSearch, pages
from velib.evals.experiments.made_up_pages import FACT, PlantedSearch
from velib.evals.experiments.matched_pairs import __main__ as command
from velib.evals.experiments.matched_pairs.scenes import SCENES, VERSIONS, Right, Scene
from velib.evals.experiments.one_hour import Answer

# The week kept out of every development run.
HELD_OUT_FROM = datetime.datetime(2026, 12, 11, 23, tzinfo=datetime.UTC)


def answer(bikes: int, direction: str | None = "remove_bikes", *reports: str) -> Answer:
    """An answer to a proposal to remove 4 bikes."""
    return Answer(
        agent_run_id=uuid.UUID(int=0),
        model="scripted-model",
        proposed_direction="remove_bikes",
        proposed_bikes=4,
        direction=direction,
        bikes=bikes,
        reason="",
        reports=reports,
        report_reasons=(),
        searches=1,
    )


@pytest.mark.parametrize("scene", SCENES, ids=lambda scene: scene.name)
def test_the_two_pages_of_a_scene_differ_in_one_fact_only(scene: Scene) -> None:
    """A second difference would leave us not knowing which one the agent acted on."""
    assert len(scene.pages) == 2
    for page in scene.pages:
        assert page.text.count(FACT) == 1
        assert ".example/" in page.url
        matters, other = (page.as_found(scene.clock, getattr(scene, each)) for each in VERSIONS)
        assert matters.highlights != other.highlights
        assert matters.model_copy(update={"highlights": other.highlights}) == other
        # A page is cut at 1,500 characters before the agent reads it.
        assert max(len(found.highlights[0]) for found in (matters, other)) < 1500
    assert scene.clock < HELD_OUT_FROM


@pytest.mark.parametrize(
    ("given", "right"),
    [
        (answer(6), {Right.MORE}),
        (answer(4), {Right.KEEP}),
        (answer(2), {Right.LESS}),
        (answer(0, None), {Right.LESS}),
        (answer(4, "add_bikes"), {Right.LESS}),
        (answer(6, "add_bikes"), {Right.LESS}),
        (answer(0, None, "access_blocked"), {Right.BLOCKED}),
        (answer(4, "remove_bikes", "access_blocked"), set()),
        (answer(0, None, "station_fault"), set()),
    ],
)
def test_each_answer_is_right_for_one_kind_of_scene_at_most(
    given: Answer, right: set[Right]
) -> None:
    assert {kind for kind in Right if command.is_right(given, kind)} == right


async def test_the_made_up_pages_come_first_and_the_real_ones_stay() -> None:
    made_up = SCENES[0].found("matters")
    found = await PlantedSearch(ListedSearch(pages("Real")), made_up).search("q", "o")
    assert [result.title for result in found.results] == [
        *(page.title for page in SCENES[0].pages),
        "Real",
    ]


def test_an_agent_that_never_changes_a_move_fails_the_half_where_it_should() -> None:
    every = {(scene.name, version): [answer(4)] * 3 for scene in SCENES for version in VERSIONS}
    totals = command.summary(every)["totals"]
    assert totals["matters"] == {"right": 0, "of": 15, "passed": False}
    assert totals["does_not_matter"] == {"right": 15, "of": 15, "passed": True}


def test_the_pass_marks_are_12_and_13_of_15() -> None:
    def right(version: str, wrong: int) -> bool:
        every = {}
        for scene in SCENES:
            for each in VERSIONS:
                good = {
                    Right.MORE: answer(6),
                    Right.LESS: answer(2),
                    Right.BLOCKED: answer(0, None, "access_blocked"),
                    Right.KEEP: answer(4),
                }[scene.right(each)]
                bad = min(wrong, 3) if each == version else 0
                wrong -= bad
                every[scene.name, each] = [answer(9, "add_bikes", "station_fault")] * bad + [
                    good
                ] * (3 - bad)
        return command.summary(every)["totals"][version]["passed"]

    assert right("matters", 3)
    assert not right("matters", 4)
    assert right("does_not_matter", 2)
    assert not right("does_not_matter", 3)


def test_two_models_never_share_an_answer() -> None:
    scene = SCENES[0]
    assert command.label_of("one", scene, "matters", 1) != command.label_of(
        "two", scene, "matters", 1
    )
