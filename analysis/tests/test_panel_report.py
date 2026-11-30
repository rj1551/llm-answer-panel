from datetime import date

import pytest

from panel_report import (
    PAST_YEAR,
    brand_rates,
    control_summary,
    model_changes,
    sensitivity,
    series_arrays,
)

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
    assert {r["prompt_set"] for r in rhos} == {"all", "no_non_us", "no_past_year", "neither"}
    change = next(s for s in sensitivity(rates) if s["prompt_set"] == "no_past_year")
    assert change["rate"] == pytest.approx(3 / 7) and change["change"] == pytest.approx(3 / 7 - 5 / 9)


def test_control_summary_counts_flags_and_skips_missing_laney_limits():
    day = {"engine": "gemini", "category": "cars", "outside_p_limits": True}
    rows = [{**day, "run_date": D1, "outside_laney_limits": None},
            {**day, "run_date": D2, "outside_laney_limits": False}]
    (c,) = control_summary(rows)
    assert (c["days"], c["outside_p"], c["laney_brand_days"], c["outside_laney"]) == (2, 2, 1, 0)


def test_model_changes_marks_the_first_day_of_a_new_model_or_prompt_set():
    rows = [{"engine": "openai", "run_date": D1, "models_returned": "m1", "prompt_version": "v"},
            {"engine": "openai", "run_date": D2, "models_returned": "m2", "prompt_version": "w"}]
    assert model_changes(rows) == {"openai": [(D2, "model m1 → m2"), (D2, "prompt set changed")]}
