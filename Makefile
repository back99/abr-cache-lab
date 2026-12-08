# ABR cache lab 명령 모음. 주요 명령: make setup, make content, make run GRID=<파일>, make analyze
# 실행기(runner)는 맥에서 직접 돌고 Docker를 조종한다.
# FFmpeg, 시청자, 분석기, 단위 테스트는 tools 컨테이너 안에서 돈다. 그래서 맥에는 Python 3과 Docker만 있으면 된다.
PY      := .venv/bin/python
COMPOSE := docker compose
TOOLS   := $(COMPOSE) run --rm -T tools
GRID    ?= configs/t2_depth.yaml

.PHONY: setup build content content-small test test-integration smoke pilot run all analyze figures stop demo hitmiss

setup:                ## 맥용 Python 환경(.venv) + Docker 이미지 3개 만들기
	python3 -m venv .venv
	.venv/bin/pip install -q -r requirements-host.txt
	$(COMPOSE) --profile tools build

build:                ## Docker 이미지 다시 만들기
	$(COMPOSE) --profile tools build

content:              ## M1: 실험용 영상 만들기 (약 22GB, 30분)
	$(TOOLS) python -m abrlab.content --config configs/content.yaml

content-small:        ## 빠른 확인용 작은 영상 (약 2GB)
	$(TOOLS) python -m abrlab.content --config configs/content_small.yaml

test:                 ## 단위 테스트 C2, C3, C6, C7 (컨테이너 안, 5초)
	$(TOOLS) python -m pytest -q -m "not integration"

test-integration:     ## Docker 테스트 C1, C4, C5 (약 1.5분)
	PYTHONPATH=src $(PY) -m pytest -q -s -m integration tests/test_integration.py

smoke:                ## 작은 영상으로 2분짜리 전체 확인
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/smoke.yaml --content content_small --runs-dir runs_smoke
	$(TOOLS) python -m abrlab.analyze --runs runs_smoke --out results_smoke

pilot:                ## T1 완료 확인: 시청자 200명, 10분 1번, 오류 1% 미만
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/pilot.yaml

run:                  ## 실험 돌리기. 예: make run GRID=configs/t2_depth.yaml (끝난 실행은 건너뜀)
	PYTHONPATH=src $(PY) -m abrlab.runner --grid $(GRID)

all:                  ## 모든 실험 (필수인 T2, T3부터)
	for g in t2_depth t3_seglen t4_cache t5_policy; do \
	  PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/$$g.yaml || exit 1; done

analyze:              ## M6: 로그로 지표, 비교, 그림 F1~F4 만들기 → results/
	$(TOOLS) python -m abrlab.analyze --runs runs --out results

figures:              ## 저장소의 results/metrics.csv로 비교, summary.md, 그림 F1, F3, F4 다시 만들기 (runs/ 없이, 약 10초) → results_check/
	$(TOOLS) python -m abrlab.analyze --from-metrics results/metrics.csv --out results_check

demo:                 ## 발표 시연 (약 2분): 시청자 50명, 10초마다 진행 표시, 끝나면 분석
	rm -rf runs_demo results_demo
	PYTHONPATH=src $(PY) -m abrlab.runner --grid configs/demo.yaml --runs-dir runs_demo
	$(TOOLS) python -m abrlab.analyze --runs runs_demo --out results_demo

hitmiss:              ## 같은 세그먼트를 두 번 요청: MISS 다음 HIT
	@curl -s -o /dev/null -D - http://127.0.0.1:8080/s4/clip29/l7/seg029.ts | grep -i x-cache
	@curl -s -o /dev/null -D - http://127.0.0.1:8080/s4/clip29/l7/seg029.ts | grep -i x-cache

stop:                 ## 컨테이너 모두 끄기
	$(COMPOSE) down -t 1
