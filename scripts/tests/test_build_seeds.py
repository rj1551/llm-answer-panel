import re

import pytest
import yaml

from build_seeds import (
    BRANDS_YAML,
    INTENT_YAML,
    alias_pattern,
    brand_rows,
    intent_rule_rows,
    main,
)


def test_generated_seeds_are_up_to_date():
    """The CI sync check (SPEC §6): run `make seeds` after editing a YAML source."""
    assert main(["--check"]) == 0


@pytest.mark.parametrize(
    ("alias", "cs", "text", "hit"),
    [
        ("hp", False, "The HP Spectre is light.", True),
        ("hp", False, "Chapter 3 is long.", False),
        ("iphone", False, "Most iPhones last years.", True),
        ("iphone", False, "Apple's iPhone's camera", True),
        ("monday.com", False, "Try Monday.com, or Asana.", True),
        ("mr. coffee", False, "A Mr.  Coffee maker", True),
        ("new balance", False, "New Balance makes wide shoes", True),
        ("Ninja", True, "The Ninja Specialty brews well", True),
        ("Ninja", True, "a ninja-level barista", False),
        ("on running", False, "On Running Cloudmonster", True),
        ("sony", False, "sonya's headphones", False),
    ],
)
def test_alias_pattern_is_a_whole_word_match(alias, cs, text, hit):
    assert bool(re.search(alias_pattern(alias, cs), text)) is hit


def test_ordinary_word_brands_never_match_case_insensitively():
    """SPEC §12: "on" or "nothing" would match almost every answer."""
    ordinary = {"on", "nothing", "boat", "framework", "copper", "arm", "ninja", "notion",
                "meta", "perplexity", "warp", "beats", "omen", "latitude", "deco", "archer"}
    rows = brand_rows(BRANDS_YAML.read_bytes())
    loose = {r["alias"] for r in rows if r["case_sensitive"] == "false"}
    assert not loose & ordinary


def test_every_category_has_brands_and_an_intent_keyword_rule():
    brands = yaml.safe_load(BRANDS_YAML.read_bytes())
    rules = intent_rule_rows(INTENT_YAML.read_bytes())
    categories = {r["category"] for r in rules if r["rule_type"] == "category"}
    assert set(brands) == categories
    assert all(len(b) >= 5 for b in brands.values())


def test_lookarounds_are_refused():
    source = b"nouns: [x]\nintent: {a: '(?=x)'}\nexclude: {}\ncategories: {}\n"
    with pytest.raises(ValueError, match="RE2"):
        intent_rule_rows(source)


# The SQL model decides; this mirror of it documents what the rules catch and miss.
RULES = intent_rule_rows(INTENT_YAML.read_bytes())
MAX_WORDS = 60


def tag(text: str) -> tuple[bool, list[str]]:
    lower = text.lower()
    hits = {t: [r for r in RULES if r["rule_type"] == t and re.search(r["pattern"], lower)]
            for t in ["intent", "exclude", "category"]}
    commercial = (len(text.split()) <= MAX_WORDS and bool(hits["intent"])
                  and not hits["exclude"])
    return commercial, [r["category"] for r in hits["category"]] if commercial else []


@pytest.mark.parametrize(
    ("text", "commercial", "categories"),
    [
        ("What laptop should I buy for college?", True, ["laptops"]),
        ("suggest me best earbuds for calling under 1000rs", True, []),  # not a panel category
        ("Which GPU do you recommend for 1440p gaming?", True, ["graphics_cards"]),
        ("Pixel 8 or iPhone 15, which is better for photos?", True, ["smartphones"]),
        ("What is the most reliable used car under $15,000?", True, ["cars"]),
        ("What is the best software for editing video", True, []),
        ("Write an Amazon listing for my wireless earbuds, the best for running.", False, []),
        ("Suggest a brand name for my running shoe company", False, []),
        ("Should I buy bitcoin now?", False, []),
        ("My laptop overheats when gaming, what should I do?", False, []),
        ("Which of the following is the best laptop for a student? a) b) c)", False, []),
        ("best laptop for students " + "word " * 60, False, []),  # too long
    ],
)
def test_intent_rules_on_examples(text, commercial, categories):
    assert tag(text) == (commercial, categories)
