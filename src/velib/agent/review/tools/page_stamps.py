"""When a web page says it was written: the date beside words such as "Mise à jour le".

Most pages reach us with no publication date, and some are rewritten every day, such as
a metro status page. A replay of a past hour must not read one written after that hour,
and the page's own text is often the only sign that it was.
"""

import datetime
import re
from collections.abc import Iterator
from typing import Final

# Each month's French and English names and short forms, January first.
_MONTHS: Final = (
    "janv?|janvier|january",
    "f[ée]vr?|f[ée]vrier|feb|february",
    "mar|mars|march",
    "avr|avril|apr|april",
    "mai|may",
    "juin|june?",
    "juil|juillet|july?",
    "ao[uû]t|aug|august",
    "sept?|septembre|september",
    "oct|octobre|october",
    "nov|novembre|november",
    "d[ée]c|d[ée]cembre|december",
)
_WORD: Final = r"[^\W\d_]{3,9}"
# One date, in the four ways pages write it: 17/12/2026 (day first, as in France),
# 2026-12-17, 17 décembre 2026, December 17, 2026.
_DATES: Final = (
    r"(?P<day>\d{1,2})/(?P<month>\d{1,2})/(?P<year>20\d\d)",
    r"(?P<year>20\d\d)-(?P<month>\d\d)-(?P<day>\d\d)",
    rf"(?P<day>\d{{1,2}})(?:er)?\s+(?P<month>{_WORD})\.?\s+(?P<year>20\d\d)",
    rf"(?P<month>{_WORD})\.?\s+(?P<day>\d{{1,2}}),?\s+(?P<year>20\d\d)",
)
# The words that make a date the day of writing, then at most 40 characters of the same
# sentence. A bare date isn't one: it is usually the day of an event.
_STAMP: Final = (
    r"\b(?:mise?s? à jour|màj|modifiée?|actualisée?|publiée?|updated?|modified|posted|as of"
    r"|données du|incidents du|aujourd.hui|today)\b[^\n\d.]{0,40}?"
)
_STAMPED: Final = tuple(re.compile(_STAMP + date, re.IGNORECASE) for date in _DATES)


def written_days(text: str) -> Iterator[datetime.date]:
    """Each day `text` says it was written or updated on; a date that can't exist is skipped."""
    for pattern in _STAMPED:
        for found in pattern.finditer(text):
            day = _day(found["year"], found["month"], found["day"])
            if day is not None:
                yield day


def _day(year: str, month: str, day: str) -> datetime.date | None:
    """The day these three name, or None if there is no such day."""
    number = _month_number(month)
    if number is None:
        return None
    try:
        return datetime.date(int(year), number, int(day))
    except ValueError:
        return None


def _month_number(month: str) -> int | None:
    """1 to 12 for a month written as a number or a name, or None."""
    if month.isdecimal():
        return int(month)
    for number, names in enumerate(_MONTHS, start=1):
        if re.fullmatch(names, month, re.IGNORECASE):
            return number
    return None
