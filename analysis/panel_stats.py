"""Statistics for the panel analysis (SPEC §1): Wilson intervals, the cluster bootstrap,
the intraclass correlation ρ, design effect and n_eff, and the prompts-vs-reruns budget.

Pure functions on counts, so they are unit-tested without a database. The unit of data is
a *cell*: one prompt on one day, with n ok answers and k of them naming the brand
(a row of `fct_panel_mentions_daily`).

Two sources of noise (SPEC §1, law of total variance):
- between prompts ("wording"): prompts have their own true rate around the category rate;
- within a prompt ("reruns"): asking the same prompt again, the same day or another.
ρ = between-prompt variance / total variance. If ρ is high, reruns add little.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

Z95 = 1.959963984540054
# Two-sided 95% Student t quantiles for df = 1..30; beyond that the Cornish–Fisher
# expansion is within 0.001 (no scipy needed for one quantile).
_T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179,
         2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064,
         2.060, 2.056, 2.052, 2.048, 2.045, 2.042]
# Normal-approximation limits need about 5 expected mentions and 5 non-mentions per day
# (DECISIONS #217): below that, a brand-day isn't flagged.
MIN_EXPECTED = 5


def t975(df: int) -> float:
    """95% two-sided Student t quantile."""
    if df < 1:
        return math.nan
    if df <= len(_T975):
        return _T975[df - 1]
    z = Z95
    return z + (z**3 + z) / (4 * df) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)


def wilson(k: float, n: float, z: float = Z95) -> tuple[float, float]:
    """95% Wilson score interval for k successes in n trials; (nan, nan) when n = 0."""
    if n <= 0:
        return math.nan, math.nan
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    denom = 1 + z * z / n
    return max(0.0, (centre - half) / denom), min(1.0, (centre + half) / denom)


def wilson_half_width(p: float, n: float, z: float = Z95) -> float:
    """Half the width of the Wilson interval at observed rate p and sample size n."""
    low, high = wilson(p * n, n, z)
    return (high - low) / 2


@dataclass(frozen=True)
class Interval:
    """A pooled rate with its design-adjusted Wilson interval (DECISIONS #216)."""

    rate: float
    low: float
    high: float
    design_effect: float  # ≥ 1: cluster variance / binomial variance, floored at 1
    n_eff: float  # n / design_effect
    n: int
    prompts: int


def adjusted_wilson(n: np.ndarray, k: np.ndarray, fallback_design_effect: float = 1.0,
                    ) -> Interval:
    """Wilson interval on the effective sample size, with a t quantile on prompts − 1 df.

    `n`, `k` are per-prompt totals (or prompts × days, summed over days). The variance of
    the pooled rate p̂ = Σk / Σn comes from the spread between prompts (the ratio-estimator
    variance P / (P − 1) · Σ (k_i − p̂ n_i)² / N²); the design effect is that over the
    binomial p̂(1 − p̂) / N, floored at 1. Wilson is then computed with n_eff = N / design
    effect answers, and z replaced by t(P − 1) because only P prompts carry the
    information. With 10–12 prompts, the plain percentile bootstrap covered 86–92% in
    simulation, this 93–97% (DECISIONS #216).

    When every answer agrees (p̂ = 0 or 1) the spread is 0 and says nothing about
    clustering; `fallback_design_effect` (the category's 1 + (n0 − 1)ρ) is used instead,
    so the interval never collapses to a point.
    """
    n = np.asarray(n, dtype=float)
    k = np.asarray(k, dtype=float)
    if n.ndim == 2:
        n, k = n.sum(axis=1), k.sum(axis=1)
    keep = n > 0
    n, k = n[keep], k[keep]
    big_n, prompts = n.sum(), len(n)
    if big_n == 0:
        return Interval(math.nan, math.nan, math.nan, math.nan, math.nan, 0, 0)
    p = k.sum() / big_n
    binomial = p * (1 - p) / big_n
    if prompts < 2:
        deff = math.nan
    elif binomial == 0:
        deff = max(1.0, fallback_design_effect if not math.isnan(fallback_design_effect) else 1.0)
    else:
        var = prompts / (prompts - 1) * ((k - p * n) ** 2).sum() / big_n**2
        deff = max(1.0, var / binomial)
    if math.isnan(deff):
        return Interval(p, math.nan, math.nan, math.nan, math.nan, int(big_n), prompts)
    n_eff = big_n / deff
    low, high = wilson(p * n_eff, n_eff, t975(prompts - 1))
    return Interval(p, low, high, deff, n_eff, int(big_n), prompts)


@dataclass(frozen=True)
class Variance:
    """One-way ANOVA variance components for a binary outcome clustered by prompt."""

    between: float  # σ²_between, variance of the prompts' true rates (may be < 0 by chance)
    within: float  # σ²_within, rerun (binomial) variance inside a prompt
    n0: float  # effective answers per prompt (equals m when balanced)
    n_prompts: int
    n_answers: int

    @property
    def rho(self) -> float:
        """ρ in [0, 1]; a negative between-prompt estimate counts as 0; nan if no variance."""
        total = max(self.between, 0.0) + self.within
        return math.nan if total <= 0 else max(self.between, 0.0) / total

    @property
    def design_effect(self) -> float:
        """1 + (n0 − 1)ρ: how much the variance of a pooled rate exceeds simple random sampling."""
        return math.nan if math.isnan(self.rho) else 1 + (self.n0 - 1) * self.rho


def variance_components(n: np.ndarray, k: np.ndarray) -> Variance:
    """ANOVA estimator over prompts, from per-prompt totals n_i answers and k_i mentions.

    MSB = Σ n_i (p_i − p̄)² / (P − 1);  MSW = Σ n_i p_i (1 − p_i) / (N − P)
    n0 = (N − Σ n_i² / N) / (P − 1);   σ²_between = (MSB − MSW) / n0;  σ²_within = MSW
    """
    n = np.asarray(n, dtype=float)
    k = np.asarray(k, dtype=float)
    keep = n > 0
    n, k = n[keep], k[keep]
    big_n, prompts = n.sum(), len(n)
    if prompts < 2 or big_n <= prompts:
        return Variance(math.nan, math.nan, math.nan, prompts, int(big_n))
    p = k / n
    p_bar = k.sum() / big_n
    msb = (n * (p - p_bar) ** 2).sum() / (prompts - 1)
    msw = (n * p * (1 - p)).sum() / (big_n - prompts)
    n0 = (big_n - (n * n).sum() / big_n) / (prompts - 1)
    return Variance((msb - msw) / n0, msw, n0, prompts, int(big_n))


def pooled_rho(parts: list[Variance]) -> float:
    """One ρ for several brands: Σ σ²_between / Σ (σ²_between + σ²_within).

    Each brand's negative between-prompt estimate counts as 0, as in Variance.rho.
    """
    ok = [v for v in parts if not math.isnan(v.within)]
    between = sum(max(v.between, 0.0) for v in ok)
    total = between + sum(v.within for v in ok)
    return math.nan if total <= 0 else between / total


@dataclass(frozen=True)
class Bootstrap:
    rate: float  # Σk / Σn on the data
    low: float  # 2.5th percentile of the resampled rates
    high: float  # 97.5th percentile
    se: float  # standard deviation of the resampled rates
    n: int

    @property
    def design_effect(self) -> float:
        """Bootstrap variance / binomial variance p(1 − p) / n, floored at 1.

        Below 1 would mean answers cluster *less* than independent ones, which here is
        sampling noise (DECISIONS #220); n_eff then never exceeds n.
        """
        binomial = self.rate * (1 - self.rate) / self.n if self.n else math.nan
        return math.nan if not binomial else max(1.0, self.se**2 / binomial)

    @property
    def n_eff(self) -> float:
        """Effective sample size n / design effect: as many independent answers as this."""
        d = self.design_effect
        return math.nan if not d or math.isnan(d) else self.n / d


def cluster_bootstrap(n: np.ndarray, k: np.ndarray, draws: int = 2000,
                      rng: np.random.Generator | None = None) -> Bootstrap:
    """Cluster bootstrap of the pooled rate Σk / Σn, resampling prompts (DECISIONS #209).

    `n` and `k` are per-prompt counts, or prompts × days arrays (summed over days). Each
    draw takes as many prompts as there are, with replacement, keeping every answer of a
    drawn prompt, and recomputes Σk / Σn. A prompt's own day-to-day wobble is inside its
    total, so it is counted once; resampling days again inside each prompt would count it
    twice. A shock shared by every prompt on one day (a model update) doesn't make prompts
    differ, so it isn't in this interval: the control charts look for those.
    """
    n = np.asarray(n, dtype=float)
    k = np.asarray(k, dtype=float)
    if n.shape != k.shape or n.ndim not in (1, 2):
        raise ValueError("n and k must be per-prompt or prompts × days arrays of one shape")
    if n.ndim == 2:
        n, k = n.sum(axis=1), k.sum(axis=1)
    total = n.sum()
    if total == 0:
        return Bootstrap(math.nan, math.nan, math.nan, math.nan, 0)
    rng = rng or np.random.default_rng(0)
    # A cross-check for adjusted_wilson; with 10–12 prompts its percentile interval is too
    # narrow (86–92% coverage in simulation, DECISIONS #216) and it collapses to a point
    # when every answer agrees.
    pick = rng.integers(len(n), size=(draws, len(n)))
    big_n, big_k = n[pick].sum(axis=1), k[pick].sum(axis=1)
    rates = np.divide(big_k, big_n, out=np.full(draws, np.nan), where=big_n > 0)
    rates = rates[~np.isnan(rates)]
    low, high = np.percentile(rates, [2.5, 97.5])
    return Bootstrap(float(k.sum() / total), float(low), float(high),
                     float(rates.std(ddof=1)), int(total))


def budget_half_width(p: float, rho: float, prompts: float, reruns: float,
                      z: float = Z95) -> float:
    """95% half-width of a pooled rate from `prompts` distinct prompts × `reruns` each.

    Var(p̂) = p(1 − p) / (prompts · reruns) · (1 + (reruns − 1) ρ): the binomial variance
    times the design effect. For a fixed number of calls, more reruns per prompt only
    help when ρ = 0; at ρ = 1 every rerun repeats what the first answer said.
    """
    calls = prompts * reruns
    return z * math.sqrt(p * (1 - p) / calls * (1 + (reruns - 1) * rho))


def _pooled_rho_draws(n: np.ndarray, k: np.ndarray) -> np.ndarray:
    """pooled_rho(variance_components(...)) for every draw at once: brands × draws ×
    prompts in, one ρ per draw out. A unit test holds it to the readable versions."""
    big_n, big_k = n.sum(axis=2), k.sum(axis=2)
    prompts = (n > 0).sum(axis=2)
    with np.errstate(divide="ignore", invalid="ignore"):
        p = np.where(n > 0, k / n, 0.0)
        msb = (n * (p - (big_k / big_n)[..., None]) ** 2).sum(axis=2) / (prompts - 1)
        within = (n * p * (1 - p)).sum(axis=2) / (big_n - prompts)
        n0 = (big_n - (n * n).sum(axis=2) / big_n) / (prompts - 1)
        between = np.maximum((msb - within) / n0, 0.0)
        ok = (prompts >= 2) & (big_n > prompts)
        between = np.where(ok, between, 0.0).sum(axis=0)
        total = between + np.where(ok, within, 0.0).sum(axis=0)
        return np.where(total > 0, between / total, np.nan)


def pooled_rho_interval(n: np.ndarray, k: np.ndarray, draws: int = 1000,
                        rng: np.random.Generator | None = None) -> tuple[float, float]:
    """95% percentile interval for the pooled ρ, resampling prompts (DECISIONS #219).

    `n`, `k` are brands × prompts arrays of one engine × category: every brand has a row
    for every answer, so the same prompt draw is applied to all brands at once.
    """
    n = np.asarray(n, dtype=float)
    k = np.asarray(k, dtype=float)
    rng = rng or np.random.default_rng(0)
    prompts = n.shape[1]
    pick = rng.integers(prompts, size=(draws, prompts))
    out = _pooled_rho_draws(n[:, pick], k[:, pick])
    out = out[~np.isnan(out)]
    if not len(out):
        return math.nan, math.nan
    low, high = np.percentile(out, [2.5, 97.5])
    return float(low), float(high)


@dataclass(frozen=True)
class ControlChart:
    """Reference implementation of fct_panel_category_daily's limits, for the tests."""

    p_bar: float
    sigma_z: float
    eligible: np.ndarray  # bool per day: n p̄ ≥ 5 and n (1 − p̄) ≥ 5
    outside_p: np.ndarray  # bool per day, False where not eligible
    outside_laney: np.ndarray


def p_chart(k: np.ndarray, n: np.ndarray) -> ControlChart:
    """Plain p-chart and Laney p′ flags for one series of days, as the dbt mart computes
    them (DECISIONS #198, #199, #217). σ_z = mean moving range of z / 1.128."""
    k = np.asarray(k, dtype=float)
    n = np.asarray(n, dtype=float)
    p_bar = k.sum() / n.sum()
    sigma = np.sqrt(p_bar * (1 - p_bar) / n)
    rate = k / n
    z = np.where(sigma > 0, (rate - p_bar) / np.where(sigma > 0, sigma, 1), 0.0)
    sigma_z = float(np.abs(np.diff(z)).mean() / 1.128) if len(z) > 1 else math.nan
    eligible = (n * p_bar >= MIN_EXPECTED) & (n * (1 - p_bar) >= MIN_EXPECTED)

    def outside(width):
        return eligible & ((rate < np.maximum(0, p_bar - width)) |
                           (rate > np.minimum(1, p_bar + width)))

    laney = outside(3 * sigma * sigma_z) if not math.isnan(sigma_z) else np.zeros_like(eligible)
    return ControlChart(float(p_bar), sigma_z, eligible, outside(3 * sigma), laney)


def fisher_exact(k1: int, n1: int, k2: int, n2: int) -> float:
    """Two-sided Fisher exact test p-value for k1 of n1 vs k2 of n2 (2 × 2 table).

    Sums the hypergeometric probabilities of every table with the same margins that is no
    more likely than the observed one (the usual two-sided definition).
    """
    total_k, total = k1 + k2, n1 + n2
    if n1 == 0 or n2 == 0 or total_k in (0, total):
        return 1.0

    def log_p(x: int) -> float:
        return (_log_comb(n1, x) + _log_comb(n2, total_k - x) - _log_comb(total, total_k))

    lo, hi = max(0, total_k - n2), min(n1, total_k)
    observed = log_p(k1)
    probs = [log_p(x) for x in range(lo, hi + 1)]
    return float(min(1.0, sum(math.exp(lp) for lp in probs if lp <= observed + 1e-9)))


def _log_comb(n: int, r: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(r + 1) - math.lgamma(n - r + 1)


# The weekly check flags at the same false-alarm rate as a 3σ control limit.
WEEKLY_ALPHA = 0.0027


@dataclass(frozen=True)
class WeekShift:
    week: int  # 1-based, 7-day blocks from the panel start
    days: int  # days of data in the week (fewer while it is in progress)
    k: int
    n: int
    k_before: int  # all earlier weeks pooled
    n_before: int
    p_value: float

    @property
    def rate(self) -> float:
        return self.k / self.n if self.n else math.nan

    @property
    def rate_before(self) -> float:
        return self.k_before / self.n_before if self.n_before else math.nan

    @property
    def flagged(self) -> bool:
        return self.p_value < WEEKLY_ALPHA


def weekly_shifts(day_index: np.ndarray, k: np.ndarray, n: np.ndarray,
                  week_len: int = 7) -> list[WeekShift]:
    """Each week's pooled rate against all earlier weeks, by Fisher's exact test
    (DECISIONS #224). Week 1 is the first baseline, so it has no test.

    For brands the daily charts can't flag (fewer than 5 expected mentions or non-mentions
    a day, #217): a week pools about 168 answers, enough for an exact test to see a real
    shift a few days late instead of not at all. Comparing with the *earlier* weeks, not
    the rest of the panel, flags a change once, in the week it happens: against the rest,
    the weeks before a drop would look high too. `day_index` is 0 for the first panel day.
    The same prompts are asked every week, so differences between prompts don't make weeks
    differ; answers moving together within a day would, which makes this a little
    optimistic, like the daily charts.
    """
    day_index = np.asarray(day_index)
    k = np.asarray(k, dtype=int)
    n = np.asarray(n, dtype=int)
    weeks = day_index // week_len
    out = []
    for w in np.unique(weeks)[1:]:
        inside, before = weeks == w, weeks < w
        kw, nw = int(k[inside].sum()), int(n[inside].sum())
        kr, nr = int(k[before].sum()), int(n[before].sum())
        out.append(WeekShift(int(w) + 1, int(inside.sum()), kw, nw, kr, nr,
                             fisher_exact(kw, nw, kr, nr)))
    return out
