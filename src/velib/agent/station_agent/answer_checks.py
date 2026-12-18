"""Code's checks on the final answer the agent submits, shared by every task.

Each failed check is one plain sentence. The loop sends the sentences back to the
agent, which can then fix its answer and submit again, as often as its turns allow.

Square brackets in a reason hold citation labels and nothing else: `context`
(the facts code gave the run at its start), and `q<n>` and `w<n>` (the run's own
query and web results), comma-separated, such as [q1, w2] or [context].
"""

import re
from collections.abc import Collection
from typing import Final

import pydantic

from velib.agent.station_agent.task_protocol import Task

# The label of the facts code hands every run at its start; it always exists.
CONTEXT: Final = "context"

# One citation label, as a regular expression.
LABEL: Final = rf"(?:{CONTEXT}|[qw][1-9]\d*)"

_BRACKET: Final = re.compile(r"\[([^\[\]]*)\]")
_LABEL: Final = re.compile(LABEL)


def _labels(inside: str) -> list[str] | None:
    """The labels a bracket holds, in order; None if it holds anything else."""
    labels = [part.strip() for part in inside.split(",")]
    if all(_LABEL.fullmatch(label) for label in labels):
        return labels
    return None


def brackets(text: str) -> list[tuple[int, list[str]]]:
    """Each well-formed citation bracket of `text`: where it starts, and its labels, in order."""
    found = []
    for match in _BRACKET.finditer(text):
        labels = _labels(match.group(1))
        if labels is not None:
            found.append((match.start(), labels))
    return found


def citations(text: str) -> list[str]:
    """Every label `text` cites, in order, from its well-formed brackets only."""
    return [label for _, labels in brackets(text) for label in labels]


def _citation_problems(text: str, result_ids: Collection[str]) -> list[str]:
    """Problems with the square brackets of `text`, one sentence each."""
    problems = []
    for match in _BRACKET.finditer(text):
        labels = _labels(match.group(1))
        if labels is None:
            problems.append(
                f"{match.group()} is not a citation. Square brackets hold citation labels only: "
                f"[{CONTEXT}], [q1], [w2], or several in one bracket split by commas, such as "
                "[q1, w2]. Anything else, such as a check time, goes outside the bracket: "
                "open until 22:00 (checked 12:00) [w6]."
            )
            continue
        problems += [
            f"[{label}] is not a result of this run."
            for label in labels
            if label != CONTEXT and label not in result_ids
        ]
    return problems


def answer_problems[AnswerT: pydantic.BaseModel](
    task: Task[AnswerT], answer: AnswerT, *, result_ids: Collection[str]
) -> list[str]:
    """What is wrong with a task's final `answer`, one sentence per problem; empty if it passes.

    `result_ids` are the labels of this run's results (`q1`, `w2`, ...). First,
    for every text `task.reasons_of` gives: square brackets hold labels only, and
    every label exists in this run. Then the task's own checks. Whether a claim
    is true to its source is not checked here. A problem met twice is listed once.
    """
    problems = [
        problem
        for reason in task.reasons_of(answer)
        for problem in _citation_problems(reason, result_ids)
    ]
    problems += task.problems(answer)
    return list(dict.fromkeys(problems))
