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
    00:00 on 25 December in Paris, belongs to 25 December.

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
