# 1차 미팅 공부 자료 (11/13)

네 부분: A. 코드가 어떻게 돌아가는지, B. 테스트가 무엇을 확인하는지, C. F1 그림 설명, D. 앞으로 할 일.
각 부분에 "말할 영어 문장"이 있어요. 한국어는 이해용이에요.

---

## A. 한 번의 실행이 어떻게 돌아가는지

`make run GRID=configs/t2_depth.yaml` 하면 이 순서로 돌아요.

| 단계 | 무슨 일 | 파일 |
|---|---|---|
| 1 | 설정 파일(YAML)을 읽어서 "설정 x seed" 목록을 만든다 | `src/abrlab/runner.py` (`expand_grid`) |
| 2 | 이번 실행의 캐시 크기를 계산하고, 그 크기로 새 엣지 컨테이너를 띄운다 (빈 캐시) | `runner.py` (`cache_bytes`, `fresh_edge`) |
| 3 | 시청자 200명을 seed로 만든다: 시작 시간, 대역폭, 볼 영상 목록(Zipf) | `src/abrlab/workload.py` (`make_plans`) |
| 4 | 각 시청자가 master playlist → 화질 선택 → media playlist → 세그먼트를 하나씩 받는다. 대역폭만큼만 천천히 받는다. 요청마다 X-Req-Id를 붙이고 한 줄씩 기록한다 | `src/abrlab/viewer.py`, `ladder.py` (`pick_level`) |
| 5 | 엣지(Varnish)가 캐시에 있으면 HIT, 없으면 원본(nginx, 50ms 지연)에서 받아 저장하고 MISS. 엣지와 원본도 로그를 남긴다 | `docker/edge.vcl`, `docker/origin.conf` |
| 6 | 실행이 끝나면 로그를 `runs/<grid>/<run_id>/`에 모으고, 오류가 1% 넘으면 실패로 표시한다 | `runner.py` (`one_run`) |
| 7 | 분석기가 시청자 로그와 엣지 로그를 X-Req-Id로 합치고, 처음 120초를 빼고, hit rate를 계산하고, 그림을 그린다 | `src/abrlab/analyze.py` |

**말할 영어 (짧게)**
```
The runner reads a grid file and makes a list of runs.
For each run, it starts a new edge cache with an empty cache of a fixed size.
Then it starts 200 viewers. Each viewer picks a clip, picks a quality level, and downloads segments at its own bandwidth.
The edge answers HIT or MISS. On a MISS, it gets the segment from the origin, which has a 50 ms delay.
Every request has an ID, so I can join the viewer log and the edge log.
The analyzer drops the first 120 seconds and computes the hit rate.
```
> 실행기가 설정 파일을 읽어 실행 목록을 만듭니다. 실행마다 고정 크기의 빈 캐시로 엣지를 새로 띄웁니다.
> 그다음 시청자 200명을 시작합니다. 각 시청자는 영상과 화질을 고르고, 자기 대역폭으로 세그먼트를 받습니다.
> 엣지는 HIT 또는 MISS로 답합니다. MISS면 50ms 지연이 있는 원본에서 받아옵니다.
> 모든 요청에 ID가 있어서 시청자 로그와 엣지 로그를 합칠 수 있습니다.
> 분석기는 처음 120초를 빼고 hit rate를 계산합니다.

---

## B. 테스트가 무엇을 확인하는지

| 테스트 | 모듈 | 무엇을 | 어떻게 확인 |
|---|---|---|---|
| C1 | 엣지 | 캐시가 작동하나 | 같은 URL 두 번 → MISS 다음 HIT, 원본 로그에 1줄 |
| C2 | 분석기 | hit rate 계산이 맞나 | 손으로 만든 10줄 로그: 앞 2줄 제외, HIT 4개(200KB) + MISS 4개(100KB) → 요청 HR 0.5, BHR 0.667 |
| C3 | 시청자 | 화질 선택 규칙 경계값 | 100kbps → 0.2 (맞는 게 없어 최저), 1500kbps → 80%가 정확히 1200이라 "아래"가 아님 → 0.8, 10000 → 6.0 |
| C4 | 엣지 | 캐시 크기 제한 | 10MB 제한에 1MB 15개 → 한 번도 10.1MB 안 넘음, 1번은 MISS(밀려남), 15번은 HIT |
| C5 | 시청자+실행기 | 장애 처리 | 60초 실행 중 30초에 원본을 끔 → 5xx가 기록되고, 프로그램은 안 죽고, 실행은 실패로 표시 |
| C6 | 시청자 | 속도 제한이 정확한가 | 2Mbps로 1,000,000바이트 → 4.0초 ±10% |
| C7 | 분석기 | Varnish가 진짜 LRU처럼 동작하나 | 같은 요청을 Python LRU로 재생 → hit rate 차이 3%p 이내 |

- `make test`는 C2, C3, C6, C7 (+분석 테스트)을 5초에 돌려요. 미팅에서는 이걸 보여줘요.
- C1, C4, C5는 Docker가 필요해서 `make test-integration`으로 따로 돌려요 (약 1.5분). 물어보면 "Docker tests take about 1.5 minutes. I can run them if you want."

**말할 영어**
```
These are unit tests for the metric math, the level rule, the download speed, and the LRU check.
The other three tests use Docker and check the cache itself: HIT and MISS, the size limit, and an origin failure.
```
> 이건 지표 계산, 화질 규칙, 다운로드 속도, LRU 확인의 단위 테스트입니다.
> 나머지 세 개는 Docker로 캐시 자체를 확인합니다: HIT/MISS, 크기 제한, 원본 장애.

---

## C. F1 그림 설명 (`results/F1_bhr_vs_depth.png`)

- **x축**: 사다리 깊이 d (화질 단계 수 1, 3, 5, 7)
- **y축**: hit rate
- **검은 실선**: byte hit rate (바이트 기준), **점선**: request hit rate (요청 수 기준)
- **세로 막대**: seed 5개의 95% 신뢰구간
- **조건**: 캐시 크기는 모든 사다리에 똑같이 269MB, 세그먼트 4초, 대역폭 일정
- **결과**: d=1 81% → d=3 32% → d=5 21% → d=7 19%. 단계가 많을수록 떨어지고, 3→5에서 크게, 5→7에서는 조금.
- d=1은 기준선이에요 (단계가 하나라 나눌 게 없음). 진짜 비교는 d=3 대 d=7이에요 (최저, 최고 단계가 같음).

**말할 영어**
```
The x-axis is the number of quality levels, and the y-axis is the hit rate.
The cache size is the same for all ladders.
The hit rate drops from 32% at d=3 to 19% at d=7, and the confidence intervals do not overlap zero, so H1 is supported.
Most of the drop is from 3 to 5 levels. From 5 to 7 it is small.
```
> x축은 화질 단계 수, y축은 hit rate입니다. 캐시 크기는 모든 사다리에서 같습니다.
> hit rate가 d=3의 32%에서 d=7의 19%로 떨어지고, 신뢰구간이 0과 겹치지 않아 H1이 지지됩니다.
> 감소의 대부분은 3단계에서 5단계로 갈 때이고, 5에서 7은 작습니다.

**예상 질문: "Why does it drop?"**
```
There are more objects, so viewers are split over more files, and there are also more bytes to store. I will separate these two reasons with Alternative B next week.
```
> 객체가 많아져서 시청자가 더 많은 파일로 나뉘고, 저장할 바이트도 많아집니다. 다음 주에 대안 B로 두 원인을 분리하겠습니다.

---

## D. 앞으로 할 일 (11/30 제출까지)

| 스프린트 | 기간 | 할 일 | 다음 미팅에서 보여줄 것 |
|---|---|---|---|
| 1 | 11/13~20 (컨퍼런스 11/15~19) | 세그먼트 길이 결과(T3) 분석, 보고서 초안 시작 | F2, F3, H2와 RQ3 답, 보고서 초안 |
| 2 | 11/20~30 | 캐시 크기와 대안 B(T4), 인기 기반 사다리(T5), 보고서 완성, 포스터, README | 최종 보고서, 포스터, 발표 준비 |
| - | 11/30 | 제출 | |

**말할 영어**
```
This week I will analyze the segment length results and start the report.
After that, I will finish the cache size check and the report, and make the poster. I will submit by Nov 30.
```
> 이번 주는 세그먼트 길이 결과를 분석하고 보고서를 시작합니다.
> 그다음에 캐시 크기 확인과 보고서를 끝내고 포스터를 만들어서 11월 30일까지 제출합니다.
