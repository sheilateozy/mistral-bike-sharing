"""Paired agent-minus-code differences: counts, day-clustered error bars, the sign-flip test, sample size."""

import datetime

import pytest

from velib.agent.evals.stats import decisions_needed, paired

D1, D2, D3 = (datetime.date(2026, 11, day) for day in (20, 21, 22))


def test_counts_wins_losses_and_ties_per_decision() -> None:
    found = paired({D1: [-1.0, 0.0, 0.0], D2: [2.0]})
    assert (found.decisions, found.days) == (4, 2)
    assert (found.better, found.worse, found.same) == (1, 1, 2)
    assert found.mean == pytest.approx(0.25)


def test_one_day_gives_no_range_and_no_test() -> None:
    found = paired({D1: [-1.0, -2.0]})
    assert (found.low, found.high, found.p_value) == (None, None, None)


def test_clustered_range_and_exact_sign_flip_over_days() -> None:
    days = {D1: [1.0, 1.0], D2: [2.0], D3: [0.0, 0.0, 3.0]}
    found = paired(days, min_days=3)
    # Mean 7/6. Day sums of (d - mean): 2 - 14/6, 2 - 7/6, 3 - 21/6 -> -1/3, 5/6, -1/2.
    # Variance = 3/2 * (1/9 + 25/36 + 1/4) / 36; t(2) at 97.5% is 4.303.
    se = (1.5 * (1 / 9 + 25 / 36 + 1 / 4) / 36) ** 0.5
    assert found.mean == pytest.approx(7 / 6)
    assert found.low == pytest.approx(7 / 6 - 4.303 * se, abs=1e-3)
    assert found.high == pytest.approx(7 / 6 + 4.303 * se, abs=1e-3)
    # Day sums 2, 2, 3 all positive: of 8 sign patterns only all-plus and all-minus reach 7.
    assert found.p_value == pytest.approx(2 / 8)


def test_decisions_needed_grows_with_the_spread_and_shrinks_with_the_effect() -> None:
    # (1.96 + 0.8416)^2 * 2^2 / 0.5^2 = 125.6 -> 126.
    assert decisions_needed(sd=2.0, effect=0.5) == 126
    assert decisions_needed(sd=2.0, effect=0.25) > decisions_needed(sd=2.0, effect=0.5)
