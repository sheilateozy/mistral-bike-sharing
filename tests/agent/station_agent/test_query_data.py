"""The agent's queries on a real Postgres: "now" is the run's clock, whatever the real time is."""

import datetime

import pytest

from velib.agent.station_agent.tools import check_sql, query_data, run_sql

# A run time well in the past, so the real clock can't pass for it.
CLOCK = datetime.datetime(2026, 11, 28, 0, 30, tzinfo=datetime.UTC)
MOMENT = "2026-11-28 00:30 UTC = 01:30 on Sat 28 Nov in Paris"


@pytest.fixture
def clocked(runner: run_sql.QueryRunner) -> query_data.ClockedQueries:
    """The agent's queries for a run whose clock is 28 November, 00:30 UTC."""
    return query_data.ClockedQueries(runner, CLOCK)


async def ask(clocked: query_data.ClockedQueries, query: str) -> list:
    """The one row `query` gives when the agent asks it."""
    (row,) = (await clocked.run(clocked.prepare(query))).rows
    return row


@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ("now()", MOMENT),
        ("pg_catalog.now()", MOMENT),
        ("transaction_timestamp()", MOMENT),
        ("statement_timestamp()", MOMENT),
        ("clock_timestamp()", MOMENT),
        ("current_timestamp", MOMENT),
        ("current_timestamp(0)", MOMENT),
        ("current_date", "2026-11-28"),
        ("localtimestamp", "2026-11-28T00:30:00"),
        ("localtimestamp(3)", "2026-11-28T00:30:00"),
        ("timeofday()", "Sat Nov 28 00:30:00.000000 2026 UTC"),
        ("'now'::timestamptz", MOMENT),
        ("timestamptz 'now'", MOMENT),
        ("'now'::timestamp", "2026-11-28T00:30:00"),
        ("'now'::date", "2026-11-28"),
        ("'today'::date", "2026-11-28"),
        ("timestamp 'today'", "2026-11-28T00:00:00"),
        ("'today'::timestamptz", "2026-11-28 00:00 UTC = 01:00 on Sat 28 Nov in Paris"),
        ("cast('tomorrow' as date)", "2026-11-29"),
        ("'yesterday'::date", "2026-11-27"),
        ("'yesterday'::timestamptz", "2026-11-27 00:00 UTC = 01:00 on Fri 27 Nov in Paris"),
        ("extract(epoch from now())::bigint", 1795825800),
        ("(now() - interval '1 day')::date", "2026-11-27"),
        ("date_trunc('hour', now())", "2026-11-28 00:00 UTC = 01:00 on Sat 28 Nov in Paris"),
        ("now() at time zone 'Europe/Paris'", "2026-11-28T01:30:00"),
        # The hour in Paris, the way the refusal of a bare time of day tells the model to ask.
        ("extract(hour from now() at time zone 'Europe/Paris')::int", 1),
        ("age(now(), timestamptz '2026-11-27 00:30+00')::text", "1 day"),
    ],
)
async def test_every_way_of_asking_the_time_gives_the_runs_clock(
    clocked: query_data.ClockedQueries, asked: str, answer: object
) -> None:
    assert await ask(clocked, f"select {asked}") == [answer]


async def test_rows_are_filtered_by_the_runs_clock_not_the_real_one(
    clocked: query_data.ClockedQueries,
) -> None:
    # The scratch rides are from 25 to 27 November: all before the run, all before today.
    before_run = await ask(clocked, "select count(*) from rides where day < current_date - 1")
    assert before_run == [2]


async def test_a_word_inside_a_text_and_a_column_named_now_are_left_alone(
    clocked: query_data.ClockedQueries,
) -> None:
    query = "select note <> 'now and then'::text as now, note from rides where note like '%full%' limit 1"
    prepared = clocked.prepare(query)
    assert prepared.sql == query
    assert (await clocked.run(prepared)).rows == [[True, "50% full"]]


@pytest.mark.parametrize(
    "query",
    [
        "select 1; delete from rides",
        "delete from rides",
        "select lo_create(0)::text || now()::text; select 2",
        "alter role current_user set default_transaction_read_only = off",
        "set transaction read write",
        "reset all",
        "commit; begin; delete from rides",
    ],
)
async def test_what_is_not_one_select_never_reaches_the_database(
    clocked: query_data.ClockedQueries, query: str
) -> None:
    with pytest.raises(check_sql.Refused, match="one SELECT"):
        clocked.prepare(query)


@pytest.mark.parametrize("query", ["select lo_create(0)", "select lo_from_bytea(0, 'x')"])
async def test_a_select_that_would_write_is_still_refused_by_the_database(
    clocked: query_data.ClockedQueries, query: str
) -> None:
    with pytest.raises(run_sql.QueryFailed, match="read-only transaction"):
        await clocked.run(clocked.prepare(query))


def test_the_model_is_told_which_words_were_replaced(clocked: query_data.ClockedQueries) -> None:
    prepared = clocked.prepare("select count(*) from rides where day < current_date")
    assert clocked.about(prepared) == {
        "note": (
            "now() and current_date give the time now, 2026-11-28 00:30:00+00. "
            "Your query ran with current_date written as that time, as query_as_run shows."
        ),
        "query_as_run": "select count(*) from rides where day < ('2026-11-28'::date)",
    }


def test_nothing_is_said_about_a_query_that_ran_as_written(
    clocked: query_data.ClockedQueries,
) -> None:
    assert clocked.about(clocked.prepare("select 1")) == {}


def test_a_clock_with_no_time_zone_is_refused(runner: run_sql.QueryRunner) -> None:
    with pytest.raises(ValueError, match="time zone"):
        query_data.ClockedQueries(runner, datetime.datetime(2026, 11, 28, 0, 30))  # noqa: DTZ001 - the test needs a time with no zone


@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        # A precision rounds the run's clock as it would round the real one.
        (
            "current_timestamp",
            "2026-11-28 00:30:05.678912 UTC = 01:30:05.678912 on Sat 28 Nov in Paris",
        ),
        ("current_timestamp(0)", "2026-11-28 00:30:06 UTC = 01:30:06 on Sat 28 Nov in Paris"),
        (
            "current_timestamp(2)",
            "2026-11-28 00:30:05.680000 UTC = 01:30:05.680000 on Sat 28 Nov in Paris",
        ),
        ("localtimestamp(1)", "2026-11-28T00:30:05.700000"),
        (
            "'now'::timestamptz",
            "2026-11-28 00:30:05.678912 UTC = 01:30:05.678912 on Sat 28 Nov in Paris",
        ),
    ],
)
async def test_a_clock_with_a_fraction_of_a_second_keeps_it_or_rounds_it_as_asked(
    runner: run_sql.QueryRunner, asked: str, answer: str
) -> None:
    exact = query_data.ClockedQueries(runner, CLOCK.replace(second=5, microsecond=678_912))
    assert await ask(exact, f"select {asked}") == [answer]


@pytest.mark.parametrize(
    "query",
    [
        # The allowed shapes keep a text a text: next to a date column the database
        # refuses the comparison, it does not read the word as today.
        "select count(*) from rides where day = '_today'::text",
        "select count(*) from rides where day in ('!today'::varchar, 'now.'::text)",
        "select count(*) from rides where day like '%today%'",
        "select count(*) from rides where day ~ 'today|now'",
    ],
)
async def test_an_allowed_text_shape_is_never_read_as_a_time_by_the_database(
    clocked: query_data.ClockedQueries, query: str
) -> None:
    prepared = clocked.prepare(query)
    assert prepared.sql == query
    with pytest.raises(run_sql.QueryFailed, match="operator does not exist"):
        await clocked.run(prepared)


async def test_the_run_time_as_the_brief_writes_it_can_take_an_interval(
    clocked: query_data.ClockedQueries,
) -> None:
    # An untyped '2026-11-28 00:30+00' - interval '48 hours' fails: the database reads
    # the text as an interval. The brief gives the typed form, and now() is typed too.
    typed = "select timestamptz '2026-11-28 00:30+00' - interval '48 hours', now() - interval '48 hours'"
    assert await ask(clocked, typed) == [
        "2026-11-26 00:30 UTC = 01:30 on Thu 26 Nov in Paris",
        "2026-11-26 00:30 UTC = 01:30 on Thu 26 Nov in Paris",
    ]
    with pytest.raises(run_sql.QueryFailed, match="interval"):
        await ask(clocked, "select '2026-11-28 00:30+00' - interval '48 hours'")


async def test_an_answer_at_the_row_cap_comes_back_whole_and_in_order(
    clocked: query_data.ClockedQueries,
) -> None:
    asked = clocked.prepare("select n from generate_series(1, 1000) as n order by n desc")
    answer = await clocked.run(asked)
    assert answer.rows == [[n] for n in range(1000, 0, -1)]


async def test_an_answer_past_the_row_cap_is_refused_before_it_is_read_whole(
    clocked: query_data.ClockedQueries,
) -> None:
    # 5 billion rows: reading them all would hit the time limit, and the error would say so.
    asked = clocked.prepare(
        "select n from generate_series(1, 100000) as n cross join generate_series(1, 50000) as m"
    )
    with pytest.raises(run_sql.QueryFailed, match="more than 1,000 rows, so none are shown"):
        await clocked.run(asked)


@pytest.mark.parametrize(
    "query",
    [
        "select 1 as a, 2 as a",
        "select 1 as a, 2 as a;",
        "select 1 as a, 2 as a ; -- done;",
        "select 1 as a, 2 as a -- no line break after this",
        "with one as (select 1 as a) select a, 2 as a from one",
        "(select 1 as a, 2 as a) union all (select 1, 2) limit 1",
        "values (1, 2)",
    ],
)
async def test_the_row_cap_changes_no_shape_of_select(
    clocked: query_data.ClockedQueries, query: str
) -> None:
    assert await ask(clocked, query) == [1, 2]


async def test_an_answer_with_no_rows_still_names_its_columns(
    clocked: query_data.ClockedQueries,
) -> None:
    answer = await clocked.run(clocked.prepare("select day, pickups from rides where false"))
    assert (answer.columns, answer.rows) == (["day", "pickups"], [])
