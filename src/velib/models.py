"""The database tables, as SQLAlchemy 2 typed models.

Every timestamp column stores a time zone (`timestamptz`), so a time always reads
back as a tz-aware instant. Every table must be defined here: Alembic's
autogenerate only sees tables on `Base.metadata`.
"""

import datetime
import enum

import sqlalchemy
import sqlalchemy.orm

TIMESTAMPTZ = sqlalchemy.DateTime(timezone=True)


class Base(sqlalchemy.orm.DeclarativeBase):
    """Base for every table; names constraints and indexes predictably for migrations."""

    metadata = sqlalchemy.MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Feed(enum.StrEnum):
    """A source the collector fetches; stored as plain text in `fetch_log.feed`."""

    STATION_STATUS = "station_status"
    STATION_INFORMATION = "station_information"
    WEATHER = "weather"


class Station(Base):
    """One bike station, as the newest station-information file describes it."""

    __tablename__ = "stations"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    station_code: sqlalchemy.orm.Mapped[str]
    name: sqlalchemy.orm.Mapped[str]
    latitude: sqlalchemy.orm.Mapped[float]
    longitude: sqlalchemy.orm.Mapped[float]
    capacity: sqlalchemy.orm.Mapped[int]
    # The timestamp inside the feed file this row came from.
    listed_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)


class StationStatus(Base):
    """One station at one 15-minute mark (e.g. 14:00:00Z), built from the readings up to it.

    The bike and dock counts are a snapshot from the newest reading in the 15
    minutes up to the mark, and are NULL when that reading is more than 5 minutes
    older than the mark. The `readings_*` columns count the minute readings in
    those 15 minutes: all of them, and those where the station was empty or full.
    """

    __tablename__ = "station_status_15min"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True, index=True
    )
    reading_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    bikes: sqlalchemy.orm.Mapped[int | None]
    docks: sqlalchemy.orm.Mapped[int | None]
    mechanical: sqlalchemy.orm.Mapped[int | None]
    ebikes: sqlalchemy.orm.Mapped[int | None]
    is_installed: sqlalchemy.orm.Mapped[bool]
    is_renting: sqlalchemy.orm.Mapped[bool]
    is_returning: sqlalchemy.orm.Mapped[bool]
    last_reported: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    is_dead: sqlalchemy.orm.Mapped[bool]
    readings_got: sqlalchemy.orm.Mapped[int]
    readings_empty: sqlalchemy.orm.Mapped[int]
    readings_full: sqlalchemy.orm.Mapped[int]


class WeatherForecast(Base):
    """One 15-minute step of forecast (`target_time`) for one grid point, as fetched on one beat."""

    __tablename__ = "weather_forecasts"

    fetched_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    # Index of the grid point in the collector's list of points.
    point: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger, primary_key=True, autoincrement=False
    )
    target_time: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    latitude: sqlalchemy.orm.Mapped[float]
    longitude: sqlalchemy.orm.Mapped[float]
    temperature_c: sqlalchemy.orm.Mapped[float | None]
    apparent_temperature_c: sqlalchemy.orm.Mapped[float | None]
    precipitation_mm: sqlalchemy.orm.Mapped[float | None]
    rain_mm: sqlalchemy.orm.Mapped[float | None]
    snowfall_cm: sqlalchemy.orm.Mapped[float | None]
    wind_speed_kmh: sqlalchemy.orm.Mapped[float | None]
    wind_gusts_kmh: sqlalchemy.orm.Mapped[float | None]
    relative_humidity_pct: sqlalchemy.orm.Mapped[float | None]
    precipitation_probability_pct: sqlalchemy.orm.Mapped[float | None]
    cloud_cover_pct: sqlalchemy.orm.Mapped[float | None]
    weather_code: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger
    )
    is_day: sqlalchemy.orm.Mapped[bool | None]


class WeatherModelRun(Base):
    """Which run of one weather model the forecasts fetched on one beat came from."""

    __tablename__ = "weather_model_runs"

    fetched_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    model: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    run_started_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    run_published_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )


class FetchLog(Base):
    """One fetch attempt of one feed, on one beat, by one collector copy."""

    __tablename__ = "fetch_log"

    feed: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    scheduled_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    collector: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    finished_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    ok: sqlalchemy.orm.Mapped[bool]
    # True when this fetch created a new raw file (the other copy may have saved it first).
    saved: sqlalchemy.orm.Mapped[bool]
    error: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    # The timestamp inside the fetched file, and how old it was when fetched.
    data_timestamp: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    data_age_seconds: sqlalchemy.orm.Mapped[float | None]


class WeatherActual(Base):
    """The weather that happened at one grid point at one 15-minute step, as best known afterwards.

    Not a forecast and not a station measurement: it is Open-Meteo's Historical
    Forecast series, which joins the first hours of each Météo-France model run.
    It was not known before `target_time`, so it must never be used as a forecast
    of that time. Same grid points, variables and units as `weather_forecasts`.

    Rows up to 10 Dec 2026 came from the history load. Later rows come from the
    collector's hourly weather fetch, which rewrites the last two days each time:
    a row less than two days old can still change.
    """

    __tablename__ = "weather_actuals"

    # Index of the grid point in the collector's list of points.
    point: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger, primary_key=True, autoincrement=False
    )
    target_time: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    latitude: sqlalchemy.orm.Mapped[float]
    longitude: sqlalchemy.orm.Mapped[float]
    temperature_c: sqlalchemy.orm.Mapped[float | None]
    apparent_temperature_c: sqlalchemy.orm.Mapped[float | None]
    precipitation_mm: sqlalchemy.orm.Mapped[float | None]
    rain_mm: sqlalchemy.orm.Mapped[float | None]
    snowfall_cm: sqlalchemy.orm.Mapped[float | None]
    wind_speed_kmh: sqlalchemy.orm.Mapped[float | None]
    wind_gusts_kmh: sqlalchemy.orm.Mapped[float | None]
    relative_humidity_pct: sqlalchemy.orm.Mapped[float | None]
    # Hourly in the source: filled on whole hours only, like in `weather_forecasts`.
    cloud_cover_pct: sqlalchemy.orm.Mapped[float | None]
    weather_code: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger
    )
    is_day: sqlalchemy.orm.Mapped[bool | None]


class Flow(Base):
    """Bikes taken from and brought to one station in the 15 minutes up to a mark.

    Worked out from the change in the bike count between one minute reading and
    the next (see `velib.flows` for the exact rule). `pickups` and `returns` are
    riders; `truck_in` and `truck_out` are bikes moved by the operator's vans and
    are in neither rider column. All four are lower bounds: a bike taken and one
    returned between two readings cancel out. `steps` is how many pairs of
    readings were compared, about 15 when no reading is missing; a station-mark
    with none has no row. Same UTC marks and window as `station_status_15min`.
    """

    __tablename__ = "flows_15min"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True, index=True
    )
    pickups: sqlalchemy.orm.Mapped[int]
    returns: sqlalchemy.orm.Mapped[int]
    truck_in: sqlalchemy.orm.Mapped[int]
    truck_out: sqlalchemy.orm.Mapped[int]
    steps: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)


class DayType(enum.StrEnum):
    """The kind of day people ride on; stored as plain text in `calendar_days.day_type`."""

    WORKING_DAY = "working_day"
    SATURDAY = "saturday"
    SUNDAY_OR_HOLIDAY = "sunday_or_holiday"


class CalendarDay(Base):
    """One calendar day in Paris: what kind of day it is, for past and future days alike.

    `day` is a local Europe/Paris date. A 15-minute UTC mark belongs to the
    Paris date of the moment it names, so the mark 2026-12-24T23:00Z, which is
    00:00 on 25 December in Paris, belongs to 25 December. The hourly view
    `calendar_hourly` names an hour by its END and gives it the Paris day it
    STARTS in, so there the hour that ends at 2026-12-24T23:00Z belongs to
    24 December.

    `day_type` is `sunday_or_holiday` on a Sunday or a public holiday (even one
    that falls on a Saturday), else `saturday` on a Saturday, else `working_day`.
    School holidays are those of the Paris school zone (zone C) and do not change
    `day_type`. A day is a school holiday from the day after classes end to the
    day before they start again, weekends included.
    """

    __tablename__ = "calendar_days"

    day: sqlalchemy.orm.Mapped[datetime.date] = sqlalchemy.orm.mapped_column(primary_key=True)
    day_type: sqlalchemy.orm.Mapped[str]
    is_public_holiday: sqlalchemy.orm.Mapped[bool]
    is_school_holiday: sqlalchemy.orm.Mapped[bool]
    # The public holiday's French name, as the official list gives it.
    holiday_name: sqlalchemy.orm.Mapped[str | None]
    # The school holiday's French name, as the ministry's calendar gives it.
    school_holiday_name: sqlalchemy.orm.Mapped[str | None]


class StationFacts(Base):
    """Where a station is: the Paris arrondissement or the town its coordinates fall in.

    `area_code` is the INSEE code of the official boundary that contains the
    station (75101 to 75120 for the Paris arrondissements, the commune's code
    elsewhere). Worked out once from the coordinates in `stations`.
    """

    __tablename__ = "station_facts"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    area_code: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(index=True)
    area_name: sqlalchemy.orm.Mapped[str]


class StationNeighbour(Base):
    """A station within 600 metres of another, as the crow flies; each pair is stored both ways."""

    __tablename__ = "station_neighbours"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    neighbour_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    distance_m: sqlalchemy.orm.Mapped[float]


class BackfillLog(Base):
    """One batch of history the one-time backfill loaded: which table, which source, which times.

    The live collector never writes here. `first_time` and `last_time` are the
    earliest and latest row time in the batch (`ts` for station rows, `fetched_at`
    for forecasts, `target_time` for actuals). When `rows_inserted` equals
    `rows_built`, every row of `dataset` in that range came from `source`. When it
    is lower, some rows in the range were already there, and the log can't say which.
    """

    __tablename__ = "backfill_log"

    id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Identity(always=True), primary_key=True
    )
    # The table the batch went into, e.g. "station_status_15min".
    dataset: sqlalchemy.orm.Mapped[str]
    source: sqlalchemy.orm.Mapped[str]
    # The batch's name within its dataset: a UTC day, or a weather model run's start time.
    batch: sqlalchemy.orm.Mapped[str]
    first_time: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    last_time: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    # Rows the batch held, and how many of them were new (a row already there is left alone).
    rows_built: sqlalchemy.orm.Mapped[int]
    rows_inserted: sqlalchemy.orm.Mapped[int]
    loaded_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)


class StationHour(Base):
    """One station in one hour, added up from its 15-minute rows.

    `ts` is the END of the hour in UTC, like the marks of the 15-minute tables: the
    row for 14:00 is built from the marks 13:15, 13:30, 13:45 and 14:00. Nothing is
    filled in: a station-hour with no 15-minute row at all has no row here.

    The four rider and van counts are the plain sums of `flows_15min`, hidden hours
    included (a station with no bike shows 0 pickups whoever wanted one); the view
    `station_hourly_model` turns those into gaps. The sums are BIGINT because four
    INTEGER counts can add up past INTEGER.

    The `readings_*` columns add up the minute readings of the hour: about 60 when
    none is missing, so one reading stands for about one minute. The bike and dock
    counts and the four flags are a snapshot at the hour mark itself, copied from
    the `station_status_15min` row with the same `ts`.
    """

    __tablename__ = "station_hourly"
    __table_args__ = (
        sqlalchemy.CheckConstraint("flow_marks BETWEEN 0 AND 4", name="flow_marks_range"),
        sqlalchemy.CheckConstraint("status_marks BETWEEN 0 AND 4", name="status_marks_range"),
    )

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True, index=True
    )
    # How many of the hour's four `flows_15min` rows exist. The four counts are NULL at 0.
    flow_marks: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    pickups: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    returns: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    truck_in: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger
    )
    truck_out: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger
    )
    # How many of the hour's four `station_status_15min` rows exist.
    status_marks: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    # Minute readings in the hour: all of them, those with 0 bikes, those with 0 free docks.
    readings_got: sqlalchemy.orm.Mapped[int]
    readings_empty: sqlalchemy.orm.Mapped[int]
    readings_full: sqlalchemy.orm.Mapped[int]
    # The snapshot at the hour mark. The counts are NULL when the 15-minute row has none
    # (its newest reading was over 5 minutes old) and, like the flags, when that row is missing.
    bikes: sqlalchemy.orm.Mapped[int | None]
    docks: sqlalchemy.orm.Mapped[int | None]
    mechanical: sqlalchemy.orm.Mapped[int | None]
    ebikes: sqlalchemy.orm.Mapped[int | None]
    is_installed: sqlalchemy.orm.Mapped[bool | None]
    is_renting: sqlalchemy.orm.Mapped[bool | None]
    is_returning: sqlalchemy.orm.Mapped[bool | None]
    is_dead: sqlalchemy.orm.Mapped[bool | None]
    # Of the hour's 15-minute rows, how many show the station out of service: not
    # installed, not renting or not returning. The flags are sampled four times an
    # hour, so a closure shorter than 15 minutes can be missed.
    marks_out_of_service: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger
    )


class StationNeighboursHour(Base):
    """What a station's close neighbours did in one hour: the stations within 300 metres.

    Built from the neighbours' own `station_hourly` rows for the same hour (`ts` is
    the hour's END in UTC). A station gets a row only when at least one neighbour
    within 300 metres has a row that hour; about a third of all stations have no
    such neighbour and never appear here.
    """

    __tablename__ = "station_neighbours_hourly"

    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    # Neighbours within 300 metres that have a `station_hourly` row this hour.
    neighbours: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    # Their minute readings added together: all, those with 0 bikes, those with 0 free docks.
    readings_got: sqlalchemy.orm.Mapped[int]
    readings_empty: sqlalchemy.orm.Mapped[int]
    readings_full: sqlalchemy.orm.Mapped[int]
    # How many of them were out of service at one or more of the hour's 15-minute marks.
    neighbours_out_of_service: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.SmallInteger
    )


class NetworkHour(Base):
    """Every station's rider and van counts in one hour, added together (`ts` is the hour's END, UTC).

    Built from `station_hourly`. `stations` is how many stations have a flow row in
    the hour and `flow_marks` how many 15-minute flow rows they have between them:
    4 times `stations` when no row is missing. An hour with fewer is a lower count
    because data is missing, not because fewer people rode.
    """

    __tablename__ = "network_hourly"

    ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    stations: sqlalchemy.orm.Mapped[int]
    flow_marks: sqlalchemy.orm.Mapped[int]
    pickups: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    returns: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    truck_in: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    truck_out: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
