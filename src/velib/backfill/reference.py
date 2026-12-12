"""Load the slow-changing facts: the calendar of Paris days, and where each station is.

Three official open-data sources, all under France's Licence Ouverte 2.0:

- public holidays: the government's "Jours fériés" list (Etalab),
  calendrier.api.gouv.fr, mainland France;
- school holidays: the Education Ministry's school calendar,
  data.education.gouv.fr, for Paris (school zone C);
- area outlines: the government's geo API, geo.api.gouv.fr, built on INSEE's
  official geographic code: the 20 Paris arrondissements, and every commune of
  the six departments around Paris that have Vélib' stations.

`fetch` saves each answer in a folder exactly as it arrived; `load` builds the
rows from those files and adds the ones that aren't in the database yet.
"""

import asyncio
import datetime
import itertools
import json
import math
import pathlib
import zoneinfo
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import httpx2
import sqlalchemy
import structlog

from velib.backfill import load as loading
from velib.collector import fetching
from velib.models import CalendarDay, DayType, Station, StationFacts, StationNeighbour

log = structlog.get_logger()

PARIS = zoneinfo.ZoneInfo("Europe/Paris")
NEIGHBOUR_METRES = 600.0
_EARTH_RADIUS_M = 6_371_008.8  # the mean radius, as the haversine formula wants
_DAY = datetime.timedelta(days=1)
_SATURDAY, _SUNDAY = 5, 6
_GEO = "https://geo.api.gouv.fr"
_OUTLINE = {"format": "geojson", "geometry": "contour", "fields": "code,nom"}
# Paris is fetched as its 20 arrondissements; then the departments around it.
_DEPARTMENTS = ("92", "93", "94", "78", "91", "95")
_SOURCES: dict[str, tuple[str, dict[str, str]]] = {
    "public_holidays.json": ("https://calendrier.api.gouv.fr/jours-feries/metropole.json", {}),
    "school_holidays_paris.json": (
        (
            "https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/"
            "fr-en-calendrier-scolaire/exports/json"
        ),
        {"where": 'location="Paris"', "timezone": "Europe/Paris"},
    ),
    "areas_paris.json": (
        f"{_GEO}/communes",
        {"type": "arrondissement-municipal", "codeParent": "75056", **_OUTLINE},
    ),
    **{
        f"areas_{code}.json": (f"{_GEO}/departements/{code}/communes", dict(_OUTLINE))
        for code in _DEPARTMENTS
    },
}

type Ring = list[tuple[float, float]]
# An area's code and name, and its outline as pieces, each a list of rings (outer, then holes).
type Area = tuple[str, str, list[list[Ring]]]


async def fetch(
    client: httpx2.AsyncClient, folder: pathlib.Path, pause_seconds: float = 0.0
) -> int:
    """Save each official file in `folder`, replacing an older copy; returns how many."""
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    for name, (url, params) in _SOURCES.items():
        body = await fetching.get(client, url, params)
        json.loads(body)  # a file that isn't JSON must fail here, not at load time
        (folder / name).write_bytes(body)
        log.info("reference_file_saved", file=name, size=len(body))
        await asyncio.sleep(pause_seconds)
    return len(_SOURCES)


def paris_day(moment: datetime.datetime) -> datetime.date:
    """The Paris calendar day a moment falls in; use it to join a UTC mark to `calendar_days`."""
    return moment.astimezone(PARIS).date()


def _school_days(records: Iterable[Mapping[str, Any]]) -> dict[datetime.date, str]:
    """Each school-holiday day of pupils, with the holiday's name.

    The ministry gives the day classes end (pupils leave after school) and the
    day they resume (in the morning), so the days off are those in between. A
    record whose two dates are the same is a single day off. Records for
    teachers only are skipped.
    """
    days: dict[datetime.date, str] = {}
    for record in records:
        if record["population"] not in ("-", "Élèves") or not record["end_date"]:
            continue
        leave = paris_day(datetime.datetime.fromisoformat(record["start_date"]))
        back = paris_day(datetime.datetime.fromisoformat(record["end_date"]))
        first, last = (leave, back) if leave == back else (leave + _DAY, back - _DAY)
        while first <= last:
            days[first] = record["description"]
            first += _DAY
    return days


def calendar_rows(
    holidays: Mapping[str, str],
    school_records: Iterable[Mapping[str, Any]],
    first: datetime.date,
    last: datetime.date,
) -> list[dict[str, Any]]:
    """One `calendar_days` row for each day from `first` to `last`.

    `holidays` maps an ISO date to the public holiday's name; `school_records`
    are the ministry's rows for Paris, with their times in Paris time.
    """
    school = _school_days(school_records)
    rows = []
    day = first
    while day <= last:
        holiday = holidays.get(day.isoformat())
        if holiday or day.weekday() == _SUNDAY:
            day_type = DayType.SUNDAY_OR_HOLIDAY
        elif day.weekday() == _SATURDAY:
            day_type = DayType.SATURDAY
        else:
            day_type = DayType.WORKING_DAY
        rows.append(
            {
                "day": day,
                "day_type": day_type.value,
                "is_public_holiday": holiday is not None,
                "is_school_holiday": day in school,
                "holiday_name": holiday,
                "school_holiday_name": school.get(day),
            }
        )
        day += _DAY
    return rows


def areas(collections: Iterable[Mapping[str, Any]]) -> list[Area]:
    """The areas in some GeoJSON feature collections, in the order given."""
    found: list[Area] = []
    for collection in collections:
        for feature in collection["features"]:
            geometry = feature["geometry"]
            pieces = (
                [geometry["coordinates"]]
                if geometry["type"] == "Polygon"
                else geometry["coordinates"]
            )
            outline = [[[(x, y) for x, y, *_ in ring] for ring in piece] for piece in pieces]
            found.append((feature["properties"]["code"], feature["properties"]["nom"], outline))
    return found


def _inside(longitude: float, latitude: float, rings: Sequence[Ring]) -> bool:
    """Whether a point is inside a polygon piece: inside its outer ring and outside its holes.

    The even-odd rule: a line from the point crosses the rings an odd number of times.
    """
    inside = False
    for ring in rings:
        for (x1, y1), (x2, y2) in itertools.pairwise(ring):
            if (y1 > latitude) != (y2 > latitude) and longitude < x1 + (latitude - y1) * (
                x2 - x1
            ) / (y2 - y1):
                inside = not inside
    return inside


def area_of(latitude: float, longitude: float, known: Sequence[Area]) -> tuple[str, str] | None:
    """The code and name of the first area whose outline contains the point; None if none does."""
    for code, name, pieces in known:
        if any(_inside(longitude, latitude, rings) for rings in pieces):
            return code, name
    return None


def _metres(here: tuple[float, float], there: tuple[float, float]) -> float:
    """The distance between two (latitude, longitude) points along the Earth's surface."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*here, *there))
    half = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(half))


def neighbour_rows(
    places: Mapping[int, tuple[float, float]], within_m: float = NEIGHBOUR_METRES
) -> list[dict[str, Any]]:
    """Every ordered pair of different stations at most `within_m` apart, with the distance.

    `places` maps a station id to its (latitude, longitude). Sorted by station, then neighbour.
    """
    rows = []
    ids = sorted(places)
    for index, one in enumerate(ids):
        for other in ids[index + 1 :]:
            distance = _metres(places[one], places[other])
            if distance <= within_m:
                rows.append({"station_id": one, "neighbour_id": other, "distance_m": distance})
                rows.append({"station_id": other, "neighbour_id": one, "distance_m": distance})
    return sorted(rows, key=lambda row: (row["station_id"], row["neighbour_id"]))


def _code_agrees(station_code: str, area_code: str) -> bool | None:
    """Whether a Paris station's code names the arrondissement its outline gave; None elsewhere.

    Paris station codes are the arrondissement number followed by three digits.
    """
    if not area_code.startswith("751") or not station_code.isdigit():
        return None
    return int(station_code) // 1000 == int(area_code) - 75100


async def load(
    folder: pathlib.Path,
    first: datetime.date,
    last: datetime.date,
    *,
    session_factory: loading.SessionFactory,
) -> dict[str, int]:
    """Fill `calendar_days` (`first` to `last`), `station_facts` and `station_neighbours`.

    Reads the files `fetch` saved in `folder` and the stations in the database.
    Adds only rows that aren't there yet and returns how many per table. A
    station inside no outline gets no `station_facts` row, and is logged.
    """
    holidays = json.loads((folder / "public_holidays.json").read_bytes())
    school = json.loads((folder / "school_holidays_paris.json").read_bytes())
    known = areas(
        json.loads((folder / name).read_bytes()) for name in _SOURCES if name.startswith("areas_")
    )
    async with session_factory() as session:
        stations = (await session.scalars(sqlalchemy.select(Station))).all()
    facts = []
    agree = {True: 0, False: 0}
    for station in stations:
        area = area_of(station.latitude, station.longitude, known)
        if area is None:
            log.warning("station_in_no_area", station_id=station.station_id)
            continue
        facts.append({"station_id": station.station_id, "area_code": area[0], "area_name": area[1]})
        verdict = _code_agrees(station.station_code, area[0])
        if verdict is not None:
            agree[verdict] += 1
    log.info(
        "station_codes_checked",
        paris_stations=agree[True] + agree[False],
        code_names_the_same_arrondissement=agree[True],
    )
    neighbours = neighbour_rows(
        {station.station_id: (station.latitude, station.longitude) for station in stations}
    )
    added = {}
    async with session_factory() as session, session.begin():
        for model, rows in (
            (CalendarDay, calendar_rows(holidays, school, first, last)),
            (StationFacts, facts),
            (StationNeighbour, neighbours),
        ):
            added[model.__tablename__] = await loading.insert_new(session, model, rows)
    return added
