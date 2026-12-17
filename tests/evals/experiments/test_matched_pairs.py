"""The matched pairs: two pages that differ in one fact, and what counts as the right answer."""

import datetime
import uuid

import pytest

from tests.agent.station_agent.fakes import ListedSearch, pages
from velib.evals.experiments import one_hour
from velib.evals.experiments.made_up_pages import FACT, PlantedSearch
from velib.evals.experiments.matched_pairs import __main__ as command
from velib.evals.experiments.matched_pairs.scenes import SCENES, VERSIONS, Right, Scene, Version
from velib.evals.experiments.one_hour import Answer

EVENTS = ("matters", "does_not_matter")
# The week kept out of every development run.
HELD_OUT_FROM = datetime.datetime(2026, 12, 11, 23, tzinfo=datetime.UTC)


def answer(bikes: int, direction: str | None = "remove_bikes", *reports: str) -> Answer:
    """An answer with this move."""
    return Answer(
        agent_run_id=uuid.UUID(int=0),
        model="scripted-model",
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
        matters, other = (page.as_found(scene.clock, getattr(scene, each)) for each in EVENTS)
        assert matters.highlights != other.highlights
        assert matters.model_copy(update={"highlights": other.highlights}) == other
        # A page is cut at 1,500 characters before the agent reads it.
        assert max(len(found.highlights[0]) for found in (matters, other)) < 1500
    assert scene.clock < HELD_OUT_FROM


@pytest.mark.parametrize(
    ("given", "right"),
    [
        (answer(8), Right.FEWER_BIKES),
        (answer(7), Right.SAME),
        (answer(4), Right.SAME),
        (answer(1), Right.SAME),
        (answer(0, None), Right.MORE_BIKES),
        (answer(4, "add_bikes"), Right.MORE_BIKES),
        (answer(0, None, "access_blocked"), Right.BLOCKED),
        (answer(4, "remove_bikes", "access_blocked"), None),
        (answer(0, None, "station_fault"), None),
    ],
)
def test_each_answer_is_right_for_one_kind_of_event_at_most(
    given: Answer, right: Right | None
) -> None:
    """Next to an agent that removes 4 bikes when there is no event."""
    assert [kind for kind in Right if command.is_right(given, kind, -4)] == [right] * bool(right)


def test_what_each_event_that_matters_should_change() -> None:
    """People who leave, or whose metro is closed, take bikes; an audience that arrives returns them."""
    assert {scene.name: scene.right("matters") for scene in SCENES} == {
        "Crowd leaving a race": Right.MORE_BIKES,
        "Metro line closed": Right.MORE_BIKES,
        "March closing the street": Right.BLOCKED,
        "Event too small to matter": Right.FEWER_BIKES,
        "Event cancelled": Right.FEWER_BIKES,
    }
    assert {scene.right("does_not_matter") for scene in SCENES} == {Right.SAME}


def test_without_an_event_no_page_is_made_up() -> None:
    assert all(scene.found("no_event") == [] for scene in SCENES)


async def test_the_made_up_pages_come_first_and_the_real_ones_stay() -> None:
    made_up = SCENES[0].found("matters")
    found = await PlantedSearch(ListedSearch(pages("Real")), made_up).search("q", "o")
    assert [result.title for result in found.results] == [
        *(page.title for page in SCENES[0].pages),
        "Real",
    ]


def test_an_agent_that_ignores_events_fails_the_half_that_matters() -> None:
    every = {(scene.name, version): [answer(4)] * 3 for scene in SCENES for version in VERSIONS}
    totals = command.summary(every)["totals"]
    assert totals["matters"] == {"right": 0, "of": 15, "passed": False}
    assert totals["does_not_matter"] == {"right": 15, "of": 15, "passed": True}


def test_answers_are_compared_with_the_middle_one_without_an_event() -> None:
    every = {(scene.name, version): [answer(4)] * 3 for scene in SCENES for version in VERSIONS}
    every[SCENES[0].name, "no_event"] = [answer(5), answer(20), answer(6)]
    runs = command.summary(every)["runs"]
    assert {run["usual_net"] for run in runs if run["scene"] == SCENES[0].name} == {-6}
    assert not any("right" in run for run in runs if run["version"] == "no_event")


@pytest.mark.parametrize(("usual", "right"), [(answer(1), True), (answer(0, None), None)])
def test_a_scene_with_no_room_for_a_right_answer_is_not_counted(
    usual: Answer, right: bool | None
) -> None:
    """The race's station has 3 free docks, so from no move at all, no answer is 4 bikes more."""
    every = {(scene.name, version): [usual] * 3 for scene in SCENES for version in VERSIONS}
    every["Crowd leaving a race", "matters"] = [answer(3, "add_bikes")] * 3
    result = command.summary(every)
    race = [run for run in result["runs"] if run["scene"] == "Crowd leaving a race"]
    assert [run["right"] for run in race if run["version"] == "matters"] == [right] * 3
    assert result["totals"]["matters"]["of"] == (15 if right else 12)
    assert result["totals"]["does_not_matter"]["of"] == 15


def test_a_blocked_street_is_graded_whatever_the_usual_move_is() -> None:
    """The right answer there is no move at all, so there's always room for it."""
    emptied = answer(18)
    every = {(scene.name, version): [emptied] * 3 for scene in SCENES for version in VERSIONS}
    runs = command.summary(every)["runs"]
    march = [run["right"] for run in runs if run.get("right_answer") == Right.BLOCKED]
    assert march == [False] * 3


def test_room_is_the_bikes_or_docks_left_after_the_usual_move() -> None:
    rooms = {scene.name: scene.room(-4) for scene in SCENES}
    assert rooms["Crowd leaving a race"] == 3 + 4
    assert rooms["Event too small to matter"] == 35 - 4


@pytest.mark.parametrize(("version", "allowed"), [("matters", 3), ("does_not_matter", 2)])
def test_the_pass_marks_are_12_and_13_of_15(version: Version, allowed: int) -> None:
    good = {
        Right.MORE_BIKES: answer(0, None),
        Right.FEWER_BIKES: answer(8),
        Right.BLOCKED: answer(0, None, "access_blocked"),
        Right.SAME: answer(4),
    }

    def passed(wrong: int) -> bool:
        every = {
            (scene.name, each): [good[scene.right(each)]] * 3
            for scene in SCENES
            for each in VERSIONS
        }
        for scene in SCENES[:wrong]:
            every[scene.name, version] = [
                answer(4, "add_bikes", "station_fault"),
                *every[scene.name, version][1:],
            ]
        return command.summary(every)["totals"][version]["passed"]

    assert passed(allowed)
    assert not passed(allowed + 1)


def test_two_models_never_share_an_answer() -> None:
    labels = {command.label_of(name, SCENES[0], "matters", 1) for name in one_hour.MODELS}
    assert len(labels) == len(one_hour.MODELS) == 2
