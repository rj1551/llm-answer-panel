"""After-day-21 checks on the panel's own numbers (PLAN session 11, DECISIONS #234, #235).

    python analysis/coverage_check.py          # or: make coverage

1. Interval coverage. The audit behind DECISIONS #216 drew prompt rates from a beta
   distribution. Here every prompt's observed rate is taken as its true rate: each
   simulated panel draws as many prompts as the real one, with replacement and for all of a
   category's brands at once, then binomial answers, and asks whether the headline interval
   (the same code as `make analysis`) contains the known pooled rate.
2. Flagged days. Each prompt's own days are shuffled, independently of the other prompts,
   so any effect shared by a day is gone while each prompt's answers stay as they were.
   The Laney flags that remain are false alarms; the real count is compared with them.
   Every really flagged brand-day is listed with the rate before and after it.

Reads the marts and writes coverage.csv, flagged_days.csv and coverage.md to --out
(gitignored). No API calls.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from panel_report import ROOT, hash_key, load, series_arrays, write_csv
from panel_stats import (
    adjusted_wilson,
    p_chart,
    pooled_rho_interval,
    variance_components,
    wilson,
)

BANDS = [(0.0, 0.05), (0.05, 0.20), (0.20, 0.80), (0.80, 1.0)]


def fallback_design_effect(n: np.ndarray, k: np.ndarray, rng, draws: int = 500) -> float:
    """The design effect panel_report uses when every answer agrees (DECISIONS #225)."""
    parts = [variance_components(n[b], k[b]) for b in range(len(n))]
    n0 = np.mean([v.n0 for v in parts])
    return float(1 + (n0 - 1) * pooled_rho_interval(n, k, draws=draws, rng=rng)[1])


def simulate_coverage(n: np.ndarray, k: np.ndarray, reps: int,
                      rng: np.random.Generator) -> dict[str, np.ndarray]:
    """Coverage per brand of one engine × category; `n`, `k` are brands × prompts totals.

    The truth is the mean of the observed prompt rates, one weight per prompt. `above` and
    `below` are the misses, by where the truth lay relative to the interval.
    """
    brands, prompts = n.shape
    rates = k / n
    truth = rates.mean(axis=1)
    hits = {name: np.zeros(brands) for name in ("adjusted", "wilson", "above", "below")}
    for _ in range(reps):
        pick = rng.integers(prompts, size=prompts)
        sim_n = n[:, pick]
        sim_k = rng.binomial(sim_n.astype(int), rates[:, pick])
        total_n, total_k = sim_n.sum(axis=1), sim_k.sum(axis=1)
        unanimous = (total_k == 0) | (total_k == total_n)
        deff = fallback_design_effect(sim_n, sim_k, rng) if unanimous.any() else 1.0
        for b in range(brands):
            iv = adjusted_wilson(sim_n[b], sim_k[b], fallback_design_effect=deff)
            # 1e-12: a truth of exactly 0 or 1 sits on the clipped end of the interval.
            hits["above"][b] += truth[b] > iv.high + 1e-12
            hits["below"][b] += truth[b] < iv.low - 1e-12
            low, high = wilson(total_k[b], total_n[b])
            hits["wilson"][b] += low - 1e-12 <= truth[b] <= high + 1e-12
    hits["adjusted"] = reps - hits["above"] - hits["below"]
    return {name: h / reps for name, h in hits.items()}


def by_group(series: dict) -> dict[tuple[str, str], dict]:
    """(engine, category) -> the part of `series` in it, brands in order."""
    groups = defaultdict(dict)
    for key in sorted(series):
        groups[key[:2]][key] = series[key]
    return dict(groups)


def coverage_table(group: dict, reps: int, seed: int = 0) -> list[dict]:
    """Coverage rows for the brands of one engine × category (one item of by_group)."""
    keys, arrays = list(group), list(group.values())
    assert all(a[0] == arrays[0][0] for a in arrays), "brands must share their prompts"
    n = np.array([a[2].sum(axis=1) for a in arrays])
    k = np.array([a[3].sum(axis=1) for a in arrays])
    # Seeded per group, so the result doesn't depend on which process runs it.
    cov = simulate_coverage(n, k, reps, np.random.default_rng(
        [seed, hash_key("coverage", *keys[0][:2])]))
    return [{"engine": engine, "category": category, "brand": brand,
             "prompts": n.shape[1], "prompts_naming": int((k[b] > 0).sum()),
             "rate": float((k[b] / n[b]).mean()),
             "coverage": float(cov["adjusted"][b]),
             "truth_above": float(cov["above"][b]), "truth_below": float(cov["below"][b]),
             "coverage_wilson": float(cov["wilson"][b])}
            for b, (engine, category, brand) in enumerate(keys)]


def flagged_days(series: dict) -> list[dict]:
    """Brand-days outside the Laney limits, with the pooled rate before and after each."""
    out = []
    for (engine, category, brand), (_, days, n, k) in sorted(series.items()):
        dn, dk = n.sum(axis=0), k.sum(axis=0)
        chart = p_chart(dk, dn)
        for i in np.flatnonzero(chart.outside_laney):
            row = {"engine": engine, "category": category, "brand": brand, "day": days[i],
                   "rate": dk[i] / dn[i], "p_bar": chart.p_bar, "sigma_z": chart.sigma_z,
                   "outside_plain": bool(chart.outside_p[i])}
            for name, part in (("before", slice(0, i)), ("after", slice(i + 1, None))):
                total = dn[part].sum()
                row[f"n_{name}"] = int(total)
                row[f"rate_{name}"] = float(dk[part].sum() / total) if total else None
            out.append(row)
    return out


def null_flags(group: dict, reps: int, seed: int = 1) -> np.ndarray:
    """Laney flags of one engine × category in `reps` panels with no day effect.

    Its brands share each shuffle, because they are read from the same answers.
    """
    keys, arrays = list(group), [a[2:] for a in group.values()]
    rng = np.random.default_rng([seed, hash_key("null", *keys[0][:2])])
    counts = np.zeros(reps, dtype=int)
    for r in range(reps):
        order = np.argsort(rng.random(arrays[0][0].shape), axis=1)
        for n, k in arrays:
            chart = p_chart(np.take_along_axis(k, order, axis=1).sum(axis=0),
                            np.take_along_axis(n, order, axis=1).sum(axis=0))
            counts[r] += int(chart.outside_laney.sum())
    return counts


def pct(x: float | None) -> str:
    return "–" if x is None else f"{x * 100:.1f}%"


def markdown(cov: list[dict], flags: list[dict], null: np.ndarray, reps: int) -> str:
    lines = ["# Checks on the panel's own numbers", "",
             f"## Interval coverage ({reps} simulated panels per engine × category)", "",
             "| Brands | Count | Median coverage | Lowest | Plain Wilson, median |",
             "|---|---|---|---|---|"]
    named = [c for c in cov if 0 < c["rate"] < 1]

    def row(label, part):
        if part:
            lines.append(f"| {label} | {len(part)} | "
                         f"{pct(float(np.median([c['coverage'] for c in part])))} | "
                         f"{pct(min(c['coverage'] for c in part))} | "
                         f"{pct(float(np.median([c['coverage_wilson'] for c in part])))} |")

    for low, high in BANDS:
        row(f"rate {low:.0%}–{high:.0%}", [c for c in named if low <= c["rate"] < high])
    for low, high in [(1, 1), (2, 2), (3, 4), (5, 99)]:
        label = f"{low}" if low == high else f"{low}+" if high == 99 else f"{low}–{high}"
        row(f"named by {label} prompt(s)",
            [c for c in named if low <= c["prompts_naming"] <= high])
    lines += ["", f"Left out: {len(cov) - len(named)} brands never named (nothing to cover).",
              "", "## Days outside the Laney limits", "",
              (f"{len(flags)} flagged. With each prompt's days shuffled (no day effect, "
               f"{len(null)} panels): mean {null.mean():.1f}, 95% range "
               f"{np.percentile(null, 2.5):.0f}–{np.percentile(null, 97.5):.0f}, "
               f"share with at least {len(flags)}: {(null >= len(flags)).mean():.0%}."), "",
              "| Engine | Category | Brand | Day | That day | Before | After | Plain limits |",
              "|---|---|---|---|---|---|---|---|"]
    for f in flags:
        lines.append(f"| {f['engine']} | {f['category']} | {f['brand']} | {f['day']} | "
                     f"{pct(f['rate'])} | {pct(f['rate_before'])} | {pct(f['rate_after'])} | "
                     f"{'outside' if f['outside_plain'] else 'inside'} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "analysis")
    ap.add_argument("--reps", type=int, default=2000)
    args = ap.parse_args(argv)

    sys.path.insert(0, str(ROOT))
    from orchestration.resources import clickhouse_from_env

    series = series_arrays(load(clickhouse_from_env().get_client())["cells"], set())
    if not series:
        print("No panel days in the marts yet.")
        return 1
    groups = list(by_group(series).values())
    flags = flagged_days(series)
    # Half the cores: the groups are independent, and ClickHouse runs on this machine too.
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        tables = [pool.submit(coverage_table, g, args.reps) for g in groups]
        nulls = [pool.submit(null_flags, g, args.reps) for g in groups]
        cov = [row for t in tables for row in t.result()]
        null = np.sum([c.result() for c in nulls], axis=0)
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(args.out / "coverage.csv", cov)
    write_csv(args.out / "flagged_days.csv", flags)
    text = markdown(cov, flags, null, args.reps)
    (args.out / "coverage.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
