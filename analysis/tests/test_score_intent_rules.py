import math

from score_intent_rules import Labeled, intervals, naive_estimates, point_estimates


def _rows(stratum, size, tagged, commercial, n):
    return [Labeled(stratum, size, tagged, commercial)] * n


# 1,000 tagged messages (90 of 100 labeled commercial) and 99,000 untagged (2 of 100).
SAMPLE = (
    _rows("tagged", 1_000, True, True, 90) + _rows("tagged", 1_000, True, False, 10)
    + _rows("untagged", 99_000, False, True, 2) + _rows("untagged", 99_000, False, False, 98)
)


def test_recall_is_weighted_by_stratum_size():
    point = point_estimates(SAMPLE)
    assert math.isclose(point["precision"], 0.9)
    # 900 true positives in the population vs 1,980 missed: recall is about 0.31 ...
    assert math.isclose(point["recall"], 900 / (900 + 1_980))
    assert math.isclose(point["commercial_share"], (900 + 1_980) / 100_000)
    # ... while the unweighted 200 would claim 0.98.
    assert math.isclose(naive_estimates(SAMPLE)["recall"], 90 / 92)


def test_intervals_bracket_the_estimate_and_are_reproducible():
    ci = intervals(SAMPLE, draws=4_000, seed=1)
    point = point_estimates(SAMPLE)
    for name in ["precision", "recall", "commercial_share"]:
        lo, hi = ci[name]
        assert lo < point[name] < hi
    assert ci == intervals(SAMPLE, draws=4_000, seed=1)
    # Two commercial messages in 100 untagged stand for ~2,000: recall's interval is wide.
    lo, hi = ci["recall"]
    assert hi - lo > 0.3


def test_zero_counts_still_give_an_interval():
    rows = _rows("tagged", 500, True, True, 100) + _rows("untagged", 50_000, False, False, 100)
    point = point_estimates(rows)
    assert point["recall"] == 1.0 and point["precision"] == 1.0
    lo, _ = intervals(rows, draws=4_000)["recall"]
    assert lo < 0.9  # no misses seen in 100 doesn't prove there are none in 50,000


def test_rules_changed_after_the_draw_are_scored_by_the_original_strata():
    # The new rules untag 10 of the tagged stratum's commercial messages; they are now
    # misses, still weighted at 1,000 / 100.
    rows = (
        _rows("tagged", 1_000, True, True, 80) + _rows("tagged", 1_000, False, True, 10)
        + _rows("tagged", 1_000, True, False, 10)
        + _rows("untagged", 99_000, False, False, 100)
    )
    assert math.isclose(point_estimates(rows)["recall"], 800 / 900)


def test_untagged_stratum_cannot_invent_tagged_messages():
    """32 of 100 tagged are commercial: precision's interval must stay near Wilson's
    0.23-0.42, however large the untagged stratum is."""
    rows = (
        _rows("tagged", 920, True, True, 32) + _rows("tagged", 920, True, False, 68)
        + _rows("untagged", 346_969, False, True, 1)
        + _rows("untagged", 346_969, False, False, 99)
    )
    lo, hi = intervals(rows, draws=4_000)["precision"]
    assert 0.2 < lo < 0.3 and 0.38 < hi < 0.45
