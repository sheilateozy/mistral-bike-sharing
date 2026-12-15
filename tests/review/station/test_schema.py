"""`submit_decision` as each run builds it: strict, with this run's choices, and its answer model."""

from typing import Any

import pydantic
import pytest

from tests.review.station.factories import anomaly_facts, station_facts
from velib.agent.review.station.task import StationTask

BASE_KINDS = ["station_fault", "faulty_bikes", "access_blocked", "other"]
ANOMALY_KINDS = ["unusual_demand", "ordinary", "unexplained"]


def parameters(task: StationTask) -> dict[str, Any]:
    """The JSON schema of the final tool's arguments."""
    return task.final_tool["function"]["parameters"]


def test_the_tool_is_strict_and_named_submit_decision() -> None:
    function = StationTask(station_facts()).final_tool["function"]
    assert (function["name"], function["strict"]) == ("submit_decision", True)
    assert StationTask(station_facts()).final_tool["type"] == "function"


def test_the_schema_has_the_verified_shape_for_a_need_list_station() -> None:
    # 18 bikes in 20 docks: room to remove 18, to add 2.
    schema = parameters(StationTask(station_facts()))
    move = schema["properties"]["move"]
    reports = schema["properties"]["reports"]
    report = reports["items"]

    assert (schema["required"], schema["additionalProperties"]) == (
        ["move", "reports", "note_for_next_run"],
        False,
    )
    note = schema["properties"]["note_for_next_run"]
    assert note["type"] == ["string", "null"]
    assert "At most 150 words" in note["description"]
    assert "operator" not in note["description"]
    assert (move["type"], move["additionalProperties"]) == ("object", False)
    assert move["required"] == ["decision", "direction", "bikes_needed", "by_when", "reason"]
    props = move["properties"]
    assert (props["decision"]["type"], props["decision"]["enum"]) == ("string", ["keep", "change"])
    assert props["direction"]["type"] == ["string", "null"]
    assert props["direction"]["enum"] == ["add_bikes", "remove_bikes", None]
    assert props["bikes_needed"]["type"] == ["integer", "null"]
    assert (props["bikes_needed"]["minimum"], props["bikes_needed"]["maximum"]) == (0, 18)
    assert props["by_when"]["type"] == ["string", "null"]
    assert props["by_when"]["enum"] == ["now", "14:00", "15:00", "16:00", None]
    assert props["reason"]["type"] == "string"

    assert reports["type"] == "array"
    assert "minItems" not in reports
    assert (report["type"], report["additionalProperties"]) == ("object", False)
    assert report["required"] == ["kind", "faulty_bikes_count", "reason"]
    assert report["properties"]["kind"]["type"] == "string"
    assert report["properties"]["kind"]["enum"] == BASE_KINDS
    assert report["properties"]["faulty_bikes_count"]["type"] == ["integer", "null"]
    assert report["properties"]["faulty_bikes_count"]["minimum"] == 0
    assert report["properties"]["reason"]["type"] == "string"


def test_every_field_has_a_description() -> None:
    schema = parameters(StationTask(anomaly_facts()))
    move = schema["properties"]["move"]["properties"]
    report = schema["properties"]["reports"]["items"]["properties"]
    others = [schema["properties"]["reports"], schema["properties"]["note_for_next_run"]]
    for field in [*move.values(), *report.values(), *others]:
        assert len(field["description"]) > 20


def test_the_tool_and_the_three_move_fields_say_to_leave_them_null_with_keep() -> None:
    function = StationTask(station_facts()).final_tool["function"]
    move = function["parameters"]["properties"]["move"]["properties"]
    said = (
        "With keep, leave direction, bikes_needed and by_when null; code fills in its own proposal."
    )
    assert said in function["description"]
    for field in ("direction", "bikes_needed", "by_when"):
        assert said in move[field]["description"]


def test_an_anomaly_run_adds_the_anomaly_kinds_and_needs_a_report() -> None:
    reports = parameters(StationTask(anomaly_facts()))["properties"]["reports"]
    assert reports["items"]["properties"]["kind"]["enum"] == BASE_KINDS + ANOMALY_KINDS
    assert reports["minItems"] == 1


def test_the_maximum_is_the_room_on_the_bigger_side() -> None:
    # 3 bikes in 20 docks: room to remove 3, to add 17.
    schema = parameters(StationTask(station_facts(bikes_now=3)))
    assert schema["properties"]["move"]["properties"]["bikes_needed"]["maximum"] == 17


def test_the_by_when_choices_come_from_the_run() -> None:
    task = StationTask(station_facts(by_when_choices=["23:00", "00:00", "01:00"]))
    by_when = parameters(task)["properties"]["move"]["properties"]["by_when"]
    assert by_when["enum"] == ["now", "23:00", "00:00", "01:00", None]


# --- The answer model checks the same as the schema ---


def submitted(task: StationTask, reports: list[dict[str, Any]] | None = None, **move: Any) -> Any:
    """`task`'s answer model applied to one answer."""
    fields = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}
    fields |= {"reason": "Fine [context]."} | move
    return task.answer_type.model_validate(
        {"move": fields, "reports": reports or [], "note_for_next_run": None}
    )


def test_a_good_answer_passes_and_keeps_its_values() -> None:
    task = StationTask(station_facts())
    answer = submitted(
        task,
        [{"kind": "other", "faulty_bikes_count": None, "reason": "A note [q1]."}],
        decision="change",
        direction="add_bikes",
        bikes_needed=2,
        by_when="16:00",
    )
    assert (answer.move.by_when, answer.move.bikes_needed, answer.reports[0].kind) == (
        "16:00",
        2,
        "other",
    )


@pytest.mark.parametrize(
    ("move", "reports"),
    [
        ({"by_when": "17:00"}, None),  # not one of this run's hours
        ({"direction": "both"}, None),
        ({"decision": "maybe"}, None),
        ({"bikes_needed": 19}, None),  # above the room on the bigger side, 18
        ({"bikes_needed": -1}, None),
        ({"bikes_needed": "3"}, None),  # text is not a number
        ({"bikes_needed": True}, None),
        ({"reason": ""}, None),
        ({"note": "extra"}, None),
        ({}, [{"kind": "ordinary", "faulty_bikes_count": None, "reason": "x"}]),  # anomaly only
        ({}, [{"kind": "faulty_bikes", "faulty_bikes_count": -2, "reason": "x"}]),
        ({}, [{"kind": "other", "reason": "x"}]),  # a field left out
        ({}, [{"kind": "other", "faulty_bikes_count": None, "reason": ""}]),  # an empty reason
    ],
)
def test_an_answer_the_schema_forbids_is_refused(
    move: dict[str, Any], reports: list[dict[str, Any]] | None
) -> None:
    with pytest.raises(pydantic.ValidationError):
        submitted(StationTask(station_facts()), reports, **move)


def test_a_field_left_out_of_the_move_is_refused() -> None:
    task = StationTask(station_facts())
    with pytest.raises(pydantic.ValidationError, match="by_when"):
        task.answer_type.model_validate(
            {"move": {"decision": "keep", "direction": None, "bikes_needed": None,
                      "reason": "x"}, "reports": [], "note_for_next_run": None}
        )  # fmt: skip


def test_an_anomaly_run_takes_the_anomaly_kinds_and_refuses_no_report() -> None:
    task = StationTask(anomaly_facts())
    report = {"kind": "unexplained", "faulty_bikes_count": None, "reason": "Nothing found."}
    assert submitted(task, [report]).reports[0].kind == "unexplained"
    with pytest.raises(pydantic.ValidationError, match="reports"):
        submitted(task, [])


def test_the_reasons_carry_their_length_limits_and_reports_are_only_for_action() -> None:
    schema = parameters(StationTask(station_facts()))
    move = schema["properties"]["move"]["properties"]
    reports = schema["properties"]["reports"]
    assert "At most 3 sentences and 60 words" in move["reason"]["description"]
    # With a report, the move's reason is one short sentence, as the prompt says.
    assert "With a report: one sentence of at most 25 words" in move["reason"]["description"]
    report_reason = reports["items"]["properties"]["reason"]["description"]
    assert "At most 4 sentences and 80 words" in report_reason
    # What is wrong and the evidence; the page adds the operator's action from the kind.
    assert "what is wrong and the evidence for it." in report_reason
    assert "It never says what the operator should do; the page adds that from the kind." in (
        report_reason
    )
    assert "what it means for the operator" not in report_reason
    assert "how the count was estimated" in report_reason
    assert "act on" in reports["description"]
    assert "usual case" in reports["description"]
