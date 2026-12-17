"""The two single-answer commands: which database they accept, and what a missing answer does."""

import asyncio
import contextlib
import json
import pathlib
import types
from collections.abc import AsyncGenerator, Sequence
from typing import Any
from unittest import mock

import pytest

from tests.evals.experiments.test_matched_pairs import answer
from velib.agent.station_agent import llm
from velib.evals.experiments import one_hour
from velib.evals.experiments.matched_pairs import __main__ as matched_pairs
from velib.evals.experiments.report_cases import __main__ as report_cases

COMMANDS = pytest.mark.parametrize("command", [matched_pairs, report_cases])


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the test run's own logging as it is."""
    for command in (matched_pairs, report_cases):
        monkeypatch.setattr(command, "configure_logging", lambda _level: None)


@pytest.mark.usefixtures("engine")  # Empties the database: no live hours from another test.
async def test_report_cases_refuses_an_ordinary_copy_before_it_plants(
    database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """The fault never leaves a database, and every later test on it would read the fault."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    with pytest.raises(ValueError, match="plant a fault only"):
        await asyncio.to_thread(report_cases.main, ["--out", str(tmp_path / "result.json")])


@COMMANDS
@pytest.mark.parametrize(
    ("chosen", "runs_on"), [([], llm.MODEL), (["--model", one_hour.OPUS], one_hour.OPUS)]
)
def test_a_question_without_an_answer_is_named_and_fails_the_command(
    command: types.ModuleType,
    chosen: list[str],
    runs_on: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """Else the pass mark would be worked out on fewer runs, and nobody would see it."""
    asked: list[str] = []

    @contextlib.asynccontextmanager
    async def opened(*_: object, **__: object) -> AsyncGenerator[mock.MagicMock]:
        yield mock.MagicMock()

    async def all_but_the_last(
        _sessions: object, questions: Sequence[tuple[one_hour.Question, Any]], *, at_once: int
    ) -> dict[str, one_hour.Answer]:
        assert at_once > 0
        asked.extend(question.label for question, _ in questions)
        return {label: answer(4) for label in asked[:-1]}

    monkeypatch.setattr(one_hour, "open_sessions", opened)
    models = []

    def tools_for(model_name: str, _sessions: object) -> contextlib.AbstractAsyncContextManager:
        models.append(model_name)
        return opened()

    monkeypatch.setattr(one_hour, "open_tools", tools_for)
    monkeypatch.setattr(one_hour, "ask_all", all_but_the_last)
    monkeypatch.setattr(command.dataclasses, "replace", lambda tools, **_: tools)
    monkeypatch.setattr(report_cases.planted, "freeze", mock.AsyncMock())
    out = tmp_path / "result.json"
    with pytest.raises(SystemExit, match="no answer"):
        command.main(["--out", str(out), *chosen])
    result = json.loads(out.read_text())
    assert result["unanswered"] == asked[-1:]
    assert [result["model"], *models] == [runs_on] * 2
    assert all(runs_on in label for label in asked)
    if command is matched_pairs:  # The missing answer may be one the others are compared with.
        assert not {"totals", "runs"} & set(result)
    else:
        assert len(result["runs"]) == len(asked) - 1
