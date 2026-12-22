from datetime import date, timedelta

import numpy as np

from coverage_check import (
    by_group,
    coverage_table,
    flagged_days,
    null_flags,
    simulate_coverage,
)

DAYS = [date(2026, 11, 30) + timedelta(days=i) for i in range(21)]


def _series(rates, seed=0, drop_day=None, brand="X"):
    """One brand's series_arrays entry: prompts × 21 days, 2 answers each."""
    rng = np.random.default_rng(seed)
    n = np.full((len(rates), 21), 2.0)
    k = rng.binomial(2, np.array(rates)[:, None], size=n.shape).astype(float)
    if drop_day is not None:
        k[:, drop_day] = 0
    return {("gemini", "cars", brand): ([f"p{i}" for i in range(len(rates))], DAYS, n, k)}


def test_coverage_is_high_when_prompts_agree_and_wilson_fails_when_they_do_not():
    n = np.full((2, 12), 42.0)
    k = np.array([[21.0] * 12, [42.0] * 6 + [0.0] * 6])
    cov = simulate_coverage(n, k, 400, np.random.default_rng(1))
    assert cov["adjusted"][0] > 0.95  # no clustering: t instead of z only widens it
    assert cov["adjusted"][1] > 0.9 and cov["wilson"][1] < 0.6
    assert np.allclose(cov["adjusted"] + cov["above"] + cov["below"], 1)


def test_coverage_misses_a_brand_named_by_one_prompt_when_its_draw_is_unlucky():
    # One of 12 prompts always names the brand, so 35% of draws never see it; the borrowed
    # design effect (DECISIONS #225) must keep those intervals from collapsing to 0.
    n = np.full((2, 12), 42.0)
    k = np.array([[42.0] + [0.0] * 11, [42.0] * 6 + [0.0] * 6])
    cov = simulate_coverage(n, k, 400, np.random.default_rng(2))
    assert cov["adjusted"][0] > 0.8


def test_table_does_not_depend_on_the_other_groups():
    a = _series([0.2, 0.5, 0.8])
    b = {("openai", *key[1:]): v for key, v in _series([0.1, 0.4, 0.9], seed=1).items()}
    alone = coverage_table(a, 50)
    together = coverage_table(by_group(a | b)[("gemini", "cars")], 50)
    assert alone == together and alone[0]["prompts_naming"] == 3


def test_flagged_day_reports_the_rate_before_and_after_it():
    series = _series([0.3, 0.5, 0.7] * 4, drop_day=10)
    flags = [f for f in flagged_days(series) if f["day"] == DAYS[10]]
    assert len(flags) == 1 and flags[0]["rate"] == 0
    assert flags[0]["n_before"] == flags[0]["n_after"] == 240
    assert flags[0]["rate_before"] > 0.4 and flags[0]["rate_after"] > 0.4


def test_first_day_has_no_rate_before_it():
    flags = [f for f in flagged_days(_series([0.3, 0.5, 0.7] * 4, drop_day=0))
             if f["day"] == DAYS[0]]
    assert flags[0]["rate_before"] is None and flags[0]["rate_after"] > 0.4


def test_shuffling_days_removes_a_shared_drop():
    # Every prompt drops on the same day; shuffled, the zeros scatter over the panel.
    series = _series([0.3, 0.5, 0.7] * 4, drop_day=10)
    null = null_flags(series, 200)
    assert len(flagged_days(series)) >= 1 and null.mean() < 0.5
