# Blast radius reviewer. Run from .github/bandwidth-reviewer/. `make help` lists targets.
# Each target wraps one CLI command; see `uv run python -m blast_radius <command> --help`.

PY := uv run python -m blast_radius
FIXTURE ?= rounding
REV ?= HEAD
SET ?= fixtures
ARMS ?= 3
RUNS ?= 1

FLAGS :=
ifeq ($(LLM),0)
FLAGS += --no-llm
endif
ifdef MODEL
FLAGS += --model $(MODEL)
endif
ifeq ($(BEDROCK),fake)
FLAGS += --fake-bedrock $(FIXTURE)
endif
ifdef CONFIG
FLAGS += --config $(CONFIG)
endif
ifeq ($(RECORD),1)
FLAGS += --record tests/transcripts/$(FIXTURE).json
endif

.PHONY: help setup doctor fixtures test lint index query run eval feedback

help:
	@echo "make setup                     install deps + grammars (checks git, uv)"
	@echo "make doctor                    check tools, grammars, AWS credentials and Bedrock model access"
	@echo "make fixtures                  fetch the fixture/* branches from origin"
	@echo "make test                      unit + fixture tests (no AWS needed)"
	@echo "make lint                      ruff check"
	@echo "make run FIXTURE=rounding      print the review for main..fixture/rounding (never posts)"
	@echo "    LLM=0                      rules + impact summary only"
	@echo "    BEDROCK=fake               replay tests/transcripts/<FIXTURE>.json instead of Bedrock"
	@echo "    MODEL=<id>  CONFIG=<path>  RECORD=1"
	@echo "make query CALLERS=segment_count   callers up to 3 levels"
	@echo "make index REV=HEAD            build graph.sqlite and print counts"
	@echo "make eval                      fixtures, blast radius arm, 1 run (LLM=0 for rules only)"
	@echo "    SET=fixtures|replay|all  ARMS=1,2,3  RUNS=3  YES=1"
	@echo "make feedback PR=12            collect 👍/👎 on a PR's findings"

setup:
	@command -v git >/dev/null || (echo "git is missing: install it first" && exit 1)
	@command -v uv >/dev/null || (echo "uv is missing: curl -LsSf https://astral.sh/uv/install.sh | sh" && exit 1)
	uv sync --group dev
	$(PY) grammars

doctor:
	$(PY) doctor $(if $(MODEL),--model $(MODEL),)

fixtures:
	git fetch --no-tags origin '+refs/heads/fixture/*:refs/remotes/origin/fixture/*' '+refs/heads/main:refs/remotes/origin/main'
	@git branch -r | grep fixture/ | sed 's/^/  /'

test:
	uv run --group dev pytest -q

lint:
	uv run --group dev ruff check blast_radius tests eval

index:
	$(PY) index --rev $(REV)

query:
	$(PY) query callers $(CALLERS)

run:
	$(PY) run --base main --head fixture/$(FIXTURE) $(FLAGS)

eval:
	$(PY) eval --set $(SET) --arms $(ARMS) --runs $(RUNS) $(if $(filter 0,$(LLM)),--no-llm,) $(if $(MODEL),--model $(MODEL),) $(if $(YES),--yes,)

feedback:
	$(PY) feedback --pr $(PR)
