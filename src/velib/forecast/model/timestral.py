"""Runs Timestral on built inputs and returns the forecast as a typed result.

Two calls per run. The demand call forecasts pick-ups and returns together, as the
two variates of one series per station. The availability call forecasts bikes
available on its own. Both look 24 hours ahead in hourly steps.
"""

import dataclasses
import datetime
import enum
from collections.abc import Collection, Sequence
from typing import Any, Final, Protocol

import numpy

from velib.forecast.model.timestral_inputs import (
    GROUP_ROWS,
    CovariateGroup,
    FloatArray,
    ForecastInputs,
)

# The largest Timestral, pinned to one commit of its weights on the Hugging Face Hub.
MODEL_REPO: Final = "mistralai/Timestral-209M"
MODEL_REVISION: Final = "9874d252ab0aae16f7f7c999f98f98d6ad7d8365"
# The levels kept, of the 21 Timestral gives. 0.50 is the middle forecast.
LEVELS: Final = (0.10, 0.25, 0.50, 0.75, 0.90)
ALL_GROUPS: Final = frozenset(CovariateGroup)
# Timestral can forecast twice, once on the series turned upside down, and average the
# two. On 24 past nights that changed the error by less than 0.01 pick-ups an hour and
# doubled the time, and it has two open bugs with 0-or-1 covariates (Timestral issues
# 7 and 9). So it is off.
SYMMETRIC_AVERAGING: Final = False
_KNOWN_GROUPS: Final = (CovariateGroup.CALENDAR, CovariateGroup.WEATHER, CovariateGroup.CLOSURES)
# What a forecast is given unless told otherwise: every group. On 24 past nights the
# past group carried most of what the covariates added, so it is in.
DEFAULT_GROUPS: Final = ALL_GROUPS


class Target(enum.StrEnum):
    """A series that is forecast; stored as plain text in `forecasts.target`."""

    PICKUPS = "pickups"
    RETURNS = "returns"
    BIKES_AVAILABLE = "bikes_available"


class QuantileForecast(Protocol):
    """What a model call returns: one value per series, variate, step and level."""

    @property
    def quantiles(self) -> Any:
        """An array shaped (series, variates, steps, levels)."""
        ...

    @property
    def quantile_levels(self) -> Sequence[float]:
        """The probability level of each entry on the last axis."""
        ...


class QuantileModel(Protocol):
    """The one Timestral method this module calls, so a test can pass a small fake."""

    def forecast(
        self,
        context: FloatArray,
        prediction_length: int,
        *,
        past_covariates: FloatArray | None,
        known_covariates: FloatArray | None,
        symmetric_averaging: bool,
        clip_nonnegative: bool,
    ) -> QuantileForecast:
        """Forecast `prediction_length` steps after `context`, shaped (series, variates, time)."""
        ...


@dataclasses.dataclass(frozen=True, eq=False)
class Forecast:
    """One forecast run's numbers.

    Attributes:
        as_of: The clock of the inputs the forecast was made from.
        station_ids: The stations, in the order of the first axis of `values`.
        target_hours: The hours forecast, each named by its end, in UTC.
        covariate_groups: The covariate groups the model was given.
        values: Shaped (stations, targets, hours, levels), in the order of `targets`
            and of the levels asked for (`LEVELS` unless told otherwise). Never below zero.
        targets: The targets forecast, in `Target`'s order.
    """

    as_of: datetime.datetime
    station_ids: tuple[int, ...]
    target_hours: tuple[datetime.datetime, ...]
    covariate_groups: frozenset[CovariateGroup]
    values: FloatArray
    targets: tuple[Target, ...] = tuple(Target)


def load_model() -> QuantileModel:
    """Load Timestral's weights onto the CPU: about 2 GB of RAM, a few seconds.

    The first call on a machine downloads 837 MB from the Hugging Face Hub; later
    calls read the Hub's local cache. Load once and reuse the model for every forecast.
    """
    # Imported here, not at the top: importing PyTorch takes seconds, and only the
    # process that really forecasts should pay for it.
    import timestral

    return timestral.TimestralForecaster.from_pretrained(
        MODEL_REPO, device="cpu", revision=MODEL_REVISION
    )


def forecast(
    model: QuantileModel,
    inputs: ForecastInputs,
    groups: Collection[CovariateGroup] = DEFAULT_GROUPS,
    *,
    levels: Sequence[float] = LEVELS,
    targets: Collection[Target] = tuple(Target),
) -> Forecast:
    """Forecast every station's targets for the hours of `inputs.target_hours`.

    `groups` names the covariate groups to give the model. The default is all of
    them; the evals switch groups off to measure what each adds. `levels` are the
    quantile levels kept, `targets` the series kept; without pick-ups and returns
    the demand call is skipped. This call computes for seconds and holds the CPU:
    from async code, run it in a thread.

    Raises:
        ValueError: The model does not give one of `levels`, or no target is asked for.
    """
    kept = tuple(target for target in Target if target in targets)
    if not kept:
        raise ValueError("forecast at least one target")
    horizon = len(inputs.target_hours)
    known = _stack(
        [inputs.known[name] for g in _KNOWN_GROUPS if g in groups for name in GROUP_ROWS[g]]
    )
    past = (
        [inputs.past[name] for name in GROUP_ROWS[CovariateGroup.PAST_SERIES]]
        if CovariateGroup.PAST_SERIES in groups
        else []
    )
    # Bikes available say where the day starts, so they are a past covariate of demand.
    # In the availability call they are the target, so they are not a covariate there.
    bikes_as_covariate = [inputs.bikes] if CovariateGroup.PAST_SERIES in groups else []
    parts = []
    if Target.PICKUPS in kept or Target.RETURNS in kept:
        demand = _quantiles(
            model,
            numpy.stack([inputs.pickups, inputs.returns], axis=1),
            _stack(bikes_as_covariate + past),
            known,
            horizon,
            levels,
        )
        parts.append(demand[:, [Target.PICKUPS in kept, Target.RETURNS in kept]])
    if Target.BIKES_AVAILABLE in kept:
        parts.append(
            _quantiles(model, inputs.bikes[:, numpy.newaxis], _stack(past), known, horizon, levels)
        )
    return Forecast(
        as_of=inputs.as_of,
        station_ids=inputs.station_ids,
        target_hours=inputs.target_hours,
        covariate_groups=frozenset(groups),
        values=numpy.concatenate(parts, axis=1),
        targets=kept,
    )


def _stack(rows: Sequence[FloatArray]) -> FloatArray | None:
    """Rows shaped (stations, time) as one array (stations, rows, time); None for no rows."""
    return numpy.stack(rows, axis=1) if rows else None


def _quantiles(
    model: QuantileModel,
    context: FloatArray,
    past: FloatArray | None,
    known: FloatArray | None,
    horizon: int,
    levels: Sequence[float],
) -> FloatArray:
    """One model call; the answer at `levels`, shaped (stations, variates, hours, levels).

    Timestral clips at zero itself when a series' whole history is non-negative. The
    clip here does not depend on that rule: a count is never negative.
    """
    answer = model.forecast(
        context,
        horizon,
        past_covariates=past,
        known_covariates=known,
        symmetric_averaging=SYMMETRIC_AVERAGING,
        clip_nonnegative=True,
    )
    model_levels = list(answer.quantile_levels)
    missing = [level for level in levels if level not in model_levels]
    if missing:
        raise ValueError(f"the model gives no forecast at the levels {missing}")
    kept = numpy.asarray(answer.quantiles, dtype=numpy.float64)[
        ..., [model_levels.index(level) for level in levels]
    ]
    return numpy.maximum(kept, 0.0)
