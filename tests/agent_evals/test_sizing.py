"""Code's sizing step run on other flows than Timestral's middle: the eval-side variants.

Every variant keeps code's direction and deadline and sizes with code's own
`needs._turned_away`; only the pick-ups and returns it plays change.
"""

import decimal
from collections.abc import Callable

import pytest

from velib.agent import tables
from velib.agent.evals import sizing
from velib.agent.evals.replay import HourRiders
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
        "weighted_mean": 1,  # the levels from 0.50 up weigh 0.525: -0.525 an hour
        "independent": 5,
        "same_level": 2,
        "usual_floor": 2,  # no usual value given: code's own sizing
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


def _by_level(
    pickups: Callable[[decimal.Decimal], float], returns: Callable[[decimal.Decimal], float]
) -> needs.Forecast:
    """Three equal steps whose pick-ups and returns at each level are given by a function."""
    steps = lambda value: [{level: value(level) for level in tables.KNOTS}] * 3
    return needs.Forecast(
        bikes=steps(lambda _: 5.0), pickups=steps(pickups), returns=steps(returns)
    )


def test_same_level_pairs_a_level_with_itself() -> None:
    # 5 of 40, adding. Above the 0.50 level, 10 pick-ups and 10 returns an hour; at and
    # below it, none. A level with itself always nets 0: no bikes. (Pairing each pick-up
    # level with the middle return, 0, would need 25.) Independent: 110 pairs net -10 an
    # hour (25 bikes cover them), 110 net +10 (overflow beyond 5 bikes), so any number from
    # 5 to 25 is as good on average; the smallest is 5.
    busy = lambda level: 10.0 if level > HIGH else 0.0
    forecast = _by_level(busy, busy)
    assert _adding("same_level", 5, 40, forecast) == 0
    assert _adding("independent", 5, 40, forecast) == 5


def test_independent_takes_the_mean_over_pairs_not_the_worst_pair() -> None:
    # 50 of 100, adding. 30 pick-ups an hour at the 0.95 and 0.99 levels, 30 returns at
    # 0.99, none elsewhere. 40 pairs empty the station (40 - x riders lost), 19 overflow it
    # (40 + x lost). On average each bike saves more than it costs up to 40 bikes, so 40;
    # the worst pair alone would say 0.
    forecast = _by_level(
        lambda level: 30.0 if level >= decimal.Decimal("0.95") else 0.0,
        lambda level: 30.0 if level == decimal.Decimal("0.99") else 0.0,
    )
    assert _adding("independent", 50, 100, forecast) == 40


def test_usual_floor_sizes_the_driving_side_on_the_larger_of_the_middle_and_the_usual() -> None:
    # 3 of 20, adding: pick-ups drive the move. The middle is 1 an hour; the usual pick-ups
    # are 6, 0.5 and 6 an hour, so the floor plays 6, 1 and 6: 13 over 3 hours, and
    # 3 + x - 13 >= 0 needs x = 10. The usual returns (9 an hour) are never used,
    # since returns don't drive an add. Without a usual value, the variant is code's sizing.
    forecast = _forecast({False: 1.0, True: 1.0}, {False: 0.0, True: 0.0}, middle_is_high=False)
    usual = [HourRiders(6.0, 9.0), HourRiders(0.5, 9.0), HourRiders(6.0, 9.0)]
    size = lambda found: sizing.bikes(
        "usual_floor",
        bikes=3,
        docks=20,
        direction="add_bikes",
        at_step=0,
        forecast=forecast,
        usual=found,
    )
    assert size(usual) == 10
    assert size(None) == _adding("code", 3, 20, forecast) == 0


def test_usual_floor_when_removing_floors_the_returns_and_never_the_pick_ups() -> None:
    # 15 of 20, removing: returns drive the move. The middle is 1 pick-up and 2 returns an
    # hour. Usual returns of 6, 1 and 6 floor the returns to 6, 2 and 6: the count after
    # removing x goes 15 - x + 5, + 1, + 5, so 26 - x <= 20 needs x = 6. Flooring with min
    # (2, 1, 2) gives 17 - x <= 20, so 0; flooring the usual pick-ups (5 an hour) instead
    # drains the station, so 0 too. On the middle alone: 18 <= 20, so 0.
    forecast = _forecast({False: 1.0, True: 1.0}, {False: 2.0, True: 2.0}, middle_is_high=False)
    usual = [HourRiders(5.0, 6.0), HourRiders(5.0, 1.0), HourRiders(5.0, 6.0)]
    size = lambda rule, found: sizing.bikes(
        rule,
        bikes=15,
        docks=20,
        direction="remove_bikes",
        at_step=0,
        forecast=forecast,
        usual=found,
    )
    assert size("usual_floor", usual) == 6
    assert size("code", None) == 0


def test_the_level_weights_are_the_share_of_outcomes_each_level_stands_for() -> None:
    weights = {float(level): weight for level, weight in sizing.LEVEL_WEIGHTS.items()}
    ends = {0.01: 0.03, 0.99: 0.03, 0.05: 0.045, 0.95: 0.045}
    assert weights == pytest.approx(
        {float(level): ends.get(float(level), 0.05) for level in tables.KNOTS}
    )
    assert sum(weights.values()) == pytest.approx(1.0)


def test_weighted_mean_gives_each_level_its_share_where_mean_flows_gives_equal_weight() -> None:
    # 3 of 20, adding. Pick-ups are 100 an hour at the 0.99 level and 0 below. The plain
    # mean is 100 / 21 = 4.76 an hour, 14.29 in 3 hours: 12 bikes cover it. The weighted
    # mean is 0.03 x 100 = 3 an hour, 9 in 3 hours: 6 bikes cover it. The middle is 0.
    top = {level: (100.0 if level == max(tables.KNOTS) else 0.0) for level in tables.KNOTS}
    zero = dict.fromkeys(tables.KNOTS, 0.0)
    forecast = needs.Forecast(
        bikes=[dict.fromkeys(tables.KNOTS, 5.0)] * 3, pickups=[top] * 3, returns=[zero] * 3
    )
    assert _adding("code", 3, 20, forecast) == 0
    assert _adding("mean_flows", 3, 20, forecast) == 12
    assert _adding("weighted_mean", 3, 20, forecast) == 6


def test_weighted_mean_weights_the_returns_too() -> None:
    # 17 of 20 (3 free docks), removing. Returns are 100 an hour at the 0.99 level and 0
    # below. Plain mean: 14.29 in 3 hours, so 12 bikes must go (11 leave 14 free, 0.29
    # short). Weighted: 9 in 3 hours, so 6. The middle is 0: code removes 0.
    top = {level: (100.0 if level == max(tables.KNOTS) else 0.0) for level in tables.KNOTS}
    zero = dict.fromkeys(tables.KNOTS, 0.0)
    forecast = needs.Forecast(
        bikes=[dict.fromkeys(tables.KNOTS, 17.0)] * 3, pickups=[zero] * 3, returns=[top] * 3
    )
    removing = lambda rule: sizing.bikes(
        rule, bikes=17, docks=20, direction="remove_bikes", at_step=0, forecast=forecast
    )
    assert {rule: removing(rule) for rule in ("code", "mean_flows", "weighted_mean")} == {
        "code": 0,
        "mean_flows": 12,
        "weighted_mean": 6,
    }
