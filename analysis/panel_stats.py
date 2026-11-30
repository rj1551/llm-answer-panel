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
        """Bootstrap variance / binomial variance p(1 − p) / n."""
        binomial = self.rate * (1 - self.rate) / self.n if self.n else math.nan
        return math.nan if not binomial else self.se**2 / binomial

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
