import pytest

from labels import parse_labels


def _row(sid, value, category="", note=""):
    return {"sample_id": str(sid), "message": "x", "is_commercial": value,
            "category": category, "note": note}


def test_unlabeled_rows_are_skipped_and_values_normalized():
    rows = [_row(1, "Yes", "Laptops"), _row(2, ""), _row(3, "no")]
    assert parse_labels(rows) == [
        {"sample_id": 1, "is_commercial": "yes", "category": "laptops", "note": ""},
        {"sample_id": 3, "is_commercial": "no", "category": "", "note": ""},
    ]


def test_message_text_is_never_copied():
    (out,) = parse_labels([_row(1, "no")])
    assert "message" not in out


@pytest.mark.parametrize(
    "row",
    [_row(1, "maybe"), _row(1, "yes", "toasters"), _row(1, "yes"), _row(1, "no", "laptops")],
)
def test_invalid_labels_are_refused(row):
    with pytest.raises(ValueError):
        parse_labels([row])


def test_long_messages_keep_start_and_end():
    from labels import shorten

    text = "Q" + "x" * 50_000 + "which laptop?"
    out = shorten(text, limit=1_000)
    assert len(out) < 1_100
    assert out.startswith("Q") and out.endswith("which laptop?")
    assert "characters cut" in out
    assert shorten("short") == "short"
