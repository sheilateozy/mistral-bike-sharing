"""When a web page says it was written: the date beside words such as "Mise à jour le".

Most pages reach us with no publication date, and some are rewritten every day, such as
a metro status page. A replay of a past hour must not read one written after that hour,
and the page's own text is often the only sign that it was.

Not read: a date with no year, a date with no such word before it, "Published", and times
such as "2 hours ago". A page that says only one of these is kept.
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
_ORDINAL: Final = r"(?:er|st|nd|rd|th)?"
# One date, in the ways pages write it: 17/12/2026 or 17.12.26 (day first, as in France),
# 2026-12-17, 17 décembre 2026, December 17, 2026.
_DATES: Final = (
    r"(?P<day>\d{1,2})[/.](?P<month>\d{1,2})[/.](?P<year>20\d\d|\d\d)(?!\d)",
    r"(?P<year>20\d\d)-(?P<month>\d\d)-(?P<day>\d\d)",
    rf"(?P<day>\d{{1,2}}){_ORDINAL}\s+(?P<month>{_WORD})\.?\s+(?P<year>20\d\d)",
    rf"(?P<month>{_WORD})\.?\s+(?P<day>\d{{1,2}}){_ORDINAL},?\s+(?P<year>20\d\d)",
)
# The words that make a date the day of writing. "Updated" and its like count only where
# they speak of the page: at the start of a line, after a sign, or after a word such as
# "page" or "last". After any other word they speak of that: "trafic modifié le 20 décembre",
# in capitals too. Pages also run their header on in one line, where a capital starts each
# new part: "Par Léa Martin Publié le", "Publié le 7 décembre 2026 Mis à jour le". So a
# capital counts after the author's name, or after a year, a short date or a time.
_PAGE_WORD: Final = (
    r"page|article|fiche|contenu|content|informations?|données|guide|publication"
    r"|derni[eè]re|last"
)
_NAME: Final = r"[^\W\d_][\w'\u2019.\-]{0,20}"
_AUTHOR: Final = rf"\b(?-i:Par|By)\s+(?:{_NAME}\s+){{1,6}}"
_AFTER_A_DAY: Final = r"(?:(?<=\b20\d\d\s)|(?<=[/.]\d\d\s)|(?<=\d[h:]\d\d\s)|(?<=\dh\s))"
_OF_THE_PAGE: Final = (
    rf"(?:^[^\S\n]{{0,9}}|[^\w\s'\u2019]\s{{0,9}}|\b(?:{_PAGE_WORD})\s+"
    rf"|(?:{_AUTHOR}|{_AFTER_A_DAY})(?-i:(?=[A-Z])))"
)
_UPDATED: Final = r"(?:mise?s?\s+à\s+jour|m[àa]j|modification|modifiée?|actualisée?|publiée?|updated?|modified|posted)"
_STAMP: Final = (
    rf"(?:{_OF_THE_PAGE}{_UPDATED}|\b(?:données\s+du|incidents\s+du|aujourd.hui|today))\b"
)
# All that may stand between them and the date: signs, "le" or "on", a time and a weekday.
# Any other word means the date is of something else: "publié le programme du 20 décembre".
_WEEKDAY: Final = (
    r"(?:lun|mar|mer|jeu|ven|sam|dim|mon|tue|wed|thu|fri|sat|sun)(?:[^\W\d_]{0,6})?\.?"
)
_TIME: Final = (
    r"(?:à\s+|at\s+)?\d{1,2}\s?[h:]\s?(?:\d\d)?(?:\s?[ap]\.?m\.?)?(?:\s(?:GMT|UTC|CET)(?:[+-]\d)?)?"
)
_SIGNS: Final = r"[\s:,|*\-\u2013\u2014]{0,5}"
_BETWEEN: Final = (
    rf"{_SIGNS}(?:{_TIME})?{_SIGNS}(?:(?:le|du|on|the)\b)?{_SIGNS}(?:{_WEEKDAY}(?=[\s,]))?{_SIGNS}"
)
_STAMPED: Final = tuple(
    re.compile(_STAMP + _BETWEEN + date, re.IGNORECASE | re.MULTILINE) for date in _DATES
)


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
        return datetime.date(int(year) % 100 + 2000, number, int(day))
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
