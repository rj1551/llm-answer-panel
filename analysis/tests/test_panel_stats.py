import math

import numpy as np
import pytest

from panel_stats import (
    Variance,
    _pooled_rho_draws,
    adjusted_wilson,
    budget_half_width,
    cluster_bootstrap,
    fisher_exact,
    p_chart,
    pooled_rho,
    pooled_rho_interval,
    t975,
    variance_components,
    weekly_shifts,
    wilson,
    wilson_half_width,
)


def _prompts(rng, mu, rho, prompts=12, answers=42):
    """Beta-binomial prompts: true rates with mean mu and intraclass correlation rho."""
    a, b = mu * (1 / rho - 1), (1 - mu) * (1 / rho - 1)
    rates = rng.beta(a, b, prompts)
    return np.full(prompts, answers), rng.binomial(answers, rates), rates


@pytest.mark.parametrize("k, n, low, high", [
    (5, 10, 0.2366, 0.7634), (0, 10, 0.0, 0.2775), (10, 10, 0.7225, 1.0),
])
def test_wilson_matches_textbook_values_and_the_dbt_macro(k, n, low, high):
    # Same cases as dbt/tests/assert_wilson_interval_known_values.sql.
    lo, hi = wilson(k, n)
    assert lo == pytest.approx(low, abs=1e-4) and hi == pytest.approx(high, abs=1e-4)


def test_wilson_is_nan_without_samples():
    assert all(math.isnan(x) for x in wilson(0, 0))


def test_wilson_needs_about_385_samples_for_five_points_at_one_half():
    # SPEC §1: n = 1.96² · 0.25 / 0.05² ≈ 384.
    assert wilson_half_width(0.5, 385) < 0.05 < wilson_half_width(0.5, 300)


def test_rho_is_one_when_prompts_fully_decide_the_answer():
    # Each prompt always or never mentions the brand: reruns add no information.
    v = variance_components(n=[4, 4, 4, 4], k=[4, 0, 4, 0])
    assert v.within == 0 and v.rho == 1
    assert v.design_effect == pytest.approx(4)  # 1 + (4 − 1) · 1


def test_rho_is_zero_when_prompts_share_one_rate():
    # Identical per-prompt rates: the between estimate is negative by construction.
    v = variance_components(n=[4, 4, 4, 4], k=[2, 2, 2, 2])
    assert v.between < 0 and v.rho == 0 and v.design_effect == 1


def test_rho_hand_computed_example():
    # p_i = 1, 0.5, 0, 0.5 with 2 answers each: p̄ = 0.5, MSB = 2·(0.25+0+0.25+0)/3 = 1/3,
    # MSW = (0 + 2·0.25 + 0 + 2·0.25)/(8 − 4) = 0.25, n0 = 2, σ²_b = (1/3 − 1/4)/2 = 1/24.
    v = variance_components(n=[2, 2, 2, 2], k=[2, 1, 0, 1])
    assert v.between == pytest.approx(1 / 24) and v.within == pytest.approx(0.25)
    assert v.rho == pytest.approx((1 / 24) / (1 / 24 + 0.25))


def test_rho_is_nan_without_variation_or_enough_prompts():
    assert math.isnan(variance_components(n=[2, 2, 2], k=[0, 0, 0]).rho)
    assert math.isnan(variance_components(n=[6], k=[3]).rho)


def test_rho_recovers_a_known_value_from_simulated_prompts():
    # Beta-binomial: prompt rates ~ Beta with mean 0.3 and ρ = 1 / (a + b + 1) = 0.25.
    rng = np.random.default_rng(1)
    a, b = 0.9, 2.1
    rates = rng.beta(a, b, size=4000)
    k = rng.binomial(10, rates)
    v = variance_components(n=np.full(4000, 10), k=k)
    assert v.rho == pytest.approx(0.25, abs=0.02)


def test_pooled_rho_weights_brands_by_their_variance():
    high = Variance(between=0.09, within=0.01, n0=2, n_prompts=10, n_answers=20)
    none = Variance(between=-0.01, within=0.10, n0=2, n_prompts=10, n_answers=20)
    assert pooled_rho([high, none]) == pytest.approx(0.09 / 0.20)
    assert math.isnan(pooled_rho([Variance(math.nan, math.nan, math.nan, 1, 2)]))


def test_bootstrap_is_reproducible_and_brackets_the_rate():
    n = np.full((12, 3), 2)
    k = np.random.default_rng(2).binomial(2, 0.4, size=(12, 3))
    a = cluster_bootstrap(n, k, rng=np.random.default_rng(7))
    b = cluster_bootstrap(n, k, rng=np.random.default_rng(7))
    assert a == b
    assert a.low <= a.rate <= a.high and a.n == 72


def test_bootstrap_has_no_width_when_every_answer_agrees():
    boot = cluster_bootstrap(np.full((5, 2), 2), np.full((5, 2), 2))
    assert boot.rate == boot.low == boot.high == 1 and boot.se == 0


def test_bootstrap_matches_binomial_without_clustering_and_widens_with_it():
    rng = np.random.default_rng(3)
    n = np.full((200, 5), 2)
    independent = rng.binomial(2, 0.3, size=(200, 5))
    clustered = np.repeat(rng.choice([0, 2], p=[0.7, 0.3], size=(200, 1)), 5, axis=1)
    flat = cluster_bootstrap(n, independent, rng=np.random.default_rng(4))
    lumpy = cluster_bootstrap(n, clustered, rng=np.random.default_rng(4))
    assert flat.design_effect == pytest.approx(1, abs=0.25)
    # Every answer of a prompt agrees, 10 per prompt: design effect ≈ 1 + 9 · 1 = 10.
    assert lumpy.design_effect == pytest.approx(10, rel=0.25)
    assert lumpy.n_eff == pytest.approx(200, rel=0.25)  # one answer's worth per prompt


def test_bootstrap_ignores_empty_cells_and_rejects_bad_shapes():
    n = np.array([[2, 0], [2, 2]])
    k = np.array([[1, 0], [2, 1]])
    assert cluster_bootstrap(n, k).rate == pytest.approx(4 / 6)
    with pytest.raises(ValueError):
        cluster_bootstrap(np.ones(3), np.ones(4))


def test_bootstrap_counts_rerun_noise_once():
    # The reason it resamples prompts only (DECISIONS #209): redrawing each prompt's days
    # as well gave a design effect of about 1.7 here, with no clustering at all.
    rng = np.random.default_rng(5)
    n = np.full((300, 21), 2)
    k = rng.binomial(2, 0.5, size=(300, 21))
    assert cluster_bootstrap(n, k, rng=np.random.default_rng(6)).design_effect == pytest.approx(1, abs=0.15)


def test_budget_reruns_help_only_without_clustering():
    p, calls = 0.4, 96
    # ρ = 0: only the number of calls matters.
    assert budget_half_width(p, 0, 48, 2) == pytest.approx(budget_half_width(p, 0, 96, 1))
    # ρ = 1: 48 prompts × 2 reruns are as good as 48 answers.
    assert budget_half_width(p, 1, 48, 2) == pytest.approx(budget_half_width(p, 0, 48, 1))
    # In between, spending the calls on prompts beats spending them on reruns.
    assert budget_half_width(p, 0.3, calls, 1) < budget_half_width(p, 0.3, calls // 4, 4)


def test_t_quantiles_match_the_table_and_the_normal_limit():
    assert t975(11) == 2.201 and t975(9) == 2.262
    assert t975(60) == pytest.approx(2.000, abs=0.002) and t975(10_000) == pytest.approx(1.96, abs=1e-3)


def test_adjusted_wilson_equals_wilson_without_clustering_apart_from_t():
    # Equal rates in every prompt: no spread, design effect floored at 1.
    iv = adjusted_wilson(np.full(12, 10), np.full(12, 5))
    assert iv.design_effect == 1 and iv.n_eff == 120
    assert (iv.low, iv.high) == pytest.approx(wilson(60, 120, t975(11)))


def test_adjusted_wilson_never_collapses_when_every_answer_agrees():
    iv = adjusted_wilson(np.full(10, 2), np.full(10, 2), fallback_design_effect=1.5)
    assert iv.rate == 1 and iv.design_effect == 1.5 and iv.low < 0.9 and iv.high == 1


def test_adjusted_wilson_covers_where_the_percentile_bootstrap_falls_short():
    # Audit finding 1 (DECISIONS #216): 12 prompts × 42 answers, ρ = 0.3, rate 0.3.
    rng = np.random.default_rng(11)
    reps, mu, hit_adj, hit_boot = 400, 0.3, 0, 0
    for _ in range(reps):
        n, k, _ = _prompts(rng, mu, 0.3)
        iv = adjusted_wilson(n, k)
        hit_adj += iv.low <= mu <= iv.high
        b = cluster_bootstrap(n, k, draws=400, rng=rng)
        hit_boot += b.low <= mu <= b.high
    assert hit_adj / reps >= 0.92
    assert hit_boot / reps < hit_adj / reps


def test_bootstrap_design_effect_is_floored_at_one():
    # Identical prompts with binomial noise can give a spread below binomial by chance.
    rng = np.random.default_rng(12)
    effects = [cluster_bootstrap(np.full(12, 4), rng.binomial(4, 0.5, 12), draws=300,
                                 rng=rng).design_effect for _ in range(30)]
    assert min(effects) >= 1


def test_rho_interval_brackets_the_estimate_and_is_wide_with_few_prompts():
    rng = np.random.default_rng(13)
    rows = [_prompts(rng, mu, 0.5) for mu in (0.2, 0.5, 0.7)]
    n = np.array([r[0] for r in rows])
    k = np.array([r[1] for r in rows])
    rho = pooled_rho([variance_components(n[b], k[b]) for b in range(3)])
    low, high = pooled_rho_interval(n, k, draws=300, rng=rng)
    assert low <= rho <= high and high - low > 0.2


def test_vectorised_rho_draws_equal_the_readable_version():
    rng = np.random.default_rng(17)
    n = rng.integers(0, 5, size=(4, 50, 10)).astype(float)  # some prompts without answers
    k = np.floor(rng.random(n.shape) * (n + 1))
    k[3] = 0  # a brand nobody names
    slow = [pooled_rho([variance_components(n[b, d], k[b, d]) for b in range(4)])
            for d in range(50)]
    assert _pooled_rho_draws(n, k) == pytest.approx(slow)


def _days(rng, mu, rho, days=21, prompts=12, per_day=2):
    """Fixed prompts asked `per_day` times a day, no real change: daily k and n."""
    a, b = mu * (1 / rho - 1), (1 - mu) * (1 / rho - 1)
    rates = rng.beta(a, b, prompts)
    k = rng.binomial(per_day, rates[:, None], size=(prompts, days)).sum(axis=0)
    return k, np.full(days, prompts * per_day)


def test_rare_brands_are_not_flagged_and_common_ones_flag_near_the_nominal_rate():
    # Audit finding 2 (DECISIONS #217): without the eligibility rule, a 1% brand had
    # 1.7–4.9% of its days outside the Laney limits with nothing changing.
    rng = np.random.default_rng(14)
    rare = [p_chart(*_days(rng, 0.01, 0.3)) for _ in range(300)]
    assert not any(c.eligible.any() for c in rare)
    common = [p_chart(*_days(rng, 0.4, 0.3)) for _ in range(1500)]
    flagged = sum(c.outside_laney.sum() for c in common) / (1500 * 21)
    assert flagged < 0.006  # 0.27% nominal; well under the rare-brand rates


def test_fixed_prompts_make_laney_narrow_the_limits():
    # Audit finding 3 (DECISIONS #218): the same prompts every day vary *less* than
    # binomial, so σ_z is below 1 and the Laney limits sit inside the plain ones.
    rng = np.random.default_rng(15)
    sz = [p_chart(*_days(rng, 0.4, 0.5)).sigma_z for _ in range(300)]
    assert np.median(sz) < 0.9


def test_fisher_exact_matches_known_values():
    # The tea-tasting table [[3, 1], [1, 3]]: two-sided p = 0.4857.
    assert fisher_exact(3, 4, 1, 4) == pytest.approx(0.4857, abs=1e-4)
    # [[10, 0], [0, 10]]: p = 2 / C(20, 10) = 1.08e-5.
    assert fisher_exact(10, 10, 0, 10) == pytest.approx(2 / math.comb(20, 10), rel=1e-6)
    assert fisher_exact(0, 5, 0, 7) == 1.0


def test_weekly_shift_catches_what_the_daily_chart_cannot():
    # A 95% brand (too common for daily limits at 24 answers) drops to 60% in week 3.
    days = np.arange(21)
    n = np.full(21, 24)
    k = np.where(days < 14, 23, 14)
    assert not p_chart(k[:14], n[:14]).eligible.any()  # the daily chart is blind here
    shifts = weekly_shifts(days, k, n)
    assert [s.week for s in shifts] == [2, 3]  # week 1 is the baseline
    assert shifts[1].flagged and not shifts[0].flagged  # flagged once, where it happened


def test_weekly_shift_needs_two_weeks_and_rarely_flags_noise():
    assert weekly_shifts(np.arange(5), np.ones(5), np.full(5, 24)) == []
    rng = np.random.default_rng(16)
    flags = tests = 0
    for _ in range(500):
        k, n = _days(rng, 0.03, 0.3)
        shifts = weekly_shifts(np.arange(21), k, n)
        flags += sum(s.flagged for s in shifts)
        tests += len(shifts)
    assert flags / tests < 0.01
