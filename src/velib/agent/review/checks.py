"""Code's checks on the final answer the LLM submits, shared by every task.

Each failed check is one plain sentence. The loop sends the sentences back to the
LLM, which can then fix its answer and submit again.
"""

import bisect
import decimal
import re
from collections.abc import Collection, Iterator, Sequence
from typing import Final, NamedTuple

import pydantic

from velib.agent.review.task import Task

Decimal = decimal.Decimal

# Square brackets in a reason hold result ids and nothing else.
_BRACKET: Final = re.compile(r"\[([^\[\]]*)\]")
_RESULT_ID: Final = re.compile(r"[qw][1-9]\d*")
# A run of digits, with any dots and commas inside it: 19, 18.7, 1,547, 36,5.
_NUMBER: Final = re.compile(r"\d+(?:[.,]\d+)*")
_PERCENT: Final = re.compile(r"\s?(?:%|percent\b|per cent\b)")
# Thousands split by spaces, as French pages write them: 1 547 (plain, no-break or narrow).
_SPACED_THOUSANDS: Final = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)")
# How a run of digits with dots and commas can be read as one number.
_ENGLISH: Final = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")  # 1,547 or 1,547.5
_EUROPEAN: Final = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?")  # 1.547 or 1.547,5
_POINT: Final = re.compile(r"\d+\.\d+")  # 18.7
_COMMA: Final = re.compile(r"\d+,\d+")  # 18,7


class _Reading(NamedTuple):
    """One way to read a written number: its value, and how many decimals it states."""

    value: Decimal
    decimals: int


def _reading(text: str) -> _Reading:
    """The reading of a number written with at most one mark, a decimal point."""
    return _Reading(Decimal(text), len(text.partition(".")[2]))


def _readings(token: str, *, european: bool) -> list[_Reading]:
    """Every way to read `token` as one number; empty if it isn't one (such as 1.2.3).

    `european` also reads a dot as a thousands mark (1.547 as 1547), which web
    pages do and a reason written in English doesn't.
    """
    if token.isdecimal():
        return [_reading(token)]
    found = []
    if _ENGLISH.fullmatch(token):
        found.append(_reading(token.replace(",", "")))
    if european and _EUROPEAN.fullmatch(token):
        found.append(_reading(token.replace(".", "").replace(",", ".")))
    if _POINT.fullmatch(token):
        found.append(_reading(token))
    if _COMMA.fullmatch(token):
        found.append(_reading(token.replace(",", ".")))
    return found


def _pieces(token: str) -> list[_Reading]:
    """Each run of digits in `token`, read alone: 3,4 gives 3 and 4."""
    return [_reading(piece) for piece in re.findall(r"\d+", token)]


def _source_values(given: Sequence[str]) -> list[Decimal]:
    """Every number the texts of `given` could mean, sorted.

    Sources are data, web pages and JSON, so they are read generously: a digit
    run counts under every reading. One with a comma, or with several marks, also
    counts piece by piece, because 3,4 can be a list and 28.11.2026 is a date. A
    plain decimal such as 19.6 is only ever 19.6.
    """
    values: set[Decimal] = set()
    for text in given:
        for token in _NUMBER.findall(text):
            readings = _readings(token, european=True)
            values.update(reading.value for reading in readings)
            if "," in token or not readings:
                values.update(piece.value for piece in _pieces(token))
        for spaced in _SPACED_THOUSANDS.findall(text):
            values.add(Decimal(re.sub(r"\D", "", spaced)))
    return sorted(values)


def _is_found(reading: _Reading, sources: Sequence[Decimal]) -> bool:
    """Whether some source value rounds to `reading` at the decimals it states.

    A tie counts either way: 18.5 is found as "18" and as "19".
    """
    half_step = Decimal(5).scaleb(-reading.decimals - 1)
    at = bisect.bisect_left(sources, reading.value - half_step)
    return at < len(sources) and sources[at] <= reading.value + half_step


def _alternatives(token: str, is_percent: bool) -> Iterator[list[_Reading]]:
    """The ways a number in the reason can be backed; each is readings that must all be found."""
    readings = _readings(token, european=False)
    if not readings:
        yield _pieces(token)
    for reading in readings:
        yield [reading]
        if is_percent:
            yield [_Reading(reading.value / 100, reading.decimals + 2)]


def unfounded_numbers(reason: str, given: Sequence[str]) -> list[str]:
    """The numbers in `reason`, as written, that can't be found in any text of `given`.

    Only digits count: a number spelled as a word is not checked. Citations such as
    [q3] are skipped. A number is found when some number in `given` rounds to it at
    the precision the reason states: "19" is found in 18.7, and "18.7" in 18.6667.
    Signs are ignored, because a reason says "takes 4 away" for a move of -4. A
    time or a date is checked piece by piece: "14:00" needs a 14 and a 0. A
    percentage is also found as a share: "36%" is found in 0.36.
    """
    sources = _source_values(given)
    text = _BRACKET.sub(" ", reason)
    missing: dict[str, None] = {}
    for match in _NUMBER.finditer(text):
        is_percent = _PERCENT.match(text, match.end()) is not None
        if not any(
            all(_is_found(reading, sources) for reading in readings)
            for readings in _alternatives(match.group(), is_percent)
        ):
            missing[match.group()] = None
    return list(missing)


def _citation_problems(reason: str, result_ids: Collection[str]) -> tuple[list[str], int]:
    """Problems with the square brackets of `reason`, and how many real ids it cites."""
    problems, cited = [], 0
    for match in _BRACKET.finditer(reason):
        ids = [part for part in re.split(r"[,\s]+", match.group(1)) if part]
        if not ids or not all(_RESULT_ID.fullmatch(part) for part in ids):
            problems.append(
                f"{match.group()} is not a citation. Square brackets hold result ids only, "
                "such as [q3] or [w2]."
            )
            continue
        for result_id in ids:
            if result_id in result_ids:
                cited += 1
            else:
                problems.append(
                    f"[{result_id}] is not a result of this run. Cite only ids you got."
                )
    return problems, cited


def answer_problems[AnswerT: pydantic.BaseModel](
    task: Task[AnswerT], answer: AnswerT, *, result_ids: Collection[str], given: Sequence[str]
) -> list[str]:
    """What is wrong with a task's final `answer`, one sentence per problem; empty if it passes.

    `result_ids` are the ids of this run's results (`q1`, `w2`, ...). `given` is
    every text whose numbers the answer may state: the prompt, the brief and the
    results. Checked for every task:

    - square brackets in the reason hold result ids only, and every id exists in this run;
    - every number in the reason is in `given`, or is one the answer sets itself
      (see `unfounded_numbers`).

    The task's own checks come between the two.
    """
    reason = task.reason_of(answer)
    problems, cited = _citation_problems(reason, result_ids)
    problems += task.problems(answer, cited)
    missing = unfounded_numbers(reason, [*given, *task.own_numbers(answer)])
    if missing:
        problems.append(
            f"These numbers in your reason are not in your brief or in any result of this run: "
            f"{', '.join(missing)}. State only numbers you were given or looked up. If you "
            "worked a number out yourself, run that sum in query_data and cite the result."
        )
    return problems
