.PHONY: install up dagster down dbt-debug build test test-live lint validate load-wildchat \
	analysis coverage panel-refresh seeds seeds-check label-sample label-import score-rules \
	classify-labels score-llm prompts-draw prompts-build panel-load panel-drill-copy collector-build collector-lint deploy invoke \
	ci-fixtures ci-build

VENV := .venv
BIN := $(VENV)/bin
# dotenv loads .env into the environment of each command. Absolute paths, because the
# dbt targets cd into dbt/ first; skipped when there is no .env (e.g. CI).
ENV := $(if $(wildcard .env),$(CURDIR)/$(BIN)/dotenv -f $(CURDIR)/.env run --no-override --,)
DBT := cd dbt && $(ENV) $(CURDIR)/$(BIN)/dbt
export DAGSTER_HOME := $(CURDIR)/.dagster_home

install:
	python3 -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev,analysis]"

# One command: start ClickHouse, wait until it is healthy, then run Dagster (UI on :3000).
up:
	docker compose up -d --wait
	$(MAKE) dagster

dagster:
	mkdir -p $(DAGSTER_HOME)
	$(ENV) $(BIN)/dagster dev -m orchestration.definitions

down:
	docker compose down

dbt-debug:
	$(DBT) debug --profiles-dir .

# Build every dbt model and run its tests (WildChat turns take about 4 minutes).
build:
	$(DBT) build --profiles-dir .

test:
	$(BIN)/pytest -q

test-live:
	CLICKHOUSE_LIVE=1 $(ENV) $(BIN)/pytest -q

lint:
	$(BIN)/ruff check .

# Download and load all 86 WildChat files (about 15 GB, no API calls), one Dagster run per
# file. Verified downloads are reused, and each file replaces only its own partition.
load-wildchat:
	for f in $$($(BIN)/python -c 'from orchestration.wildchat import FILES; print(*sorted(FILES))'); do \
	  $(ENV) $(BIN)/dagster asset materialize -m orchestration.definitions \
	    --select raw/wildchat_conversations --partition $$f || exit 1; \
	done

# brands.csv and wildchat_intent_rules.csv are generated from collector/brands.yaml and
# dbt/rules/intent_rules.yaml; seeds-check fails if either is stale (SPEC §6).
seeds:
	$(BIN)/python scripts/build_seeds.py

seeds-check:
	$(BIN)/python scripts/build_seeds.py --check

# Hand-labeling (LABELING.md). label-sample freezes the 200-message sample once and
# writes data/labeling/wildchat_labels.csv; you fill in the labels, never Claude Code.
label-sample:
	$(BIN)/python scripts/labels.py draw

label-import:
	$(BIN)/python scripts/labels.py import
	$(DBT) build --profiles-dir . --select wildchat_label_sample wildchat_intent_labels int_wildchat__labeled_turns

score-rules:
	$(ENV) $(BIN)/python analysis/score_intent_rules.py

# LLM classifier (SPEC §8): classify only the hand-labeled candidates (~100 calls, cents),
# then score prefilter + LLM like the rules. The full run (~3,200 calls) is a deliberate
# Dagster launch with scope "all" and max_calls raised, after you approve it.
classify-labels:
	$(ENV) $(BIN)/dagster asset materialize -m orchestration.definitions \
	  --select raw/wildchat_intent_llm --config-json '{"ops": {"raw__wildchat_intent_llm": {"config": {"scope": "label_sample", "max_calls": 200}}}}'

score-llm:
	$(ENV) $(BIN)/python analysis/score_intent_rules.py --system llm

# Panel prompts (SPEC §8.5): draw writes data/prompts/prompt_draw.csv, every candidate in a
# fixed random order; you mark keep/reject from the top of each category until 12 keeps,
# then build writes collector/src/prompts.yaml and the panel_prompt_draw seed.
prompts-draw:
	$(BIN)/python scripts/panel_prompts.py draw

prompts-build:
	$(BIN)/python scripts/panel_prompts.py build
	$(DBT) seed --profiles-dir . --select panel_prompt_draw

# Panel write-audit-publish by hand (the sensor does this on its own): one engine's day,
# e.g. make panel-load DATE=2026-11-27 ENGINE=openai. For the break-a-file drill, copy a
# day to data/panel_drill/, break a file there, and load it from that folder:
#   make panel-drill-copy DATE=2026-11-27
#   PANEL_LOCAL_DIR=data/panel_drill make panel-load DATE=2026-11-27 ENGINE=openai
panel-load:
	$(ENV) $(BIN)/python -W ignore scripts/panel_ops.py load $(DATE) $(ENGINE)

panel-drill-copy:
	$(ENV) $(BIN)/python scripts/panel_ops.py copy $(DATE)

# Panel analysis (SPEC §1, PLAN session 10): tables and charts from the marts into
# data/analysis/ (gitignored). Rebuild the panel models first so new days are in.
analysis:
	$(ENV) $(BIN)/python analysis/panel_report.py

# After day 21: does the headline interval cover on the real prompt rates, and are the flagged
# days more than chance (DECISIONS #234, #235)? Reads the marts only.
coverage:
	$(ENV) $(BIN)/python analysis/coverage_check.py

# The routine during the panel: rebuild the panel models on the newly published days, then
# the analysis. Run after `make up` has let the sensor load them (PLAN operations).
panel-refresh:
	$(DBT) build --profiles-dir . --select stg_panel__responses+
	$(MAKE) analysis

# Offline checks that need neither Docker nor a database.
validate: seeds-check
	docker compose config --quiet
	mkdir -p $(DAGSTER_HOME)
	$(ENV) $(BIN)/dagster definitions validate -m orchestration.definitions
	$(DBT) parse --profiles-dir .

# CI (SPEC §10): load the synthetic fixtures into an EMPTY ClickHouse (the script refuses
# a database that already holds raw rows), then build every model and test on them.
# Locally, point it at a throwaway server, e.g. CLICKHOUSE_PORT=18123.
ci-fixtures:
	$(BIN)/python -W ignore scripts/ci_fixtures.py

ci-build:
	$(DBT) deps --profiles-dir .
	$(DBT) build --profiles-dir . --vars '{ci_fixtures: true}'

# --- Collector (AWS, us-east-2) ---------------------------------------------------------
# sam build needs a python3.12 with pip on PATH; the venv provides one.
SAM := PATH="$(CURDIR)/$(BIN):$$PATH" sam
# The schedule stays DISABLED unless you pass COLLECTION_ENABLED=true (after session 6),
# and every later deploy must pass it again, or the schedule turns back off.
COLLECTION_ENABLED ?= false
SCHEDULE_END_DATE ?=

collector-build:
	cd collector && $(SAM) build

collector-lint:
	$(BIN)/cfn-lint collector/template.yaml

deploy: collector-lint collector-build
	@if [ "$(COLLECTION_ENABLED)" = true ] && [ -z "$(SCHEDULE_END_DATE)" ]; then \
	  echo "COLLECTION_ENABLED=true needs SCHEDULE_END_DATE (e.g. 2026-12-20T10:00:00.000Z)"; exit 1; fi
	cd collector && $(ENV) sh -c 'test -n "$$ALERT_EMAIL" || { echo "Add ALERT_EMAIL to .env first"; exit 1; }; $(SAM) deploy --parameter-overrides \
	  R2EndpointUrl="$$R2_ENDPOINT_URL" R2Bucket="$$R2_BUCKET" AlertEmail="$$ALERT_EMAIL" \
	  CollectionEnabled=$(COLLECTION_ENABLED) $(if $(SCHEDULE_END_DATE),ScheduleEndDate=$(SCHEDULE_END_DATE),)'

# One manual run, about 288 paid calls. Synchronous, with CLI retries off: a client-side
# timeout retry would start a second paid run.
invoke:
	AWS_MAX_ATTEMPTS=1 aws lambda invoke --function-name llm-panel-collector --region us-east-2 \
	  --cli-read-timeout 960 --payload '$(or $(PAYLOAD),{})' --cli-binary-format raw-in-base64-out \
	  /dev/stdout
