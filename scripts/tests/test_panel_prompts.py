import pytest
import yaml

from panel_prompts import (
    CATEGORIES,
    PER_CATEGORY,
    clean_text,
    parse_decisions,
    render_prompts_yaml,
    seed_rows,
)


def _rows(category, decisions, reasons=None):
    reasons = reasons or {}
    return [{"category": category, "draw_rank": str(i), "conversation_id": str(1000 + i),
             "turn_index": "1", "message": f'Which {category} "{i}"\nto buy?',
             "decision": d, "reason": reasons.get(i, ""), "note": ""}
            for i, d in enumerate(decisions, 1)]


def _complete(**overrides):
    rows = []
    for c in CATEGORIES:
        rows += overrides.get(c) or _rows(c, ["keep"] * PER_CATEGORY + ["", ""])
    return rows


def test_complete_reading_parses_and_stops_at_the_12th_keep():
    rows = _complete(cars=_rows("cars", ["reject"] + ["keep"] * PER_CATEGORY + [""],
                                {1: "wrong_category"}))
    decided = parse_decisions(rows)
    assert len(decided["cars"]) == PER_CATEGORY + 1
    assert len(decided["laptops"]) == PER_CATEGORY


@pytest.mark.parametrize(
    "cars, message",
    [
        (["keep", "", "keep"] + ["keep"] * 11, "read in order"),
        (["keep"] * PER_CATEGORY + ["keep"], "stop there"),
        (["reject"] + ["keep"] * PER_CATEGORY, "is not one of"),  # reject without a reason
        (["maybe"] + ["keep"] * PER_CATEGORY, "keep or reject"),
        (["keep"] * 5 + [""], "5 kept so far"),
    ],
)
def test_bad_readings_are_refused(cars, message):
    with pytest.raises(ValueError, match=message):
        parse_decisions(_complete(cars=_rows("cars", cars)))


def test_an_exhausted_category_may_end_short():
    # Every candidate read: 10 keeps is accepted, as no more random draws are left.
    gpu = _rows("graphics_cards", ["keep"] * 10 + ["reject"] * 5, {i: "duplicate" for i in
                                                                    range(11, 16)})
    assert len(parse_decisions(_complete(graphics_cards=gpu))["graphics_cards"]) == 15
    # One unread row left: still refused.
    gpu[-1]["decision"], gpu[-1]["reason"] = "", ""
    with pytest.raises(ValueError, match="10 kept so far"):
        parse_decisions(_complete(graphics_cards=gpu))


def test_prompts_yaml_is_valid_and_keeps_only_kept_texts():
    rows = _complete(laptops=_rows("laptops", ["reject"] + ["keep"] * PER_CATEGORY,
                                   {1: "personal"}))
    text = render_prompts_yaml(parse_decisions(rows))
    doc = yaml.safe_load(text)
    assert doc["samples_per_prompt"] == 2
    prompts = doc["prompts"]
    assert len(prompts) == PER_CATEGORY * len(CATEGORIES)
    assert len({p["id"] for p in prompts}) == len(prompts)
    first = prompts[0]
    assert first["id"] == "wc-lap-01" and first["category"] == "laptops"
    assert first["text"] == 'Which laptops "2" to buy?'  # rank 1 was rejected
    assert first["source"] == {"conversation_id": 1002, "turn_index": 1}
    assert "ODC-BY" in text


def test_seed_rows_carry_ids_and_decisions_but_no_text():
    rows = _complete(laptops=_rows("laptops", ["reject"] + ["keep"] * PER_CATEGORY,
                                   {1: "unreadable"}))
    out = seed_rows(parse_decisions(rows))
    assert all("message" not in r for r in out)
    lap = [r for r in out if r["category"] == "laptops"]
    assert lap[0] == {"category": "laptops", "draw_rank": 1, "conversation_id": "1001",
                      "turn_index": "1", "decision": "reject", "reason": "unreadable",
                      "prompt_id": ""}
    assert lap[1]["prompt_id"] == "wc-lap-01"


def test_clean_text_collapses_whitespace_only():
    assert clean_text("  best  laptop\n\nfor uni?? ") == "best laptop for uni??"
