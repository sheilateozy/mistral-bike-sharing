"""The calendar of Paris days, and where each station is and which stations are near it."""

import datetime
import json
import pathlib

import httpx2
import sqlalchemy

from tests.bulk import SessionFactory
from velib import db
from velib.backfill import reference
from velib.collector import fetching
from velib.models import CalendarDay, Station, StationFacts, StationNeighbour

HOLIDAYS = {"2026-11-01": "Toussaint", "2026-11-11": "11 novembre", "2027-05-01": "1er mai"}
# As the ministry's API gives them with timezone=Europe/Paris: local midnights.
SCHOOL = [
    {
        "description": "Vacances de la Toussaint",
        "population": "-",
        "start_date": "2026-10-17T00:00:00+02:00",
        "end_date": "2026-11-02T00:00:00+01:00",
    },
    {
        "description": "Pont de l'Ascension",
        "population": "-",
        "start_date": "2027-05-07T00:00:00+02:00",
        "end_date": "2027-05-07T00:00:00+02:00",
    },
    {
        "description": "Vacances d'Été",
        "population": "Enseignants",
        "start_date": "2027-04-01T00:00:00+02:00",
        "end_date": "2027-04-30T00:00:00+02:00",
    },
]


def day(text: str) -> datetime.date:
    """A date from its ISO text."""
    return datetime.date.fromisoformat(text)


def calendar(first: str, last: str) -> dict[datetime.date, dict[str, object]]:
    """The calendar rows from `first` to `last`, by day."""
    rows = reference.calendar_rows(HOLIDAYS, SCHOOL, day(first), day(last))
    return {row["day"]: row for row in rows}


def test_every_day_gets_one_row_with_its_kind_of_day() -> None:
    rows = calendar("2026-11-06", "2026-11-11")

    assert list(rows) == [day("2026-11-06") + datetime.timedelta(days=n) for n in range(6)]
    assert [row["day_type"] for row in rows.values()] == [
        "working_day",  # Friday
        "saturday",
        "sunday_or_holiday",
        "working_day",
        "working_day",
        "sunday_or_holiday",  # Wednesday 11 November
    ]
    assert rows[day("2026-11-11")]["holiday_name"] == "11 novembre"
    assert rows[day("2026-11-11")]["is_public_holiday"] is True
    assert rows[day("2026-11-10")]["holiday_name"] is None


def test_a_public_holiday_on_a_saturday_counts_as_a_sunday_or_holiday() -> None:
    row = calendar("2027-05-01", "2027-05-01")[day("2027-05-01")]

    assert (row["day_type"], row["is_public_holiday"]) == ("sunday_or_holiday", True)


def test_school_holidays_run_from_the_day_after_classes_end_to_the_day_before_they_resume() -> None:
    rows = calendar("2026-10-16", "2026-11-02")

    on_holiday = [date for date, row in rows.items() if row["is_school_holiday"]]
    # Classes end after school on Saturday 17 October and resume on Monday 2 November.
    assert (on_holiday[0], on_holiday[-1]) == (day("2026-10-18"), day("2026-11-01"))
    assert len(on_holiday) == 15
    assert rows[day("2026-10-20")]["school_holiday_name"] == "Vacances de la Toussaint"
    # A school holiday doesn't change the kind of day.
    assert rows[day("2026-10-20")]["day_type"] == "working_day"


def test_a_one_day_break_is_that_day_and_teachers_only_dates_are_ignored() -> None:
    rows = calendar("2027-04-10", "2027-05-08")

    assert [date for date, row in rows.items() if row["is_school_holiday"]] == [day("2027-05-07")]


def test_a_utc_mark_belongs_to_the_paris_day_of_its_moment() -> None:
    utc = datetime.UTC
    # 23:00 UTC on 24 December is midnight in Paris: already the 25th.
    assert reference.paris_day(datetime.datetime(2026, 12, 24, 23, 0, tzinfo=utc)) == day(
        "2026-12-25"
    )
    assert reference.paris_day(datetime.datetime(2026, 12, 24, 22, 45, tzinfo=utc)) == day(
        "2026-12-24"
    )
    # In summer Paris is 2 hours ahead, so the day turns at 22:00 UTC.
    assert reference.paris_day(datetime.datetime(2027, 7, 13, 22, 0, tzinfo=utc)) == day(
        "2027-07-14"
    )


def square(west: float, south: float, east: float, north: float) -> list[list[list[float]]]:
    """A GeoJSON polygon's rings for a box; GeoJSON points are [longitude, latitude]."""
    return [[[west, south], [east, south], [east, north], [west, north], [west, south]]]


AREAS = {
    "type": "FeatureCollection",
    "features": [
        {
            "properties": {"code": "75104", "nom": "Paris 4e Arrondissement"},
            "geometry": {"type": "Polygon", "coordinates": square(2.34, 48.85, 2.37, 48.86)},
        },
        {
            # Two separate pieces, the second with a hole in it.
            "properties": {"code": "94041", "nom": "Ivry-sur-Seine"},
            "geometry": {
                "type": "MultiPolygon",
                "coordinates": [
                    square(2.37, 48.80, 2.40, 48.82),
                    [*square(2.40, 48.80, 2.50, 48.90), *square(2.44, 48.84, 2.46, 48.86)],
                ],
            },
        },
    ],
}


def test_a_point_gets_the_area_whose_outline_contains_it() -> None:
    areas = reference.areas([AREAS])

    assert reference.area_of(48.855, 2.35, areas) == ("75104", "Paris 4e Arrondissement")
    assert reference.area_of(48.81, 2.38, areas) == ("94041", "Ivry-sur-Seine")
    assert reference.area_of(48.89, 2.49, areas) == ("94041", "Ivry-sur-Seine")
    # In the hole, and outside everything.
    assert reference.area_of(48.85, 2.45, areas) is None
    assert reference.area_of(48.90, 2.30, areas) is None


def test_neighbours_are_the_stations_within_600_metres_listed_both_ways() -> None:
    # 0.005 degrees of latitude is 556 m; 0.006 is 667 m.
    places = {1: (48.85, 2.35), 2: (48.855, 2.35), 3: (48.861, 2.35), 4: (48.95, 2.35)}

    rows = reference.neighbour_rows(places, within_m=600.0)

    assert [(row["station_id"], row["neighbour_id"]) for row in rows] == [(1, 2), (2, 1)]
    assert round(rows[0]["distance_m"]) == 556


class FakeOfficialSites:
    """The three official sites: answers with small made-up files and keeps the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Answer by host: holidays, school calendar, or outlines."""
        self.requests.append(request)
        if request.url.host == "calendrier.api.gouv.fr":
            return httpx2.Response(200, json=HOLIDAYS)
        if request.url.host == "data.education.gouv.fr":
            return httpx2.Response(200, json=SCHOOL)
        return httpx2.Response(200, json=AREAS)


async def test_the_reference_step_saves_the_official_files_and_loads_the_three_tables_once(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    listed = datetime.datetime(2026, 12, 12, tzinfo=datetime.UTC)
    stations = [
        {"station_id": 1, "station_code": "4010", "latitude": 48.855, "longitude": 2.35},
        {"station_id": 2, "station_code": "4011", "latitude": 48.857, "longitude": 2.35},
        {"station_id": 3, "station_code": "42010", "latitude": 48.81, "longitude": 2.38},
        {"station_id": 4, "station_code": "99001", "latitude": 48.90, "longitude": 2.30},
    ]
    async with session_factory() as session, session.begin():
        await db.upsert(
            session,
            Station,
            [{**row, "name": "x", "capacity": 20, "listed_at": listed} for row in stations],
        )
    fake = FakeOfficialSites()

    async def run() -> dict[str, int]:
        async with fetching.make_http_client(transport=httpx2.MockTransport(fake)) as client:
            await reference.fetch(client, tmp_path)
        return await reference.load(
            tmp_path, day("2026-10-01"), day("2026-11-30"), session_factory=session_factory
        )

    first, second = await run(), await run()

    assert first == {"calendar_days": 61, "station_facts": 3, "station_neighbours": 2}
    assert second == {"calendar_days": 0, "station_facts": 0, "station_neighbours": 0}
    assert json.loads((tmp_path / "public_holidays.json").read_text()) == HOLIDAYS
    async with session_factory() as session:
        facts = (
            await session.execute(
                sqlalchemy.select(StationFacts.station_id, StationFacts.area_code).order_by(
                    StationFacts.station_id
                )
            )
        ).all()
        days = await session.scalar(sqlalchemy.select(sqlalchemy.func.count(CalendarDay.day)))
        pairs = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count(StationNeighbour.station_id))
        )
    # Station 4 is inside no outline, so it gets no row rather than a guess.
    assert [tuple(row) for row in facts] == [(1, "75104"), (2, "75104"), (3, "94041")]
    assert (days, pairs) == (61, 2)
    # Nothing about us goes out: each request is a plain GET of a public file.
    assert all(request.method == "GET" for request in fake.requests)
