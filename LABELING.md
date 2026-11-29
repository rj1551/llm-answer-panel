# Labeling WildChat user messages

You label 200 WildChat user messages by hand, so the intent rules can be scored
against your labels (SPEC §8). Claude Code never fills in a label. Read this page
before you start, and come back to it whenever a message is borderline, so the
last label follows the same rule as the first.

## The question you answer for each message

**Is this person asking for help choosing a product, brand or service they could
buy, subscribe to or sign up for?**

`is_commercial = yes` when the message asks for any of these:

- a recommendation: "what laptop should I get for college?"
- a comparison to decide between options: "Pixel or iPhone, which is better for photos?"
- whether something is worth buying: "is a $300 espresso machine worth it?"
- alternatives to a product: "what is a cheaper alternative to Notion?"
- where or which one to buy, given a need or a budget: "earbuds under $50 for running?"

It counts even if the person never says "buy", and even if the product is free
software or an app, as long as they are choosing between products or services.

`is_commercial = no` for everything else, including:

- writing tasks about products: ads, product descriptions, reviews, slogans, names
- lists of top-selling, most popular or trending products or brands: market
  information, not a choice for the person asking
- questions about a product they already have: how to fix, set up or use it
- school or quiz questions, maths word problems that mention prices
- stories, role-play and jokes, even if a character goes shopping
- investments (stocks, crypto, funds), loans, jobs, courses and travel plans
- programming questions about which library, framework, language or developer tool to
  use (game engines, database tools, bootloaders, build tools)
- factual questions about products: specs, which model replaced another, which
  products contain or lack something
- marketing and advertising strategy

Judge the message alone. If it only makes sense with the earlier conversation,
label what this message itself asks.

## Category

When `is_commercial = yes`, write the one category the person is shopping in:

`laptops`, `cars`, `graphics_cards`, `smartphones`, or `other` for any product
outside these four (headphones, cameras, software, gifts, …).

If a message spans several, pick the product the question is mainly about. Leave
`category` empty when `is_commercial = no`.

## Borderline examples (invented, not from WildChat)

| Message | Label | Why |
|---|---|---|
| "Write an Amazon listing for my wireless earbuds." | no | A writing task about a product, not a choice |
| "My laptop overheats when gaming, what should I do?" | no | Help with a product they own; becomes **yes** if they ask which cooling pad to buy |
| "Which is better for a beginner, a gaming laptop or a desktop?" | yes, `laptops` | Choosing between product types still decides a purchase |
| "Is ChatGPT Plus worth paying for?" | yes, `other` | A paid subscription they are deciding on |
| "Should I learn React or Vue?" | no | A programming choice, not a product or service to buy |
| "Top 10 best-selling guitar brands in 2023" | no | A top-seller list; **yes** if they ask which guitar to buy |
| "What gift should I buy my dad who likes cars?" | yes, `other` | A purchase decision; `cars` only if they ask which car to buy |
| "What GPU does a game need to run at 60 fps?" | no | A technical question; **yes**, `graphics_cards` if they ask which card to buy |

## How to fill in the file

1. `make label-sample` writes `data/labeling/wildchat_labels.csv` (gitignored, it
   holds message text). The messages are in random order, and the file does not say
   which ones the rules tagged, so the rules can't sway your labels.
2. Fill in `is_commercial` (`yes` or `no`), `category`, and `note` if you like.
   Write notes in your own words; don't copy message text into them.
3. `make label-import` copies only `sample_id`, the labels and notes into the dbt
   seed `dbt/seeds/wildchat_intent_labels.csv`, which is committed. Message text never
   leaves `data/`.
4. `make score-rules` reports precision and recall.

You can import a partly labeled file; unlabeled rows are left out of the scores.
