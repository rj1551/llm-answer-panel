"""Draw the panel prompts from WildChat and build collector/src/prompts.yaml (SPEC §8.5).

    python scripts/panel_prompts.py draw    # write the reading file, candidates in draw order
    python scripts/panel_prompts.py build   # check your decisions, write prompts.yaml + seed

`draw` lists every candidate of each panel category (int_wildchat__prompt_candidates) in a
fixed random order. You read each category from the top, mark each message `keep` or
`reject` with a reason, and stop at the 12th keep. A rejected prompt is replaced by the next
one in the order, never a hand-picked favorite, so the sample stays random. The reading file
sits in data/ (gitignored); only ids and decisions go into the committed seed, and only the
kept texts into prompts.yaml (the one stated exception to "never publish WildChat text").
"""

import csv
import json
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
TO_READ = ROOT / "data" / "prompts" / "prompt_draw.csv"
DRAW_SEED = ROOT / "dbt" / "seeds" / "panel_prompt_draw.csv"
PROMPTS_YAML = ROOT / "collector" / "src" / "prompts.yaml"

PER_CATEGORY = 12
SAMPLES_PER_PROMPT = 2
# Prompt ids carry a "wc-" prefix so they never collide with the starter prompts' ids.
CATEGORIES = {"laptops": "wc-lap", "cars": "wc-car", "graphics_cards": "wc-gpu",
              "smartphones": "wc-phone"}
# The only reasons a drawn prompt may be rejected (SPEC §8.5, DECISIONS 2026-11-29).
REJECT_REASONS = {
    "personal": "shares personal details",
    "not_product": "not really a question about choosing a product",
    "wrong_category": "a product question, but its main choice is in another category",
    "unreadable": "unreadable or garbled",
    "names_brand": "names a brand or model the matcher missed (e.g. a model number)",
    "needs_context": "leans on the earlier conversation, so it can't stand alone",
    "duplicate": "near-duplicate of a prompt already kept",
}
# A new salt, not the candidates' own dedup hash: that hash picked the lowest-keyed message
# of each user, so ranking by it would put users with many messages first.
SALT = 20261129
READ_COLUMNS = ["category", "draw_rank", "conversation_id", "turn_index", "message",
                "decision", "reason", "note"]
SEED_COLUMNS = ["category", "draw_rank", "conversation_id", "turn_index", "decision",
                "reason", "prompt_id"]


def _client():
    load_dotenv(ROOT / ".env")
    from orchestration.resources import clickhouse_from_env

    return clickhouse_from_env().get_client()


def clean_text(text: str) -> str:
    """The prompt as asked, with line breaks and runs of spaces collapsed; typos stay."""
    return re.sub(r"\s+", " ", text).strip()


def draw() -> None:
    if TO_READ.exists():
        sys.exit(f"{TO_READ.relative_to(ROOT)} exists and may hold your decisions; "
                 "delete it first if you mean to start over.")
    rows = _client().query(
        """
        with keyed as (
            select c.category as category, c.conversation_id as conversation_id,
                   c.turn_index as turn_index,
                   cityHash64(c.conversation_id, c.turn_index, {salt:UInt64}) as draw_key
            from analytics.int_wildchat__prompt_candidates as c
        )
        select k.category, row_number() over (partition by k.category order by k.draw_key),
               k.conversation_id, k.turn_index, t.content
        from keyed as k
        inner join analytics.stg_wildchat__turns as t
            on t.conversation_id = k.conversation_id and t.turn_index = k.turn_index
        where t.role = 'user'
        order by k.category, k.draw_key
        """,
        parameters={"salt": SALT},
    ).result_rows
    counts = {c: sum(r[0] == c for r in rows) for c in CATEGORIES}
    short = {c: n for c, n in counts.items() if n < PER_CATEGORY}
    if short:
        sys.exit(f"fewer than {PER_CATEGORY} candidates: {short}")
    TO_READ.parent.mkdir(parents=True, exist_ok=True)
    with TO_READ.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(READ_COLUMNS)
        for category, rank, cid, ti, content in rows:
            writer.writerow([category, rank, cid, ti, content, "", "", ""])
    print(f"wrote {TO_READ.relative_to(ROOT)}: candidates per category {counts}")


def parse_decisions(rows: list[dict]) -> dict[str, list[dict]]:
    """Validate the reading file; return the decided rows per category, in draw order.

    Each category must be read from the top with no gaps, end exactly at its 12th keep,
    and give an allowed reason for every reject. A category may end with fewer keeps only
    when every candidate in it was read (no more random draws are left).
    """
    errors, decided = [], {}
    for category in CATEGORIES:
        rows_c = sorted((r for r in rows if r["category"] == category),
                        key=lambda r: int(r["draw_rank"]))
        out, keeps, seen_blank = [], 0, False
        for r in rows_c:
            where = f"{category} rank {r['draw_rank']}"
            decision = (r.get("decision") or "").strip().lower()
            reason = (r.get("reason") or "").strip().lower()
            if not decision:
                seen_blank = True
                continue
            if seen_blank:
                errors.append(f"{where}: decided after an undecided row; read in order")
            elif keeps == PER_CATEGORY:
                errors.append(f"{where}: decided after the {PER_CATEGORY}th keep; stop there")
            if decision == "keep":
                if reason:
                    errors.append(f"{where}: a kept prompt needs no reason")
                keeps += 1
            elif decision == "reject":
                if reason not in REJECT_REASONS:
                    errors.append(f"{where}: reason {reason!r} is not one of "
                                  f"{sorted(REJECT_REASONS)}")
            else:
                errors.append(f"{where}: decision must be keep or reject, not {decision!r}")
            out.append({**r, "decision": decision, "reason": reason})
        if keeps < PER_CATEGORY and (seen_blank or not rows_c) and not errors:
            errors.append(f"{category}: {keeps} kept so far, {PER_CATEGORY} needed")
        decided[category] = out
    if errors:
        raise ValueError("\n".join(errors))
    return decided


def render_prompts_yaml(decided: dict[str, list[dict]]) -> str:
    lines = [
        "# Panel prompts (SPEC §3, §8.5): real product questions from WildChat-4.8M",
        "# (allenai/WildChat-4.8M, ODC-BY; https://huggingface.co/datasets/allenai/WildChat-4.8M),",
        "# drawn at random per category and read by hand; generated by",
        "# `python scripts/panel_prompts.py build`, never edited by hand. Texts are as the users",
        "# wrote them, with whitespace collapsed. `source` is the WildChat conversation_id",
        "# (first turn's turn_identifier) and 1-based turn_index. The starter prompts used for",
        "# the manual test runs are in git history. prompt_version = SHA-256 of this file.",
        f"samples_per_prompt: {SAMPLES_PER_PROMPT}",
        "",
        "prompts:",
    ]
    for category, prefix in CATEGORIES.items():
        lines.append(f"  # {category}")
        kept = [r for r in decided[category] if r["decision"] == "keep"]
        for i, r in enumerate(kept, 1):
            # A JSON string is a valid YAML double-quoted scalar.
            text = json.dumps(clean_text(r["message"]), ensure_ascii=False)
            lines.append(f"  - {{id: {prefix}-{i:02d}, category: {category}, text: {text}, "
                         f"source: {{conversation_id: {r['conversation_id']}, "
                         f"turn_index: {r['turn_index']}}}}}")
    return "\n".join(lines) + "\n"


def seed_rows(decided: dict[str, list[dict]]) -> list[dict]:
    out = []
    for category, prefix in CATEGORIES.items():
        n = 0
        for r in decided[category]:
            prompt_id = ""
            if r["decision"] == "keep":
                n += 1
                prompt_id = f"{prefix}-{n:02d}"
            out.append({"category": category, "draw_rank": int(r["draw_rank"]),
                        "conversation_id": r["conversation_id"], "turn_index": r["turn_index"],
                        "decision": r["decision"], "reason": r["reason"],
                        "prompt_id": prompt_id})
    return out


def build() -> None:
    csv.field_size_limit(sys.maxsize)
    with TO_READ.open(newline="") as f:
        decided = parse_decisions(list(csv.DictReader(f)))
    PROMPTS_YAML.write_text(render_prompts_yaml(decided))
    with DRAW_SEED.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SEED_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(seed_rows(decided))
    rejects = {c: sum(r["decision"] == "reject" for r in rows) for c, rows in decided.items()}
    keeps = {c: sum(r["decision"] == "keep" for r in rows) for c, rows in decided.items()}
    print(f"wrote {PROMPTS_YAML.relative_to(ROOT)} and {DRAW_SEED.relative_to(ROOT)}; "
          f"kept {keeps}, rejected {rejects}")


if __name__ == "__main__":
    commands = {"draw": draw, "build": build}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        commands[sys.argv[1]]()
    except ValueError as e:
        sys.exit(str(e))
