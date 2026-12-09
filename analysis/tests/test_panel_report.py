from datetime import date, timedelta

import pytest

from panel_report import (
    PANEL_START,
    PAST_YEAR,
    brand_rates,
    control_summary,
    mart_disagreements,
    model_changes,
    sensitivity,
    series_arrays,
    weekly_table,
    zero_citations,
)
from panel_stats import p_chart

D1, D2 = date(2026, 11, 30), date(2026, 12, 1)
# (engine, category, brand, prompt_id, run_date, n, k): two prompts × two days, plus a
# past-year prompt that only names the brand.
CELLS = [
    ("openai", "smartphones", "Apple", "wc-phone-01", D1, 2, 2),
    ("openai", "smartphones", "Apple", "wc-phone-01", D2, 2, 1),
    ("openai", "smartphones", "Apple", "wc-phone-04", D1, 2, 0),
    ("openai", "smartphones", "Apple", "wc-phone-04", D2, 1, 0),
    ("openai", "smartphones", "Apple", "wc-phone-07", D1, 2, 2),
]


def test_series_arrays_lays_cells_out_as_prompts_by_days():
    prompts, days, n, k = series_arrays(CELLS, drop=set())[("openai", "smartphones", "Apple")]
    assert prompts == ["wc-phone-01", "wc-phone-04", "wc-phone-07"] and days == [D1, D2]
    assert n.tolist() == [[2, 2], [2, 1], [2, 0]] and k.sum() == 5


def test_dropping_a_prompt_set_removes_its_prompts():
    prompts, *_ = series_arrays(CELLS, drop=PAST_YEAR)[("openai", "smartphones", "Apple")]
    assert "wc-phone-07" not in prompts


def test_brand_rates_and_sensitivity_report_the_change():
    rates, rhos = brand_rates(CELLS, draws=200)
    full = next(r for r in rates if r["prompt_set"] == "all")
    assert (full["n"], full["k"]) == (9, 5)
    assert full["wilson_low"] < full["rate"] < full["wilson_high"]
    assert full["adj_low"] <= full["wilson_low"] and full["adj_high"] >= full["wilson_high"]
    assert all(r["rho_low"] <= r["rho"] <= r["rho_high"] for r in rhos if r["rho"] == r["rho"])
    assert {r["prompt_set"] for r in rhos} == {"all", "no_non_us", "no_past_year", "neither"}
    change = next(s for s in sensitivity(rates) if s["prompt_set"] == "no_past_year")
    assert change["rate"] == pytest.approx(3 / 7) and change["change"] == pytest.approx(3 / 7 - 5 / 9)


def test_control_summary_counts_only_flaggable_brand_days():
    day = {"engine": "gemini", "category": "cars"}
    rows = [{**day, "run_date": D1, "chart_eligible": True, "outside_p_limits": True,
             "outside_laney_limits": None},
            {**day, "run_date": D2, "chart_eligible": True, "outside_p_limits": False,
             "outside_laney_limits": False},
            # Too rare for normal limits: never counted (DECISIONS #217).
            {**day, "run_date": D2, "chart_eligible": False, "outside_p_limits": None,
             "outside_laney_limits": None}]
    (c,) = control_summary(rows)
    assert (c["days"], c["brand_days"], c["eligible_brand_days"]) == (2, 3, 2)
    assert (c["outside_p"], c["laney_brand_days"], c["outside_laney"]) == (1, 1, 0)


def test_zero_citation_share_is_clustered_by_prompt():
    # Search is skipped prompt by prompt: one prompt never searches, the rest always do.
    rows = [("gemini", "laptops", f"wc-lap-{i:02d}", 2, 2 if i == 1 else 0) for i in range(1, 13)]
    (z,) = zero_citations(rows)
    assert z["share"] == pytest.approx(2 / 24)
    assert z["high"] - z["low"] > 0.15  # far wider than 24 independent answers would give


def test_model_changes_marks_the_first_day_of_a_new_model_or_prompt_set():
    rows = [{"engine": "openai", "run_date": D1, "models_returned": "m1", "prompt_version": "v"},
            {"engine": "openai", "run_date": D2, "models_returned": "m2", "prompt_version": "w"}]
    assert model_changes(rows) == {"openai": [(D2, "model m1 → m2"), (D2, "prompt set changed")]}


def _mart_rows(k, n, tamper=None):
    """fct_panel_category_daily-shaped rows for one series, from the Python reference."""
    chart = p_chart(k, n)
    rows = []
    for i, (ki, ni) in enumerate(zip(k, n)):
        rows.append({"engine": "openai", "category": "cars", "brand": "Toyota",
                     "prompt_version": "v", "run_date": PANEL_START + timedelta(days=i),
                     "k": ki, "n": ni, "p_bar": chart.p_bar,
                     "sigma_z": None if chart.sigma_z != chart.sigma_z else chart.sigma_z,
                     "chart_eligible": bool(chart.eligible[i]),
                     "outside_p_limits": bool(chart.outside_p[i]) if chart.eligible[i] else None,
                     "outside_laney_limits": bool(chart.outside_laney[i]) if chart.eligible[i]
                     and len(k) > 1 else None})
    if tamper:
        rows[tamper[0]][tamper[1]] = tamper[2]
    return rows


def test_mart_guard_passes_on_agreement_and_names_a_disagreement():
    k, n = [12, 12, 12, 12, 12, 24], [24] * 6
    assert mart_disagreements(_mart_rows(k, n)) == []
    problems = mart_disagreements(_mart_rows(k, n, tamper=(5, "outside_p_limits", False)))
    assert len(problems) == 1 and "2026-12-05" in problems[0]


def test_weekly_table_flags_a_drop_the_daily_chart_cannot_see():
    k = [23] * 14 + [14] * 7  # 95% for two weeks, then 60%
    rows = weekly_table(_mart_rows(k, [24] * 21))
    assert [(r["week"], r["flagged"], r["daily_flaggable"]) for r in rows] == [
        (2, False, False), (3, True, False)]


def test_a_lost_day_is_a_gap_not_a_zero():
    # 2026-12-08: every OpenAI call failed (no credits), so the marts have no row that day
    # (DECISIONS #232). The day must vanish, never become an all-zero column or a 0% day.
    d3 = D2 + timedelta(days=1)
    cells = [c for c in CELLS if c[4] == D1] + [(*c[:4], d3, *c[5:]) for c in CELLS if c[4] == D2]
    _, days, n, _ = series_arrays(cells, drop=set())[("openai", "smartphones", "Apple")]
    assert days == [D1, d3] and (n.sum(axis=0) > 0).all()

    rows = _mart_rows([12] * 21, [24] * 21)
    del rows[8]
    weeks = weekly_table(rows)
    assert [(r["week"], r["days"], r["flagged"]) for r in weeks] == [(2, 6, False), (3, 7, False)]
