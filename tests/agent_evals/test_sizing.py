"""Code's sizing step run on other flows than Timestral's middle: the eval-side variants.

Every variant keeps code's direction and deadline and sizes with code's own
`needs._turned_away`; only the pick-ups and returns it plays change.
"""

import decimal

import pytest

from velib.agent import tables
from velib.agent.evals import sizing
from velib.agent.job import needs

HIGH = decimal.Decimal("0.50")


def _forecast(
    pickups: dict[bool, float], returns: dict[bool, float], *, middle_is_high: bool
) -> needs.Forecast:
    """Three equal steps; each target's value depends only on whether its level is high.

    High is above 0.50, or 0.50 and above when `middle_is_high`.
    """
    high = lambda level: level >= HIGH if middle_is_high else level > HIGH
    steps = lambda values: [{level: values[high(level)] for level in tables.KNOTS}] * 3
    return needs.Forecast(
        bikes=steps({False: 5.0, True: 5.0}), pickups=steps(pickups), returns=steps(returns)
    )


def _adding(rule: sizing.Rule, bikes: int, docks: int, forecast: needs.Forecast) -> int:
    """The bikes `rule` adds now to a station of `bikes` in `docks`."""
    return sizing.bikes(
        rule, bikes=bikes, docks=docks, direction="add_bikes", at_step=0, forecast=forecast
    )


def test_mean_flows_sizes_on_the_mean_of_the_levels_where_code_sizes_on_the_middle() -> None:
    # 3 of 20, adding. Pick-ups are 1 an hour at the 0.50 level and below, 10 above: the
    # middle is 1, the mean of the 21 levels (11 x 1 + 10 x 10) / 21 = 5.29 an hour.
    # On the middle, 3 bikes last 3 hours: code adds 0. On the mean, 15.86 go in 3
    # hours: 12 bikes leave 0.86 short, 13 cover it.
    forecast = _forecast({False: 1.0, True: 10.0}, {False: 0.0, True: 0.0}, middle_is_high=False)
    assert _adding("code", 3, 20, forecast) == 0
    assert _adding("mean_flows", 3, 20, forecast) == 13


def test_the_level_pairings_differ_when_pick_ups_and_returns_move_apart() -> None:
    # 1 of 10, adding. From the 0.50 level up, 2 pick-ups and 1 return an hour; below it,
    # none. Same level: the net is -1 an hour at 11 levels and 0 at 10, so 2 bikes cover
    # it (as on the middle, which is a high level). Independent: 110 of the 441 pairs have
    # 2 pick-ups and no return (-2 an hour), which takes 5 bikes; 5 bikes overflow no pair,
    # since the pairs with returns only (+1 an hour) reach 1 + 5 + 3 = 9. Mean flows:
    # -0.52 an hour, so 1 bike.
    forecast = _forecast({False: 0.0, True: 2.0}, {False: 0.0, True: 1.0}, middle_is_high=True)
    assert {rule: _adding(rule, 1, 10, forecast) for rule in sizing.RULES} == {
        "code": 2,
        "mean_flows": 1,
        "independent": 5,
        "same_level": 2,
    }


def test_every_variant_plays_codes_own_turned_away(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = needs._turned_away

    def spy(*args: object, **kwargs: object) -> float:
        calls.append(args)
        return real(*args, **kwargs)  # ty: ignore[invalid-argument-type] # passed through as given

    monkeypatch.setattr(needs, "_turned_away", spy)
    forecast = _forecast({False: 0.0, True: 2.0}, {False: 0.0, True: 1.0}, middle_is_high=True)
    for rule in ("mean_flows", "independent", "same_level"):
        calls.clear()
        sizing.bikes(rule, bikes=1, docks=10, direction="add_bikes", at_step=0, forecast=forecast)
        assert calls, rule
