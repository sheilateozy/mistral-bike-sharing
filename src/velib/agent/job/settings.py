"""The job's frozen settings, read from `day_settings.toml`, and its stations, from `day_stations.toml`."""

import decimal
import importlib.resources
import tomllib
from typing import Final, Literal

import pydantic

from velib.agent.job import anomaly, needs
from velib.agent.review import search

SETTINGS_FILE: Final = "day_settings.toml"
STATIONS_FILE: Final = "day_stations.toml"
# The development set: the first ten stations of the station list.
DEVELOPMENT_STATIONS: Final = 10
# The longest need list agent.needs takes: its rank CHECK allows 1 to 5.
LONGEST_LIST: Final = 5


class NeedListSettings(pydantic.BaseModel):
    """How the need list is made."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")

    threshold: decimal.Decimal
    threshold_chosen_on: str
    length: int = pydantic.Field(ge=1, le=LONGEST_LIST)
    order: needs.Order
    sizing_rule: Literal["middle_flows"]

    @pydantic.field_validator("threshold")
    @classmethod
    def _allowed(cls, value: decimal.Decimal) -> decimal.Decimal:
        """Only a threshold the spec allows: each is a pair of Timestral's levels."""
        if value not in needs.ALLOWED_THRESHOLDS:
            raise ValueError(f"{value} is not an allowed threshold")
        return value


class AnomalySettings(pydantic.BaseModel):
    """The trigger's levels. The code uses its own constants; this records them and must agree."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")

    low_level: decimal.Decimal
    high_level: decimal.Decimal
    min_middle: float
    levels_chosen_on: str

    @pydantic.model_validator(mode="after")
    def _matches_the_code(self) -> AnomalySettings:
        """The file and the trigger's constants say the same thing."""
        if (self.low_level, self.high_level, self.min_middle) != (
            anomaly.LOW,
            anomaly.HIGH,
            anomaly.MIN_MIDDLE,
        ):
            raise ValueError("day_settings.toml's anomaly levels differ from the trigger's")
        return self


class JobSettings(pydantic.BaseModel):
    """Everything in `day_settings.toml`."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")

    need_list: NeedListSettings
    web_search: search.SearchLimits
    anomaly: AnomalySettings


def _read(name: str) -> dict:
    """The TOML file `name` that sits beside the agent package, parsed."""
    text = importlib.resources.files("velib.agent").joinpath(name).read_text("utf-8")
    return tomllib.loads(text)


def job_settings() -> JobSettings:
    """The settings file, checked."""
    return JobSettings.model_validate(_read(SETTINGS_FILE))


def development_stations() -> list[int]:
    """The ten station ids the job runs on, in the station list's order."""
    return [int(station["id"]) for station in _read(STATIONS_FILE)["station"]][
        :DEVELOPMENT_STATIONS
    ]
