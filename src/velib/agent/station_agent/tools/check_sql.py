"""The agent's SQL before it runs: one SELECT only, and "now" always means the run's clock.

`prepare` reads the query with PostgreSQL's own parser (pglast carries the
parser of PostgreSQL 17). It does two things.

It refuses anything that is not one SELECT statement. The database refuses a
write too, inside its read-only transaction; this refusal comes first and gives
the agent a clearer error.

It replaces every way of asking for the current time with the run's clock, so a
query gives the same answer live and when a past night is replayed. Only the
clock words change: the rest of the query runs exactly as the agent wrote it. A
way to the real time that can't be replaced safely is refused, with the run
time to write in its place.

The rule for quoted texts is one allow-list. PostgreSQL reads four words inside a
text as the current time: 'now', 'today', 'tomorrow' and 'yesterday' (its other
special inputs, 'epoch', 'infinity', '-infinity' and 'allballs', are fixed
values and are left alone). A text that holds one of the four, next to anything
that is not a letter, is refused unless it has one of three shapes:

1. It is exactly the word, cast straight to `timestamptz`, `timestamp` or
   `date`. It is replaced by the run's clock.
2. It is the pattern of LIKE, ILIKE, SIMILAR TO or a regular expression (`~`),
   and more than the word itself. A pattern is always read as text.
3. It is more than the word itself and cast straight to a text type, as one
   side of a comparison (`=`, `<`, IN, BETWEEN and the like). A comparison
   gives only true or false, so the text can't become a time later.

Nothing guesses what a text "looks like": a shape the parser doesn't show
exactly is refused, and the refusal tells the agent what to write.

A time of day with no date is refused altogether: CURRENT_TIME, LOCALTIME, and
the types `time` and `timetz` wherever they are named. With a named zone such a
value takes its summer or winter offset from the real date, and the tables have
no column of these types, so nothing is lost. The refusal points to the hour
columns and to `extract(hour from ... AT TIME ZONE ...)` on a full moment.

Known limits of that refusal, found in review and left as they are: the
internal array type names `_time` and `_timetz`, and the input functions
`time_in` and `timetz_in`, still give a time of day. Nobody writes these by
accident.

It refuses every function that changes a setting (`set_config`) or runs SQL
written inside a text (`query_to_xml` and its kin, `ts_rewrite`, `ts_stat`),
whatever schema is in front, and any function named with a database in front
(`db.pg_catalog.now()`), which every other check here would misread. The names
are also refused anywhere in the plain text, as a check apart from the tree. A
setting holds the run's clock, which the views of schema `asof` cut their rows
at: this gate is the guard that keeps the agent from moving it. The runner's
read-back of the clock catches only a query that leaves it moved; a query that
moves it and sets it back, or that fails with row values in its error, is
stopped here or not at all.

The gate reads function names only where the tree shows a function call, so a
one-argument function called in field form, `(x).f`, which PostgreSQL reads as
`f(x)`, is caught by the plain-text word checks alone. A name spelled with a U&
escape (`U&"ts\005fstat"`) would hide from those too, and through `ts_stat` such
a query once ran SQL written inside a text that moved the clock and read later
rows (`test_a_field_form_function_with_an_escaped_name_can_t_read_past_the_clock`
in tests/database/test_asof.py). Every U&-escaped name is now refused. Known limits left:
an unescaped field-form call of a name no word check lists, such as `(ts).age`,
still reaches the real time; a replay's search path shows the schema's name; a
cast to a relation's row type (`null::asof.needs`) shows its column names;
`('to' || 'day')::date`, a clock word built from pieces, reads the real date; and
the input, output, send and receive functions of the catalog types (`regclassin`,
`regclassout`, `regroleout`, `regnamespaceout`, `regtypein` and their kin, called
directly or in field form) look up an object's oid from its name or its name from an
oid, so they can list the names of relations, roles, schemas and functions. They show
names and oids only: no rows past the cut, no rows the login has no right to, no run
kind or label, no view body and no setting. This family is a known limit, so the gate
refuses only the type names themselves. The
second guard for all of these is the eval judge, which reads every query.

It reads only the table map. A query may name only relations of the schemas its
runner is fenced to that the runner's login may read (an allow-list, checked in
`ClockedQueries.run` against `QueryRunner.readable`). Before that, this gate
refuses the system catalog and information_schema, qualified or bare, anywhere
in the query; functions that read a setting (`current_setting`), a view body
(the `pg_get_*def` family and every other `pg_*` function), the login's rights
(`has_*_privilege`) or a catalog note; casts to the catalog's name types such as
`regclass`; and the names of the login, the database and the server. Their
answers would show the clock the asof views cut at, the live/replay pick, or
names that differ between runs. The refusal the agent reads says only that a query
may read the tables in its table map (`NOT_IN_MAP`), never why.

What this guard is: the correctness guard for "what time is it" in the agent's
SQL, so every query of a run agrees on one clock. What it is not: the data
cutoff for a replayed night. It does not hide the present. A text built while
the query runs, such as `('to' || 'day')::date`, still reads the real date, and
so do the newest rows of a live table. Keeping a replayed night from seeing
later rows is the job of the views of schema `asof` and the replay login, which
reads those views and nothing else.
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

from velib.agent.station_agent.tools.run_sql import QueryFailed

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
# Functions that change a setting, or run SQL that is written inside a text, where this
# gate can't read it. A setting holds the run's clock (`velib.as_of`), which the views
# of schema `asof` cut their rows at, and the query's limits. PostgreSQL 17, sections
# 9.28.1 (set_config), 9.15.4 (query_to_xml and its kin) and 12.4.4 (ts_rewrite, ts_stat).
_SETTING_OR_SQL_FUNCTIONS: Final = frozenset(
    {
        "set_config",
        "query_to_xml",
        "query_to_xmlschema",
        "query_to_xml_and_xmlschema",
        "ts_rewrite",
        "ts_stat",
    }
)
_SETTING_OR_SQL_REFUSAL: Final = "{name}() isn't available in query_data. Write the SELECT itself."
# One of those names as a whole word: no letter, digit, `_` or `$` on either side.
_SETTING_OR_SQL_WORD: Final = re.compile(
    r"(?<![a-z0-9_$])(?:"
    + "|".join(sorted(_SETTING_OR_SQL_FUNCTIONS, key=len, reverse=True))
    + r")(?![a-z0-9_$])"
)
_Op = pglast.enums.SQLValueFunctionOp
_REFUSED_RELATIONS: Final = frozenset({"pg_cursors", "pg_prepared_statements", "pg_prepared_xacts"})
# Outside the table map. A query may read only relations of the schemas its runner is
# fenced to (`QueryRunner.readable` holds that list, checked in `ClockedQueries.run`).
# Here, before any database is asked, the gate refuses what is never on such a list:
# the system catalog and information_schema, whose view bodies and column lists would
# show the clock setting the asof views cut at and the live/replay pick; functions that
# read a setting, a view body, the login's rights or a catalog note; and the names of
# the login, the database and the server, which differ between runs. The refusal says
# only that the query may read its table map's tables, never why.
NOT_IN_MAP: Final = (
    "{what} isn't available in query_data. A query may only read the tables its description lists."
)
_CATALOG_SCHEMAS: Final = frozenset({"pg_catalog", "information_schema", "pg_toast"})
# Every relation of the system catalog is named pg_...; a bare one is found there first,
# whatever the search path says.
_CATALOG_PREFIX: Final = "pg_"
_HIDDEN_FUNCTIONS: Final = frozenset(
    {
        "current_setting",
        "current_database",
        "current_catalog",
        "current_schema",
        "current_schemas",
        "current_user",
        "current_role",
        "session_user",
        "user",
        "version",
        "inet_server_addr",
        "inet_server_port",
        "inet_client_addr",
        "inet_client_port",
        "obj_description",
        "col_description",
        "shobj_description",
        "row_security_active",
        "format_type",
        "getpgusername",
        "system_user",
    }
)
# The XML functions read a relation, a schema, a cursor or the whole database named in a
# text, which neither this gate nor the allow-list sees (PostgreSQL 17, section 9.15.4).
_HIDDEN_PREFIXES: Final = (
    "pg_",
    "has_",
    "to_reg",
    "txid_",
    "xid",
    "aclexplode",
    "acldefault",
    "table_to_xml",
    "schema_to_xml",
    "database_to_xml",
    "cursor_to_xml",
)
# The keywords the parser turns into the login's, the schema's or the database's name.
_HIDDEN_KEYWORDS: Final = frozenset(
    {
        _Op.SVFOP_CURRENT_ROLE,
        _Op.SVFOP_CURRENT_USER,
        _Op.SVFOP_USER,
        _Op.SVFOP_SESSION_USER,
        _Op.SVFOP_CURRENT_CATALOG,
        _Op.SVFOP_CURRENT_SCHEMA,
    }
)
# Types whose input looks a name up in the catalog ('needs'::regclass).
_CATALOG_TYPES: Final = frozenset(
    {
        "regclass",
        "regtype",
        "regproc",
        "regprocedure",
        "regoper",
        "regoperator",
        "regnamespace",
        "regrole",
        "regconfig",
        "regdictionary",
        "regcollation",
        "oid",
    }
)
# Names in _HIDDEN_FUNCTIONS that take no argument (or are keywords): a field-form call,
# `(x).f`, passes one, so they can't be reached that way, and as plain words they are
# too common (`user`, `version`) to refuse in the text.
_NO_ARGUMENT: Final = frozenset(
    {
        "current_database",
        "current_catalog",
        "current_schema",
        "current_user",
        "current_role",
        "session_user",
        "user",
        "version",
        "inet_server_addr",
        "inet_server_port",
        "inet_client_addr",
        "inet_client_port",
        "getpgusername",
        "system_user",
    }
)
# The same names as whole words in the plain text, a check apart from the tree: it
# catches a field-form call, `('x'::text).current_setting`, which PostgreSQL runs as
# current_setting('x') but the tree shows as a column. Built from the lists above, so
# the two checks refuse one family. No table or column of the maps has such a name; a
# column alias or a quoted text holding one is refused too, which costs nothing real.
_HIDDEN_WORD: Final = re.compile(
    r"(?<![a-z0-9_$])(information_schema|"
    + "|".join(sorted(_HIDDEN_FUNCTIONS - _NO_ARGUMENT))
    + "|"
    # Not oid: oid(x) only turns a number into an oid, and the word is a common column.
    + "|".join(sorted(_CATALOG_TYPES - {"oid"}))
    + "|"
    + "|".join(f"{prefix}[a-z0-9_]*" for prefix in _HIDDEN_PREFIXES)
    # Not the schema name itself: pg_catalog.now() is a clock word replaced above, and a
    # relation of pg_catalog is refused by the tree check wherever it is named.
    + r")(?![a-z0-9_$])(?<!(?<![a-z0-9_$])pg_catalog)"
)
_STATISTICS_PREFIX: Final = "pg_stat"
# The text inputs PostgreSQL reads as the current time (table 8.13 of its manual, and
# `datetktbl` in its datetime.c), as days from today. Its other special inputs, 'epoch',
# 'infinity', '-infinity' and 'allballs', are fixed values and are left alone.
_SPECIAL_DAYS: Final = {"today": 0, "tomorrow": 1, "yesterday": -1}
_SPECIAL_NOW: Final = "now"
# PostgreSQL reads a date word by word, a word being a run of letters, and skips the
# punctuation between words. So '_now', 'now!' and 'now5' all hold the word "now".
_SPECIAL_WORD: Final = re.compile(
    r"(?<![A-Za-z])(now|today|tomorrow|yesterday)(?![A-Za-z])", re.IGNORECASE
)
_TIME_TYPES: Final = frozenset({"timestamptz", "timestamp", "date"})
# The two types that hold a time of day with no date. With a named zone, such a value
# takes its summer or winter offset from the real date, so both are refused everywhere.
_TIME_OF_DAY_TYPES: Final = frozenset({"time", "timetz"})
_TIME_OF_DAY_FUNCTIONS: Final = frozenset({"time", "timetz", "make_time"})
# A cast to one of these keeps a text a text, so the words in it are only words.
_TEXT_TYPES: Final = frozenset({"text", "varchar", "bpchar", "char", "name"})
_Kind = pglast.enums.A_Expr_Kind
# Operators whose right side is a pattern, which is always read as text.
_PATTERN_KINDS: Final = frozenset({_Kind.AEXPR_LIKE, _Kind.AEXPR_ILIKE, _Kind.AEXPR_SIMILAR})
_REGEX_OPERATORS: Final = frozenset({"~", "~*", "!~", "!~*"})
# Operators that compare two values and give only true or false.
_COMPARISONS: Final = frozenset({"=", "<>", "<", ">", "<=", ">="})
_COMPARING_KINDS: Final = frozenset(
    {
        _Kind.AEXPR_IN,
        _Kind.AEXPR_BETWEEN,
        _Kind.AEXPR_NOT_BETWEEN,
        _Kind.AEXPR_BETWEEN_SYM,
        _Kind.AEXPR_NOT_BETWEEN_SYM,
        _Kind.AEXPR_DISTINCT,
        _Kind.AEXPR_NOT_DISTINCT,
    }
)
# What the parser wraps a pattern in when the query gives an ESCAPE, or uses SIMILAR TO.
_PATTERN_WRAPPERS: Final = frozenset({"like_escape", "similar_to_escape"})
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
_SEMICOLON: Final = "ASCII_59"
_STRING_TOKEN: Final = "SCONST"  # noqa: S105 - the parser's name for a quoted string token, not a secret
_COMMENTS: Final = frozenset({"SQL_COMMENT", "C_COMMENT"})
_ESCAPED_NAME: Final = "UIDENT"


class Refused(QueryFailed):
    """A query that will not be run; `str()` is the text to show the agent."""


@dataclasses.dataclass(frozen=True)
class Prepared:
    """A query ready to run: its SQL, and the clock words that were replaced in it."""

    sql: str
    replaced: tuple[str, ...]
    # Every relation the query names, as (schema or None, name), and its CTEs' names.
    relations: tuple[tuple[str | None, str], ...] = ()
    ctes: frozenset[str] = frozenset()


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
            case (
                _Op.SVFOP_CURRENT_TIME
                | _Op.SVFOP_CURRENT_TIME_N
                | _Op.SVFOP_LOCALTIME
                | _Op.SVFOP_LOCALTIME_N
            ):
                raise self.time_of_day_refusal()
            case _Op.SVFOP_CURRENT_TIMESTAMP | _Op.SVFOP_CURRENT_TIMESTAMP_N:
                return f"('{self.stamp}'::timestamptz{digits})"
            case _Op.SVFOP_LOCALTIMESTAMP | _Op.SVFOP_LOCALTIMESTAMP_N:
                return f"('{self._local}'::timestamp{digits})"
            case _:
                return None

    def special(self, word: str) -> str:
        """The quoted text that replaces a special input such as 'today'."""
        return f"'{self.stamp}'" if word == _SPECIAL_NOW else f"'{self.day(_SPECIAL_DAYS[word])}'"

    # The refusals below never hint that the time could be anything but the time now:
    # the agent must not be able to tell a live run from a replayed hour.

    def refusal(self, what: str) -> Refused:
        """A refusal that tells the agent what to write in place of `what`."""
        return Refused(
            f"{what} can't be used in a query here. now() and current_date give the time now, "
            f"{self.stamp}: use them, or write timestamptz '{self.stamp}' or "
            f"date '{self.day()}' in the query yourself."
        )

    def time_of_day_refusal(self) -> Refused:
        """The refusal for a time of day with no date: CURRENT_TIME, LOCALTIME, `time`, `timetz`."""
        return Refused(
            "A time of day with no date (CURRENT_TIME, LOCALTIME, or the types time and timetz) "
            "can't be used in a query here. For the hour in Paris, use the hour columns the "
            "tables have, such as paris_hour, or extract(hour from now() AT TIME ZONE "
            f"'Europe/Paris'). now() and current_date give the time now, {self.stamp}."
        )

    def text_refusal(self, text: str) -> Refused:
        """The refusal for a text that holds a clock word in a place the code can't vouch for."""
        return Refused(
            f"The text '{text}' holds a word that the database can read as a time, and it can't "
            f"be used in this place. now() and current_date give the time now, {self.stamp}. "
            f"For a time, write them, or timestamptz '{self.stamp}' or date '{self.day()}', "
            "yourself. To compare texts, "
            "use a LIKE pattern such as note LIKE '%now%', or cast the text inside the comparison, "
            "such as note = 'open now'::text. A text that is only the word itself is refused."
        )


def _text(node: object) -> str | None:
    """The value of `node` if it is a quoted text in the query."""
    if isinstance(node, pglast.ast.A_Const) and isinstance(node.val, pglast.ast.String):
        return node.val.sval
    return None


def _cast_to_text(node: object) -> pglast.ast.A_Const | None:
    """The quoted text under `node`, if `node` is that text cast straight to a text type."""
    if not isinstance(node, pglast.ast.TypeCast) or _text(node.arg) is None:
        return None
    kind = node.typeName
    if kind is None or not kind.names or kind.arrayBounds:
        return None
    # Only PostgreSQL's own text types: a type named "text" in another schema could be anything.
    names = [name.sval for name in kind.names]
    built_in = len(names) == 1 or names[:-1] == ["pg_catalog"]
    return node.arg if built_in and names[-1] in _TEXT_TYPES else None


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


def _hidden(name: str) -> bool:
    """Whether a function of this name reads something outside the table map.

    A function named after a catalog type, regclass('needs'), looks the name up
    like the cast 'needs'::regclass does.
    """
    lowered = name.lower()
    return (
        lowered in _HIDDEN_FUNCTIONS
        or lowered in _CATALOG_TYPES
        or lowered.startswith(_HIDDEN_PREFIXES)
    )


class _Finder(pglast.visitors.Visitor):
    """Walks one statement and notes every use of the clock, refusing what can't be replaced."""

    def __init__(self, clock: _Clock) -> None:
        super().__init__()
        self._clock = clock
        # Where a clock word starts in the query, with its replacement and its name.
        self.at: dict[int, tuple[str, str]] = {}
        # Every text that holds a clock word, by the identity of its node.
        self.held: dict[int, str] = {}
        # Those that are exactly a clock word under a cast to a date or time type.
        self.cast_specials: set[int] = set()
        # Those that are a pattern, or a longer text cast to text inside a comparison.
        self.allowed: set[int] = set()
        # Every relation named, as (schema or None, name), and every CTE's name.
        self.relations: list[tuple[str | None, str]] = []
        self.ctes: set[str] = set()

    def _note(self, location: int | None, replacement: str, name: str) -> None:
        """Remember a clock word to replace; one the parser gave no place for is refused."""
        if location is None or location < 0:
            raise self._clock.refusal("A clock word in this place")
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
        parts = [part.sval for part in node.funcname or ()]
        if len(parts) > 2:
            # PostgreSQL accepts the current database's name in front of the schema, and
            # every check below reads a name of one or two parts.
            raise Refused(
                f"The function name {'.'.join(parts)} has a database in front, which is "
                "refused. Write it with no database name, such as now()."
            )
        if parts and parts[-1] in _SETTING_OR_SQL_FUNCTIONS:
            # Whatever schema is in front: none but pg_catalog holds them today.
            raise Refused(_SETTING_OR_SQL_REFUSAL.format(name=parts[-1]))
        name = _built_in(node.funcname)
        if (
            parts
            and _hidden(parts[-1])
            and not (
                name is not None
                and (name in _REFUSED_FUNCTIONS or name.startswith(_STATISTICS_PREFIX))
            )
        ):
            # Whatever schema is in front. The real-time ones above keep their own refusal.
            raise Refused(NOT_IN_MAP.format(what=f"{parts[-1]}()"))
        if name is None:
            return
        if name in _TIME_OF_DAY_FUNCTIONS:
            raise self._clock.time_of_day_refusal()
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
        if node.op in _HIDDEN_KEYWORDS:
            raise Refused(NOT_IN_MAP.format(what=node.op.name.removeprefix("SVFOP_")))
        replacement = None if node.op is None else self._clock.keyword(node.op, node.typmod)
        if replacement is not None:
            self._note(node.location, replacement, "")

    def visit_TypeName(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.TypeName
    ) -> None:
        """Refuse the time-of-day types wherever one is named: a cast, a literal, a column list."""
        del ancestors
        if node.names and node.names[-1].sval in _TIME_OF_DAY_TYPES:
            raise self._clock.time_of_day_refusal()
        # An array type's name is the element type's with a _ in front: _regclass.
        if node.names and node.names[-1].sval.lstrip("_") in _CATALOG_TYPES:
            raise Refused(NOT_IN_MAP.format(what=f"The type {node.names[-1].sval}"))

    def visit_RangeVar(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.RangeVar
    ) -> None:
        """Refuse the server's statistics views, whose columns hold the real time."""
        del ancestors
        name = node.relname or ""
        if name.startswith(_STATISTICS_PREFIX) or name in _REFUSED_RELATIONS:
            raise self._clock.refusal(f"The view {node.relname}")
        schema = node.schemaname
        if (
            node.catalogname is not None
            or (schema is not None and schema.lower() in _CATALOG_SCHEMAS)
            or (schema is None and name.lower().startswith(_CATALOG_PREFIX))
        ):
            raise Refused(NOT_IN_MAP.format(what=name))
        self.relations.append((schema, name))

    def visit_CommonTableExpr(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.CommonTableExpr
    ) -> None:
        """Note a CTE's name: a bare name that matches one reads the CTE, not a table."""
        del ancestors
        if node.ctename:
            self.ctes.add(node.ctename)

    def visit_TypeCast(
        self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.TypeCast
    ) -> None:
        """Note a clock word such as 'today' cast to a date or time type."""
        del ancestors
        text = node.arg
        if not (isinstance(text, pglast.ast.A_Const) and isinstance(text.val, pglast.ast.String)):
            return
        kind = node.typeName
        name = kind.names[-1].sval if kind is not None and kind.names else None
        if _special(text.val.sval) is not None and name in _TIME_TYPES:
            self.cast_specials.add(id(text))

    def visit_A_Expr(self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.A_Expr) -> None:
        """Allow a text that is a pattern, or is cast to text, where two values are compared.

        A comparison gives only true or false, so a text in it can't become a time
        later. The right side of LIKE, ILIKE, SIMILAR TO and of a regular expression
        is always read as text.
        """
        del ancestors
        operator = node.name[0].sval if node.name and len(node.name) == 1 else None
        plain = node.kind == _Kind.AEXPR_OP and node.lexpr is not None
        matching = node.kind in _PATTERN_KINDS or (plain and operator in _REGEX_OPERATORS)
        comparing = node.kind in _COMPARING_KINDS or (plain and operator in _COMPARISONS)
        if not (matching or comparing):
            return
        right = node.rexpr
        if isinstance(right, pglast.ast.FuncCall) and right.args:
            # LIKE with ESCAPE, and SIMILAR TO: the pattern is the first argument.
            wrapped = matching and _built_in(right.funcname) in _PATTERN_WRAPPERS
            right = right.args[0] if wrapped else None
        sides = (node.lexpr, *(right if isinstance(right, tuple) else (right,)))
        for side in sides:
            text = _cast_to_text(side)
            if text is not None:
                self.allowed.add(id(text))
        if matching and _text(right) is not None:
            self.allowed.add(id(right))

    def visit_A_Const(self, ancestors: pglast.visitors.Ancestor, node: pglast.ast.A_Const) -> None:
        """Note every special text, cast or not."""
        del ancestors
        if isinstance(node.val, pglast.ast.String) and _SPECIAL_WORD.search(node.val.sval):
            self.held[id(node)] = node.val.sval

    def refuse_unvouched_texts(self) -> None:
        """Refuse a text that holds a clock word unless it has one of the three allowed shapes."""
        for text, value in self.held.items():
            exact = _special(value) is not None
            if not (text in self.cast_specials if exact else text in self.allowed):
                raise self._clock.text_refusal(value)


def _find(query: str, clock: _Clock) -> _Finder:
    """Parse `query` and find its clock words; raises `Refused` if it must not run."""
    if "\x00" in query:
        # The parser stops reading at a NUL, so what follows it would go unchecked.
        raise Refused("The query could not be read: it holds a NUL character.")
    # A second check, on the plain text and apart from the tree below: a form of name the
    # tree walk misses (as a database name in front once was) still can't get through.
    # It matches whole words only, so a longer name the agent makes up (`counts_stats`) passes.
    # No table or column here has one of these names, so nothing real is lost.
    found = _SETTING_OR_SQL_WORD.search(query.lower())
    if found:
        raise Refused(_SETTING_OR_SQL_REFUSAL.format(name=found.group()))
    # A name written with a Unicode escape, U&"ts\005fstat", is one no word check here can
    # read; in field form, (x).name, the tree doesn't show it as a function either. So
    # every such name is refused: the maps never need one.
    if any(token.name == _ESCAPED_NAME for token in pglast.parser.scan(query)):
        raise Refused(NOT_IN_MAP.format(what="U&"))
    try:
        statements = pglast.parse_sql(query)
    except pglast.parser.ParseError as error:
        raise Refused(f"The query could not be read: {error}.") from error
    if len(statements) != 1 or not isinstance(statements[0].stmt, pglast.ast.SelectStmt):
        raise Refused(ONE_SELECT)
    finder = _Finder(clock)
    finder(statements[0])
    finder.refuse_unvouched_texts()
    hidden = _HIDDEN_WORD.search(query.lower())
    if hidden:
        raise Refused(NOT_IN_MAP.format(what=hidden.group()))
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
            raise clock.refusal("A clock word in this place")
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
    raise clock.refusal("A clock word in this place")


def at_most(sql: str, rows: int) -> str:
    """The checked SELECT `sql`, cut by the database after `rows` rows.

    `prepare` has proved that `sql` is one whole SELECT, so it can't close the
    bracket around it early. The line break ends a comment on its last line.
    """
    tokens = [token for token in pglast.parser.scan(sql) if token.name not in _COMMENTS]
    while tokens and tokens[-1].name == _SEMICOLON:
        sql = sql[: tokens.pop().start]
    return f"SELECT * FROM (\n{sql}\n) AS answer LIMIT {rows:d}"  # noqa: S608, SQL001 - the agent's own query, after the gate above


def stamp(clock: datetime.datetime) -> str:
    """`clock` as every text here writes it: UTC, the way PostgreSQL prints a `timestamptz`."""
    return _Clock(clock.astimezone(datetime.UTC)).stamp


def prepare(query: str, clock: datetime.datetime) -> Prepared:
    """`query` as it may run at `clock`, the one moment the whole run calls "now".

    Raises `Refused`, with a text for the agent, if the query is not one SELECT or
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
        # The agent wrote this text. Whatever the parser makes of it, the answer is a
        # refusal, never a crashed run.
        raise Refused(f"The query could not be read ({type(error).__name__}).") from error


def _prepare(query: str, fixed: _Clock) -> Prepared:
    """The work of `prepare`, for a clock already in UTC."""
    finder = _find(query, fixed)
    named = {"relations": tuple(finder.relations), "ctes": frozenset(finder.ctes)}
    pieces = _splices(query, finder, fixed)
    if not pieces:
        return Prepared(query, (), **named)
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
        raise fixed.refusal("A clock word in this place")
    return Prepared(sql, tuple(name for *_, name in pieces), **named)
