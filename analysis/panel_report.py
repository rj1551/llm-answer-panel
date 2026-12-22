"""Panel analysis from the marts (SPEC §1, PLAN session 10): tables and charts.

    python analysis/panel_report.py            # or: make analysis
    python analysis/panel_report.py --out data/analysis --draws 2000

Reads analytics.fct_panel_mentions_daily, fct_panel_category_daily and stg_panel__responses
(panel days only) and writes to --out (gitignored; session 11 moves the final charts into
the README):

- brand_rates.csv: engine × category × brand × prompt set: n, k, rate, the design-adjusted
  Wilson interval (headline), plain Wilson, the cluster bootstrap, design effect, n_eff, ρ
- rho.csv: engine × category × prompt set: pooled ρ with its interval, answers per
  prompt, design effect
- sensitivity.csv: how far each rate moves without the non-US or past-year prompts
- control_summary.csv: brand-days outside the plain p-chart and the Laney p′ limits
- weekly_shifts.csv: each week against the earlier weeks (Fisher's exact test), for every
  brand, including those too rare or too common for the daily flags
- zero_citations.csv: share of ok answers without a citation, engine × category
- summary.md and the charts (*.png)

The statistics live in panel_stats.py, which is unit-tested; this file only queries,
groups and draws.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import math
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from panel_stats import (
    WEEKLY_ALPHA,
    adjusted_wilson,
    budget_half_width,
    cluster_bootstrap,
    p_chart,
    pooled_rho,
    pooled_rho_interval,
    variance_components,
    weekly_shifts,
    wilson,
    wilson_half_width,
)

ROOT = Path(__file__).resolve().parent.parent
CATEGORIES = ["laptops", "cars", "graphics_cards", "smartphones"]
ENGINES = ["openai", "gemini"]
# Sensitivity sets (PLAN session 10): prompts naming a non-US market (DECISIONS #193) and
# prompts pinned to a past year (#208). Kept in the panel; the analysis drops them to see
# whether they move the rates.
NON_US = {"wc-phone-02", "wc-phone-06", "wc-gpu-07", "wc-gpu-09", "wc-phone-03", "wc-car-09"}
PAST_YEAR = {"wc-lap-05", "wc-phone-07", "wc-phone-11"}
PROMPT_SETS = {
    "all": set(),
    "no_non_us": NON_US,
    "no_past_year": PAST_YEAR,
    "neither": NON_US | PAST_YEAR,
}
# The scheduled panel (dbt var panel_start_date; 21 days, SPEC §3): the control charts'
# x-axis, so day 1 and day 21 are drawn on the same scale.
PANEL_START, PANEL_DAYS = date(2026, 11, 30), 21
EXPECTED_OUTSIDE = 0.0027  # two-sided beyond 3σ under the normal approximation

# Chart styling: the light reference palette (dataviz skill), three colored series at most.
SURFACE, INK, INK_2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]
ENGINE_COLOR = dict(zip(ENGINES, SERIES))
LABEL = {"openai": "OpenAI", "gemini": "Gemini", "laptops": "Laptops", "cars": "Cars",
         "graphics_cards": "Graphics cards", "smartphones": "Smartphones"}


# --- Loading -------------------------------------------------------------------------------

def load(client) -> dict:
    cells = client.query("""
        select engine, category, brand, prompt_id, run_date, n, k
        from analytics.fct_panel_mentions_daily""").result_rows
    daily = client.query("""
        select engine, category, brand, run_date, n, k, rate, p_bar, sigma_z, p_lcl, p_ucl,
               laney_lcl, laney_ucl, chart_eligible, outside_p_limits, outside_laney_limits,
               models_returned, prompt_version
        from analytics.fct_panel_category_daily
        order by engine, category, brand, run_date""").named_results()
    # Per prompt, so the share's interval can allow for clustering (DECISIONS #221).
    citations = client.query("""
        select engine, category, prompt_id, count() as answers, countIf(n_citations = 0) as zero
        from analytics.stg_panel__responses
        where is_panel and status = 'ok'
        group by engine, category, prompt_id""").result_rows
    return {"cells": cells, "daily": list(daily), "citations": citations}


# --- Tables --------------------------------------------------------------------------------

def series_arrays(cells, drop: set[str]):
    """(engine, category, brand) -> (prompt ids, days, n[prompts × days], k[...])."""
    grouped = defaultdict(list)
    for engine, category, brand, prompt_id, run_date, n, k in cells:
        if prompt_id not in drop:
            grouped[(engine, category, brand)].append((prompt_id, run_date, n, k))
    out = {}
    for key, rows in grouped.items():
        prompts = sorted({r[0] for r in rows})
        days = sorted({r[1] for r in rows})
        pi, di = {p: i for i, p in enumerate(prompts)}, {d: i for i, d in enumerate(days)}
        n = np.zeros((len(prompts), len(days)))
        k = np.zeros_like(n)
        for prompt_id, run_date, cn, ck in rows:
            n[pi[prompt_id], di[run_date]] = cn
            k[pi[prompt_id], di[run_date]] = ck
        out[key] = (prompts, days, n, k)
    return out


def brand_rates(cells, draws: int, seed: int = 0) -> tuple[list[dict], list[dict]]:
    """Per brand: Wilson, the design-adjusted Wilson (headline, DECISIONS #216) and the
    cluster bootstrap (cross-check); per engine × category: pooled ρ with its interval."""
    rates, rhos = [], []
    for set_name, drop in PROMPT_SETS.items():
        series = series_arrays(cells, drop)
        groups = defaultdict(dict)
        for (engine, category, brand), arrays in series.items():
            groups[(engine, category)][brand] = arrays
        for (engine, category), brands in sorted(groups.items()):
            # Brands × prompts totals on one prompt axis (every brand has every answer).
            prompts = sorted({p for ps, *_ in brands.values() for p in ps})
            col = {p: i for i, p in enumerate(prompts)}
            tot_n = np.zeros((len(brands), len(prompts)))
            tot_k = np.zeros_like(tot_n)
            names = sorted(brands)
            for b, brand in enumerate(names):
                ps, _, n, k = brands[brand]
                for i, p in enumerate(ps):
                    tot_n[b, col[p]], tot_k[b, col[p]] = n[i].sum(), k[i].sum()
            parts = [variance_components(tot_n[b], tot_k[b]) for b in range(len(names))]
            ok = [v for v in parts if not math.isnan(v.within)]
            n0 = float(np.mean([v.n0 for v in ok])) if ok else math.nan
            rho = pooled_rho(parts)
            rho_low, rho_high = pooled_rho_interval(
                tot_n, tot_k, draws=max(200, draws // 4),
                rng=np.random.default_rng([seed, hash_key(set_name, engine, category)]))
            category_deff = 1 + (n0 - 1) * rho if ok else math.nan
            # When every answer agrees, the interval borrows the category's clustering;
            # the upper end of ρ, so it errs wide (DECISIONS #225).
            cautious_deff = (1 + (n0 - 1) * rho_high if ok and not math.isnan(rho_high)
                             else category_deff)
            rhos.append({
                "prompt_set": set_name, "engine": engine, "category": category,
                "brands": len(names), "brands_with_variance": len(ok),
                "prompts": len(prompts), "answers_per_prompt": n0, "rho": rho,
                "rho_low": rho_low, "rho_high": rho_high, "design_effect": category_deff,
            })
            for b, brand in enumerate(names):
                ps, days, n, k = brands[brand]
                big_n, big_k = int(n.sum()), int(k.sum())
                if big_n == 0:
                    continue
                w_low, w_high = wilson(big_k, big_n)
                adj = adjusted_wilson(n, k, fallback_design_effect=cautious_deff)
                # One generator per series, so a row doesn't depend on which others ran.
                boot = cluster_bootstrap(n, k, draws, np.random.default_rng([seed, hash_key(
                    set_name, engine, category, brand)]))
                rates.append({
                    "prompt_set": set_name, "engine": engine, "category": category,
                    "brand": brand, "prompts": len(ps), "days": len(days), "n": big_n,
                    "k": big_k, "rate": big_k / big_n,
                    "wilson_low": w_low, "wilson_high": w_high,
                    "adj_low": adj.low, "adj_high": adj.high,
                    "design_effect": adj.design_effect, "n_eff": adj.n_eff,
                    "boot_low": boot.low, "boot_high": boot.high,
                    "boot_design_effect": boot.design_effect, "rho": parts[b].rho,
                })
    return rates, rhos


def hash_key(*parts: str) -> int:
    """A stable integer per series (Python's hash() changes between runs)."""
    h = 0
    for ch in "|".join(parts):
        h = (h * 131 + ord(ch)) % (2**32)
    return h


def sensitivity(rates: list[dict]) -> list[dict]:
    base = {(r["engine"], r["category"], r["brand"]): r for r in rates if r["prompt_set"] == "all"}
    out = []
    for r in rates:
        b = base.get((r["engine"], r["category"], r["brand"]))
        if r["prompt_set"] == "all" or b is None:
            continue
        out.append({"prompt_set": r["prompt_set"], "engine": r["engine"],
                    "category": r["category"], "brand": r["brand"],
                    # Fewer prompts means a larger t quantile, so part of a subset's
                    # extra width is the count, not the rates (DECISIONS #227).
                    "prompts_all": b["prompts"], "prompts": r["prompts"], "rate_all": b["rate"],
                    "rate": r["rate"], "change": r["rate"] - b["rate"],
                    # For scale only: the subset is part of the full set, so a move beyond
                    # this is not a significance test (DECISIONS #222).
                    "all_half_width": (b["adj_high"] - b["adj_low"]) / 2})
    return out


def control_summary(daily: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for d in daily:
        groups[(d["engine"], d["category"])].append(d)
    out = []
    for (engine, category), rows in sorted(groups.items()):
        # Only brand-days common enough for normal limits are flagged (DECISIONS #217).
        eligible = [r for r in rows if r["chart_eligible"]]
        laney = [r for r in eligible if r["outside_laney_limits"] is not None]
        out.append({
            "engine": engine, "category": category,
            "days": len({r["run_date"] for r in rows}), "brand_days": len(rows),
            "eligible_brand_days": len(eligible),
            "outside_p": sum(bool(r["outside_p_limits"]) for r in eligible),
            "laney_brand_days": len(laney),
            "outside_laney": sum(bool(r["outside_laney_limits"]) for r in laney),
            "expected_by_chance": EXPECTED_OUTSIDE * len(eligible),
        })
    return out


def _series(daily: list[dict]):
    """(engine, category, brand, prompt_version) -> that series' days, in date order."""
    groups = defaultdict(list)
    for d in daily:
        groups[(d["engine"], d["category"], d["brand"], d["prompt_version"])].append(d)
    return {key: sorted(rows, key=lambda d: d["run_date"]) for key, rows in groups.items()}


def weekly_table(daily: list[dict]) -> list[dict]:
    """Every brand's week-on-earlier-weeks test (DECISIONS #224); `daily_flaggable` says
    whether the daily chart could already flag every day of that week."""
    out = []
    for (engine, category, brand, _), rows in sorted(_series(daily).items()):
        index = np.array([(d["run_date"] - PANEL_START).days for d in rows])
        k = np.array([d["k"] for d in rows])
        n = np.array([d["n"] for d in rows])
        for w in weekly_shifts(index, k, n):
            in_week = [d for d, i in zip(rows, index) if i // 7 == w.week - 1]
            out.append({"engine": engine, "category": category, "brand": brand,
                        "week": w.week, "days": w.days, "n": w.n, "rate": w.rate,
                        "n_before": w.n_before, "rate_before": w.rate_before,
                        "p_value": w.p_value, "flagged": w.flagged,
                        "daily_flaggable": all(d["chart_eligible"] for d in in_week)})
    return out


def mart_disagreements(daily: list[dict]) -> list[str]:
    """Where fct_panel_category_daily's limits differ from panel_stats.p_chart, the tested
    Python copy of the same rules (DECISIONS #226). Empty means they agree."""
    problems = []
    for key, rows in _series(daily).items():
        chart = p_chart([d["k"] for d in rows], [d["n"] for d in rows])
        mart_sz = rows[0]["sigma_z"]
        if abs(chart.p_bar - rows[0]["p_bar"]) > 1e-9 or (
                (mart_sz is None) != math.isnan(chart.sigma_z)
                or (mart_sz is not None and abs(mart_sz - chart.sigma_z) > 1e-9)):
            problems.append(f"{key}: p_bar or sigma_z differ")
        for d, el, op, ol in zip(rows, chart.eligible, chart.outside_p, chart.outside_laney):
            mart = (bool(d["chart_eligible"]), bool(d["outside_p_limits"]),
                    bool(d["outside_laney_limits"]))
            if mart != (bool(el), bool(op), bool(ol)):
                problems.append(f"{key} {d['run_date']}: mart {mart}, python "
                                f"{(bool(el), bool(op), bool(ol))}")
    return problems


def model_changes(daily: list[dict]) -> dict[str, list[tuple[date, str]]]:
    """engine -> [(day, what changed)] where model_returned or prompt_version moved."""
    seen = {}
    for d in daily:
        seen.setdefault(d["engine"], {})[d["run_date"]] = (d["models_returned"],
                                                            d["prompt_version"])
    out = {}
    for engine, by_day in seen.items():
        days, marks = sorted(by_day), []
        for prev, day in itertools.pairwise(days):
            (m0, v0), (m1, v1) = by_day[prev], by_day[day]
            if m0 != m1:
                marks.append((day, f"model {m0} → {m1}"))
            if v0 != v1:
                marks.append((day, "prompt set changed"))
        out[engine] = marks
    return out


def zero_citations(citations) -> list[dict]:
    """Share of ok answers with no citation per engine × category, with the clustered
    interval: whether a search runs depends on the prompt (DECISIONS #221)."""
    groups = defaultdict(list)
    for engine, category, _prompt, answers, zero in citations:
        groups[(engine, category)].append((answers, zero))
    out = []
    for (engine, category), rows in sorted(groups.items()):
        n = np.array([a for a, _ in rows], dtype=float)
        k = np.array([z for _, z in rows], dtype=float)
        iv = adjusted_wilson(n, k)
        out.append({"engine": engine, "category": category, "ok_answers": int(n.sum()),
                    "zero_citations": int(k.sum()), "share": iv.rate,
                    "low": iv.low, "high": iv.high})
    return out


# --- Charts --------------------------------------------------------------------------------

def _style(plt):
    plt.rcParams.update({
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "axes.edgecolor": GRID, "axes.labelcolor": INK_2, "axes.titlecolor": INK,
        "axes.titlesize": 11, "axes.titleweight": "bold", "axes.labelsize": 9,
        "xtick.color": INK_2, "ytick.color": INK_2, "xtick.labelsize": 8, "ytick.labelsize": 8,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
        "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
        "legend.fontsize": 8, "lines.linewidth": 2, "font.size": 9,
    })


def chart_wilson_curve(plt, out: Path, rho: float) -> None:
    """Finding 1: how the 95% interval narrows with n, and where clustering stops it."""
    n = np.unique(np.round(np.logspace(0, np.log10(3000), 200)).astype(int))
    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    for i, p in enumerate([0.5, 0.1]):
        hw = [wilson_half_width(p, x) * 100 for x in n]
        ax.plot(n, hw, color=SERIES[i], label=f"independent answers, p = {p} (Wilson)")
    if not math.isnan(rho):
        per_prompt = 42  # 2 samples × 21 days
        xs = n[n >= per_prompt]
        hw = [budget_half_width(0.5, rho, x / per_prompt, per_prompt) * 100 for x in xs]
        ax.plot(xs, hw, color=SERIES[2], linestyle=(0, (4, 2)),
                label=f"p = 0.5, 42 answers per prompt, ρ = {rho:.2f} (this panel)")
    ax.axhline(5, color=INK_2, linewidth=1, linestyle=":")
    ax.annotate("±5 points", (1.1, 5), xytext=(0, 3), textcoords="offset points",
                color=INK_2, fontsize=8)
    for x, label in [(2, "one prompt-day"), (24, "one category-day"), (504, "one category,\n21 days")]:
        ax.axvline(x, color=GRID, linewidth=1)
        ax.annotate(label, (x, 48), xytext=(3, 0), textcoords="offset points", color=INK_2,
                    fontsize=8, va="top")
    ax.set(xscale="log", ylim=(0, 50), xlabel="answers pooled (log scale)",
           ylabel="95% interval half-width (points)",
           title="How many answers a mention rate needs")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=2)
    fig.tight_layout()
    fig.savefig(out / "wilson_curve.png", dpi=160)
    plt.close(fig)


def chart_budget(plt, out: Path, rhos: list[dict]) -> None:
    """Prompts vs reruns at a fixed budget: 504 answers per engine and category."""
    budget, reruns = 504, [1, 2, 3, 4, 6, 7, 12, 14, 21, 42]
    rho = {(r["engine"], r["category"]): r for r in rhos if r["prompt_set"] == "all"}
    fig, axes = plt.subplots(1, 4, figsize=(10, 3.9), sharey=True)
    for ax, category in zip(axes, CATEGORIES):
        for engine in ENGINES:
            row = rho.get((engine, category))
            if not row or math.isnan(row["rho"]):
                continue
            hw = [budget_half_width(0.5, row["rho"], budget // m, m) * 100 for m in reruns]
            ax.plot(reruns, hw, color=ENGINE_COLOR[engine], marker="o", markersize=4,
                    label=f"{LABEL[engine]} ρ = {row['rho']:.2f} "
                          f"[{row['rho_low']:.2f}–{row['rho_high']:.2f}]")
        ax.axvline(42, color=GRID, linewidth=1)
        ax.annotate("this panel", (42, 1), xycoords=("data", "axes fraction"), xytext=(-3, -3),
                    textcoords="offset points", ha="right", va="top", fontsize=7, color=INK_2)
        ax.set(xscale="log", title=LABEL[category], xlabel="answers per prompt")
        ax.set_xticks([1, 2, 6, 42], ["1", "2", "6", "42"])
        if ax.get_legend_handles_labels()[0]:  # the marker line at 42 has no label
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.24))  # clear of the lines
    axes[0].set_ylabel("95% half-width at p = 0.5 (points)")
    fig.suptitle(f"Same {budget} answers: spread over more prompts, or rerun fewer",
                 color=INK, fontsize=11, fontweight="bold")
    # DECISIONS #223: the left end needs 504 distinct prompts; graphics cards had 10.
    fig.text(0.5, 0.01, "Assumes new prompts come from the same pool of real questions; "
             "WildChat had only 10 usable graphics-card questions.", ha="center",
             fontsize=7.5, color=INK_2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(out / "budget_tradeoff.png", dpi=160)
    plt.close(fig)


def chart_intervals(plt, out: Path, rates: list[dict], top: int = 5) -> None:
    """Wilson (independence) vs the design-adjusted interval, top brands per category."""
    rows = [r for r in rates if r["prompt_set"] == "all"]
    fig, axes = plt.subplots(2, 2, figsize=(10, 6.4))
    for ax, category in zip(axes.flat, CATEGORIES):
        cat = [r for r in rows if r["category"] == category]
        best = defaultdict(float)
        for r in cat:
            best[r["brand"]] = max(best[r["brand"]], r["rate"])
        brands = sorted(best, key=lambda b: -best[b])[:top]
        for j, engine in enumerate(ENGINES):
            by = {r["brand"]: r for r in cat if r["engine"] == engine}
            for i, brand in enumerate(brands):
                r = by.get(brand)
                if not r:
                    continue
                y = i + (j - 0.5) * 0.36
                ax.plot([r["adj_low"] * 100, r["adj_high"] * 100], [y, y], linewidth=5,
                        color=ENGINE_COLOR[engine], alpha=0.35, solid_capstyle="round")
                ax.plot([r["wilson_low"] * 100, r["wilson_high"] * 100], [y, y], linewidth=1.5,
                        color=ENGINE_COLOR[engine], solid_capstyle="round")
                ax.plot(r["rate"] * 100, y, "o", color=ENGINE_COLOR[engine], markersize=5,
                        markeredgecolor=SURFACE, markeredgewidth=1.5)
        ax.set_yticks(range(len(brands)), brands)
        ax.invert_yaxis()
        ax.set(xlim=(0, 100), title=LABEL[category], xlabel="mention rate (%)")
        ax.grid(axis="y", visible=False)
    handles = [plt.Line2D([], [], color=ENGINE_COLOR[e], marker="o", label=LABEL[e])
               for e in ENGINES]
    handles += [plt.Line2D([], [], color=INK_2, linewidth=1.5, label="Wilson (independent)"),
                plt.Line2D([], [], color=INK_2, linewidth=5, alpha=0.35,
                           label="adjusted for clustering by prompt")]
    fig.legend(handles=handles, loc="lower center", ncol=4)
    fig.suptitle("Wilson intervals are too narrow once answers cluster by prompt",
                 color=INK, fontsize=11, fontweight="bold")
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(out / "intervals.png", dpi=160)
    plt.close(fig)


def _percent_of(rows: list[dict]):
    """key -> that column of `rows` in percent, None kept (no Laney limits before day 2)."""
    return lambda key: [None if d[key] is None else d[key] * 100 for d in rows]


def chart_control(plt, out: Path, daily: list[dict], changes: dict, top: int = 3) -> None:
    """Finding 2: Laney p′ limits beside the plain p-chart, per category, top brands."""
    import matplotlib.dates
    for category in CATEGORIES:
        rows = [d for d in daily if d["category"] == category]
        if not rows:
            continue
        mean_pbar = defaultdict(list)
        for d in rows:
            mean_pbar[d["brand"]].append(d["p_bar"])
        brands = sorted(mean_pbar, key=lambda b: -np.mean(mean_pbar[b]))[:top]
        fig, axes = plt.subplots(len(brands), 2, figsize=(10, 2.3 * len(brands)),
                                 sharex=True, squeeze=False)
        for i, brand in enumerate(brands):
            for j, engine in enumerate(ENGINES):
                ax = axes[i][j]
                s = [d for d in rows if d["brand"] == brand and d["engine"] == engine]
                if not s:
                    ax.set_visible(False)
                    continue
                # datetimes, not dates: date − 16 h is still the same date.
                x = [datetime.combine(d["run_date"], time(12)) for d in s]
                pct = _percent_of(s)
                # Each day's limits as a short bar centred on the day: they change with n,
                # and a single day still shows them.
                width = timedelta(hours=16)
                laney = [(d, lo, hi) for d, lo, hi in zip(x, pct("laney_lcl"), pct("laney_ucl"))
                         if lo is not None]
                if laney:
                    ax.bar([d for d, _, _ in laney], [hi - lo for _, lo, hi in laney],
                           bottom=[lo for _, lo, _ in laney], width=width / timedelta(days=1),
                           color=SERIES[0],
                           alpha=0.15, linewidth=0, label="Laney p′ limits")
                for key, label in [("p_lcl", "plain p-chart limits"), ("p_ucl", None)]:
                    ax.hlines(pct(key), [d - width / 2 for d in x], [d + width / 2 for d in x],
                              color=INK_2, linewidth=1.2, label=label)
                ax.hlines(pct("p_bar"), [d - width / 2 for d in x], [d + width / 2 for d in x],
                          color=INK_2, linewidth=0.8, linestyles=(0, (2, 2)), label="centre p̄")
                ax.plot(x, pct("rate"), color=INK, marker="o", markersize=4, linewidth=1.2,
                        label="daily rate")
                rare = [xi for xi, d in zip(x, s) if not d["chart_eligible"]]
                if rare:
                    ax.plot(rare, [d["rate"] * 100 for d in s if not d["chart_eligible"]], "o",
                            markersize=5, markerfacecolor=SURFACE, markeredgecolor=INK_2,
                            label="too rare to flag (n·p̄ < 5)")
                flagged = [d for d in s if d["outside_laney_limits"]]
                ax.plot([datetime.combine(d["run_date"], time(12)) for d in flagged],
                        [d["rate"] * 100 for d in flagged],
                        "o", markersize=8, markerfacecolor="none", markeredgecolor=SERIES[1],
                        markeredgewidth=2, label="outside Laney limits")
                for day, what in changes.get(engine, []):
                    # A short tag; the full model names are in summary.md.
                    day = datetime.combine(day, time())
                    ax.axvline(day, color=SERIES[1], linewidth=1, linestyle=":")
                    ax.text(day, 0.97, " model" if what.startswith("model") else " prompts",
                            transform=ax.get_xaxis_transform(), fontsize=7, color=INK_2,
                            va="top", clip_on=True)
                ax.set(ylim=(0, 100), title=f"{brand} · {LABEL[engine]}",
                       xlim=(PANEL_START - timedelta(days=1),
                             PANEL_START + timedelta(days=PANEL_DAYS)))
                ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%b %d"))
                ax.set_ylabel("mention rate (%)")
        seen = {}
        for ax in axes.flat:
            for h, label in zip(*ax.get_legend_handles_labels()):
                seen.setdefault(label, h)
        fig.legend(list(seen.values()), list(seen), loc="lower center", ncol=6)
        fig.autofmt_xdate()
        fig.suptitle(f"{LABEL[category]}: daily mention rate against its control limits",
                     color=INK, fontsize=11, fontweight="bold")
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        fig.savefig(out / f"control_{category}.png", dpi=160)
        plt.close(fig)


# --- Output --------------------------------------------------------------------------------

def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({k: (f"{v:.6g}" if isinstance(v, float) else v) for k, v in r.items()})


def pct(x: float) -> str:
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:.0f}%"


def num(x: float) -> str:
    """n_eff for the table; '–' when every answer agrees (no variance to compare)."""
    return "–" if math.isnan(x) else f"{x:.0f}"


def summary_md(data, rates, rhos, sens, control, zero, changes, weekly) -> str:
    days = sorted({c[4] for c in data["cells"]})
    lines = [f"# Panel analysis: {days[0]} to {days[-1]} ({len(days)} day(s))", "",
             "Generated by `make analysis` from the panel marts. Intervals are 95%.", "",
             "## ρ per engine × category (all prompts)", "",
             ("ρ = share of a brand's mention-rate variance that comes from which prompt was "
              "asked; the rest is rerun noise. Pooled over the category's brands."), "",
             "| Engine | Category | Prompts | Answers per prompt | ρ [95%] | Design effect |",
             "|---|---|---|---|---|---|"]
    for r in rhos:
        if r["prompt_set"] == "all":
            lines.append(f"| {LABEL[r['engine']]} | {LABEL[r['category']]} | {r['prompts']} | "
                         f"{r['answers_per_prompt']:.1f} | {r['rho']:.2f} "
                         f"[{r['rho_low']:.2f}, {r['rho_high']:.2f}] | "
                         f"{r['design_effect']:.2f} |")
    lines += ["", "## Top brands: three intervals", "",
              ("Adjusted = Wilson on n_eff with a t quantile on prompts − 1 df (the headline); "
               "Wilson assumes independent answers; the bootstrap is a cross-check."), "",
              "| Engine | Category | Brand | n | Rate | Adjusted | Wilson | Bootstrap | n_eff |",
              "|---|---|---|---|---|---|---|---|---|"]
    for engine in ENGINES:
        for category in CATEGORIES:
            top = sorted((r for r in rates if r["prompt_set"] == "all" and
                          r["engine"] == engine and r["category"] == category),
                         key=lambda r: -r["rate"])[:3]
            for r in top:
                lines.append(
                    f"| {LABEL[engine]} | {LABEL[category]} | {r['brand']} | {r['n']} | "
                    f"{pct(r['rate'])} | {pct(r['adj_low'])}–{pct(r['adj_high'])} | "
                    f"{pct(r['wilson_low'])}–{pct(r['wilson_high'])} | "
                    f"{pct(r['boot_low'])}–{pct(r['boot_high'])} | {num(r['n_eff'])} |")
    lines += ["", "## Sensitivity: rates without some prompts", "",
              ("Largest change in any brand's rate, beside that brand's all-prompts half-width "
               "for scale. Descriptive only: the subset is part of the full set."), "",
              ("| Prompt set | Engine | Category | Prompts kept | Largest change | "
              "All-prompts half-width |"),
              "|---|---|---|---|---|---|"]
    groups = defaultdict(list)
    for s in sens:
        groups[(s["prompt_set"], s["engine"], s["category"])].append(s)
    for (ps, engine, category), rows in sorted(groups.items()):
        big = max(rows, key=lambda s: abs(s["change"]))
        if abs(big["change"]) < 1e-12:
            continue  # the set drops no prompt in this category
        lines.append(f"| {ps} | {LABEL[engine]} | {LABEL[category]} | "
                     f"{big['prompts']} of {big['prompts_all']} | {big['brand']} "
                     f"{big['change'] * 100:+.1f} pts | "
                     f"±{big['all_half_width'] * 100:.1f} pts |")
    lines += ["", "## Control charts", "",
              (f"Brand-days outside the limits, against {EXPECTED_OUTSIDE:.2%} expected by chance."
               " Only brand-days with n·p̄ ≥ 5 and n·(1 − p̄) ≥ 5 are flagged."), "",
              "| Engine | Category | Days | Flaggable brand-days | Outside plain | Outside Laney |",
              "|---|---|---|---|---|---|"]
    for c in control:
        laney = (f"{c['outside_laney']} of {c['laney_brand_days']}" if c["laney_brand_days"]
                 else "– (needs 2 days)")
        lines.append(f"| {LABEL[c['engine']]} | {LABEL[c['category']]} | {c['days']} | "
                     f"{c['eligible_brand_days']} of {c['brand_days']} | {c['outside_p']} | "
                     f"{laney} |")
    flagged = [w for w in weekly if w["flagged"]]
    lines += ["", "## Weekly check (each week against the weeks before it)", "",
              (f"Fisher's exact test at p < {WEEKLY_ALPHA}, the same false-alarm rate as the "
               "3σ limits; it covers the brands too rare or too common for the daily flags. "
               f"{len(weekly)} tests so far, so about {len(weekly) * WEEKLY_ALPHA:.1f} "
               "false flags are expected by chance."), ""]
    if not weekly:
        lines.append("Needs a second week of data.")
    elif not flagged:
        lines.append("No week flagged.")
    else:
        lines += [("| Engine | Category | Brand | Week | Rate | Earlier weeks | p | "
                  "Daily chart could flag |"), "|---|---|---|---|---|---|---|---|"]
        for w in flagged:
            lines.append(f"| {LABEL[w['engine']]} | {LABEL[w['category']]} | {w['brand']} | "
                         f"{w['week']} ({w['days']} days) | {pct(w['rate'])} | "
                         f"{pct(w['rate_before'])} | {w['p_value']:.1g} | "
                         f"{'yes' if w['daily_flaggable'] else 'no'} |")
    marks = [f"- {LABEL[e]} {d}: {w}" for e, ms in changes.items() for d, w in ms]
    lines += ["", "Model or prompt-set changes:", "", *(marks or ["- none"])]
    lines += ["", "## Answers without a citation (search skipped)", "",
              "| Engine | Category | Ok answers | No citation | Share [adjusted 95%] |",
              "|---|---|---|---|---|"]
    for z in zero:
        lines.append(f"| {LABEL[z['engine']]} | {LABEL[z['category']]} | {z['ok_answers']} | "
                     f"{z['zero_citations']} | {pct(z['share'])} "
                     f"[{pct(z['low'])}, {pct(z['high'])}] |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "analysis")
    ap.add_argument("--draws", type=int, default=2000)
    args = ap.parse_args(argv)

    sys.path.insert(0, str(ROOT))
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from orchestration.resources import clickhouse_from_env

    data = load(clickhouse_from_env().get_client())
    if not data["cells"]:
        print("No panel days in the marts yet; run dbt build after the first scheduled day.")
        return 1
    problems = mart_disagreements(data["daily"])
    if problems:
        print("fct_panel_category_daily disagrees with panel_stats.p_chart:", *problems[:10],
              sep="\n  ")
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    rates, rhos = brand_rates(data["cells"], args.draws)
    weekly = weekly_table(data["daily"])
    sens = sensitivity(rates)
    control = control_summary(data["daily"])
    zero = zero_citations(data["citations"])
    changes = model_changes(data["daily"])
    for name, rows in [("brand_rates", rates), ("rho", rhos), ("sensitivity", sens),
                       ("control_summary", control), ("zero_citations", zero),
                       ("weekly_shifts", weekly)]:
        write_csv(args.out / f"{name}.csv", rows)
    (args.out / "summary.md").write_text(
        summary_md(data, rates, rhos, sens, control, zero, changes, weekly))

    _style(plt)
    all_rho = [r["rho"] for r in rhos if r["prompt_set"] == "all" and not math.isnan(r["rho"])]
    chart_wilson_curve(plt, args.out, float(np.median(all_rho)) if all_rho else math.nan)
    chart_budget(plt, args.out, rhos)
    chart_intervals(plt, args.out, rates)
    chart_control(plt, args.out, data["daily"], changes)
    print(f"Wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
