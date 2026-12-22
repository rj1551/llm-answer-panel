# LLM answer panel

**How much of a brand's "AI visibility" number is real, and how much is noise?**

Any metric like "the model mentions your brand in 40% of answers" has to deal with two
sources of noise. LLM answers are random, so asking the same question again gives a
different answer (**rerun noise**), and they are sensitive to wording, so the result
depends on which questions were asked (**wording noise**). This project measures both
directly, with a daily panel of real user questions sent to two LLM APIs with web search,
and works out how many distinct prompts and how many reruns a trustworthy number needs.

The stack: **Dagster + dbt + ClickHouse** on the laptop, an **AWS Lambda** collector in the
cloud, raw data in **Cloudflare R2**, and **WildChat-4.8M** as the source of real prompt
wording.

> Results describe specific models called through the official APIs with web search
> (OpenAI `gpt-6-luna`, Google `gemini-3.5-flash-lite`), **not** the ChatGPT or Gemini
> consumer apps, which add their own system prompts, memory and personalization.

## Status

| Part | State |
|---|---|
| Daily collector | Finished: 21 scheduled days, 2026-11-30 to 2026-12-20, 09:00 UTC; collection is off |
| Write-audit-publish, dbt models (staging to panel marts), CI | Built and tested |
| Panel analysis code (intervals, ρ, control charts, weekly check) | Built, tested and checked by simulation, on the real prompt rates too (`make coverage`) |
| WildChat finding | Done, below |
| Panel findings (ρ, prompts vs. reruns, control charts) | Done, below |

## Panel findings

21 days, 46 prompts × 2 answers a day per engine: 3,772 answers (Gemini 21 days, OpenAI 20;
[one day was lost](#problems-found-and-fixed)). Intervals are 95%.

**1. Which question was asked mostly matters more than chance, so reruns buy little.** ρ is the
share of a brand's mention-rate variance that comes from the prompt; the rest is rerun noise.

| Category | OpenAI ρ | Gemini ρ | Its 400–504 answers are worth |
|---|---|---|---|
| Laptops | 0.56 [0.33, 0.70] | 0.66 [0.49, 0.77] | 21 / 18 independent ones |
| Cars | 0.73 [0.57, 0.81] | 0.58 [0.46, 0.65] | 16 / 20 |
| Graphics cards | 0.46 [0.28, 0.61] | 0.61 [0.35, 0.84] | 21 / 16 |
| Smartphones | 0.54 [0.41, 0.60] | 0.60 [0.51, 0.65] | 22 / 20 |

The prompts are different real questions (the best laptop for Blender, a light and cheap 15.6"
one), not paraphrases of one, so ρ measures the choice of question, not wording alone.

**2. A trustworthy number needs hundreds of different questions.** For ±5 points on a 50%
brand: about 385 prompts asked once, or about 305 asked twice (at the median ρ, 0.59). With
12 prompts, even unlimited reruns stop at about ±22 points. The same 504 answers, split
differently:

![Half-width of the 95% interval against answers per prompt, for a fixed 504 answers: about 4 points at one answer per prompt, 19 to 24 points at this panel's 42](docs/charts/budget_tradeoff.png)

Two answers per prompt is still useful: it is the minimum that measures ρ at all.

**3. The wide intervals are the result.** Treating answers as independent gives OpenAI's
Lenovo rate as 44% [39, 48]. Allowing for only 12 prompts behind it, it is 44% [25, 64].
Neighbouring brands overlap almost completely.

![Mention rates of the top five brands per category and engine, with the plain Wilson interval and the much wider one adjusted for clustering by prompt](docs/charts/intervals.png)

On the same prompts, Gemini names more of the tracked brands per answer (4.0 against 2.1)
and has the higher rate for 48 of 51 brands. That is a description of these prompts: the
difference between engines wasn't tested.

**4. Nothing measurable moved in 21 days.** No brand-day common enough to test left
the plain control limits, and no week differed from the weeks before it. Laney's p′-chart, which rescales the limits to the
day-to-day spread actually observed, narrowed them here (median σ_z 0.56 for Gemini, 0.58 for
OpenAI), because the same prompts every day vary less than coin flips. It flagged 6 of 722
brand-days. Shuffling each prompt's days, which removes any real day effect, still gives 2.8
flags on average and 6 or more in 7% of panels, so these are weak evidence:

| Engine, brand | Day | That day | Days before | Days after |
|---|---|---|---|---|
| Gemini, Mazda | Nov 30 | 29% | – | 49% |
| OpenAI, Acer (laptops) | Nov 30 | 50% | – | 31% |
| Gemini, Motorola | Dec 9 | 33% | 50% | 44% |
| Gemini, Lenovo | Dec 10 | 58% | 71% | 70% |
| Gemini, Subaru | Dec 13 | 33% | 19% | 26% |
| Gemini, Dell | Dec 15 | 54% | 37% | 37% |

![Daily mention rates of Lenovo, ASUS and Apple laptops on both engines, inside their control limits except Lenovo on Gemini on December 10](docs/charts/control_laptops.png)

A steady daily number is therefore not a precise one: the same questions repeat the same
answers, and a different set of questions could land 20 points away.

## What to look at

| If you care about | Look at |
|---|---|
| **Reliable loads** | Write-audit-publish in [`orchestration/panel.py`](orchestration/panel.py): six blocking audit checks as Dagster asset checks, so a failed audit makes publishing impossible, and an atomic partition swap, so reloading a day is safe; [a break-a-file drill](#architecture) confirmed both |
| **Data quality and alerting** | Warn-level checks against earlier days (model or prompt set changed, answer length shifted from the 7-day median, citations vanished, daily cost, freshness); CloudWatch alarms in [`collector/template.yaml`](collector/template.yaml) for errors, an error rate over 10%, and a day with no run |
| **Statistics you can check** | [`analysis/panel_stats.py`](analysis/panel_stats.py): every interval, ρ estimate and control-chart rule is a pure function with unit tests, several of which re-run a simulation to show the method covers or flags at the rate it claims ([Problems found and fixed](#problems-found-and-fixed)) |
| **Tested transformations** | dbt tests on every model's grain, plus tests that flattening neither drops nor adds rows ([`dbt/tests/`](dbt/tests)); Python unit tests for the collector, loaders, classifier and scoring |
| **CI/CD** | [`.github/workflows/ci.yml`](.github/workflows/ci.yml): required on `main`; runs `dbt build` on synthetic fixtures in a ClickHouse service container, `cfn-lint`, `dagster definitions validate`. The Lambda is deployed from a SAM template, never from the console |
| **Cost control** | Budgets enforced in code and config, not by hand: the schedule's end date, retries off, a `max_calls` guard on the classifier, one search per answer ([Costs](#costs)) |
| **Operating it** | [Problems found and fixed](#problems-found-and-fixed); every design choice and its reason in [`DECISIONS.md`](DECISIONS.md) |
| **Real human–LLM data, handled carefully** | WildChat is loaded with only the personal fields the analysis needs, sampled per user, and no conversation text is published ([Data and credit](#data-and-credit)) |

## Architecture

```mermaid
flowchart TB
    subgraph aws["AWS us-east-2 · runs while the laptop is off"]
        sched["EventBridge Scheduler<br/>daily 09:00 UTC, end date set"] -->|"starts the run"| lambda["Lambda collector<br/>no VPC, retries off"]
        ssm[("Parameter Store<br/>API keys")] -.->|"keys"| lambda
        lambda <-->|"1 · prompts out, answers back"| apis["OpenAI Responses API + web_search<br/>Gemini API + Search grounding"]
        lambda -.->|"health metrics"| alarm["CloudWatch alarms → email<br/>errors, error rate > 10%, no run in 26 h"]
    end

    lambda -->|"2 · saves the answers: JSONL per engine, manifest last"| r2[("Cloudflare R2<br/>raw/panel/dt=YYYY-MM-DD/run=…<br/>immutable")]

    subgraph laptop["Laptop · whenever it is on"]
        sensor["Dagster sensor<br/>new manifests"] --> write["write<br/>staging.panel_responses"]
        write --> audit{"6 blocking<br/>audit checks"}
        audit -->|pass| publish["publish: REPLACE PARTITION<br/>raw.panel_responses"]
        audit -->|fail| stop["nothing published"]
        hf[("WildChat-4.8M parquet<br/>Hugging Face, pinned revision")] --> wc["Dagster asset<br/>raw.wildchat_conversations"]
        wc --> llm["LLM intent classifier<br/>raw.wildchat_intent_llm"]
        publish --> dbt["dbt: staging → intermediate → marts<br/>every dbt test is a Dagster asset check"]
        wc --> dbt
        llm --> dbt
        dbt --> analysis["analysis/ · Python<br/>adjusted intervals, ρ, n_eff,<br/>control charts, weekly check"]
    end

    r2 --> sensor
```

Solid arrows carry data; dotted ones carry keys or monitoring. The collector calls the APIs
first (1), holding the answers in memory, and only then saves them to R2 (2).

**Collection and processing are separate jobs.** Collection has to happen every day,
because an answer belongs to the day it was generated and a missed day can never be
backfilled, so it runs in the cloud. Processing can happen whenever the laptop is on: the
raw files wait in R2, and the Dagster sensor catches up on any days it missed.

**Write-audit-publish.** Each `(run_date, engine)` is loaded into a staging table and
audited: schema, exact row count against the run's manifest, no duplicate calls, exactly
one `run_id`, error rate ≤ 10%, no empty `ok` answers. Only if every blocking check passes
does `ALTER TABLE … REPLACE PARTITION` swap that engine's day into the published table in
one atomic step. Readers see the old day or the new one, never a mix, and reloading a day
replaces it instead of duplicating it. Failed API calls are written as error rows, never
dropped, so the row count can be exact and a failed call can't count as "brand not
mentioned".

**Tested on purpose.** A drill broke a local copy of one engine's day (2026-11-27, OpenAI,
144 calls) two ways, never the immutable file in R2:

| Break | What stopped it | Published? |
|---|---|---|
| One line duplicated | Staged, then two blocking checks failed: `no_duplicate_calls` (145 rows, 144 distinct calls) and `row_count_exact` (145 vs. 144) | No: the publish step never ran |
| One line cut off | The write step itself: `line 3: not JSON`, so the audit never started | No |

Through both runs the published table kept the same `run_id` and `loaded_at`, so readers
never saw the broken data. Reloading the real day from R2 then restored staging
(`make panel-drill-copy`, `make panel-load`).

## Why Lambda and R2

| Choice | Why | Rejected |
|---|---|---|
| **Lambda + EventBridge Scheduler** | Runs with the laptop off, inside AWS's permanent free limits. The schedule carries an end date, so collection stops by itself at the budget, and retries are off, so one bad day can't become three paid runs | **GitHub Actions cron:** scheduled workflows can be delayed or skipped under load and are disabled after 60 days without activity, too risky when a missed day is lost for good. **Laptop cron:** misses days |
| **No VPC** | The function only calls public APIs | A VPC would need a NAT gateway, about $30+ a month, for nothing |
| **Cloudflare R2** | Free under 10 GB permanently, **no egress fees** for the daily download to the laptop, and it speaks the S3 API | **S3:** free credits run out and downloads are billed. Switching is a config change: the endpoint and bucket come from `.env` |
| **Parameter Store (SecureString)** | Free standard tier, encrypted; the role can decrypt only through SSM (`kms:ViaService`) | **Secrets Manager:** $0.40 per secret a month for rotation this project doesn't need |
| **Raw files immutable** | Each run writes new dated files under its own `run_id`; the manifest is written last, so a half-written run is never loaded | Overwriting a day would destroy the evidence an audit failure needs |

## ClickHouse ordering keys

A MergeTree table is stored sorted by its `ORDER BY` key, which is also its sparse primary
index, and split into parts by `PARTITION BY`. The choices:

| Table | `PARTITION BY` | `ORDER BY` | Why |
|---|---|---|---|
| `raw.panel_responses` (and `staging.`) | `(run_date, engine)` | `(category, prompt_id, run_id, sample_idx)` | The partition is the unit of publishing: one engine's day is swapped atomically, so a Gemini outage never blocks OpenAI's data. `run_date` and `engine` are constant inside a partition, so repeating them in the sort key would add nothing; the marts group by category and prompt. Staging and raw share the exact structure, which `REPLACE PARTITION` requires |
| `raw.wildchat_conversations` | `source_file` | `(timestamp, conversation_id)` | One partition per parquet file makes the 15 GB load resumable and each file reloadable on its own. Time first, because the analysis window is a time filter |
| `raw.wildchat_intent_llm` | none | `(classifier_version, conversation_id, turn_index, classified_at)` | Append-only, one row per attempt. Every read filters to one classifier version and takes each message's latest judgment |
| `stg_wildchat__turns` (dbt) | none | `(conversation_id, turn_index)` | The model's grain. Joins from tagged messages to their text and to the next message (the reply) are lookups on this key |
| `stg_panel__responses` (dbt) | none | `(run_date, engine, category, prompt_id, run_id, sample_idx)` | Daily series per engine and category are the panel's main reads |

**At larger scale:** day × engine partitions are fine here (41 over the panel). Over years
you'd partition by month and swap at a finer level, because thousands of small partitions
slow merges. And every dbt model here is a full-refresh table (about 3,800 panel rows
rebuild in under a second). A typical "new rows only" incremental model would silently keep
the old version of a republished day, so at scale the right tool is
`incremental_strategy='insert_overwrite'` by partition.

## WildChat finding

WildChat is a public chatbot that gave free access to OpenAI models through the API. The
analysis uses English user messages from **April 2023 to August 2024** (after that, traffic
looks scripted), at most **5 messages per user** (`hashed_ip`), so one heavy user can't
dominate: 347,889 messages from 127,982 users. These answers came from 2023–24 models
(about two-thirds GPT-3.5) **without web search**, so they are a separate finding and are
never compared with the panel's rates.

**1. About 1 in 100 messages is a product-buying question, and that estimate is very
uncertain.** Against 200 hand-labeled messages (stratified, weighted by stratum size), the
commercial share is **1.1%, 95% interval 0.2% – 4.8%**. The interval is wide because the
untagged stratum (346,969 messages) held one commercial message among its 100 labels.

The pipeline's detector (a keyword prefilter, then an LLM classifier) has **precision 0.875
[0.75, 0.95]** but **recall only 0.08 [0.02, 0.43]**: it finds 415 messages, a small, precise
slice of the true total. The unweighted recall on the same 200 labels would read **0.875**,
because a 50/50 sample over-represents the messages the rules already flag. That gap is why
every share in this project carries its denominator.

**2. Which brands the answers name** (replies to commercial questions in each category;
mention rate with a 95% Wilson interval):

| Category | Replies (users) | Most-mentioned brands |
|---|---|---|
| Laptops | 31 (23) | Dell 52% [35, 68] · ASUS 48% [32, 65] · HP 48% [32, 65] · Lenovo 39% [24, 56] |
| Cars | 32 (29) | Toyota 44% [28, 61] · Ford 31% [18, 49] · Honda 31% [18, 49] · Chevrolet 28% [16, 45] |
| Smartphones | 26 (21) | Samsung 42% [26, 61] · Xiaomi 38% [22, 57] · Apple 27% [14, 46] · Google and Motorola 23% [11, 42] |
| Graphics cards | 9 (9) | NVIDIA 89% [56, 98] · AMD 56% [27, 81] |

**Who asks shapes which brands get named.** "English" doesn't mean "American": WildChat's
users came from all over the world. Of the 26 smartphone replies, **15 answer users in India**
(10 people), and 8 of the 10 replies naming Xiaomi are among them; India is 6% of all the
English messages but 58% of the smartphone buying questions. Half the car replies answer
US users, which is where Ford and Chevrolet come from. So each category's ranking describes
the mix of people who asked, as much as the model, which is why the panel's estimand is
defined over the questions real people ask.

With 9 to 32 replies per category the intervals overlap heavily: the order inside a
category is mostly not significant, which is the panel's whole point in miniature.
Replies from one user aren't independent, so these intervals are slightly too narrow. Full
table: `analytics.fct_wildchat_brand_share` (`make build`); scores: `make score-llm`.

## Costs

| Item | Cost |
|---|---|
| OpenAI, 92 calls a day with web search | **$22.46 billed**, test runs included: about $0.98 a day, and nothing on the lost day. The estimate from the price table was $22.07; hard limit $40 on a dedicated project |
| Gemini, 92 calls a day with grounding | **$4.93 billed**, test runs included: about $0.20 a day, all tokens (estimate: $4.90). The 4,101 searches stayed inside the 5,000 free each month; `est_cost_usd` prices them at list price, so it reads $62; spend cap $20 |
| WildChat intent classifier, one full run | $0.21 for 3,187 calls |
| Lambda, Scheduler, Parameter Store, CloudWatch, R2 | $0 (permanent free limits; R2 under 10 GB with no egress fees) |

What kept it there:

- **Classify only what can be commercial.** A keyword prefilter sends 3,187 of 1.18M messages
  (0.3%) to the LLM: $0.21 instead of about $78 at the same cost per call, with a measured precision of 0.875.
- **One search per answer.** Uncapped, 8 of 10 test answers searched twice;
  `max_tool_calls: 1` roughly halved the projected OpenAI cost.
- **No paid retries.** Scheduler and Lambda retries are off, so a failed day can't become
  three paid runs; failed calls become error rows, and reruns are manual and per engine.
- **No VPC.** A NAT gateway alone would cost more per month than the whole panel.
- **Guards in code.** The schedule ends on a fixed date, and any classifier run above
  `max_calls` refuses to start until the limit is raised on purpose.

## Problems found and fixed

- **ClickHouse ran out of memory** flattening 4.7M messages (limit 6.7 GB on the laptop).
  Fewer threads and smaller blocks for that one model: peak 1.6 GB, about 4 minutes.
- **A filter push-down made a query explode:** ClickHouse ran 400 brand regexes on every
  message before the join narrowed them to a few hundred. Turning push-down off for that
  model fixed it, with the reason in a comment beside the setting.
- **Downloads failed** on 2 of the first 13 WildChat files (a DNS error, a cut-off file).
  Downloads now go to a `.part` file, are checked against a pinned SHA-256, and retry
  with backoff, so a broken file can never be loaded.
- **The data changed character in September 2024:** 8× the volume, 94–97% one-message
  conversations, one IP per conversation on spike days. A per-user cap can't remove that,
  so the analysis window ends in August 2024.
- **A deploy rolled back** because Scheduler rejected the end-date format. The template now
  validates the format, and `make deploy` refuses to enable the schedule without an end date.
- **Automatic loads crashed on the laptop** for one engine on three days: two audit-check
  steps died without a log, so nothing was published (the audit did its job). Dagster's
  default executor starts a process per step, and both engines' runs start together; the
  tests and the manual reload both run in one process, so only sensor runs failed. The
  92-row job now runs in one process, verified by launching both engines at once.
- **The bootstrap counted rerun noise twice.** The planned cluster bootstrap resampled
  prompts, then days inside each prompt. A unit test with no clustering at all gave a
  design effect of 1.66 instead of 1: a prompt's day-to-day wobble is already in its total.
  It now resamples prompts only, and shocks shared by every prompt on one day are left to
  the control charts.
- **A simulation audit of the statistics** found three more problems before any finding
  was reported:
  - With 10–12 prompts, the bootstrap's "95%" intervals covered 86–92% of the time and
    collapsed to a point when every answer agreed. Wilson on the effective sample size
    with a t quantile covers 93–97% and is now the headline interval.
  - Brands mentioned in only a few answers a day were flagged as "changes" on 2–5% of days
    with nothing changing, against 0.27%. The daily charts now flag only brand-days with at
    least 5 mentions and 5 non-mentions, and a weekly exact test covers the rest.
  - The design said Laney widens the control limits because prompts differ. For a fixed
    prompt set it usually narrows them (σ_z 0.6–0.9 in simulation): the same prompts every
    day vary less than coin flips. Laney rescales to the observed spread either way.

  Each problem now has a unit test that re-runs the simulation, so none can come back.
- **One OpenAI day was lost** (2026-12-08): the prepaid credit ran out, so all 92 calls
  failed. The error alarm sent its email and the error-rate audit kept the day unpublished.
  It is a gap in the charts, not a 0% day, and a unit test holds that. A hard limit doesn't
  help when the balance behind it is empty.
- **Turning the collector off failed.** The final deploy rolled back, because it reused the
  schedule's end date, and Scheduler rejects any update to a schedule whose end date has
  passed, even one that disables it. The deploy now passes a future date with collection off.

## Limits

- **API models, not apps.** Consumer apps add system prompts, memory and personalization;
  nothing here measures them.
- **One model version, no snapshot.** `gpt-6-luna` has no dated snapshot, so OpenAI could
  change it mid-panel. `model_returned` is recorded on every row and never changed, but an
  update under the same name wouldn't show there.
- **Search isn't forced.** 8% of Gemini's answers and 7% of OpenAI's carry no citation, so
  they probably come from model memory. Laptops have the most: 21% [7, 50] on Gemini and
  17% [4, 50] on OpenAI. A daily check tracks the share.
- **Small panel.** 46 prompts × 2 samples × 21 days. 2 samples is the minimum that measures
  rerun noise; graphics cards has 10 prompts, because only 10 of its candidates were real,
  brand-free questions.
- **Few prompts per category.** 10–12 prompts carry the information, so intervals are
  adjusted for clustering and use a t quantile (DECISIONS #216). Simulated on the panel's own
  prompt rates, these "95%" intervals cover a median of 96% for brands mentioned in 20–80%
  of answers, but 91% for those at 5–20%, and as little as 76–79% for some near 0% or 100%
  (Gemini's 94% for AMD is one), where a few unusual prompts decide the rate. Plain Wilson
  covers about 30–58% (#234).
  Brands mentioned in fewer than about 5 answers a day, or in all but 5, aren't flagged on
  the daily control charts (#217); a weekly exact test watches them instead, so a shift
  shows up days late rather than never (#224). The prompts-vs-reruns trade-off assumes more
  real questions exist (WildChat had only 10 usable graphics-card ones).
- **The prompts are WildChat questions from 2023–24**, chosen at random from automatic
  filters and read by hand only to reject (with a logged reason). They are real wording, but
  from one chatbot's English-speaking users, not a sample of all shoppers.
- **Simple brand matcher.** Case-insensitive whole-word match on a brand or its aliases.
  It's transparent but blunt: "Apple" the fruit would count, and "Mac" without "MacBook"
  doesn't count as Apple (a bare "mac" would also match "MAC address"). A mention isn't a
  recommendation: "MacBook-like build quality" said of another laptop counts for Apple
  (1 of 565 brand mentions on the first panel day). Brand names that are ordinary words
  (On, Nothing, Framework) only match multiword aliases.
- **WildChat's askers aren't a fixed market.** The country mix differs by category (India
  dominates smartphones, the US cars), so its brand rankings can't be read as one market's.
  The panel's prompts come from the same pool: 6 of the 46 name a market outside the US
  (2 India, 3 with euro budgets, 1 UK), while the panel's web search is set to the US. They
  stay, as real questions. Without them, Apple's smartphone rate rises 15 points on OpenAI
  and 18 on Gemini; no brand in the other categories moves more than 6.
- **Some prompts are pinned to their year.** 3 of the 46 ask for the best laptop or phone
  "in 2023" or "in 2024 this year", and the answers mostly stay in that year, even with web
  search. They stay too. Without them, no brand's rate moves more than 10 points.
- **The WildChat finding is small and old:** 9–32 replies per category, from models without
  web search. The classifier's instructions were clarified while looking at the same labels
  it is scored on, so its true precision is probably a little lower than 0.875.
- **Costs in the data are estimates** from a price table in the code. Over the whole project
  they came within 2% of the providers' dashboards, once Gemini's free searches are left out.

## Running it

Needs Docker, Python 3.12 and `make`.

```bash
make install        # venv with pinned dbt, Dagster, ClickHouse client
make up             # ClickHouse (localhost:8123) + Dagster UI on :3000
make load-wildchat  # one-time: 86 parquet files, about 15 GB, no API calls
make build          # every dbt model and test (WildChat turns take about 4 minutes)
make test           # Python unit tests; make validate for the offline checks
make panel-refresh  # rebuild the panel marts, then the analysis
                    # (tables, summary.md and charts in data/analysis/)
make coverage       # simulate interval coverage and chance flags on the panel's own rates
```

Create a `.env` with these keys (names only; never commit values): `CLICKHOUSE_HOST`,
`CLICKHOUSE_PORT`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` (all optional, defaults match
`docker-compose.yml`), `R2_ENDPOINT_URL`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY` (Dagster reads the panel files), `ALERT_EMAIL` (`make deploy`) and
`OPENAI_API_KEY` (the WildChat classifier). The Lambda reads its API keys from Parameter
Store, never from `.env`. Deploying the collector: `make deploy` (SAM, us-east-2); it stays
disabled unless you pass `COLLECTION_ENABLED=true` with an end date.

CI runs on every pull request, and `main` requires it: `ruff`, `pytest`, `cfn-lint` on the SAM
template, `dagster definitions validate`, the brand-list sync check, and `dbt build` on
synthetic fixtures in a ClickHouse service container.

## Repository

```
collector/      Lambda handler, engines, prompts.yaml, brands.yaml, SAM template, tests
orchestration/  Dagster: WildChat load, intent classifier, panel write-audit-publish, sensor
dbt/            models (staging, intermediate, marts), seeds, tests, fixtures/ci
analysis/       intent-rule scoring; panel statistics and report (make analysis)
docs/charts/    the charts in this README, copied from make analysis
scripts/        seed generation, labeling, prompt draw, CI fixture loader
SPEC.md         the design and its reasoning;  DECISIONS.md  every choice, with why
LABELING.md     the hand-labeling guide;       PLAN.md       the build sessions
```

## Data and credit

WildChat-4.8M by the Allen Institute for AI ([`allenai/WildChat-4.8M`](https://huggingface.co/datasets/allenai/WildChat-4.8M)),
licensed **ODC-BY**. This repo publishes aggregate figures only and never conversation
text, with one stated exception: the 46 panel prompts in `collector/src/prompts.yaml` are
short product questions taken verbatim from WildChat (ODC-BY allows redistribution with
attribution), each with its source ids. The hand labels and the prompt-draw log in
`dbt/seeds/` hold ids and decisions only.

Panel answers are collected through the official APIs only. Gemini runs on the paid tier,
which doesn't use prompts or answers to improve Google's products; OpenAI requests set
`store: false`.
