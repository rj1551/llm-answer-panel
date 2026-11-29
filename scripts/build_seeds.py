"""Generate dbt seeds from their YAML sources of truth.

    python scripts/build_seeds.py           # write the seeds
    python scripts/build_seeds.py --check   # exit 1 if a seed is out of date (CI)

dbt/rules/intent_rules.yaml -> dbt/seeds/wildchat_intent_rules.csv  (SPEC §8)
collector/brands.yaml       -> dbt/seeds/brands.csv                  (SPEC §6)
"""

import csv
import hashlib
import io
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
INTENT_YAML = ROOT / "dbt" / "rules" / "intent_rules.yaml"
INTENT_CSV = ROOT / "dbt" / "seeds" / "wildchat_intent_rules.csv"

BRANDS_YAML = ROOT / "collector" / "brands.yaml"
BRANDS_CSV = ROOT / "dbt" / "seeds" / "brands.csv"

INTENT_COLUMNS = ["rule_id", "rule_type", "category", "pattern", "rules_version"]
# RE2 (ClickHouse) has no lookarounds or backreferences; Python's re does. Refusing them
# keeps the SQL matcher and the Python tests on the same regex dialect.
_NOT_RE2 = re.compile(r"\(\?[=!<]|\\[1-9]")


def _check_pattern(rule_id: str, pattern: str) -> str:
    if _NOT_RE2.search(pattern):
        raise ValueError(f"{rule_id}: lookarounds and backreferences are not RE2")
    literal = re.sub(r"\\.", "", pattern)  # escapes such as \S and \b may be uppercase
    if literal != literal.lower():
        raise ValueError(f"{rule_id}: patterns run on lowercased text, so must be lowercase")
    re.compile(pattern)  # raises on a syntax error
    return pattern


def intent_rule_rows(source: bytes) -> list[dict]:
    """One row per rule; `{N}` and `{P}` are replaced by the noun alternations."""
    spec = yaml.safe_load(source)
    nouns = "(?:" + "|".join(spec["nouns"]) + ")"
    products = "(?:" + "|".join(spec.get("product_nouns", [])) + ")"
    version = hashlib.sha256(source).hexdigest()[:12]
    rows = []
    sections = [("intent", "intent"), ("prefilter", "prefilter"), ("exclude", "exclude"),
                ("category", "categories")]
    for rule_type, key in sections:
        for name, pattern in (spec.get(key) or {}).items():
            pattern = _check_pattern(name, pattern.replace("{N}", nouns).replace("{P}", products))
            rows.append({
                "rule_id": f"{rule_type}:{name}",
                "rule_type": rule_type,
                "category": name if rule_type == "category" else "",
                "pattern": pattern,
                "rules_version": version,
            })
    ids = [r["rule_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate rule ids")
    return rows


BRAND_COLUMNS = ["category", "brand", "alias", "case_sensitive", "pattern"]
_REGEX_META = re.compile(r"([.^$*+?()\[\]{}|\\])")


def alias_pattern(alias: str, case_sensitive: bool) -> str:
    """RE2 for a whole-word match on `alias`, allowing a plural or possessive ('s).

    Word edges are "not a letter or digit" rather than \\b, so aliases that start or end
    with punctuation (monday.com, mr. coffee) still match. Runs of spaces match any
    whitespace.
    """
    words = [_REGEX_META.sub(r"\\\1", w) for w in alias.split()]
    body = r"\s+".join(words)
    edge = "[^A-Za-z0-9]" if case_sensitive else "[^a-z0-9]"
    flags = "" if case_sensitive else "(?i)"
    return f"{flags}(?:^|{edge}){body}(?:'s|s)?(?:$|{edge})"


def brand_rows(source: bytes) -> list[dict]:
    """One row per (category, brand, alias); the brand name counts as an alias too."""
    spec = yaml.safe_load(source)
    rows, seen = [], set()
    for category, brands in spec.items():
        if len(brands) < 5:
            raise ValueError(f"{category}: SPEC §12 needs at least 5 brands")
        for brand, entry in brands.items():
            if isinstance(entry, list):
                entry = {"aliases": entry}
            aliases = list(entry["aliases"])
            if entry.get("match_name", True):
                aliases.insert(0, brand)
            for alias in aliases:
                cs = isinstance(alias, dict)
                text = alias["cs"] if cs else alias.lower()
                key = (category, brand, text, cs)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({
                    "category": category,
                    "brand": brand,
                    "alias": text,
                    "case_sensitive": "true" if cs else "false",
                    "pattern": alias_pattern(text, cs),
                })
    return rows


def render_csv(columns: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def seeds() -> dict[Path, str]:
    """Every generated seed and the content it should have."""
    return {
        INTENT_CSV: render_csv(INTENT_COLUMNS, intent_rule_rows(INTENT_YAML.read_bytes())),
        BRANDS_CSV: render_csv(BRAND_COLUMNS, brand_rows(BRANDS_YAML.read_bytes())),
    }


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale = []
    for path, content in seeds().items():
        current = path.read_text() if path.exists() else None
        if current == content:
            continue
        if check:
            stale.append(path.relative_to(ROOT))
        else:
            path.write_text(content)
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print("out of date (run `make seeds`):", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
