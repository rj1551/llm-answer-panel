"""Score the commercial-intent rules against your hand labels (SPEC §8).

    python analysis/score_intent_rules.py              # the rules; or: make score-rules
    python analysis/score_intent_rules.py --system llm # prefilter + LLM; make score-llm

Reads analytics.int_wildchat__labeled_turns. The sample is stratified (100 messages the
rules tagged, 100 they didn't), but the untagged stratum stands for about a thousand
times more messages, so every count is weighted by stratum_size / labeled-in-stratum.
Unweighted recall would be badly inflated.

Intervals: each stratum's four cells (tagged or not × labeled commercial or not) get a
Dirichlet posterior with a Jeffreys prior (0.5 per cell); each draw is scaled to the
stratum's population and the metrics are recomputed. The 2.5th and 97.5th percentiles
are the 95% interval. That works with zero counts, and for rules changed after the draw.
"""

import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRECISION_TARGET = 0.8  # SPEC §8: below this, revise the rules before reporting
DRAWS = 20_000


@dataclass(frozen=True)
class Labeled:
    stratum: str
    stratum_size: int
    tagged: bool  # what the current rules say
    commercial: bool  # your label


def _cells(rows: list[Labeled]) -> dict[str, dict]:
    """Per stratum: population size and labeled counts of (tagged, commercial)."""
    out: dict[str, dict] = {}
    for r in rows:
        s = out.setdefault(r.stratum, {"size": r.stratum_size, "counts": {}})
        key = (r.tagged, r.commercial)
        s["counts"][key] = s["counts"].get(key, 0) + 1
    return out


KEYS = [(True, True), (True, False), (False, True), (False, False)]


def _metrics(pop: dict[tuple[bool, bool], float]) -> dict[str, float]:
    tp, fp, fn = pop[(True, True)], pop[(True, False)], pop[(False, True)]
    total = sum(pop.values())
    return {
        "precision": tp / (tp + fp) if tp + fp else float("nan"),
        "recall": tp / (tp + fn) if tp + fn else float("nan"),
        "commercial_share": (tp + fn) / total if total else float("nan"),
    }


def point_estimates(rows: list[Labeled]) -> dict[str, float]:
    """Design-weighted estimates: each stratum's counts scaled to its population."""
    pop = dict.fromkeys(KEYS, 0.0)
    for s in _cells(rows).values():
        n = sum(s["counts"].values())
        for k in KEYS:
            pop[k] += s["size"] * s["counts"].get(k, 0) / n
    return _metrics(pop)


def naive_estimates(rows: list[Labeled]) -> dict[str, float]:
    """Unweighted, as if the 200 were a simple random sample: shown only for contrast."""
    pop = dict.fromkeys(KEYS, 0.0)
    for r in rows:
        pop[(r.tagged, r.commercial)] += 1
    return _metrics(pop)


def _percentile(sorted_values: list[float], q: float) -> float:
    i = min(len(sorted_values) - 1, max(0, round(q * (len(sorted_values) - 1))))
    return sorted_values[i]


def _possible_cells(counts: dict) -> list[tuple[bool, bool]]:
    """Cells that get the prior: only tag values seen in the stratum.

    Without this, the prior would invent "tagged" messages inside the untagged stratum
    (which can't hold any while the rules are unchanged), and at 3,000+ messages per
    sampled one, they would swamp the real tagged stratum.
    """
    seen_tags = {tagged for tagged, _ in counts}
    return [k for k in KEYS if k[0] in seen_tags]


def intervals(rows: list[Labeled], draws: int = DRAWS, seed: int = 0) -> dict[str, tuple]:
    rng = random.Random(seed)
    strata = list(_cells(rows).values())
    samples: dict[str, list[float]] = {"precision": [], "recall": [], "commercial_share": []}
    for _ in range(draws):
        pop = dict.fromkeys(KEYS, 0.0)
        for s in strata:
            keys = _possible_cells(s["counts"])
            g = [rng.gammavariate(s["counts"].get(k, 0) + 0.5, 1.0) for k in keys]
            total = sum(g)
            for k, x in zip(keys, g):
                pop[k] += s["size"] * x / total
        for name, value in _metrics(pop).items():
            if not math.isnan(value):
                samples[name].append(value)
    out = {}
    for name, values in samples.items():
        values.sort()
        out[name] = (_percentile(values, 0.025), _percentile(values, 0.975)) if values else None
    return out


RULES_QUERY = """
select stratum, stratum_size, rule_is_commercial, label_is_commercial,
       rule_category, label_category, rules_version, sampled_rules_version
from analytics.int_wildchat__labeled_turns
where is_labeled
"""
# The LLM system tags a message when the prefilter passes it and the classifier (current
# version, latest ok row) says commercial. Candidates without an ok row are counted, not
# silently treated as untagged.
LLM_QUERY = """
with llm as (
    select conversation_id, turn_index,
           argMax(is_commercial, classified_at) as llm_yes,
           argMax(category, classified_at) as llm_category
    from raw.wildchat_intent_llm
    where classifier_version = {version:String} and status = 'ok'
    group by conversation_id, turn_index
)
select l.stratum as stratum, l.stratum_size as stratum_size,
       t.is_llm_candidate and m.conversation_id != 0 and m.llm_yes as rule_is_commercial,
       l.label_is_commercial as label_is_commercial,
       if(rule_is_commercial and m.llm_category != 'other', m.llm_category, null)
           as rule_category,
       l.label_category as label_category,
       {version:String} as rules_version, {version:String} as sampled_rules_version,
       t.is_llm_candidate and m.conversation_id = 0 as unclassified
from analytics.int_wildchat__labeled_turns as l
inner join analytics.int_wildchat__commercial_turns as t
    on t.conversation_id = l.conversation_id and t.turn_index = l.turn_index
left join llm as m on m.conversation_id = l.conversation_id and m.turn_index = l.turn_index
where l.is_labeled
"""


def _load(system: str = "rules") -> tuple[list[Labeled], list[dict], dict]:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    from orchestration.resources import clickhouse_from_env

    client = clickhouse_from_env().get_client()
    if system == "llm":
        from orchestration.intent_classifier import classifier_version

        raw = list(client.query(LLM_QUERY, parameters={"version": classifier_version()}
                                ).named_results())
        missing = sum(r["unclassified"] for r in raw)
        if missing:
            sys.exit(f"{missing} labeled candidates have no classification yet: materialize "
                     "raw/wildchat_intent_llm with scope label_sample first (make classify-labels).")
    else:
        raw = list(client.query(RULES_QUERY).named_results())
    rows = [Labeled(r["stratum"], r["stratum_size"], r["rule_is_commercial"],
                    r["label_is_commercial"]) for r in raw]
    total = client.query("select count() from analytics.int_wildchat__labeled_turns").result_rows
    return rows, raw, {"sample": total[0][0]}


def _fmt(x: float) -> str:
    return "  n/a" if math.isnan(x) else f"{x:5.3f}"


def main(argv: list[str]) -> int:
    system = "llm" if "--system" in argv and argv[argv.index("--system") + 1] == "llm" else "rules"
    rows, raw, info = _load(system)
    print(f"System: {'prefilter rules + LLM classifier' if system == 'llm' else 'keyword rules'}")
    if not rows:
        print("No labels yet: label data/labeling/wildchat_labels.csv, then `make label-import`.")
        return 1
    versions = {(r["rules_version"], r["sampled_rules_version"]) for r in raw}
    print(f"Labeled {len(rows)} of {info['sample']} sampled messages.")
    for current, sampled in versions:
        if current != sampled:
            print(f"Note: rules changed since the draw ({sampled} -> {current}). The weights "
                  "still hold, but rules tuned on these labels will score optimistically.")
    by_stratum = _cells(rows)
    for name, s in sorted(by_stratum.items()):
        n = sum(s["counts"].values())
        pos = s["counts"].get((True, True), 0) + s["counts"].get((False, True), 0)
        print(f"  {name:9s} population {s['size']:>8,}  labeled {n:>3}  commercial {pos:>3}")

    point, naive, ci = point_estimates(rows), naive_estimates(rows), intervals(rows)
    print("\nmetric             weighted  95% interval     unweighted (wrong, for contrast)")
    for name in ["precision", "recall", "commercial_share"]:
        lo, hi = ci[name] if ci[name] else (float("nan"), float("nan"))
        print(f"  {name:16s} {_fmt(point[name])}    [{_fmt(lo)}, {_fmt(hi)}]   {_fmt(naive[name])}")

    # Category: among messages that both you and the rules call commercial.
    # The rules give no category outside the four, which matches your `other`.
    both = [r for r in raw if r["rule_is_commercial"] and r["label_is_commercial"]]
    if both:
        def same(r):
            return (r["rule_category"] or "other") == r["label_category"]
        agree = sum(same(r) for r in both)
        print(f"\nCategory agrees on {agree} of {len(both)} messages both call commercial "
              "(no rule category counts as `other`).")
        for r in both:
            if not same(r):
                print(f"  rules {r['rule_category'] or 'other'!s:16s} label {r['label_category']}")

    if point["precision"] < PRECISION_TARGET:  # False when NaN
        print(f"\nPrecision is under {PRECISION_TARGET}: revise the rules before reporting "
              "the finding (SPEC §8).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
