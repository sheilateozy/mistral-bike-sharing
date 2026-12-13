"""add the hourly tables and views

Three tables that a collector job fills (`station_hourly`,
`station_neighbours_hourly`, `network_hourly`) and five views that store nothing.
Additive only: no existing table is changed. The views are written here as SQL,
not imported from the application, so this file keeps meaning the same thing
when the application changes.

Revision ID: acd15b51044b
Revises: 37123373bd10
Create Date: 2026-12-13 18:47:54.382097
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa

# Revision identifiers, used by Alembic.
revision: str = "acd15b51044b"
down_revision: str | Sequence[str] | None = "37123373bd10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# View name -> the statement that creates it, in creation order.
VIEWS = {
    # One row per hour of every day in `calendar_days`, future days included. An hour
    # belongs to the Paris day and clock hour it STARTS in: the row with ts 23:00 UTC
    # on 24 December is the hour from 23:00 to midnight in Paris, so it is 24 December,
    # hour 23. `weekday` is 1 for Monday to 7 for Sunday.
    "calendar_hourly": """
CREATE VIEW calendar_hourly AS
SELECT hours.ts,
       paris.paris_date,
       paris.paris_hour,
       paris.weekday,
       days.day_type,
       days.is_public_holiday,
       days.is_school_holiday
FROM (
    SELECT generate_series(
        (SELECT min(day) FROM calendar_days)::timestamp AT TIME ZONE 'Europe/Paris'
            + interval '1 hour',
        ((SELECT max(day) FROM calendar_days) + 1)::timestamp AT TIME ZONE 'Europe/Paris',
        interval '1 hour'
    ) AS ts
) AS hours
CROSS JOIN LATERAL (
    SELECT (hours.ts - interval '1 hour') AT TIME ZONE 'Europe/Paris' AS started
) AS local
CROSS JOIN LATERAL (
    SELECT local.started::date AS paris_date,
           extract(hour FROM local.started)::smallint AS paris_hour,
           extract(isodow FROM local.started)::smallint AS weekday
) AS paris
JOIN calendar_days AS days ON days.day = paris.paris_date
""",
    # The weather that happened, per grid point and hour (`ts` is the hour's END, UTC).
    #
    # The hour of a 15-minute step is named by its END, like the step itself: 13:15,
    # 13:30, 13:45 and 14:00 all give 14:00. `timestamptz 'epoch'` is 1970-01-01 00:00
    # UTC, so the hours are UTC hours whatever the session's time zone is.
    #
    # Open-Meteo's 15-minute values: rain and precipitation are totals of the 15
    # minutes before the step, so an hour's total is the sum of its four steps;
    # temperature and wind are the value at the step, so the hour gets their mean;
    # gusts are the strongest of the time before the step, so the hour gets the strongest.
    # https://open-meteo.com/en/docs ("15-Minutely Parameter Definition", read 13 Dec 2026)
    #
    # `steps` is how many of the hour's four 15-minute steps exist.
    "weather_actuals_hourly": """
CREATE VIEW weather_actuals_hourly AS
SELECT point,
       date_bin('1 hour', target_time - interval '15 minutes', timestamptz 'epoch')
           + interval '1 hour' AS ts,
       count(*)::smallint AS steps,
       avg(temperature_c) AS temperature_c,
       sum(precipitation_mm) AS precipitation_mm,
       sum(rain_mm) AS rain_mm,
       avg(wind_speed_kmh) AS wind_speed_kmh,
       max(wind_gusts_kmh) AS wind_gusts_kmh
FROM weather_actuals
GROUP BY point, 2
""",
    # Each fetched forecast, per grid point and hour, built like the view above.
    # `fetched_at` is kept, so a reader can take the forecast as it stood at any
    # moment. The rain probability exists on whole hours only and is about the hour
    # before, so the hour's own last step carries it.
    "weather_forecasts_hourly": """
CREATE VIEW weather_forecasts_hourly AS
SELECT fetched_at,
       point,
       date_bin('1 hour', target_time - interval '15 minutes', timestamptz 'epoch')
           + interval '1 hour' AS ts,
       count(*)::smallint AS steps,
       avg(temperature_c) AS temperature_c,
       sum(precipitation_mm) AS precipitation_mm,
       sum(rain_mm) AS rain_mm,
       avg(wind_speed_kmh) AS wind_speed_kmh,
       max(wind_gusts_kmh) AS wind_gusts_kmh,
       max(precipitation_probability_pct) AS precipitation_probability_pct
FROM weather_forecasts
GROUP BY fetched_at, point, 3
""",
    # The weather grid point nearest to each station. The grid is read from the newest
    # forecast fetch. Longitude differences are shrunk by cos(latitude), because a
    # degree of longitude is shorter than a degree of latitude at Paris.
    "station_weather_point": """
CREATE VIEW station_weather_point AS
SELECT DISTINCT ON (stations.station_id)
       stations.station_id,
       grid.point
FROM stations
CROSS JOIN (
    SELECT DISTINCT point, latitude, longitude
    FROM weather_forecasts
    WHERE fetched_at = (SELECT max(fetched_at) FROM weather_forecasts)
) AS grid
ORDER BY stations.station_id,
         power(stations.latitude - grid.latitude, 2)
             + power((stations.longitude - grid.longitude) * cos(radians(stations.latitude)), 2),
         grid.point
""",
    # What a forecasting model reads: one row per `station_hourly` row, with the
    # hidden-hour rule applied and the covariates joined on.
    #
    # The rule. A station with no bike shows 0 pickups whoever wanted one. One minute
    # reading stands for about one minute, so "minutes with a bike" is the readings
    # that showed a bike. An hour of pickups counts as seen when that is at least
    # `rule.min_minutes_seen`; it is then scaled up to the whole hour (divided by the
    # share of readings that showed a bike). Otherwise it is NULL: a gap, not a zero.
    # Returns work the same way with free docks. A missing reading counts against
    # the hour, so an hour with too few readings is a gap as well.
    #
    # The counts must also cover the whole hour: with fewer than four 15-minute flow
    # rows the sum is a part of the hour, so it is a gap too.
    #
    # `rule.min_minutes_seen` is the one place the 45 lives. To change it, replace
    # this view in a new migration; no table needs rebuilding.
    "station_hourly_model": """
CREATE VIEW station_hourly_model AS
WITH rule AS (SELECT 45 AS min_minutes_seen)
SELECT hour.station_id,
       hour.ts,
       hour.pickups,
       hour.returns,
       hour.flow_marks,
       hour.readings_got - hour.readings_empty AS minutes_with_bike,
       hour.readings_got - hour.readings_full AS minutes_with_dock,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_empty >= rule.min_minutes_seen
            THEN hour.pickups * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_empty)
       END AS pickups_model,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_full >= rule.min_minutes_seen
            THEN hour.returns * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_full)
       END AS returns_model,
       hour.bikes,
       hour.docks,
       hour.marks_out_of_service,
       network.pickups AS network_pickups,
       network.returns AS network_returns,
       network.stations AS network_stations,
       coalesce(around.neighbours, 0) AS neighbours,
       coalesce(around.readings_got, 0) AS neighbour_readings_got,
       coalesce(around.readings_empty, 0) AS neighbour_readings_empty,
       coalesce(around.readings_full, 0) AS neighbour_readings_full,
       coalesce(around.neighbours_out_of_service, 0) AS neighbours_out_of_service,
       calendar.paris_date,
       calendar.paris_hour,
       calendar.weekday,
       calendar.day_type,
       calendar.is_public_holiday,
       calendar.is_school_holiday
FROM station_hourly AS hour
CROSS JOIN rule
LEFT JOIN network_hourly AS network ON network.ts = hour.ts
LEFT JOIN station_neighbours_hourly AS around
       ON around.station_id = hour.station_id AND around.ts = hour.ts
LEFT JOIN calendar_hourly AS calendar ON calendar.ts = hour.ts
""",
}


def upgrade() -> None:
    """Apply this revision's schema change."""
    # Creating new tables and views waits for no lock a writer holds. If that is ever
    # wrong, give up after 5 seconds instead of queueing in front of the collector.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "network_hourly",
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stations", sa.Integer(), nullable=False),
        sa.Column("flow_marks", sa.Integer(), nullable=False),
        sa.Column("pickups", sa.BigInteger(), nullable=False),
        sa.Column("returns", sa.BigInteger(), nullable=False),
        sa.Column("truck_in", sa.BigInteger(), nullable=False),
        sa.Column("truck_out", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("ts", name=op.f("pk_network_hourly")),
    )
    op.create_table(
        "station_hourly",
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("flow_marks", sa.SmallInteger(), nullable=False),
        sa.Column("pickups", sa.BigInteger(), nullable=True),
        sa.Column("returns", sa.BigInteger(), nullable=True),
        sa.Column("truck_in", sa.BigInteger(), nullable=True),
        sa.Column("truck_out", sa.BigInteger(), nullable=True),
        sa.Column("status_marks", sa.SmallInteger(), nullable=False),
        sa.Column("readings_got", sa.Integer(), nullable=False),
        sa.Column("readings_empty", sa.Integer(), nullable=False),
        sa.Column("readings_full", sa.Integer(), nullable=False),
        sa.Column("bikes", sa.Integer(), nullable=True),
        sa.Column("docks", sa.Integer(), nullable=True),
        sa.Column("mechanical", sa.Integer(), nullable=True),
        sa.Column("ebikes", sa.Integer(), nullable=True),
        sa.Column("is_installed", sa.Boolean(), nullable=True),
        sa.Column("is_renting", sa.Boolean(), nullable=True),
        sa.Column("is_returning", sa.Boolean(), nullable=True),
        sa.Column("is_dead", sa.Boolean(), nullable=True),
        sa.Column("marks_out_of_service", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "flow_marks BETWEEN 0 AND 4", name=op.f("ck_station_hourly_flow_marks_range")
        ),
        sa.CheckConstraint(
            "status_marks BETWEEN 0 AND 4", name=op.f("ck_station_hourly_status_marks_range")
        ),
        sa.PrimaryKeyConstraint("station_id", "ts", name=op.f("pk_station_hourly")),
    )
    op.create_index(op.f("ix_station_hourly_ts"), "station_hourly", ["ts"], unique=False)
    op.create_table(
        "station_neighbours_hourly",
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("neighbours", sa.SmallInteger(), nullable=False),
        sa.Column("readings_got", sa.Integer(), nullable=False),
        sa.Column("readings_empty", sa.Integer(), nullable=False),
        sa.Column("readings_full", sa.Integer(), nullable=False),
        sa.Column("neighbours_out_of_service", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("station_id", "ts", name=op.f("pk_station_neighbours_hourly")),
    )
    for view in VIEWS.values():
        op.execute(view)


def downgrade() -> None:
    """Undo this revision's schema change."""
    # Newest view first: `station_hourly_model` reads `calendar_hourly`.
    for name in reversed(VIEWS):
        op.execute(f"DROP VIEW {name}")
    op.drop_table("station_neighbours_hourly")
    op.drop_index(op.f("ix_station_hourly_ts"), table_name="station_hourly")
    op.drop_table("station_hourly")
    op.drop_table("network_hourly")
