"""Draw the hand-labeling sample and import the labels (SPEC §8, LABELING.md).

    python scripts/labels.py draw     # once: freeze the sample, write the file to label
    python scripts/labels.py import   # copy your labels (not the text) into the dbt seed

The sample is stratified: half from messages the rules tag as commercial, half from the
rest, drawn from English user messages within the per-user cap. Each stratum's size is
frozen with it, so the scores can weight each half by the population it stands for, even
after the rules change.
"""

import csv
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_SEED = ROOT / "dbt" / "seeds" / "wildchat_label_sample.csv"
LABEL_SEED = ROOT / "dbt" / "seeds" / "wildchat_intent_labels.csv"
TO_LABEL = ROOT / "data" / "labeling" / "wildchat_labels.csv"

PER_STRATUM = 100
# Spreadsheets cut a cell at 32,767 characters, so longer messages keep their start and
# end (where a question usually sits) with the middle marked as cut.
MAX_CELL = 30_000
# Changing the salt draws a different sample; it is fixed so the draw is reproducible.
SALT = 20261128
SAMPLE_COLUMNS = ["sample_id", "conversation_id", "turn_index", "stratum", "stratum_size",
                  "rules_version"]
LABEL_COLUMNS = ["sample_id", "is_commercial", "category", "note"]
CATEGORIES = {
    "laptops", "running_shoes", "crm_software", "project_management", "vpns", "headphones",
    "coffee_makers", "smartphones", "graphics_cards", "cpus", "monitors", "cameras", "cars",
    "routers", "tablets", "ai_assistants", "other",
}


csv.field_size_limit(sys.maxsize)  # a few pasted messages exceed csv's 128 KB default


def shorten(text: str, limit: int = MAX_CELL) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - 2 * half:,} characters cut ...]\n{text[-half:]}"


def _client():
    load_dotenv(ROOT / ".env")
    from orchestration.resources import clickhouse_from_env

    return clickhouse_from_env().get_client()


def _labels_exist() -> bool:
    if not LABEL_SEED.exists():
        return False
    with LABEL_SEED.open() as f:
        return any(row["is_commercial"] for row in csv.DictReader(f))


def _sample_drawn() -> bool:
    with SAMPLE_SEED.open() as f:
        return any(True for _ in csv.DictReader(f))


def draw() -> None:
    if _labels_exist():
        sys.exit(f"{LABEL_SEED.relative_to(ROOT)} has labels: the sample is frozen.")
    if _sample_drawn() and "--redraw" not in sys.argv:
        print(f"{SAMPLE_SEED.relative_to(ROOT)} exists; rewriting only the file to label.")
    else:
        _draw_sample()
    _write_file_to_label()


def _draw_sample() -> None:
    client = _client()
    rows = client.query(
        """
        with
            keyed as (
                select conversation_id, turn_index, rules_version,
                       if(is_commercial, 'tagged', 'untagged') as stratum,
                       cityHash64(conversation_id, turn_index, {salt:UInt64}) as draw_key
                from analytics.int_wildchat__commercial_turns
                where in_user_cap
            ),
            -- The key is computed one step earlier: ClickHouse 25.8 loses a query
            -- parameter used directly inside a window's ORDER BY.
            pop as (
                select *,
                       count() over (partition by stratum) as stratum_size,
                       row_number() over (partition by stratum order by draw_key) as draw
                from keyed
            )
        select conversation_id, turn_index, stratum, stratum_size, rules_version
        from pop
        where draw <= {n:UInt32}
        -- Shuffled across strata, so the sample_id order hides the stratum.
        order by cityHash64(conversation_id, turn_index, {salt:UInt64} + 1)
        """,
        parameters={"salt": SALT, "n": PER_STRATUM},
    ).named_results()
    rows = [{"sample_id": i + 1, **r} for i, r in enumerate(rows)]
    if len(rows) != 2 * PER_STRATUM:
        sys.exit(f"expected {2 * PER_STRATUM} rows, got {len(rows)}")
    with SAMPLE_SEED.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SAMPLE_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    sizes = {r["stratum"]: r["stratum_size"] for r in rows}
    print(f"wrote {SAMPLE_SEED.relative_to(ROOT)}: {len(rows)} messages; population {sizes}")


def _write_file_to_label() -> None:
    if TO_LABEL.exists():
        sys.exit(f"{TO_LABEL.relative_to(ROOT)} exists; delete it first if you mean to "
                 "start over (it may hold your labels).")
    with SAMPLE_SEED.open() as f:
        sample = list(csv.DictReader(f))
    client = _client()
    texts = {
        (cid, ti): text
        for cid, ti, text in client.query(
            """
            select conversation_id, turn_index, content
            from analytics.stg_wildchat__turns
            where (conversation_id, turn_index) in {keys:Array(Tuple(Int64, UInt32))}
            """,
            parameters={"keys": [(int(r["conversation_id"]), int(r["turn_index"])) for r in sample]},
        ).result_rows
    }
    TO_LABEL.parent.mkdir(parents=True, exist_ok=True)
    with TO_LABEL.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["sample_id", "message", *LABEL_COLUMNS[1:]])
        for r in sample:
            writer.writerow([r["sample_id"], shorten(texts[(int(r["conversation_id"]), int(r["turn_index"]))]),
                             "", "", ""])
    print(f"wrote {TO_LABEL.relative_to(ROOT)}: label it as LABELING.md describes")


def parse_labels(rows: list[dict]) -> list[dict]:
    """Validated label rows; rows without is_commercial are skipped (not labeled yet)."""
    out, errors = [], []
    for r in rows:
        sid = r["sample_id"]
        value = (r.get("is_commercial") or "").strip().lower()
        category = (r.get("category") or "").strip().lower()
        if not value:
            continue
        if value not in {"yes", "no"}:
            errors.append(f"sample {sid}: is_commercial must be yes or no, not {value!r}")
        elif value == "yes" and category not in CATEGORIES:
            errors.append(f"sample {sid}: category {category!r} is not in LABELING.md")
        elif value == "no" and category:
            errors.append(f"sample {sid}: category must be empty when is_commercial is no")
        out.append({"sample_id": int(sid), "is_commercial": value, "category": category,
                    "note": (r.get("note") or "").strip()})
    if errors:
        raise ValueError("\n".join(errors))
    return out


def import_labels() -> None:
    with TO_LABEL.open(newline="") as f:
        labels = parse_labels(list(csv.DictReader(f)))
    with LABEL_SEED.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LABEL_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(labels)
    print(f"wrote {LABEL_SEED.relative_to(ROOT)}: {len(labels)} labeled messages")


if __name__ == "__main__":
    commands = {"draw": draw, "import": import_labels}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        commands[sys.argv[1]]()
    except ValueError as e:
        sys.exit(str(e))
