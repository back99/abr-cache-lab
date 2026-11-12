# ABR cache lab. Main commands: make setup, make content, make run GRID=<file>, make analyze.
# The runner runs on the host (it drives Docker). FFmpeg, the viewers, the analyzer
# and the unit tests run inside the tools container, so the host needs only Python 3 + Docker.
PY      := .venv/bin/python
COMPOSE := docker compose
TOOLS   := $(COMPOSE) run --rm -T tools
GRID    ?= configs/t2_depth.yaml

.PHONY: setup build content content-small test test-integration smoke pilot run all analyze stop demo hitmiss

setup:                ## host venv (runner) + Docker images
	python3 -m venv .venv
	.venv/bin/pip install -q -r requirements-host.txt
	$(COMPOSE) --profile tools build

build:
	$(COMPOSE) --profile tools build

content:              ## M1: full content (about 22 GB)
	$(TOOLS) python -m abrlab.content --config configs/content.yaml

content-small:        ## small real content for a quick check (about 2 GB)
	$(TOOLS) python -m abrlab.content --config configs/content_small.yaml

test:                 ## unit tests C2, C3, C6, C7 (in the tools container)
	$(TOOLS) python -m pytest -q -m "not integration"

test-integration:     ## Docker tests C1, C4, C5 (from the host)
	PYTHONPATH=src $(PY) -m pytest -q -s -m integration tests/test_integration.py

smoke:                ## 2-minute end-to-end run on small content
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/smoke.yaml --content content_small --runs-dir runs_smoke
	$(TOOLS) python -m abrlab.analyze --runs runs_smoke --out results_smoke

pilot:                ## T1 done-check: one 10-minute run, 200 viewers, < 1% errors
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/pilot.yaml

run:                  ## make run GRID=configs/t2_depth.yaml  (runs already done are skipped)
	PYTHONPATH=src $(PY) -m abrlab.runner --grid $(GRID)

all:                  ## every grid, essential first (same order as the cut order, reversed)
	for g in t2_depth t3_seglen t4_cache t5_policy; do \
	  PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/$$g.yaml || exit 1; done

analyze:              ## M6: metrics, comparisons and figures from the raw logs
	$(TOOLS) python -m abrlab.analyze --runs runs --out results

demo:                 ## live demo (about 2 min): short run with progress, then its analysis
	rm -rf runs_demo results_demo
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/demo.yaml --runs-dir runs_demo
	$(TOOLS) python -m abrlab.analyze --runs runs_demo --out results_demo

hitmiss:              ## ask the edge for one segment twice: MISS, then HIT
	@curl -s -o /dev/null -D - http://127.0.0.1:8080/s4/clip29/l7/seg029.ts | grep -i x-cache
	@curl -s -o /dev/null -D - http://127.0.0.1:8080/s4/clip29/l7/seg029.ts | grep -i x-cache

stop:
	$(COMPOSE) down -t 1
