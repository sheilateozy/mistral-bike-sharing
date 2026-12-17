"""A stand-in for Open-Meteo: small answers in the exact shapes the real API sends.

Values follow simple formulas in the point index and the time step, so a test can
write the expected number for any row by hand. Each answer has 9 locations, like
the real one, but only a few time steps: the code under test must not assume 200.
"""

import datetime
import json

import httpx2

from velib.collector import fetching
from velib.collector.feeds.weather import GRID, RUN_MODELS

UTC = datetime.UTC
BEAT = datetime.datetime(2026, 12, 12, 13, 50, tzinfo=UTC)

# Six 15-minute steps, 13:00 to 14:15 UTC; the hourly answer covers 13:00, 14:00 and 15:00.
STEP_TIMES = tuple(
    datetime.datetime(2026, 12, 12, 13, 0, tzinfo=UTC) + datetime.timedelta(minutes=15 * step)
    for step in range(6)
)
HOUR_TIMES = tuple(datetime.datetime(2026, 12, 12, 13 + hour, 0, tzinfo=UTC) for hour in range(3))

# (run started, run published) for each model, as epoch seconds.
RUN_TIMES = {
    "meteofrance_arome_france_hd_15min": (1797066000, 1797067841),
    "meteofrance_arome_france_hd": (1797062400, 1797066102),
    "meteofrance_arpege_europe": (1797048000, 1797058980),
}

# The point and step whose temperature and weather code are null in every answer.
NULL_POINT, NULL_STEP = 8, 5


def _epoch(moment: datetime.datetime) -> int:
    return int(moment.timestamp())


def seamless_body(shift: float = 0.0, *, cloud: bool = True) -> bytes:
    """The main 15-minute forecast; `shift` is added to every temperature.

    With `cloud`, each location also carries the model's own hourly cloud cover
    (70 + hour + point, so it can't be mistaken for the best-match answer's 50 + ...).
    Without it, the answer has the shape the collector saved before 14 Dec 2026.
    """
    locations = []
    for point, (latitude, longitude) in enumerate(GRID):
        steps = range(len(STEP_TIMES))
        temperature: list[float | None] = [10.0 + point + step + shift for step in steps]
        weather_code: list[int | None] = [61 if step % 2 else 3 for step in steps]
        if point == NULL_POINT:
            temperature[NULL_STEP] = None
            weather_code[NULL_STEP] = None
        locations.append(
            {
                # The API echoes the grid cell it used, not the point that was asked for.
                "latitude": latitude + 0.0049,
                "longitude": longitude + 0.0049,
                "generationtime_ms": 0.5,
                "utc_offset_seconds": 0,
                "timezone": "GMT",
                "elevation": 35.0,
                "minutely_15_units": {"time": "unixtime", "temperature_2m": "°C"},
                "minutely_15": {
                    "time": [_epoch(moment) for moment in STEP_TIMES],
                    "temperature_2m": temperature,
                    "apparent_temperature": [
                        None if value is None else value - 3.0 for value in temperature
                    ],
                    "precipitation": [0.5 * step for step in steps],
                    "rain": [0.25 * step for step in steps],
                    "snowfall": [0.0 for _ in steps],
                    "weather_code": weather_code,
                    "wind_speed_10m": [12.5 + point for _ in steps],
                    "wind_gusts_10m": [30.0 + point for _ in steps],
                    "relative_humidity_2m": [80 + step for step in steps],
                    "is_day": [1 if step >= 1 else 0 for step in steps],
                },
            }
        )
        if cloud:
            locations[-1]["hourly"] = {
                "time": [_epoch(moment) for moment in HOUR_TIMES],
                "cloud_cover": [70 + hour + point for hour in range(len(HOUR_TIMES))],
            }
    return json.dumps(locations).encode()


def best_match_body() -> bytes:
    """The hourly rain probability and cloud cover answer."""
    hours = range(len(HOUR_TIMES))
    return json.dumps(
        [
            {
                "latitude": latitude + 0.0049,
                "longitude": longitude + 0.0049,
                "hourly": {
                    "time": [_epoch(moment) for moment in HOUR_TIMES],
                    "precipitation_probability": [10 * hour + point for hour in hours],
                    "cloud_cover": [50 + hour + point for hour in hours],
                },
            }
            for point, (latitude, longitude) in enumerate(GRID)
        ]
    ).encode()


def meta_body(model: str) -> bytes:
    """One model's run-times answer."""
    started, published = RUN_TIMES[model]
    return json.dumps(
        {
            "last_run_initialisation_time": started,
            "last_run_availability_time": published,
            "last_run_modification_time": published + 5,
            "temporal_resolution_seconds": 900,
            "update_interval_seconds": 3600,
        }
    ).encode()


def all_bodies(shift: float = 0.0) -> dict[str, bytes]:
    """The five answers of one fetch, keyed by the part name they are saved under."""
    bodies = {
        "forecast_meteofrance_seamless": seamless_body(shift),
        "forecast_best_match": best_match_body(),
    }
    bodies.update({f"meta_{model}": meta_body(model) for model in RUN_MODELS})
    return bodies


class FakeOpenMeteo:
    """Answers each request from prepared bodies; parts in `failing` always answer 503.

    Every request is kept in `requests`, so tests can check what was asked for.
    """

    def __init__(self, bodies: dict[str, bytes], failing: frozenset[str] = frozenset()) -> None:
        self.bodies = bodies
        self.failing = failing
        self.requests: list[httpx2.Request] = []

    @staticmethod
    def part(request: httpx2.Request) -> str:
        """The part a request asks for: by the model in the path or in the `models` parameter."""
        if request.url.path.endswith("/meta.json"):
            return "meta_" + request.url.path.split("/")[2]
        return "forecast_" + request.url.params["models"]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Record the request and answer it, or fail it if its part is in `failing`."""
        self.requests.append(request)
        part = self.part(request)
        if part in self.failing:
            return httpx2.Response(503)
        return httpx2.Response(200, content=self.bodies[part])

    def client(self) -> httpx2.AsyncClient:
        """The collector's own HTTP client, wired to this fake instead of the network."""
        return fetching.make_http_client(transport=httpx2.MockTransport(self))
