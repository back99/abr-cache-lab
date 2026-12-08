# ABR Cache Lab

A small test system that measures how two video encoding choices change the work
of a CDN edge cache:

- **ladder depth**: how many quality levels a video has (1, 3, 5 or 7)
- **segment length**: 2, 4, 6 or 10 seconds

Everything runs on one laptop with Docker: an origin server, one edge cache, and
200 scripted HLS viewers. Each run writes raw logs. The analyzer turns the logs
into byte hit rate, request hit rate, origin load and switch delay, with paired
95% confidence intervals over 5 seeds.

This is my CSCI 5360 (Web Technologies, Fall 2026) project at Saint Louis University.

## For the grader

**Commit to grade:** the commit with the tag `final` on `main`
(`git checkout final`). The report gives the same commit hash.

You need Docker Desktop and Python 3. All commands run from this folder.

| Step | Command | Time | What you should see |
|---|---|---|---|
| 1. Install | `make setup` | 5 min | A `.venv` folder and 3 Docker images (`abrlab-origin`, `abrlab-edge`, `abrlab-tools`). |
| 2. Unit tests | `make test` | 10 s | `11 passed, 1 skipped`. The skipped test replays real runs, and `runs/` is not in the repo. |
| 3. Docker tests | `make test-integration` | 1.5 min | `3 passed`. The output also shows `finished: 0 ok, 1 failed`. This is test C5: it stops the origin on purpose. |
| 4. Main table and figures | `make figures` | 10 s | `results_check/summary.md` is the same as `results/summary.md`. The H1 line says `diff -0.1337 [-0.1529, -0.1145] -> supported`. `results_check/F1_bhr_vs_depth.png` shows byte hit rates of about 81%, 32%, 21% and 19% for 1, 3, 5 and 7 levels. |

Step 4 uses `results/metrics.csv` (one row per run, 145 runs), which is in the
repo. The raw logs of the 145 runs (`runs/`, 1.3 GB) are not in the repo.

**Live demo (needs the video files):**

```bash
make content                # FFmpeg test videos, about 25 min and 27 GB
docker compose up -d        # origin and edge
make hitmiss                # X-Cache: MISS, then X-Cache: HIT
make demo                   # 50 viewers, 90 s, then the analyzer
```

`make demo` ends with `finished: 1 ok, 0 failed`, and its summary says
`edge/viewer count match: 1/1 runs` and `C7 LRU replay within 3 points: 1/1 runs`.

**Full reproduction of all results** (about 24 hours on one laptop):
`make content`, then `make all`, then `make analyze`. This writes `results/`.

## How it works

```
viewers (Python asyncio, 200 viewers)
   |  GET /s4/clip07/l5/seg012.ts   (X-Req-Id header)
   v
edge cache (Varnish, fixed size, LRU)  --MISS-->  origin (nginx + 50 ms delay)
   |  X-Cache: HIT or MISS                         static HLS files
   v
logs: viewer CSV + edge log + origin log  ->  analyzer  ->  metrics, figures
```

| Module | File | What it does |
|---|---|---|
| M1 Content | `src/abrlab/content.py` | FFmpeg: 30 two-minute clips, 7 levels (0.2 to 6.0 Mbps), fixed 2 s GOP, CBR. Cuts HLS segments of 2/4/6/10 s. Writes `sizes.json`. Checks bitrate (within 10%), segment length and that every segment starts with a keyframe. |
| M2 Origin | `docker/origin.*` | nginx serves the files. `tc netem` adds 50 ms delay, so a MISS costs at least 50 ms. |
| M3 Edge | `docker/edge.*` | Varnish with a fixed cache size (file storage). Cache key = URL. Evicts least recently used objects. |
| M4 Viewers | `src/abrlab/viewer.py`, `workload.py` | Zipf (alpha 0.8) clip choice, bandwidth 0.3 to 10 Mbps, the 80% level rule, real-time throttled downloads, 3 bandwidth patterns. |
| M5 Runner | `src/abrlab/runner.py` | For each setting and seed: fresh edge (empty cache), health check, viewers, collect logs. A run with more than 1% failed requests is repeated once. |
| M6 Analyzer | `src/abrlab/analyze.py`, `lru.py` | Drops the 120 s warm-up, computes metrics, paired t-intervals, figures F1 to F4. |

## Quick start

You need Docker Desktop and Python 3.

```bash
make setup            # host venv + build the 3 Docker images
make test             # unit tests C2, C3, C6, C7
make test-integration # Docker tests C1, C4, C5
make content          # full content, about 22 GB (takes a while)
make pilot            # one 10-minute run with 200 viewers (T1 done-check)
make run GRID=configs/t2_depth.yaml
make analyze          # results/metrics.csv, comparisons.csv, summary.md, F1-F4
```

A quick end-to-end check on small content (about 2 GB, a few minutes):

```bash
make content-small && make smoke
```

If `tc netem` does not work in your Docker, the origin log says `NETEM FAILED`.
Then use the Python origin, which waits 50 ms before each response:

```bash
ORIGIN_IMPL=python make pilot
```

## Experiments

| Grid | Task | Runs |
|---|---|---|
| `configs/t2_depth.yaml` | T2: d = 1, 3, 5, 7 at 4 s, stable bandwidth, 50% cache | 20 |
| `configs/t3_seglen.yaml` | T3: s = 2, 4, 6, 10 x 3 bandwidth patterns at d = 5 | 60 |
| `configs/t4_cache.yaml` | T4: 25% and 75% cache, and Alternative B | 55 |
| `configs/t5_policy.yaml` | T5: full ladder only for the top 20% of clips | 5 |

Each run takes about 11 minutes. Runs that are already done are skipped, so you
can stop and start again.

Cache size (Alternative A): the same number of bytes for every ladder, 50% of the
bytes of the 1-level ladder at 4 s. Alternative B: 50% of each ladder's own bytes.

## Output of one run

`runs/<grid>/<run_id>/`

- `config.json`: the setting, seed, cache size, code version, tool versions, host
- `requests.csv`: one row per request (time, URL, bytes, status, HIT/MISS, stall)
- `switches.csv`: one row per quality switch (change time, segment edge, done)
- `edge.log`, `origin.log`, `cache_size.log` (used cache bytes every second)
- `monitor.csv`: viewer process CPU and event-loop lag every second
- `run.json`: ok or failed, error rate

## Changes from the midterm plan

- **Edge cache: Varnish instead of nginx.** In testing, nginx `proxy_cache`
  enforced `max_size` only about every 10 seconds. With a 27 MB limit the cache
  folder grew to 156 MB between checks, and the hit rate was 21% instead of the
  4% that a strict LRU of the same size gives. The overshoot grows with the miss
  traffic, so it would change with the ladder and mix two effects. Varnish evicts
  at once when its storage is full: the cache stayed under its limit and its byte
  hit rate matched the Python LRU replay exactly (test C7). Details:
  `docs/design_changes.md`.
- **Bandwidth changes** ("changing" pattern) start at a random time 30 to 90 s
  after the viewer starts, then every 60 s, so they do not line up with clip ends.
- **Fallback origin** (`ORIGIN_IMPL=python`) for risk R1, in case `tc netem` is
  not available.

## Limitations

- Scripted viewers, not a real player. They do not estimate bandwidth, so switch
  delay here is a lower bound.
- Synthetic video (FFmpeg test source): segment sizes vary less than in real video.
- One machine: 200 viewers may slow each other. CPU and send delay are logged,
  and some runs can be repeated with 100 viewers (`configs/check_100v.yaml`).
- The results show the direction and size of the effect under controlled
  conditions, not the hit rate of a real CDN.
