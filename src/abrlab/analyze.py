"""M6 로그 분석기: 실행 폴더들 → 지표 표, 짝지은 비교, 그림 F1~F4.

이 파일이 하는 일
1) 실행 폴더마다 (run_metrics)
   - 시청자 기록(requests.csv)과 엣지 로그(edge.log)를 요청 ID(X-Req-Id)로 합친다.
   - 처음 warm-up 구간(120초)을 빼고 세그먼트 요청만 본다.
   - byte hit rate(BHR), request hit rate, 원본 부하, 전환 지연 등을 계산한다.
   - 검사: 엣지와 시청자의 요청 수가 같은지, LRU 재생(C7)과 BHR이 같은지.
2) 실행 전체로 (comparisons)
   - seed가 같은 실행끼리 짝지어 차이를 계산하고 95% 신뢰구간을 낸다.
   - H1, H2, RQ3, 6장의 규칙(대안 B), T5를 판정한다.
3) 그림 F1~F4를 그린다 (흑백).
4) results/ 폴더에 metrics.csv, comparisons.csv, summary.md, 그림을 쓴다.

용어
- BHR (byte hit rate)    = HIT로 보낸 바이트 / 전체 바이트
- request hit rate       = HIT 요청 수 / 전체 요청 수
- 전환 지연 (switch delay) = 대역폭이 바뀐 순간부터 새 화질 첫 세그먼트를 다 받을 때까지
                          = 세그먼트 경계까지 기다림(wait) + 다운로드(download)

pandas 문법 메모
- df[조건]                  : 조건에 맞는 줄만 고른다. 예: df[df["kind"] == "seg"]
- (조건1) & (조건2)          : 두 조건 모두 (and)
- df["열"].mean() / .sum()  : 열의 평균 / 합
- a.merge(b, on="req_id")   : 두 표를 req_id가 같은 줄끼리 붙인다 (SQL의 JOIN)

실행 방법:
    python -m abrlab.analyze --runs runs --out results
"""

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .ladder import LEVEL_KBPS
from .lru import replay

# 엣지 로그 한 줄의 칸: 시간, 요청 ID, URL, HIT/MISS, 상태 코드, 바이트, 걸린 시간
EDGE_COLS = ["msec", "req_id", "uri", "cache", "status", "bytes", "rtime"]
# 원본 로그 한 줄의 칸: 시간, 요청 ID, URL, 상태 코드, 바이트, 걸린 시간
ORIGIN_COLS = ["msec", "req_id", "uri", "status", "bytes", "rtime"]


# ================================================================ 1. 읽기

def read_log(path, cols):
    """공백으로 칸이 나뉜 로그 파일(엣지, 원본)을 표로 읽는다.

    입력: path - 로그 파일 경로, cols - 칸 이름 목록 (EDGE_COLS 또는 ORIGIN_COLS)
    출력: pandas 표. 시간 칸은 소수, 상태 코드와 바이트는 정수로 바꾼다.
          파일이 없거나 비어 있으면 빈 표.
    """
    if not Path(path).exists() or Path(path).stat().st_size == 0:
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, sep=" ", header=None, names=cols, dtype=str, keep_default_na=False)
    for c in ("msec", "rtime"):
        df[c] = pd.to_numeric(df[c], errors="coerce")       # 숫자가 아니면 NaN
    for c in ("status", "bytes"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)   # "-"는 0
    return df


def load_run(run_dir):
    """실행 폴더 하나의 파일을 모두 읽는다.

    입력: run_dir - 예: runs/t2_depth/d7_s4_stable_c50d1_polA_seed1
    출력: 딕셔너리
        cfg      - config.json (실행 설정)
        req      - requests.csv (시청자 요청 기록)
        sw       - switches.csv (화질 전환 기록)
        edge     - edge.log (요청 ID가 없는 줄, 즉 /health는 뺀다)
        origin   - origin.log
        run      - run.json (ok / failed)
        mon      - monitor.csv (CPU, 지연)
        cache_kb - cache_size.log (1초마다 캐시 사용량 KB)
        dir      - 폴더 경로
    """
    run_dir = Path(run_dir)
    cfg = json.loads((run_dir / "config.json").read_text())

    req = pd.read_csv(run_dir / "requests.csv",
                      dtype={"req_id": str, "kind": str, "url": str, "x_cache": str, "error": str},
                      keep_default_na=False)
    for c in ("level", "seg", "t_sched", "t_req", "t_first", "t_done", "bytes", "status",
              "stall_s", "startup_s", "bw_kbps"):
        req[c] = pd.to_numeric(req[c], errors="coerce")     # 빈칸은 NaN

    sw_path = run_dir / "switches.csv"
    if sw_path.exists():
        sw = pd.read_csv(sw_path, keep_default_na=False)
    else:
        sw = pd.DataFrame()
    for c in ("t_change", "t_edge", "t_done", "status"):
        if c in sw:
            sw[c] = pd.to_numeric(sw[c], errors="coerce")

    edge = read_log(run_dir / "edge.log", EDGE_COLS)
    edge = edge[edge["req_id"] != "-"]                      # /health 요청은 ID가 "-"
    origin = read_log(run_dir / "origin.log", ORIGIN_COLS)

    run_path = run_dir / "run.json"
    if run_path.exists():
        run = json.loads(run_path.read_text())
    else:
        run = {}

    mon_path = run_dir / "monitor.csv"
    if mon_path.exists():
        mon = pd.read_csv(mon_path)
    else:
        mon = pd.DataFrame()

    cs_path = run_dir / "cache_size.log"
    if cs_path.exists() and cs_path.stat().st_size:
        cache_kb = pd.read_csv(cs_path, sep=" ", header=None, names=["t", "kb"])
    else:
        cache_kb = pd.DataFrame(columns=["t", "kb"])

    return {"cfg": cfg, "req": req, "sw": sw, "edge": edge, "origin": origin, "run": run,
            "mon": mon, "cache_kb": cache_kb, "dir": run_dir}


# ================================================================ 2. 실행 하나의 지표

def join_edge(req, edge):
    """시청자 기록에 엣지의 HIT/MISS와 바이트를 붙인다 (요청 ID가 같은 줄끼리).

    출력: 시청자 기록 표 + "edge_cache"(엣지의 HIT/MISS), "edge_bytes"(엣지가 보낸 바이트) 열
          엣지 로그에 없는 요청은 두 칸이 비어 있다(NaN).
    """
    e = edge[["req_id", "cache", "bytes"]]
    e = e.rename(columns={"cache": "edge_cache", "bytes": "edge_bytes"})
    e = e.drop_duplicates("req_id")
    return req.merge(e, on="req_id", how="left")


def hit_rates(df, warmup):
    """warm-up 이후 세그먼트 요청의 hit rate를 계산한다. HIT만 hit으로 센다.

    입력: df - join_edge의 결과, warmup - 빼는 처음 구간(초)
    출력: (request hit rate, byte hit rate, 센 세그먼트 수, 센 전체 바이트)
    """
    is_seg = df["kind"] == "seg"
    after_warmup = df["t_req"] >= warmup
    is_ok = df["status"] == 200
    s = df[is_seg & after_warmup & is_ok]
    if s.empty:
        return float("nan"), float("nan"), 0, 0

    hit = s["edge_cache"] == "HIT"              # 줄마다 True/False
    total = s["edge_bytes"].sum()
    request_hr = hit.mean()                     # True 비율 = HIT 요청 비율
    if total:
        byte_hr = s.loc[hit, "edge_bytes"].sum() / total
    else:
        byte_hr = float("nan")
    return request_hr, byte_hr, len(s), int(total)


def switch_stats(sw, warmup):
    """warm-up 이후 화질 전환의 지연 통계.

    출력: 딕셔너리
        n_switch            - 전환 수
        sw_mean, sw_p50, sw_p95 - 전환 지연의 평균, 중앙값, 95% 값 (초)
        sw_wait_mean        - 평균 "세그먼트 경계까지 기다림"
        sw_download_mean    - 평균 "새 화질 첫 세그먼트 다운로드"
        sw_first_hit_share  - 새 화질 첫 세그먼트가 HIT였던 비율
    """
    if sw.empty:
        return {"n_switch": 0}
    s = sw[(sw["t_change"] >= warmup) & (sw["t_done"].notna())].copy()
    if s.empty:
        return {"n_switch": 0}

    s["delay"] = s["t_done"] - s["t_change"]       # 전체 지연
    s["wait"] = s["t_edge"] - s["t_change"]        # 경계까지 기다림
    s["download"] = s["t_done"] - s["t_edge"]      # 다운로드
    return {"n_switch": len(s),
            "sw_mean": s["delay"].mean(),
            "sw_p50": s["delay"].median(),
            "sw_p95": s["delay"].quantile(0.95),
            "sw_wait_mean": s["wait"].mean(),
            "sw_download_mean": s["download"].mean(),
            "sw_first_hit_share": (s["x_cache"] == "HIT").mean()}


def lru_check(df, cache_bytes, warmup):
    """테스트 C7: 이 실행의 요청을 같은 크기의 Python LRU 캐시로 다시 재생한다.

    출력: (LRU의 byte hit rate, LRU의 request hit rate)
    """
    d = df[df["status"] == 200].sort_values("t_req")          # 요청 시간 순서
    sizes = d["edge_bytes"].fillna(d["bytes"]).astype(int)    # 엣지 바이트, 없으면 시청자 바이트
    trace = zip(d["t_req"], d["url"], sizes, d["kind"] == "seg")
    bhr, rhr = replay(trace, cache_bytes, warmup)
    return bhr, rhr


def run_metrics(run_dir, with_lru=True):
    """실행 폴더 하나의 지표를 모두 계산한다.

    입력: run_dir - 실행 폴더, with_lru - C7 LRU 재생을 할지
    출력: 딕셔너리 한 줄 (metrics.csv의 한 줄이 된다)
    """
    R = load_run(run_dir)
    cfg = R["cfg"]
    req = R["req"]
    edge = R["edge"]
    origin = R["origin"]
    warm = cfg["warmup"]

    df = join_edge(req, edge)
    rhr, bhr, n_seg, seg_bytes = hit_rates(df, warm)

    # 실행 설정 (비교할 때 이 값들로 실행을 고른다)
    m = {}
    for key in ("grid", "run_id", "seed", "depth", "seg_len", "pattern", "policy",
                "cache_frac", "cache_basis", "viewers", "duration", "warmup", "cache_bytes"):
        m[key] = cfg.get(key)
    m["status"] = R["run"].get("status", "unknown")
    m["req_hr"] = rhr
    m["bhr"] = bhr
    m["n_seg"] = n_seg
    m["seg_bytes"] = seg_bytes

    # warm-up을 10%, 30%로 바꿨을 때의 BHR (warm-up 선택이 결과를 바꾸는지 확인)
    m["bhr_w10"] = hit_rates(df, 0.1 * cfg["duration"])[1]
    m["bhr_w30"] = hit_rates(df, 0.3 * cfg["duration"])[1]

    # 세그먼트와 playlist
    after = df[df["t_req"] >= warm]
    seg = after[(after["kind"] == "seg") & (after["status"] == 200)]
    pl = after[after["kind"].isin(["master", "media"]) & (after["status"] == 200)]
    m["playlist_requests"] = len(pl)
    if len(pl):
        m["playlist_hr"] = (pl["edge_cache"] == "HIT").mean()
    else:
        m["playlist_hr"] = float("nan")
    if len(seg):
        m["avg_bitrate_kbps"] = seg["level"].map(LEVEL_KBPS).mean()   # 받은 세그먼트의 평균 비트레이트
    else:
        m["avg_bitrate_kbps"] = float("nan")
    m["stall_count"] = int((seg["stall_s"] > 0).sum())
    m["stall_s_total"] = float(seg["stall_s"].sum())
    m["startup_mean_s"] = after["startup_s"].mean()

    # 원본 부하: 원본 로그를 요청 ID로 시청자 기록과 붙여서, warm-up 이후 세그먼트만 센다
    o = origin.merge(req[["req_id", "t_req", "kind"]], on="req_id", how="inner")
    o = o[o["t_req"] >= warm]
    o_seg = o[o["kind"] == "seg"]
    m["origin_seg_requests"] = len(o_seg)
    m["origin_seg_bytes"] = int(o_seg["bytes"].sum())
    m["origin_requests_all"] = len(o)

    # 화질 전환
    m.update(switch_stats(R["sw"], warm))

    # 검사 1: 응답을 받은 시청자 요청 수 = 엣지 로그 줄 수 여야 한다
    answered = req[req["status"].notna() & (req["status"] > 0)]
    m["viewer_answered"] = len(answered)
    m["edge_lines"] = len(edge)
    m["count_mismatch"] = int(abs(len(answered) - len(edge)))

    # 오류
    failed = (req["status"] != 200) | (req["error"] != "")
    m["errors"] = int(failed.sum())
    m["error_rate"] = m["errors"] / max(1, len(req))

    # 노트북 과부하 확인: 요청이 예정보다 얼마나 늦게 나갔나, CPU, 이벤트 루프 지연
    lag = (req["t_req"] - req["t_sched"]).dropna()
    if len(lag):
        m["send_lag_p95_ms"] = 1000 * lag.quantile(0.95)
    else:
        m["send_lag_p95_ms"] = float("nan")
    mon = R["mon"]
    if not mon.empty:
        m["cpu_max_pct"] = mon["cpu_pct"].max()
        m["loop_lag_p95_ms"] = mon["loop_lag_ms"].quantile(0.95)

    # 검사 2: 캐시가 크기 제한을 넘은 적이 있나 (가장 컸던 순간)
    if not R["cache_kb"].empty:
        m["cache_max_bytes"] = int(R["cache_kb"]["kb"].max() * 1024)

    # 검사 3 (C7): LRU 재생과 비교
    if with_lru and cfg.get("cache_bytes"):
        m["lru_bhr"], m["lru_req_hr"] = lru_check(df, cfg["cache_bytes"], warm)
        m["lru_bhr_diff"] = m["lru_bhr"] - bhr
    return m


# ================================================================ 3. 통계

# t 분포의 97.5% 값 (자유도별). scipy가 없을 때 쓴다.
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262}


def t_crit(df_):
    """95% 신뢰구간에 쓰는 t 값. 예: seed 5개 → 자유도 4 → 2.776"""
    try:
        from scipy import stats
        return float(stats.t.ppf(0.975, df_))
    except ImportError:
        return T975.get(df_, 1.96)


def mean_ci(values):
    """평균과 95% t-신뢰구간.

    입력: values - 숫자 목록 (NaN은 뺀다). 예: seed 5개의 BHR
    출력: (평균, 구간 아래, 구간 위, 개수). 값이 1개면 구간은 NaN.
          구간 = 평균 ± t x 표준편차 / √개수
    """
    clean = []
    for x in values:
        if isinstance(x, float) and math.isnan(x):
            continue
        clean.append(x)
    v = np.asarray(clean, dtype=float)
    n = len(v)
    if n == 0:
        return float("nan"), float("nan"), float("nan"), 0
    mu = v.mean()
    if n == 1:
        return mu, float("nan"), float("nan"), 1
    half = t_crit(n - 1) * v.std(ddof=1) / math.sqrt(n)
    return mu, mu - half, mu + half, n


def paired(metrics, where_a, where_b, metric):
    """짝지은 비교: 같은 seed끼리 (설정 a - 설정 b)의 평균 차이와 95% 구간.

    하는 일: 같은 seed면 시청자가 똑같으니, seed마다 차이를 내고 그 차이들의 평균을 본다.
    입력:
        metrics - 지표 표 (실행마다 한 줄)
        where_a - 설정 a를 고르는 조건. 예: {"depth": 7}
        where_b - 설정 b를 고르는 조건. 예: {"depth": 3}
        metric  - 비교할 지표. 예: "bhr"
    출력: 딕셔너리 (comparisons.csv의 한 줄)
        diff - 평균 차이, ci_lo / ci_hi - 95% 구간, n - 짝지은 seed 수
        구간 전체가 0보다 작으면 "a가 b보다 확실히 작다"
    """
    def select(where):
        d = metrics
        for key, value in where.items():
            d = d[d[key] == value]
        return d.set_index("seed")[metric]        # seed → 지표 값

    a = select(where_a)
    b = select(where_b)
    common = a.index.intersection(b.index)        # 둘 다 있는 seed
    diff = (a[common] - b[common]).tolist()
    mu, lo, hi, n = mean_ci(diff)

    if n:
        mean_a = a[common].mean()
        mean_b = b[common].mean()
    else:
        mean_a = float("nan")
        mean_b = float("nan")
    return {"metric": metric, "a": json.dumps(where_a), "b": json.dumps(where_b),
            "mean_a": mean_a, "mean_b": mean_b,
            "diff": mu, "ci_lo": lo, "ci_hi": hi, "n": n}


def pareto_best(points):
    """RQ3: 가장 좋은 세그먼트 길이들.

    하는 일: 다른 길이가 "BHR도 더 높고 p95 지연도 더 짧은" 경우가 없으면 그 길이는 "최선"이다.
    입력: points - {세그먼트 길이: (BHR, p95 전환 지연)}
    출력: 최선인 길이 목록 (작은 순). 예: [2, 4, 6]
    """
    best = []
    for s, (b, p) in points.items():
        beaten = False
        for s2, (b2, p2) in points.items():
            if s2 != s and b2 > b and p2 < p:
                beaten = True
        if not beaten:
            best.append(int(s))
    return sorted(best)


# ================================================================ 4. 비교와 판정

def comparisons(M):
    """모든 짝지은 비교를 하고, 가설 판정 문장을 만든다.

    입력: M - 지표 표 (실행마다 한 줄)
    출력: (비교 표, 판정 문장 목록)
        H1  - T2: d=7 - d=3의 BHR 구간 전체가 0보다 작으면 지지
        H2  - T3: s - 2초의 BHR 구간 전체가 ±5%p 안이면 성립
        RQ3 - T3: 패턴별 최선의 세그먼트 길이
        6장 - T4: (대안 B의 감소) / (대안 A의 감소) < 0.5 이면 B를 RQ1의 주 결과로
        T5  - Policy B vs A
    """
    rows = []
    notes = []
    ok = M[M["status"] == "ok"]
    base = {"policy": "A", "cache_basis": "d1"}

    # ---- T2 (RQ1, H1): 사다리 깊이, 기준 d=3
    t2 = ok[ok["grid"] == "t2_depth"]
    if not t2.empty:
        for d in (1, 5, 7):
            for metric in ("bhr", "req_hr", "avg_bitrate_kbps", "origin_seg_bytes"):
                where_a = dict(base)
                where_a["depth"] = d
                where_b = dict(base)
                where_b["depth"] = 3
                row = {"question": f"RQ1 d={d} vs d=3"}
                row.update(paired(t2, where_a, where_b, metric))
                rows.append(row)

        h1 = None
        for r in rows:
            if r["question"] == "RQ1 d=7 vs d=3" and r["metric"] == "bhr":
                h1 = r
                break
        if h1["n"] >= 2:
            if h1["ci_hi"] < 0:
                verdict = "supported"
            else:
                verdict = "not supported: the effect is smaller than the run-to-run spread"
            notes.append(f"H1 (BHR falls from d=3 to d=7): diff {h1['diff']:+.4f} "
                         f"[{h1['ci_lo']:+.4f}, {h1['ci_hi']:+.4f}] -> {verdict}")

    # ---- T3 (RQ2, H2, RQ3): 세그먼트 길이, 기준 s=2
    t3 = ok[ok["grid"] == "t3_seglen"]
    if not t3.empty:
        for pat in sorted(t3["pattern"].unique()):
            g = t3[t3["pattern"] == pat]
            for s in (4, 6, 10):
                for metric in ("bhr", "sw_p95", "sw_mean"):
                    if metric != "bhr" and pat == "stable":
                        continue          # stable은 전환이 없어서 지연 비교가 없다
                    r = paired(g, {"seg_len": s}, {"seg_len": 2}, metric)
                    row = {"question": f"RQ2 {pat} s={s} vs s=2"}
                    row.update(r)
                    rows.append(row)
                    if metric == "bhr" and r["n"] >= 2:
                        inside = r["ci_lo"] > -0.05 and r["ci_hi"] < 0.05
                        if inside:
                            verdict = "holds (inside +-5 points)"
                        else:
                            verdict = "does not hold"
                        notes.append(f"H2 BHR part, {pat}, s={s}: diff {r['diff']:+.4f} "
                                     f"[{r['ci_lo']:+.4f}, {r['ci_hi']:+.4f}] -> {verdict}")

            if pat != "stable":
                pts = {}
                for s in sorted(g["seg_len"].unique()):
                    gs = g[g["seg_len"] == s]
                    pts[s] = (gs["bhr"].mean(), gs["sw_p95"].mean())
                parts = []
                for s, (b, p) in pts.items():
                    parts.append(f"s={s}: BHR {b:.3f}, p95 {p:.2f}s")
                notes.append(f"RQ3 best s at d=5, {pat}: {pareto_best(pts)}  " + ", ".join(parts))

    # ---- T4: 캐시 크기 25%, 75%와 대안 B
    t4 = ok[ok["grid"] == "t4_cache"]
    if not t4.empty:
        a_runs = t4[t4["cache_basis"] == "d1"]
        for frac in sorted(a_runs["cache_frac"].unique()):
            g = a_runs[a_runs["cache_frac"] == frac]
            row = {"question": f"T4 cache {frac:.0%} d=7 vs d=3"}
            row.update(paired(g, {"depth": 7}, {"depth": 3}, "bhr"))
            rows.append(row)

        b_runs = t4[t4["cache_basis"] == "own"]
        if not b_runs.empty and not t2.empty:
            drop_b = paired(b_runs, {"depth": 7}, {"depth": 3}, "bhr")
            drop_a = paired(t2, {"depth": 7}, {"depth": 3}, "bhr")
            row = {"question": "T4 Alternative B d=7 vs d=3"}
            row.update(drop_b)
            rows.append(row)
            if drop_a["n"] and drop_b["n"] and drop_a["diff"]:
                ratio = drop_b["diff"] / drop_a["diff"]
                if ratio < 0.5:
                    verdict = "< 0.5: make B the main RQ1 result"
                else:
                    verdict = ">= 0.5: keep A"
                notes.append(f"Section 6 check: drop under B / drop under A = {ratio:.2f} ({verdict})")

    # 6장의 또 다른 규칙: d=3의 BHR이 95%를 넘으면 캐시가 너무 크다
    if not t2.empty:
        d3 = t2[t2["depth"] == 3]["bhr"].mean()
        if d3 > 0.95:
            notes.append(f"Section 6 check: d=3 BHR {d3:.3f} > 0.95 -> cache too large, use 25%")

    # ---- T5: Policy B vs A (A는 T2의 d=7)
    t5 = ok[ok["grid"] == "t5_policy"]
    if not t5.empty and not t2.empty:
        both = pd.concat([t5, t2[t2["depth"] == 7]])
        for metric in ("bhr", "origin_seg_bytes", "avg_bitrate_kbps"):
            row = {"question": "T5 Policy B vs A"}
            row.update(paired(both, {"policy": "B"}, {"policy": "A"}, metric))
            rows.append(row)

    return pd.DataFrame(rows), notes


# ================================================================ 5. 그림 (흑백)

def _plt():
    """matplotlib을 화면 없이(파일로만) 그리도록 준비한다."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "savefig.bbox": "tight", "savefig.dpi": 200})
    return plt


def _save(fig, out, name):
    """그림을 PNG와 PDF 두 가지로 저장한다."""
    fig.savefig(out / f"{name}.png")
    fig.savefig(out / f"{name}.pdf")


def points_with_ci(runs, metric):
    """사다리 깊이별로 지표의 평균과 95% 구간 반폭을 계산한다 (오차 막대용).

    출력: (깊이 목록, 평균 목록, 반폭 목록)
    """
    xs = []
    means = []
    errs = []
    for d in sorted(runs["depth"].unique()):
        mu, lo, hi, n = mean_ci(runs[runs["depth"] == d][metric])
        xs.append(d)
        means.append(mu)
        if math.isnan(lo):
            errs.append(0)
        else:
            errs.append(mu - lo)
    return xs, means, errs


def fig_f1(M, out):
    """F1: 사다리 깊이별 hit rate (T2). 실선 = byte hit rate, 점선 = request hit rate."""
    plt = _plt()
    t2 = M[(M["grid"] == "t2_depth") & (M["status"] == "ok")]
    if t2.empty:
        return
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    lines = (("bhr", "Byte hit rate", "-o", "black"),
             ("req_hr", "Request hit rate", "--s", "white"))
    for metric, label, style, fill in lines:
        xs, means, errs = points_with_ci(t2, metric)
        ax.errorbar(xs, means, yerr=errs, fmt=style, color="black", capsize=3, label=label,
                    markerfacecolor=fill)
    ax.set_xticks([1, 3, 5, 7])
    ax.set_xlabel("Ladder depth d (levels)")
    ax.set_ylabel("Hit rate")
    ax.set_title("F1: hit rate vs ladder depth (95% CI, 5 seeds)")
    ax.legend(frameon=False)
    _save(fig, out, "F1_bhr_vs_depth")
    plt.close(fig)


def fig_f2(M, run_dirs, out):
    """F2: 세그먼트 길이별 전환 지연 (T3, drop과 changing 패턴).

    왼쪽(F2a): 전환 지연의 분포 (상자 그림)
    오른쪽(F2b): 평균 지연 = 경계까지 기다림(진한 회색) + 다운로드(연한 회색), 위에 첫 세그먼트 HIT 비율
    """
    plt = _plt()
    t3 = M[(M["grid"] == "t3_seglen") & (M["status"] == "ok") & (M["pattern"] != "stable")]
    if t3.empty:
        return

    # 실행 폴더마다 switches.csv를 읽어서 세그먼트 길이별로 지연을 모은다
    delays = {}
    for key, folder in run_dirs.items():
        grid, rid = key.split("/", 1)
        row = t3[(t3["run_id"] == rid) & (t3["grid"] == grid)]
        if row.empty:
            continue
        sw = load_run(folder)["sw"]
        if sw.empty:
            continue
        s = sw[sw["t_change"] >= row["warmup"].iloc[0]]
        seg_len = int(row["seg_len"].iloc[0])
        if seg_len not in delays:
            delays[seg_len] = []
        delays[seg_len].extend((s["t_done"] - s["t_change"]).dropna())

    lens = sorted(delays)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(8, 3.2))

    box_data = []
    labels = []
    for s in lens:
        box_data.append(delays[s])
        labels.append(str(s))
    a1.boxplot(box_data, tick_labels=labels, showfliers=False, medianprops={"color": "black"})
    a1.set_xlabel("Segment length s (seconds)")
    a1.set_ylabel("Switch delay (s)")
    a1.set_title("F2a: switch delay")

    g = t3.groupby("seg_len")[["sw_wait_mean", "sw_download_mean", "sw_first_hit_share"]].mean()
    x = np.arange(len(g))
    a2.bar(x, g["sw_wait_mean"], color="0.35", label="wait for segment edge")
    a2.bar(x, g["sw_download_mean"], bottom=g["sw_wait_mean"], color="0.8", edgecolor="black",
           label="download")
    i = 0
    for _, r in g.iterrows():
        a2.text(i, r["sw_wait_mean"] + r["sw_download_mean"], f"HIT {r['sw_first_hit_share']:.0%}",
                ha="center", va="bottom", fontsize=8)
        i = i + 1
    tick_names = []
    for s in g.index:
        tick_names.append(str(s))
    a2.set_xticks(x, tick_names)
    a2.set_xlabel("Segment length s (seconds)")
    a2.set_ylabel("Mean switch delay (s)")
    a2.set_title("F2b: wait + download")
    a2.legend(frameon=False, fontsize=8, loc="upper left")
    _save(fig, out, "F2_switch_delay")
    plt.close(fig)


def fig_f3(M, out):
    """F3: BHR vs p95 전환 지연 (T3, d=5). 점 하나 = (세그먼트 길이, 패턴)의 평균. 채운 점 = 최선(RQ3)."""
    plt = _plt()
    t3 = M[(M["grid"] == "t3_seglen") & (M["status"] == "ok") & (M["pattern"] != "stable")]
    if t3.empty:
        return
    fig, ax = plt.subplots(figsize=(4.8, 3.4))
    markers = {"drop": "o", "changing": "s"}
    for pat, g in t3.groupby("pattern"):
        marker = markers.get(pat, "^")
        pts = {}
        for s, gs in g.groupby("seg_len"):
            pts[s] = (gs["bhr"].mean(), gs["sw_p95"].mean())
        best = pareto_best(pts)
        for s, (b, p) in pts.items():
            if s in best:
                fill = "black"
            else:
                fill = "white"
            ax.scatter(p, b, marker=marker, s=50, edgecolor="black", facecolor=fill, zorder=3)
            ax.annotate(f"{s}s", (p, b), textcoords="offset points", xytext=(5, 3), fontsize=8)
        ax.scatter([], [], marker=marker, facecolor="white", edgecolor="black", label=pat)   # 범례용
    ax.set_xlabel("p95 switch delay (s)")
    ax.set_ylabel("Byte hit rate")
    ax.set_title("F3: BHR vs switch delay at d=5 (filled = best)")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out, "F3_bhr_vs_delay")
    plt.close(fig)


def fig_f4(M, out):
    """F4: 캐시 크기(대안 A 25%, 50%, 75%)와 대안 B 50%에서 사다리 깊이별 BHR (T2 + T4)."""
    plt = _plt()
    ok = M[M["status"] == "ok"]
    t2 = ok[ok["grid"] == "t2_depth"]
    t4 = ok[ok["grid"] == "t4_cache"]
    if t4.empty:
        return
    fig, ax = plt.subplots(figsize=(4.8, 3.4))
    a25 = t4[(t4["cache_basis"] == "d1") & (t4["cache_frac"] == 0.25)]
    a75 = t4[(t4["cache_basis"] == "d1") & (t4["cache_frac"] == 0.75)]
    b50 = pd.concat([t4[t4["cache_basis"] == "own"], t2[t2["depth"] == 1]])   # B에서 d=1은 A와 같다
    series = [("A 25%", a25, ":^"), ("A 50%", t2, "-o"), ("A 75%", a75, "-.v"), ("B 50%", b50, "--s")]
    for label, g, style in series:
        if g.empty:
            continue
        xs, means, errs = points_with_ci(g, "bhr")
        ax.errorbar(xs, means, yerr=errs, fmt=style, color="black", capsize=3, label=label,
                    markerfacecolor="white")
    ax.set_xticks([1, 3, 5, 7])
    ax.set_xlabel("Ladder depth d (levels)")
    ax.set_ylabel("Byte hit rate")
    ax.set_title("F4: cache size and Alternative B")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out, "F4_cache_sizes")
    plt.close(fig)


# ================================================================ 6. 실행

def find_runs(root):
    """결과 폴더 아래의 실행 폴더를 모두 찾는다.

    출력: {"grid/run_id": 폴더}. 키에 grid를 넣는 이유: pilot과 T2가 같은 run_id를 쓴다.
    """
    found = {}
    for p in sorted(Path(root).glob("*/*/config.json")):
        folder = p.parent
        if (folder / "requests.csv").exists():
            found[f"{folder.parent.name}/{folder.name}"] = folder
    return found


def main(argv=None):
    """명령줄 실행: 모든 실행을 분석하고 결과 파일과 그림을 쓴다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="runs")         # 실행 폴더들이 있는 곳
    ap.add_argument("--out", default="results")       # 결과를 쓸 곳
    ap.add_argument("--no-lru", action="store_true")  # C7 LRU 재생을 건너뛴다 (빠르게)
    ap.add_argument("--from-metrics", default=None)   # 이미 있는 metrics.csv로 비교, 표, 그림만 다시 만든다
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    run_dirs = {}
    if args.from_metrics:
        # 원본 로그(runs/) 없이, 저장소에 들어 있는 metrics.csv에서 다시 만든다.
        # F2는 실행마다의 switches.csv가 필요해서 이 방법으로는 만들지 않는다.
        M = pd.read_csv(args.from_metrics)
        print(f"  loaded {len(M)} runs from {args.from_metrics}")
    else:
        run_dirs = find_runs(args.runs)
        if not run_dirs:
            print("no runs found under", args.runs)
            return 1

        # 1) 실행마다 지표
        rows = []
        count = 0
        for key, folder in run_dirs.items():
            rows.append(run_metrics(folder, with_lru=not args.no_lru))
            count = count + 1
            print(f"\r  analyzed {count}/{len(run_dirs)}", end="", flush=True)
        print()
        M = pd.DataFrame(rows)
        M.to_csv(out / "metrics.csv", index=False)

    # 2) 비교와 판정
    C, notes = comparisons(M)
    C.to_csv(out / "comparisons.csv", index=False)

    # 3) 그림
    fig_f1(M, out)
    if run_dirs:
        fig_f2(M, run_dirs, out)
    fig_f3(M, out)
    fig_f4(M, out)

    # 4) 요약 (summary.md)
    checks = []
    bad_count = M[M["count_mismatch"] > 0]
    checks.append(f"edge/viewer count match: {len(M) - len(bad_count)}/{len(M)} runs")
    if "lru_bhr_diff" in M:
        far = M[M["lru_bhr_diff"].abs() > 0.03]
        checks.append(f"C7 LRU replay within 3 points: {len(M) - len(far)}/{len(M)} runs "
                      f"(max diff {M['lru_bhr_diff'].abs().max():.4f})")
    checks.append(f"failed runs: {int((M['status'] != 'ok').sum())}")

    lines = ["# Results summary", "", "## Checks"]
    for c in checks:
        lines.append(f"- {c}")
    lines.append("")
    lines.append("## Findings")
    for n in notes:
        lines.append(f"- {n}")
    text = "\n".join(lines)
    (out / "summary.md").write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
