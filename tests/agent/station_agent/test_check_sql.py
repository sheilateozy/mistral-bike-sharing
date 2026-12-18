"""The agent's SQL before it runs: one SELECT only, and "now" always means the run's clock."""

import datetime

import pytest

from velib.agent.station_agent.tools import check_sql, run_sql

CLOCK = datetime.datetime(2026, 12, 12, 0, 30, tzinfo=datetime.UTC)
NOW = "('2026-12-12 00:30:00+00'::timestamptz)"


def fixed(query: str) -> str:
    """The query as it would run."""
    return check_sql.prepare(query, CLOCK).sql


@pytest.mark.parametrize(
    "query",
    [
        "select day, pickups from rides where station_id = 7 order by day limit 5",
        "SELECT  count(*)\n  FROM rides -- how many?\n  WHERE note LIKE '%now%' LIMIT 1",
        "select note = 'now and then'::text as same, note <> 'today''s plan'::text from rides",
        "with late as (select * from rides where day > date '2026-11-25') select * from late",
        "select note as now, pickups as today from rides limit 1",
        # A function of the project's own that happens to share a clock word's name.
        "select reports.now(), reports.age(day) from rides limit 1",
        'select \'é\', "now" from (select 1 as "now") t',
    ],
)
def test_a_query_that_does_not_ask_the_time_runs_exactly_as_written(query: str) -> None:
    prepared = check_sql.prepare(query, CLOCK)
    assert prepared.sql == query
    assert prepared.replaced == ()


@pytest.mark.parametrize(
    ("written", "run"),
    [
        ("select now()", f"select {NOW}"),
        ("select NOW ( )", f"select {NOW}"),
        ("select now /* when? */ ()", f"select {NOW}"),
        (
            "select current_timestamp /* p */ (3)",
            "select ('2026-12-12 00:30:00+00'::timestamptz(3))",
        ),
        ("select pg_catalog.now()", f"select {NOW}"),
        ("select transaction_timestamp()", f"select {NOW}"),
        ("select statement_timestamp()", f"select {NOW}"),
        ("select clock_timestamp()", f"select {NOW}"),
        ("select current_timestamp", f"select {NOW}"),
        ("select CURRENT_TIMESTAMP(3)", "select ('2026-12-12 00:30:00+00'::timestamptz(3))"),
        ("select current_date", "select ('2026-12-12'::date)"),
        ("select localtimestamp", "select ('2026-12-12 00:30:00'::timestamp)"),
        ("select localtimestamp(2)", "select ('2026-12-12 00:30:00'::timestamp(2))"),
        ("select timeofday()", "select ('Sat Dec 12 00:30:00.000000 2026 UTC'::text)"),
        ("select 'now'::timestamptz", "select '2026-12-12 00:30:00+00'::timestamptz"),
        ("select timestamp 'today'", "select timestamp '2026-12-12'"),
        ("select cast('tomorrow' as date)", "select cast('2026-12-13' as date)"),
        ("select ' Yesterday '::date", "select '2026-12-11'::date"),
        ("select E'now'::timestamptz", "select '2026-12-12 00:30:00+00'::timestamptz"),
        ("select $$today$$::date", "select '2026-12-12'::date"),
    ],
)
def test_every_way_of_asking_the_time_becomes_the_runs_clock(written: str, run: str) -> None:
    assert fixed(written) == run


def test_the_rest_of_the_query_is_left_as_written_around_a_replacement() -> None:
    written = (
        "select é.day, now() - interval '1 day' as since -- né\n"
        "from rides é where é.day < current_date and note <> 'now and then'::text limit 3"
    )
    assert fixed(written) == (
        f"select é.day, {NOW} - interval '1 day' as since -- né\n"
        "from rides é where é.day < ('2026-12-12'::date) and note <> 'now and then'::text limit 3"
    )


def test_a_replacement_is_named_so_the_model_can_be_told() -> None:
    prepared = check_sql.prepare("select now(), current_date, 'today'::date", CLOCK)
    assert prepared.replaced == ("now()", "current_date", "'today'")


def test_a_clock_with_microseconds_keeps_them() -> None:
    clock = CLOCK.replace(microsecond=250_000)
    assert check_sql.prepare("select now()", clock).sql == (
        "select ('2026-12-12 00:30:00.250000+00'::timestamptz)"
    )


def test_a_clock_in_another_zone_is_written_in_utc() -> None:
    paris = datetime.timezone(datetime.timedelta(hours=1))
    clock = datetime.datetime(2026, 12, 12, 0, 30, tzinfo=paris)
    assert check_sql.prepare("select now(), current_date", clock).sql == (
        "select ('2026-12-11 23:30:00+00'::timestamptz), ('2026-12-11'::date)"
    )


def test_a_clock_with_no_time_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="time zone"):
        check_sql.prepare("select 1", datetime.datetime(2026, 12, 12, 0, 30))  # noqa: DTZ001 - the test needs a time with no zone


@pytest.mark.parametrize(
    "query",
    [
        # A clock word the code can't safely replace is refused, never let through.
        "select * from rides where day >= 'yesterday'",
        "select date('today')",
        "select 'today 10:00'::timestamp",
        "select 'now'::text::date",
        "select '{now}'::timestamptz[]",
        "select 'no'\n'w'::date",
        "select age(day) from rides",
        "select pg_postmaster_start_time()",
        "select pg_conf_load_time()",
        "select max(query_start) from pg_stat_activity",
        "select max(query_start) from pg_catalog.pg_stat_activity",
        "select pg_stat_get_db_stat_reset_time(1)",
        "select now(1)",
        "select now(*)",
        "select now() over ()",
        "select * from pg_cursors",
        "select * from pg_prepared_statements",
        "select * from pg_prepared_xacts",
    ],
)
def test_a_way_to_the_real_time_that_cannot_be_replaced_is_refused_with_the_run_time(
    query: str,
) -> None:
    with pytest.raises(check_sql.Refused, match=r"2026-12-12 00:30:00\+00"):
        check_sql.prepare(query, CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "select age(day) from rides",  # the general refusal
        "select current_time",  # a time of day with no date
        "select * from rides where day > 'tomorrow at 8 pm Europe/Paris'",  # a text
    ],
)
def test_a_refusal_gives_the_time_now_and_never_hints_at_another_time(query: str) -> None:
    with pytest.raises(check_sql.Refused) as refused:
        check_sql.prepare(query, CLOCK)
    told = str(refused.value)
    assert "2026-12-12 00:30:00+00" in told
    for hint in ("fixed", "frozen", "replac", "run time", "replay", "real time", "real date"):
        assert hint not in told.lower()


@pytest.mark.parametrize(
    "query",
    [
        "select 1; select 2",
        "select 1; delete from rides",
        "commit; create table escaped (n int)",
        "begin; select 1",
        "insert into rides values (7, '2026-12-01', 1, 'x')",
        "update rides set pickups = 0",
        "delete from rides",
        "with gone as (delete from rides returning 1) select count(*) from gone",
        "with new as (insert into rides values (1, '2026-12-01', 1, 'x') returning 1) select 1",
        "select * into escaped from rides",
        "select * from rides for update",
        "create table made_by_the_llm (n int)",
        "drop table rides",
        "truncate rides",
        "set transaction read write",
        "set transaction_read_only = off",
        "set local statement_timeout = 0",
        "reset all",
        "alter role current_user set default_transaction_read_only = off",
        "commit",
        "begin",
        "explain analyze select 1",
        "copy rides to stdout",
        "do $$ begin perform 1; end $$",
        "call something()",
        "lock table rides",
        "notify hello",
        "",
        "   ",
        "-- only a comment",
    ],
)
def test_anything_but_one_select_is_refused_before_it_reaches_the_database(query: str) -> None:
    with pytest.raises(check_sql.Refused, match="one SELECT"):
        check_sql.prepare(query, CLOCK)


def test_sql_the_parser_cannot_read_is_refused_with_the_parsers_words() -> None:
    with pytest.raises(check_sql.Refused, match="syntax error"):
        check_sql.prepare("select from where", CLOCK)


def test_a_trailing_semicolon_is_fine() -> None:
    assert fixed("select 1;") == "select 1;"


def test_a_refusal_is_a_failed_query_the_loop_can_show_the_model() -> None:
    assert issubclass(check_sql.Refused, run_sql.QueryFailed)


@pytest.mark.parametrize(
    "query",
    [
        # The parser stops reading at a NUL, so what follows it would go unchecked.
        "select 1\x00; delete from rides",
        "select 1 -- \x00",
        # Text the parser can't take at all.
        "select '\ud800'",
        "select " + "(" * 200_000 + "1" + ")" * 200_000,
        # So long a sum that walking its tree overflows the stack.
        "select " + "+".join(["1"] * 100_000),
    ],
)
def test_text_the_parser_cannot_read_whole_is_refused_not_crashed_on(query: str) -> None:
    with pytest.raises(check_sql.Refused, match="could not be read"):
        check_sql.prepare(query, CLOCK)


def test_the_note_and_the_refusal_write_the_clock_the_same_way() -> None:
    assert check_sql.stamp(CLOCK) == "2026-12-12 00:30:00+00"


@pytest.mark.parametrize(
    "query",
    [
        # A special word inside a value of a type that holds times: a range, an array, a row.
        "select '[now,tomorrow)'::tstzrange",
        "select '{now}'::_timestamptz",
        "select '{[today,tomorrow)}'::datemultirange",
        "select '(now)'::some_row_type",
        "select '[today,tomorrow]'::daterange",
        "select '{today, yesterday}'::date[]",
        "select * from rides where during && '[yesterday,today)'",
        "select * from rides where day > 'today 10:00'",
        "select * from rides where day > 'yesterday 23:00+00'",
        "select * from rides where day > 'today 10:00 CET'",
        "select * from rides where day > 'tomorrow at 8 pm Europe/Paris'",
        "select * from rides where day > 'Yesterday T 10:00 z'",
        # The same inside JSON that a function turns into typed columns.
        """select * from jsonb_to_record('{"t":"now"}') as x(t timestamptz)""",
        """select '{"day": "Today"}'::jsonb""",
        """select * from json_populate_record(null::trip, '{"start": "tomorrow"}')""",
        # A text with words around it, cast to anything that isn't text.
        "select 'see you tomorrow'::my_domain",
    ],
)
def test_a_special_word_inside_a_longer_value_is_refused_with_the_run_time(query: str) -> None:
    with pytest.raises(check_sql.Refused, match="2026-12-12 00:30:00\\+00"):
        check_sql.prepare(query, CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "select * from rides where 'see you tomorrow'::text > note or note = 'now or never'::varchar(20)",
        "select * from rides where note ilike '%today%' or note ~ '^now'",
        "select * from rides where note = 'today: 3 bikes (now 5)'::text",
    ],
)
def test_a_special_word_in_plain_words_is_left_alone(query: str) -> None:
    prepared = check_sql.prepare(query, CLOCK)
    assert (prepared.sql, prepared.replaced) == (query, ())


# The strict rule: a text that holds one of the four words PostgreSQL reads as the
# current time is refused, unless it has one of three exact shapes.
@pytest.mark.parametrize(
    "query",
    [
        # Next to punctuation, which PostgreSQL skips when it reads a date.
        "select '_now'::timestamptz",
        "select 'now_'::timestamptz",
        "select date '_today'",
        "select '{_now}'::timestamptz[]",
        "select '[_today,_tomorrow)'::daterange",
        "select * from rides where day = '_today'",
        "select * from rides where day = '!today'",
        "select * from rides where day = 'today;'",
        "select * from rides where seen < 'now!'",
        "select * from rides where seen < '%now%'",
        "select * from rides where day between '_yesterday' and '_tomorrow'",
        "select * from rides where day > 'now5'",
        "select * from rides where day > 'TODAY+1'",
        # Plain words too: the code does not guess what a text will be read as.
        "select * from rides where note = 'open now'",
        "select * from rides where note in ('closed today', 'x')",
        "select 'now and then'",
        # Not the pattern itself, or not a pattern operator.
        "select * from rides where 'open now' like note",
        "select * from rides where note like any (array['%now%'])",
        "select * from rides where note like '%a%' escape 'now'",
        "select * from rides where note = lower('NOW')",
        "select * from rides where note like lower('%NOW%')",
        "select * from rides where day = '_today'::date",
        "select ~ '5 now'",
        # A text cast that is cast on.
        "select 'now'::text::date",
        "select ('today 10:00'::text)::timestamptz",
        "select cast(cast('tomorrow!' as varchar) as date)",
        "select 'now'::text",
        # A text cast that is not straight inside a comparison may become a time later.
        "select 'see you tomorrow'::text",
        "select array['_now'::text]::timestamptz[]",
        "select coalesce('_today'::text)::date",
        "select ('_now'::text || '')::timestamptz",
        "select (select '_today'::text)::date",
        "select date('_today'::text)",
        "select * from rides where day = any (array['_today'::text]::date[])",
        "select * from rides where note = 'open now'::text[]",
        "select * from rides where note = 'open now'::public.text",
        "select * from rides where note operator(pg_catalog.~) 'open now'",
        # Only the word itself, even as a pattern.
        "select * from rides where note like 'now'",
        "select * from rides where note ~ ' Today '",
    ],
)
def test_a_text_holding_a_clock_word_is_refused_outside_the_three_allowed_shapes(
    query: str,
) -> None:
    with pytest.raises(check_sql.Refused) as refused:
        check_sql.prepare(query, CLOCK)
    told = str(refused.value)
    assert "timestamptz '2026-12-12 00:30:00+00'" in told
    assert "date '2026-12-12'" in told
    assert "::text" in told
    assert "LIKE" in told


@pytest.mark.parametrize(
    "query",
    [
        # Shape 2: the pattern of LIKE, ILIKE, SIMILAR TO or a regular expression.
        "select * from rides where note like '%now%'",
        "select * from rides where note not ilike 'Today%' escape '!'",
        "select * from rides where note similar to '%(today|tomorrow)%'",
        "select * from rides where note ~ '^now' or note !~* 'yesterday$'",
        # Shape 3: a longer text cast straight to a text type.
        "select * from rides where note = 'open now'::text",
        "select * from rides where note = 'open now'::pg_catalog.text",
        "select * from rides where note in ('see you tomorrow'::varchar(20), cast('now and then' as text))",
        "select * from rides where note between 'now a'::text and 'now z'::text",
        "select * from rides where note is distinct from 'closed today'::text",
        # The other special inputs are fixed values, not the clock.
        "select 'epoch'::timestamptz, 'infinity'::date, '-infinity'::date, note = 'allballs' from rides",
        # A word that only contains one of the four.
        "select 'snowy', 'nowadays', 'knows', 'todays' from rides",
    ],
)
def test_the_allowed_shapes_and_other_words_run_exactly_as_written(query: str) -> None:
    prepared = check_sql.prepare(query, CLOCK)
    assert (prepared.sql, prepared.replaced) == (query, ())


# A time of day with a named zone takes its summer or winter offset from the real date,
# so the two time-of-day types are refused wherever they appear.
@pytest.mark.parametrize(
    "query",
    [
        "select current_time",
        "select CURRENT_TIME(0)",
        "select localtime",
        "select localtime(2)",
        "select current_time at time zone 'Europe/Paris'",
        "select timezone('Europe/Paris', localtime)",
        "select now()::time",
        "select (now()::time) at time zone 'Europe/Paris'",
        "select 'now'::time",
        "select time '12:00' at time zone 'Europe/Paris'",
        "select timetz '12:00+00' at time zone 'Europe/Paris'",
        "select time with time zone '12:00+00'",
        "select time without time zone '12:00'",
        "select time(3) '12:00'",
        "select cast(seen as time) from rides",
        "select seen::pg_catalog.timetz from rides",
        'select seen::"time" from rides',
        "select '{12:00}'::time[]",
        "select null::timetz",
        "select * from json_to_record('{}') as x(at time)",
        "select * from rides where seen::time > '08:00'",
        'select "time"(seen), timetz(seen) from rides',
        "select pg_catalog.time(seen) from rides",
        "select make_time(8, 0, 0)",
    ],
)
def test_a_time_of_day_type_is_refused_wherever_it_appears(query: str) -> None:
    with pytest.raises(check_sql.Refused) as refused:
        check_sql.prepare(query, CLOCK)
    told = str(refused.value)
    assert "paris_hour" in told
    assert "extract(hour from" in told
    assert "AT TIME ZONE 'Europe/Paris'" in told


def test_an_hour_taken_from_a_moment_is_how_to_ask_the_time_of_day() -> None:
    asked = (
        "select extract(hour from now() at time zone 'Europe/Paris'), seen::timestamp from rides"
    )
    assert check_sql.prepare(asked, CLOCK).sql == (
        "select extract(hour from ('2026-12-12 00:30:00+00'::timestamptz) "
        "at time zone 'Europe/Paris'), seen::timestamp from rides"
    )


@pytest.mark.parametrize(
    "query",
    [
        "select set_config('velib.as_of', '2099-01-01', true)",
        "select pg_catalog.set_config('statement_timeout', '0', false)",
        "select \"set_config\"('velib.as_of', '2099-01-01', true)",
        "select SET_CONFIG('velib.as_of', '2099-01-01', true)",
        "with moved as (select set_config('velib.as_of', 'x', true)) select * from moved",
        "select * from rides where day > (select set_config('velib.as_of', 'x', true))::date",
        "select query_to_xml('select 1', true, false, '')",
        "select pg_catalog.query_to_xmlschema('select 1', true, false, '')",
        "select query_to_xml_and_xmlschema('select 1', true, false, '')",
        "select * from ts_stat('select to_tsvector(note) from rides')",
        "select ts_rewrite('a'::tsquery, 'select ''a''::tsquery, ''b''::tsquery')",
    ],
)
def test_changing_a_setting_or_running_sql_inside_a_text_is_refused(query: str) -> None:
    with pytest.raises(check_sql.Refused, match="isn't available"):
        check_sql.prepare(query, CLOCK)


def test_reading_a_setting_is_refused_too() -> None:
    # The clock setting names the cut the asof views make: reading it gives the cut away.
    with pytest.raises(check_sql.Refused, match="isn't available"):
        check_sql.prepare("select current_setting('velib.as_of') from rides", CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        # A database name in front of the schema: PostgreSQL accepts the current one.
        "select live_like.pg_catalog.set_config('velib.as_of', '2099-01-01', true)",
        "select live_like.pg_catalog.now()",
        "select live_like.pg_catalog.query_to_xml('select 1', true, false, '')",
        "select a.b.c(1)",
        "select live_like.pg_catalog.pg_sleep(1)",
    ],
)
def test_a_function_named_with_its_database_is_refused(query: str) -> None:
    # The text check may refuse first, by the function's own name.
    with pytest.raises(check_sql.Refused, match=r"database|isn't available"):
        check_sql.prepare(query, CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "select public.set_config('velib.as_of', 'x', true)",
        "select asof.ts_stat('select 1')",
        "select \"pg_catalog\".\"query_to_xml\"('select 1', true, false, '')",
        "select U&\"set\\005fconfig\"('velib.as_of', 'x', true)",
        # Escaped, so the plain-text check can't see the name; only the tree check can.
        "select public.U&\"set\\005fconfig\"('velib.as_of', 'x', true)",
    ],
)
def test_a_setting_or_sql_text_function_is_refused_whatever_schema_is_in_front(
    query: str,
) -> None:
    with pytest.raises(check_sql.Refused, match="isn't available"):
        check_sql.prepare(query, CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "select 'set_config' as name",
        "select note from rides where note like '%query_to_xml%'",
        "select 1 as ts_stat",
    ],
)
def test_the_names_are_refused_anywhere_in_the_text_as_a_second_check(query: str) -> None:
    """A check on the plain text, apart from the parser's tree, in case the tree misses a form."""
    with pytest.raises(check_sql.Refused, match="isn't available"):
        check_sql.prepare(query, CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "select count(*) as counts_stats from rides",
        "select max(ts) as last_ts_status from rides",
        "select ts as first_ts_rewrite from rides",
        "select note as its_station from rides where note = 'query_to_xmls'",
        "with forecasts_stats as (select 1 as n) select n from forecasts_stats",
    ],
)
def test_the_text_check_leaves_longer_words_alone(query: str) -> None:
    """The text check matches a whole word only, so a name the agent makes up isn't refused."""
    assert fixed(query) == query


# The one refusal the agent reads for anything outside its table map: it says nothing of why.
NOT_IN_MAP = (
    "isn't available in query_data. A query may only read the tables its description lists."
)


@pytest.mark.parametrize(
    "query",
    [
        # The catalog, qualified or bare, and hidden in a subquery, a CTE or a join.
        "select * from pg_class",
        "select definition from pg_views",
        "select attname from pg_catalog.pg_attribute",
        "select column_name from information_schema.columns",
        "select * from INFORMATION_SCHEMA.tables",
        'select * from "pg_catalog"."pg_class"',
        "select * from needs where station_id in (select oid::int from pg_class)",
        "with v as (select definition from pg_views) select * from v",
        "select * from needs n join pg_namespace s on true",
        "select * from needs where exists (select 1 from information_schema.views)",
        "select (select count(*) from pg_attribute) from needs",
        "select * from velib.asof.needs",
        # Functions that read settings, view bodies, rights or catalog notes.
        "select current_setting('velib.as_of')",
        "select pg_catalog.current_setting('search_path')",
        "select pg_get_viewdef('needs')",
        "select pg_get_viewdef(16384, true)",
        "select pg_get_functiondef(1)",
        "select pg_get_expr(null, 0)",
        "select has_table_privilege('plans', 'select')",
        "select has_schema_privilege('agent', 'usage')",
        "select has_column_privilege('plans', 'label', 'select')",
        "select pg_backend_pid()",
        "select pg_typeof(1)",
        "select reports.pg_stat_x() from rides",
        "select obj_description(1)",
        "select col_description(1, 1)",
        "select to_regclass('plans')",
        "select current_database()",
        "select current_schemas(true)",
        "select current_schema()",
        "select version()",
        "select inet_server_addr()",
        "select txid_current()",
        "select * from needs where station_id = (select length(current_setting('velib.as_of')))",
        "with c as (select pg_get_viewdef('needs') as d) select * from c",
        # Who and where the query runs: the login and database names differ between runs.
        "select current_user",
        "select session_user",
        "select current_role",
        "select user",
        "select current_catalog",
        "select current_schema",
        # A name cast to a catalog type looks the object up in the catalog.
        "select 'plans'::regclass",
        "select cast('needs' as regclass)::oid",
        "select 'agent'::regnamespace",
        # The same lookup written as a function call, in any schema or in field form.
        "select regclass('plans')",
        "select pg_catalog.regclass('plans')::text",
        "select regnamespace('agent')",
        "select regtype('int4')",
        "select oid('16384')",
        "select (r).regclass from (select 'plans'::text) t(r)",
        "select ('agent'::text).regnamespace",
        # A field-form call, which the tree shows as a column: the plain text still catches it.
        "select ('velib.as_of'::text).current_setting",
        "select (n).pg_stat_get_backend_activity_start from generate_series(1, 9) n",
        "select (1259).pg_relation_filepath",
        "select (true).current_schemas",
        "select ('plans'::text).to_regclass",
        "select (16384).obj_description",
        "select (n).txid_status from generate_series(1, 9) n",
        # The XML functions read a relation, a schema or the database named in a text.
        "select table_to_xml('pg_views', true, false, '')",
        "select table_to_xmlschema('pg_views', true, false, '')",
        "select table_to_xml_and_xmlschema('pg_views', true, false, '')",
        "select schema_to_xml('pg_catalog', true, false, '')",
        "select schema_to_xmlschema('pg_catalog', true, false, '')",
        "select schema_to_xml_and_xmlschema('pg_catalog', true, false, '')",
        "select database_to_xml(true, false, '')",
        "select database_to_xmlschema(true, false, '')",
        "select database_to_xml_and_xmlschema(true, false, '')",
        "select cursor_to_xml('c', 1, true, false, '')",
        "select cursor_to_xmlschema('c', true, false, '')",
        "select (xpath('//usename/text()', table_to_xml('pg_stat_activity', true, false, '')))[1]",
        # More ways to the login's name.
        "select getpgusername()",
        "select system_user",
        # An array of a catalog name type.
        "select ('{plans}'::_regclass)[1]",
        # A name written with a Unicode escape, which no word check can read.
        'select (x).U&"ts\\005fstat" from needs',
        'select u&"needs" from needs',
        "select 1 from U&\"!006eeeds\" UESCAPE '!'",
    ],
)
def test_a_query_outside_the_table_map_is_refused_with_one_message(query: str) -> None:
    with pytest.raises(check_sql.Refused) as refused:
        check_sql.prepare(query, CLOCK)
    said = str(refused.value)
    assert said.endswith(NOT_IN_MAP)
    # Before the fixed words it names only what the query wrote, and so says nothing of why.
    what = said.removesuffix(f" {NOT_IN_MAP}").removeprefix("The type ").removesuffix("()")
    assert what.lower() in query.lower()


def test_the_refusal_names_what_was_asked_for_and_no_more() -> None:
    with pytest.raises(check_sql.Refused) as refused:
        check_sql.prepare("select * from pg_views", CLOCK)
    assert str(refused.value) == f"pg_views {NOT_IN_MAP}"


@pytest.mark.parametrize(
    "query",
    [
        "select station_id, rank from needs where rank <= 3",
        "with listed as (select * from needs) select * from listed join decisions using (station_id)",
        "select * from asof.needs",
        # Words that only look like catalog names stay allowed.
        "select count(*) as count_pg, 'pg' as note from needs",
        "select pages_seen from flows_15min",
        "select upper(name), coalesce(x, 0), date_trunc('hour', ts) from stations",
    ],
)
def test_ordinary_reads_still_pass_and_name_their_relations(query: str) -> None:
    prepared = check_sql.prepare(query, CLOCK)
    assert prepared.sql == query
    assert prepared.relations


def test_the_relations_a_query_names_are_kept_with_their_schema_and_its_cte_names() -> None:
    prepared = check_sql.prepare(
        "with listed as (select * from asof.needs) "
        "select * from listed join decisions d using (station_id) "
        "where exists (select 1 from forecasts)",
        CLOCK,
    )
    assert set(prepared.relations) == {
        ("asof", "needs"),
        (None, "listed"),
        (None, "decisions"),
        (None, "forecasts"),
    }
    assert prepared.ctes == frozenset({"listed"})


XML_FAMILY = (
    "table_to_xml",
    "table_to_xmlschema",
    "table_to_xml_and_xmlschema",
    "schema_to_xml",
    "schema_to_xmlschema",
    "schema_to_xml_and_xmlschema",
    "database_to_xml",
    "database_to_xmlschema",
    "database_to_xml_and_xmlschema",
    "cursor_to_xml",
    "cursor_to_xmlschema",
)


@pytest.mark.parametrize(
    "name",
    [
        *XML_FAMILY,
        "current_setting",
        "current_schemas",
        "obj_description",
        "row_security_active",
        "pg_stat_get_backend_activity_start",
        "pg_relation_filepath",
        "to_regclass",
        "txid_status",
        "has_table_privilege",
        "acldefault",
    ],
)
def test_each_layer_alone_refuses_the_functions_that_read_a_named_relation_or_the_cut(
    name: str,
) -> None:
    # Two checks stand guard, so each is pinned by itself: the tree's function list,
    # and the word check on the plain text, which also sees a field-form call.
    assert check_sql._hidden(name)
    assert check_sql._HIDDEN_WORD.search(f"select ('x'::text).{name}")


@pytest.mark.parametrize("name", sorted(check_sql._CATALOG_TYPES - {"oid"}))
def test_each_layer_alone_refuses_a_function_named_after_a_catalog_type(name: str) -> None:
    # regclass('plans') looks the name up like 'plans'::regclass; the field form
    # ('plans'::text).regclass is a column to the tree, so the word check stands too.
    assert check_sql._hidden(name)
    assert check_sql._HIDDEN_WORD.search(f"select ('x'::text).{name}")


def test_oid_is_refused_as_a_function_but_left_alone_as_a_word() -> None:
    # oid(x) only turns a number into an oid, and `oid` is a common column name.
    assert check_sql._hidden("oid")
    assert not check_sql._HIDDEN_WORD.search("select oid from t")


def test_the_word_check_alone_refuses_information_schema() -> None:
    assert check_sql._HIDDEN_WORD.search("select 'x' as information_schema")
