"""The LLM's SQL before it runs: one SELECT only, and "now" always means the run's clock.

`prepare` reads the query with PostgreSQL's own parser (pglast carries the
parser of PostgreSQL 17). It does two things.

It refuses anything that is not one SELECT statement. The database refuses a
write too, inside its read-only transaction; this refusal comes first and gives
the LLM a clearer error.

It replaces every way of asking for the current time with the run's clock, so a
query gives the same answer live and when a past night is replayed. Only the
clock words change: the rest of the query runs exactly as the LLM wrote it. A
way to the real time that can't be replaced safely is refused, with the run
time to write in its place.

A text is refused when it holds 'now', 'today', 'tomorrow' or 'yesterday' and
could be read as a time: on its own, inside a range, an array, a row or JSON, or
under a cast to any type that is not text. A text of plain words, such as
'open now', is left alone. The check errs on the side of refusing.

This makes "now" the same for every query of a run. It does not hide the
present: a text built while the query runs, such as `('to' || 'day')::date`,
still reads the real date, and so do the newest rows of a live table. What a
replayed night may see is fenced by the database login and its schemas.
"""

import dataclasses
import datetime
import re
from typing import Final

import pglast
import pglast.ast
import pglast.enums
import pglast.parser
import pglast.visitors

from velib.agent.review.sql import QueryFailed

ONE_SELECT: Final = (
    "query_data runs one SELECT statement and nothing else: no second statement, and "
    "nothing that writes, locks or changes a setting."
)

# Functions that give the current moment (PostgreSQL 17, section 9.9.5).
_MOMENT_FUNCTIONS: Final = frozenset(
    {"now", "transaction_timestamp", "statement_timestamp", "clock_timestamp"}
)
_TIMEOFDAY: Final = "timeofday"
# Other functions and catalogue views whose answer depends on the real time.
_REFUSED_FUNCTIONS: Final = frozenset(
    {
        "pg_postmaster_start_time",
        "pg_conf_load_time",
        "pg_xact_commit_timestamp",
        "pg_xact_commit_timestamp_origin",
        "pg_last_committed_xact",
        "pg_last_xact_replay_timestamp",
        "pg_stat_file",
        "pg_control_checkpoint",
        "pg_control_system",
    }
)
_REFUSED_RELATIONS: Final = frozenset({"pg_cursors", "pg_prepared_statements", "pg_prepared_xacts"})
_STATISTICS_PREFIX: Final = "pg_stat"
# The text inputs that mean a moment relative to today (section 8.5.1.4), as days from today.
_SPECIAL_DAYS: Final = {"today": 0, "tomorrow": 1, "yesterday": -1}
_SPECIAL_NOW: Final = "now"
_SPECIAL_WORD: Final = re.compile(r"\b(now|today|tomorrow|yesterday)\b", re.IGNORECASE)
_TIME_TYPES: Final = frozenset({"timestamptz", "timestamp", "date", "time", "timetz"})
# A cast to one of these keeps a text a text, so the words in it are only words.
_TEXT_TYPES: Final = frozenset({"text", "varchar", "bpchar", "char", "name"})
# A special word as a whole JSON value, which a function may turn into a time.
_JSON_SPECIAL: Final = re.compile(r'"\s*(now|today|tomorrow|yesterday)\s*"', re.IGNORECASE)
# What a time, a range, an array or a row of times is written with, besides words.
_VALUE_MARKS: Final = re.compile(r"""[\s\w\[\](){},:.+\-/"]*""")
_ZONE_LETTERS: Final = 5
_WORD: Final = re.compile(r"[A-Za-z_]+(?:/[A-Za-z_]+)*")
# Words PostgreSQL reads or skips inside a date or time: zones, AM and PM, day and month names.
_TIME_WORD: Final = re.compile(
    r"utc|gmt|zulu|z|t|am|pm|at|on|bc|ad|allballs|[a-z_]+/[a-z_/]+"
    r"|(mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*",
    re.IGNORECASE,
)
_WRITES: Final = (
    pglast.ast.InsertStmt,
    pglast.ast.UpdateStmt,
    pglast.ast.DeleteStmt,
    pglast.ast.MergeStmt,
)
_PLAIN_STRING: Final = re.compile(r"[eE]?'((?:[^'\\]|'')*)'")
_DOLLAR_STRING: Final = re.compile(r"\$(\w*)\$(.*)\$\1\$", re.DOTALL)
_OPEN: Final = "ASCII_40"
_CLOSE: Final = "ASCII_41"
_STRING_TOKEN: Final = "SCONST"  # noqa: S105 - the parser's name for a quoted string token, not a secret
_COMMENTS: Final = frozenset({"SQL_COMMENT", "C_COMMENT"})

_Op = pglast.enums.SQLValueFunctionOp


class Refused(QueryFailed):
    """A query that will not be run; `str()` is the text to show the LLM."""


@dataclasses.dataclass(frozen=True)
class Prepared:
    """A query ready to run: its SQL, and the clock words that were replaced in it."""

    sql: str
    replaced: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class _Clock:
    """The run's clock, as the SQL texts that replace each way of asking for it."""

    moment: datetime.datetime

    @property
    def stamp(self) -> str:
        """The moment as PostgreSQL writes a `timestamptz` in UTC."""
        return f"{self._local}+00"

    @property
    def _local(self) -> str:
        return self.moment.strftime(
            "%Y-%m-%d %H:%M:%S.%f" if self.moment.microsecond else "%Y-%m-%d %H:%M:%S"
        )

    @property
    def _time(self) -> str:
        return self._local.split(" ")[1]

    def day(self, offset: int = 0) -> str:
        """The clock's date in UTC, moved by `offset` days."""
        return (self.moment.date() + datetime.timedelta(days=offset)).isoformat()

    def function(self, name: str) -> str:
        """What replaces a call of the function `name`."""
        if name == _TIMEOFDAY:
            return f"('{self.moment.strftime('%a %b %d %H:%M:%S.%f %Y')} UTC'::text)"
        return f"('{self.stamp}'::timestamptz)"

    def keyword(self, op: _Op, precision: int | None) -> str | None:
        """What replaces a keyword such as CURRENT_DATE; None if `op` is not about time.

        `precision` is the number in a form such as CURRENT_TIMESTAMP(0). It goes
        into the cast, so the database rounds the clock as it would the real time.
        """
        digits = "" if precision is None or precision < 0 else f"({precision})"
        match op:
            case _Op.SVFOP_CURRENT_DATE:
                return f"('{self.day()}'::date)"
            case _Op.SVFOP_CURRENT_TIME | _Op.SVFOP_CURRENT_TIME_N:
                return f"('{self._time}+00'::timetz{digits})"
            case _Op.SVFOP_CURRENT_TIMESTAMP | _Op.SVFOP_CURRENT_TIMESTAMP_N:
                return f"('{self.stamp}'::timestamptz{digits})"
            case _Op.SVFOP_LOCALTIME | _Op.SVFOP_LOCALTIME_N:
                return f"('{self._time}'::time{digits})"
            case _Op.SVFOP_LOCALTIMESTAMP | _Op.SVFOP_LOCALTIMESTAMP_N:
                return f"('{self._local}'::timestamp{digits})"
            case _:
                return None

    def special(self, word: str) -> str:
        """The quoted text that replaces a special input such as 'today'."""
        return f"'{self.stamp}'" if word == _SPECIAL_NOW else f"'{self.day(_SPECIAL_DAYS[word])}'"

    def refusal(self, what: str) -> Refused:
        """A refusal that tells the LLM what to write in place of `what`."""
        return Refused(
            f"{what} would read the real time, and this run's clock is fixed at {self.stamp}. "
            f"Write timestamptz '{self.stamp}' or date '{self.day()}' in the query yourself."
        )


def _may_read_the_clock(text: str) -> bool:
    """Whether `text` holds a special word and could be read as a time, not as plain words.

    True for '[now,tomorrow)', 'today 10:00 UTC' and '{"t": "now"}'. False for
    'now and then' and '%now%': a word no date holds, or a mark none is written with.
    """
    if not _SPECIAL_WORD.search(text):
        return False
    if _JSON_SPECIAL.search(text):
        return True
    rest = _SPECIAL_WORD.sub(" ", text)
    if not _VALUE_MARKS.fullmatch(rest):
        return False
    words = _WORD.findall(rest)
    # A short word in capitals may be a time zone, such as CET.
    return all(
        _TIME_WORD.fullmatch(word) or (word.isupper() and len(word) <= _ZONE_LETTERS)
        for word in words
    )


def _special(text: str) -> str | None:
    """The special word `text` is, such as "today", whatever its case and outer spaces."""
    word = text.strip().lower()
    return word if word == _SPECIAL_NOW or word in _SPECIAL_DAYS else None


def _built_in(name: tuple[pglast.ast.String, ...] | None) -> str | None:
    """The function's name if it is a built-in one: no schema, or `pg_catalog`."""
    parts = [part.sval for part in name or ()]
    if len(parts) == 1 or (len(parts) == 2 and parts[0] == "pg_catalog"):
        return parts[-1]
    return None


class _Finder(pglast.visitors.Visitor):
    """Walks one statement and notes every use of the clock, refusing what can't be replaced."""

    def __init__(self, clock: _Clock) -> None:
        super().__init__()
        self._clock = clock
        # Where a clock word starts in the query, with its replacement and its name.
        self.at: dict[int, tuple[str, str]] = {}
        # Special texts under a cast to a date or time type, and all special texts.
        self.cast_specials: set[int] = set()
        self.all_specials: set[int] = set()

    def _note(self, location: int | None, replacement: str, name: str) -> None:
        """Remember a clock word to replace; one the parser gave no place for is refused."""
        if location is None or location < 0:
            raise self._clock.refusal("A clock word the code could not place")
        self.at[location] = (replacement, name)

    def visit(self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.Node) -> None:
        """Refuse a statement inside the SELECT that writes."""
        del ancestors
        if isinstance(node, _WRITES):
            raise Refused(ONE_SELECT)

    def visit_SelectStmt(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.SelectStmt
    ) -> None:
        """Refuse SELECT INTO, which makes a table, and FOR UPDATE, which locks rows."""
        del ancestors
        if node.intoClause is not None or node.lockingClause:
            raise Refused(ONE_SELECT)

    def visit_FuncCall(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.FuncCall
    ) -> None:
        """Note a call that gives the current moment; refuse one that leaks the real time."""
        del ancestors
        name = _built_in(node.funcname)
        if name is None:
            return
        if name in _MOMENT_FUNCTIONS or name == _TIMEOFDAY:
            if node.args or node.agg_star or node.over is not None:
                raise self._clock.refusal(f"{name}() written this way")
            self._note(node.location, self._clock.function(name), f"{name}()")
        elif name == "age" and len(node.args or ()) == 1:
            raise self._clock.refusal("age() with one argument")
        elif name in _REFUSED_FUNCTIONS or name.startswith(_STATISTICS_PREFIX):
            raise self._clock.refusal(f"{name}()")

    def visit_SQLValueFunction(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.SQLValueFunction
    ) -> None:
        """Note a keyword such as CURRENT_DATE."""
        del ancestors
        replacement = None if node.op is None else self._clock.keyword(node.op, node.typmod)
        if replacement is not None:
            self._note(node.location, replacement, "")

    def visit_RangeVar(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.RangeVar
    ) -> None:
        """Refuse the server's statistics views, whose columns hold the real time."""
        del ancestors
        name = node.relname or ""
        if name.startswith(_STATISTICS_PREFIX) or name in _REFUSED_RELATIONS:
            raise self._clock.refusal(f"The view {node.relname}")

    def visit_TypeCast(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.TypeCast
    ) -> None:
        """Note a special text such as 'today' cast to a date or time type."""
        del ancestors
        text = node.arg
        if not (isinstance(text, pglast.ast.A_Const) and isinstance(text.val, pglast.ast.String)):
            return
        kind = node.typeName
        name = kind.names[-1].sval if kind is not None and kind.names else None
        if _special(text.val.sval) is not None:
            if name in _TIME_TYPES:
                self.cast_specials.add(id(text))
        elif name not in _TEXT_TYPES and _SPECIAL_WORD.search(text.val.sval):
            # A time, a range, an array, a row, JSON, a type of the project's own:
            # any of them may read the word as the real time.
            raise self._clock.refusal(f"The text '{text.val.sval}' cast to a type that is not text")

    def visit_A_Const(self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.A_Const) -> None:
        """Note every special text, cast or not."""
        del ancestors
        if not isinstance(node.val, pglast.ast.String):
            return
        if _special(node.val.sval) is not None:
            self.all_specials.add(id(node))
        elif _may_read_the_clock(node.val.sval):
            # With no cast, the database may still read it as a time, a range or JSON.
            raise self._clock.refusal(f"The text '{node.val.sval}', which could be read as a time,")


def _find(query: str, clock: _Clock) -> _Finder:
    """Parse `query` and find its clock words; raises `Refused` if it must not run."""
    if "\x00" in query:
        # The parser stops reading at a NUL, so what follows it would go unchecked.
        raise Refused("The query could not be read: it holds a NUL character.")
    try:
        statements = pglast.parse_sql(query)
    except pglast.parser.ParseError as error:
        raise Refused(f"The query could not be read: {error}.") from error
    if len(statements) != 1 or not isinstance(statements[0].stmt, pglast.ast.SelectStmt):
        raise Refused(ONE_SELECT)
    finder = _Finder(clock)
    finder(statements[0])
    if finder.all_specials - finder.cast_specials:
        # A bare 'today' may be compared with a date column, which reads the real date.
        raise clock.refusal("A text such as 'now' or 'today' with no cast to a date or time type")
    return finder


def _string_value(token: str) -> str | None:
    """The text a quoted string token holds, for the two plain ways of writing one."""
    if plain := _PLAIN_STRING.fullmatch(token):
        return plain.group(1).replace("''", "'")
    if dollar := _DOLLAR_STRING.fullmatch(token):
        return dollar.group(2)
    return None


def _splices(query: str, finder: _Finder, clock: _Clock) -> list[tuple[int, int, str, str]]:
    """Each piece of `query` to replace: start, end, the new text, and its name."""
    # Comments are tokens too; a clock word may have one between its name and its bracket.
    tokens = [token for token in pglast.parser.scan(query) if token.name not in _COMMENTS]
    starts = {token.start: index for index, token in enumerate(tokens)}
    pieces: list[tuple[int, int, str, str]] = []
    for start, (replacement, name) in finder.at.items():
        if start not in starts:
            raise clock.refusal("A clock word the code could not place")
        last = _last_token(tokens, starts[start], clock)
        written = name or query[start : tokens[last].end + 1].lower()
        pieces.append((start, tokens[last].end + 1, replacement, written))
    specials = 0
    for token in tokens:
        if token.name != _STRING_TOKEN:
            continue
        written = query[token.start : token.end + 1]
        word = _special(_string_value(written) or "")
        if word is not None:
            specials += 1
            pieces.append((token.start, token.end + 1, clock.special(word), written))
    if specials != len(finder.cast_specials):
        # A special text written in a way the code can't find in the query.
        raise clock.refusal("A text such as 'now' or 'today' written this way")
    return sorted(pieces)


def _last_token(tokens: list[pglast.parser.Token], first: int, clock: _Clock) -> int:
    """The index of the last token of the clock word that starts at token `first`.

    A keyword alone ends where it starts. A call, or a keyword with a precision,
    ends at the bracket that closes the one right after its name.
    """
    name_end = first
    # A name may carry its schema: pg_catalog . now
    while name_end + 2 < len(tokens) and tokens[name_end + 1].name == "ASCII_46":
        name_end += 2
    if name_end + 1 >= len(tokens) or tokens[name_end + 1].name != _OPEN:
        return name_end
    depth = 0
    for index in range(name_end + 1, len(tokens)):
        if tokens[index].name == _OPEN:
            depth += 1
        elif tokens[index].name == _CLOSE:
            depth -= 1
            if depth == 0:
                return index
    raise clock.refusal("A clock word the code could not place")


def stamp(clock: datetime.datetime) -> str:
    """`clock` as every text here writes it: UTC, the way PostgreSQL prints a `timestamptz`."""
    return _Clock(clock.astimezone(datetime.UTC)).stamp


def prepare(query: str, clock: datetime.datetime) -> Prepared:
    """`query` as it may run at `clock`, the one moment the whole run calls "now".

    Raises `Refused`, with a text for the LLM, if the query is not one SELECT or
    reaches for the real time in a way that can't be replaced. A query that never
    asks the time comes back exactly as written. No other error leaves this
    function for a query, whatever the query holds.
    """
    if clock.tzinfo is None:
        raise ValueError("the clock needs a time zone, or the run's time could move")
    fixed = _Clock(clock.astimezone(datetime.UTC))
    try:
        return _prepare(query, fixed)
    except Refused:
        raise
    except Exception as error:
        # The LLM wrote this text. Whatever the parser makes of it, the answer is a
        # refusal, never a crashed run.
        raise Refused(f"The query could not be read ({type(error).__name__}).") from error


def _prepare(query: str, fixed: _Clock) -> Prepared:
    """The work of `prepare`, for a clock already in UTC."""
    pieces = _splices(query, _find(query, fixed), fixed)
    if not pieces:
        return Prepared(query, ())
    sql, end = "", 0
    for start, stop, replacement, _ in pieces:
        if start < end:
            raise fixed.refusal("A clock word inside another one")
        sql += query[end:start] + replacement
        end = stop
    sql += query[end:]
    # Read the result once more: nothing that asks the time may be left in it.
    left = _find(sql, fixed)
    if left.at or left.cast_specials:
        raise fixed.refusal("A clock word the code could not replace")
    return Prepared(sql, tuple(name for *_, name in pieces))
