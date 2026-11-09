"""M6 Log analyzer: run folders -> metrics table, paired comparisons, figures F1-F4.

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

EDGE_COLS = ["msec", "req_id", "uri", "cache", "status", "bytes", "rtime"]
ORIGIN_COLS = ["msec", "req_id", "uri", "status", "bytes", "rtime"]


# ---------------------------------------------------------------- loading

def read_log(path, cols):
    if not Path(path).exists() or Path(path).stat().st_size == 0:
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, sep=" ", header=None, names=cols, dtype=str, keep_default_na=False)
    for c in ("msec", "rtime"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in ("status", "bytes"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    return df


def load_run(run_dir):
    run_dir = Path(run_dir)
    cfg = json.loads((run_dir / "config.json").read_text())
    req = pd.read_csv(run_dir / "requests.csv", dtype={"req_id": str, "kind": str, "url": str,
                                                       "x_cache": str, "error": str},
                      keep_default_na=False)
    for c in ("level", "seg", "t_sched", "t_req", "t_first", "t_done", "bytes", "status",
              "stall_s", "startup_s", "bw_kbps"):
        req[c] = pd.to_numeric(req[c], errors="coerce")
    sw_p = run_dir / "switches.csv"
    sw = pd.read_csv(sw_p, keep_default_na=False) if sw_p.exists() else pd.DataFrame()
    for c in ("t_change", "t_edge", "t_done", "status"):
        if c in sw:
            sw[c] = pd.to_numeric(sw[c], errors="coerce")
    edge = read_log(run_dir / "edge.log", EDGE_COLS)
    edge = edge[edge["req_id"] != "-"]
    origin = read_log(run_dir / "origin.log", ORIGIN_COLS)
    run = json.loads((run_dir / "run.json").read_text()) if (run_dir / "run.json").exists() else {}
    mon_p = run_dir / "monitor.csv"
    mon = pd.read_csv(mon_p) if mon_p.exists() else pd.DataFrame()
    cs_p = run_dir / "cache_size.log"
    cache_kb = (pd.read_csv(cs_p, sep=" ", header=None, names=["t", "kb"]) if cs_p.exists()
                and cs_p.stat().st_size else pd.DataFrame(columns=["t", "kb"]))
    return {"cfg": cfg, "req": req, "sw": sw, "edge": edge, "origin": origin, "run": run,
            "mon": mon, "cache_kb": cache_kb, "dir": run_dir}


# ---------------------------------------------------------------- metrics

def join_edge(req, edge):
    """Viewer rows + the edge's own HIT/MISS and bytes (joined on X-Req-Id)."""
    e = edge[["req_id", "cache", "bytes"]].rename(columns={"cache": "edge_cache", "bytes": "edge_bytes"})
    e = e.drop_duplicates("req_id")
    return req.merge(e, on="req_id", how="left")


def hit_rates(df, warmup):
    """Request and byte hit rate over segment requests after warm-up.
    Only HIT counts as a hit. df needs t_req, kind, status, edge_cache, edge_bytes."""
    s = df[(df["kind"] == "seg") & (df["t_req"] >= warmup) & (df["status"] == 200)]
    if s.empty:
        return float("nan"), float("nan"), 0, 0
    hit = s["edge_cache"] == "HIT"
    total = s["edge_bytes"].sum()
    return hit.mean(), s.loc[hit, "edge_bytes"].sum() / total if total else float("nan"), len(s), int(total)


def switch_stats(sw, warmup):
    if sw.empty:
        return {"n_switch": 0}
    s = sw[(sw["t_change"] >= warmup) & (sw["t_done"].notna())].copy()
    if s.empty:
        return {"n_switch": 0}
    s["delay"] = s["t_done"] - s["t_change"]
    s["wait"] = s["t_edge"] - s["t_change"]
    s["download"] = s["t_done"] - s["t_edge"]
    return {"n_switch": len(s), "sw_mean": s["delay"].mean(), "sw_p50": s["delay"].median(),
            "sw_p95": s["delay"].quantile(0.95), "sw_wait_mean": s["wait"].mean(),
            "sw_download_mean": s["download"].mean(),
            "sw_first_hit_share": (s["x_cache"] == "HIT").mean()}


def lru_check(df, cache_bytes, warmup):
    """C7: replay the trace through a Python LRU of the same size."""
    d = df[df["status"] == 200].sort_values("t_req")
    trace = zip(d["t_req"], d["url"], d["edge_bytes"].fillna(d["bytes"]).astype(int), d["kind"] == "seg")
    bhr, rhr = replay(trace, cache_bytes, warmup)
    return bhr, rhr


def run_metrics(run_dir, with_lru=True):
    R = load_run(run_dir)
    cfg, req, edge, origin = R["cfg"], R["req"], R["edge"], R["origin"]
    warm = cfg["warmup"]
    df = join_edge(req, edge)
    rhr, bhr, n_seg, seg_bytes = hit_rates(df, warm)
    m = {k: cfg.get(k) for k in ("grid", "run_id", "seed", "depth", "seg_len", "pattern", "policy",
                                 "cache_frac", "cache_basis", "viewers", "duration", "warmup", "cache_bytes")}
    m.update(status=R["run"].get("status", "unknown"), req_hr=rhr, bhr=bhr, n_seg=n_seg, seg_bytes=seg_bytes)

    # warm-up sensitivity: 10% and 30% of the run
    for tag, frac in (("w10", 0.1), ("w30", 0.3)):
        m[f"bhr_{tag}"] = hit_rates(df, frac * cfg["duration"])[1]

    after = df[df["t_req"] >= warm]
    seg = after[(after["kind"] == "seg") & (after["status"] == 200)]
    pl = after[after["kind"].isin(["master", "media"]) & (after["status"] == 200)]
    m["playlist_requests"] = len(pl)
    m["playlist_hr"] = (pl["edge_cache"] == "HIT").mean() if len(pl) else float("nan")
    m["avg_bitrate_kbps"] = seg["level"].map(LEVEL_KBPS).mean() if len(seg) else float("nan")
    m["stall_count"] = int((seg["stall_s"] > 0).sum())
    m["stall_s_total"] = float(seg["stall_s"].sum())
    m["startup_mean_s"] = after["startup_s"].mean()

    # origin load (segments, after warm-up), from the origin's own log
    o = origin.merge(req[["req_id", "t_req", "kind"]], on="req_id", how="inner")
    o = o[o["t_req"] >= warm]
    o_seg = o[o["kind"] == "seg"]
    m["origin_seg_requests"] = len(o_seg)
    m["origin_seg_bytes"] = int(o_seg["bytes"].sum())
    m["origin_requests_all"] = len(o)

    m.update(switch_stats(R["sw"], warm))

    # checks
    answered = req[req["status"].notna() & (req["status"] > 0)]
    m["viewer_answered"] = len(answered)
    m["edge_lines"] = len(edge)
    m["count_mismatch"] = int(abs(len(answered) - len(edge)))
    m["errors"] = int(((req["status"] != 200) | (req["error"] != "")).sum())
    m["error_rate"] = m["errors"] / max(1, len(req))
    lag = (req["t_req"] - req["t_sched"]).dropna()
    m["send_lag_p95_ms"] = 1000 * lag.quantile(0.95) if len(lag) else float("nan")
    mon = R["mon"]
    if not mon.empty:
        m["cpu_max_pct"] = mon["cpu_pct"].max()
        m["loop_lag_p95_ms"] = mon["loop_lag_ms"].quantile(0.95)
    if not R["cache_kb"].empty:
        m["cache_max_bytes"] = int(R["cache_kb"]["kb"].max() * 1024)
    if with_lru and cfg.get("cache_bytes"):
        m["lru_bhr"], m["lru_req_hr"] = lru_check(df, cfg["cache_bytes"], warm)
        m["lru_bhr_diff"] = m["lru_bhr"] - bhr
    return m


# ---------------------------------------------------------------- statistics

T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262}


def t_crit(df_):
    try:
        from scipy import stats
        return float(stats.t.ppf(0.975, df_))
    except ImportError:
        return T975.get(df_, 1.96)


def mean_ci(values):
    v = np.asarray([x for x in values if not (isinstance(x, float) and math.isnan(x))], dtype=float)
    n = len(v)
    if n == 0:
        return float("nan"), float("nan"), float("nan"), 0
    mu = v.mean()
    if n == 1:
        return mu, float("nan"), float("nan"), 1
    h = t_crit(n - 1) * v.std(ddof=1) / math.sqrt(n)
    return mu, mu - h, mu + h, n


def paired(metrics, where_a, where_b, metric):
    """Mean difference a - b over seeds that both have, with a paired 95% t-interval."""
    def sel(where):
        d = metrics
        for k, v in where.items():
            d = d[d[k] == v]
        return d.set_index("seed")[metric]
    a, b = sel(where_a), sel(where_b)
    common = a.index.intersection(b.index)
    diff = (a[common] - b[common]).tolist()
    mu, lo, hi, n = mean_ci(diff)
    return {"metric": metric, "a": json.dumps(where_a), "b": json.dumps(where_b),
            "mean_a": a[common].mean() if n else float("nan"),
            "mean_b": b[common].mean() if n else float("nan"),
            "diff": mu, "ci_lo": lo, "ci_hi": hi, "n": n}


def pareto_best(points):
    """points: {s: (bhr, p95)}. s is best if no other s has higher BHR AND lower p95."""
    best = []
    for s, (b, p) in points.items():
        if any((b2 > b and p2 < p) for s2, (b2, p2) in points.items() if s2 != s):
            continue
        best.append(int(s))
    return sorted(best)


# ---------------------------------------------------------------- comparisons

def comparisons(M):
    rows, notes = [], []
    ok = M[M["status"] == "ok"]
    base = {"policy": "A", "cache_basis": "d1"}
    t2 = ok[ok["grid"] == "t2_depth"]
    if not t2.empty:
        for d in (1, 5, 7):
            for metric in ("bhr", "req_hr", "avg_bitrate_kbps", "origin_seg_bytes"):
                rows.append({"question": f"RQ1 d={d} vs d=3", **paired(
                    t2, {**base, "depth": d}, {**base, "depth": 3}, metric)})
        h1 = [r for r in rows if r["question"] == "RQ1 d=7 vs d=3" and r["metric"] == "bhr"][0]
        if h1["n"] >= 2:
            verdict = ("supported" if h1["ci_hi"] < 0 else
                       "not supported: the effect is smaller than the run-to-run spread")
            notes.append(f"H1 (BHR falls from d=3 to d=7): diff {h1['diff']:+.4f} "
                         f"[{h1['ci_lo']:+.4f}, {h1['ci_hi']:+.4f}] -> {verdict}")

    t3 = ok[ok["grid"] == "t3_seglen"]
    if not t3.empty:
        for pat in sorted(t3["pattern"].unique()):
            g = t3[t3["pattern"] == pat]
            for s in (4, 6, 10):
                for metric in ("bhr", "sw_p95", "sw_mean"):
                    if metric != "bhr" and pat == "stable":
                        continue
                    r = paired(g, {"seg_len": s}, {"seg_len": 2}, metric)
                    rows.append({"question": f"RQ2 {pat} s={s} vs s=2", **r})
                    if metric == "bhr" and r["n"] >= 2:
                        inside = r["ci_lo"] > -0.05 and r["ci_hi"] < 0.05
                        notes.append(f"H2 BHR part, {pat}, s={s}: diff {r['diff']:+.4f} "
                                     f"[{r['ci_lo']:+.4f}, {r['ci_hi']:+.4f}] -> "
                                     f"{'holds (inside +-5 points)' if inside else 'does not hold'}")
            if pat != "stable":
                pts = {s: (g[g["seg_len"] == s]["bhr"].mean(), g[g["seg_len"] == s]["sw_p95"].mean())
                       for s in sorted(g["seg_len"].unique())}
                notes.append(f"RQ3 best s at d=5, {pat}: {pareto_best(pts)}  "
                             + ", ".join(f"s={s}: BHR {b:.3f}, p95 {p:.2f}s" for s, (b, p) in pts.items()))

    t4 = ok[ok["grid"] == "t4_cache"]
    if not t4.empty:
        for frac in sorted(t4[t4["cache_basis"] == "d1"]["cache_frac"].unique()):
            g = t4[(t4["cache_basis"] == "d1") & (t4["cache_frac"] == frac)]
            rows.append({"question": f"T4 cache {frac:.0%} d=7 vs d=3",
                         **paired(g, {"depth": 7}, {"depth": 3}, "bhr")})
        gb = t4[t4["cache_basis"] == "own"]
        if not gb.empty and not t2.empty:
            drop_b = paired(gb, {"depth": 7}, {"depth": 3}, "bhr")
            drop_a = paired(t2, {"depth": 7}, {"depth": 3}, "bhr")
            rows.append({"question": "T4 Alternative B d=7 vs d=3", **drop_b})
            if drop_a["n"] and drop_b["n"] and drop_a["diff"]:
                ratio = drop_b["diff"] / drop_a["diff"]
                notes.append(f"Section 6 check: drop under B / drop under A = {ratio:.2f} "
                             f"({'< 0.5: make B the main RQ1 result' if ratio < 0.5 else '>= 0.5: keep A'})")
    if not t2.empty:
        d3 = t2[t2["depth"] == 3]["bhr"].mean()
        if d3 > 0.95:
            notes.append(f"Section 6 check: d=3 BHR {d3:.3f} > 0.95 -> cache too large, use 25%")

    t5 = ok[ok["grid"] == "t5_policy"]
    if not t5.empty and not t2.empty:
        both = pd.concat([t5, t2[t2["depth"] == 7]])
        for metric in ("bhr", "origin_seg_bytes", "avg_bitrate_kbps"):
            rows.append({"question": "T5 Policy B vs A", **paired(
                both, {"policy": "B"}, {"policy": "A"}, metric)})
    return pd.DataFrame(rows), notes


# ---------------------------------------------------------------- figures

def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "savefig.bbox": "tight", "savefig.dpi": 200})
    return plt


def _save(fig, out, name):
    fig.savefig(out / f"{name}.png")
    fig.savefig(out / f"{name}.pdf")


def fig_f1(M, out):
    plt = _plt()
    t2 = M[(M["grid"] == "t2_depth") & (M["status"] == "ok")]
    if t2.empty:
        return
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    for metric, label, style in (("bhr", "Byte hit rate", "-o"), ("req_hr", "Request hit rate", "--s")):
        xs, mu, err = [], [], []
        for d in sorted(t2["depth"].unique()):
            m, lo, hi, n = mean_ci(t2[t2["depth"] == d][metric])
            xs.append(d), mu.append(m), err.append(0 if math.isnan(lo) else m - lo)
        ax.errorbar(xs, mu, yerr=err, fmt=style, color="black", capsize=3, label=label,
                    markerfacecolor="white" if metric == "req_hr" else "black")
    ax.set_xticks([1, 3, 5, 7])
    ax.set_xlabel("Ladder depth d (levels)")
    ax.set_ylabel("Hit rate")
    ax.set_title("F1: hit rate vs ladder depth (95% CI, 5 seeds)")
    ax.legend(frameon=False)
    _save(fig, out, "F1_bhr_vs_depth")
    plt.close(fig)


def fig_f2(M, run_dirs, out):
    plt = _plt()
    t3 = M[(M["grid"] == "t3_seglen") & (M["status"] == "ok") & (M["pattern"] != "stable")]
    if t3.empty:
        return
    delays = {}
    for key, rd in run_dirs.items():
        grid, rid = key.split("/", 1)
        row = t3[(t3["run_id"] == rid) & (t3["grid"] == grid)]
        if row.empty:
            continue
        sw = load_run(rd)["sw"]
        if sw.empty:
            continue
        s = sw[sw["t_change"] >= row["warmup"].iloc[0]]
        delays.setdefault(int(row["seg_len"].iloc[0]), []).extend((s["t_done"] - s["t_change"]).dropna())
    lens = sorted(delays)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(8, 3.2))
    a1.boxplot([delays[s] for s in lens], tick_labels=[str(s) for s in lens], showfliers=False,
               medianprops={"color": "black"})
    a1.set_xlabel("Segment length s (seconds)")
    a1.set_ylabel("Switch delay (s)")
    a1.set_title("F2a: switch delay")
    g = t3.groupby("seg_len")[["sw_wait_mean", "sw_download_mean", "sw_first_hit_share"]].mean()
    x = np.arange(len(g))
    a2.bar(x, g["sw_wait_mean"], color="0.35", label="wait for segment edge")
    a2.bar(x, g["sw_download_mean"], bottom=g["sw_wait_mean"], color="0.8", edgecolor="black",
           label="download")
    for i, (_, r) in enumerate(g.iterrows()):
        a2.text(i, r["sw_wait_mean"] + r["sw_download_mean"], f"HIT {r['sw_first_hit_share']:.0%}",
                ha="center", va="bottom", fontsize=8)
    a2.set_xticks(x, [str(s) for s in g.index])
    a2.set_xlabel("Segment length s (seconds)")
    a2.set_ylabel("Mean switch delay (s)")
    a2.set_title("F2b: wait + download")
    a2.legend(frameon=False, fontsize=8, loc="upper left")
    _save(fig, out, "F2_switch_delay")
    plt.close(fig)


def fig_f3(M, out):
    plt = _plt()
    t3 = M[(M["grid"] == "t3_seglen") & (M["status"] == "ok") & (M["pattern"] != "stable")]
    if t3.empty:
        return
    fig, ax = plt.subplots(figsize=(4.8, 3.4))
    markers = {"drop": "o", "changing": "s"}
    for pat, g in t3.groupby("pattern"):
        pts = {s: (gg["bhr"].mean(), gg["sw_p95"].mean()) for s, gg in g.groupby("seg_len")}
        best = pareto_best(pts)
        for s, (b, p) in pts.items():
            ax.scatter(p, b, marker=markers.get(pat, "^"), s=50, edgecolor="black",
                       facecolor="black" if s in best else "white", zorder=3)
            ax.annotate(f"{s}s", (p, b), textcoords="offset points", xytext=(5, 3), fontsize=8)
        ax.scatter([], [], marker=markers.get(pat, "^"), facecolor="white", edgecolor="black", label=pat)
    ax.set_xlabel("p95 switch delay (s)")
    ax.set_ylabel("Byte hit rate")
    ax.set_title("F3: BHR vs switch delay at d=5 (filled = best)")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out, "F3_bhr_vs_delay")
    plt.close(fig)


def fig_f4(M, out):
    plt = _plt()
    ok = M[M["status"] == "ok"]
    t2, t4 = ok[ok["grid"] == "t2_depth"], ok[ok["grid"] == "t4_cache"]
    if t4.empty:
        return
    fig, ax = plt.subplots(figsize=(4.8, 3.4))
    series = [("A 25%", t4[(t4["cache_basis"] == "d1") & (t4["cache_frac"] == 0.25)], ":^"),
              ("A 50%", t2, "-o"),
              ("A 75%", t4[(t4["cache_basis"] == "d1") & (t4["cache_frac"] == 0.75)], "-.v"),
              ("B 50%", pd.concat([t4[t4["cache_basis"] == "own"], t2[t2["depth"] == 1]]), "--s")]
    for label, g, style in series:
        if g.empty:
            continue
        xs, mu, err = [], [], []
        for d in sorted(g["depth"].unique()):
            m, lo, hi, n = mean_ci(g[g["depth"] == d]["bhr"])
            xs.append(d), mu.append(m), err.append(0 if math.isnan(lo) else m - lo)
        ax.errorbar(xs, mu, yerr=err, fmt=style, color="black", capsize=3, label=label,
                    markerfacecolor="white")
    ax.set_xticks([1, 3, 5, 7])
    ax.set_xlabel("Ladder depth d (levels)")
    ax.set_ylabel("Byte hit rate")
    ax.set_title("F4: cache size and Alternative B")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out, "F4_cache_sizes")
    plt.close(fig)


# ---------------------------------------------------------------- main

def find_runs(root):
    """{"grid/run_id": folder}. The grid is part of the key: the pilot and T2 share run ids."""
    return {f"{p.parent.parent.name}/{p.parent.name}": p.parent
            for p in sorted(Path(root).glob("*/*/config.json")) if (p.parent / "requests.csv").exists()}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="runs")
    ap.add_argument("--out", default="results")
    ap.add_argument("--no-lru", action="store_true")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    run_dirs = find_runs(args.runs)
    if not run_dirs:
        print("no runs found under", args.runs)
        return 1
    rows = []
    for i, (rid, rd) in enumerate(run_dirs.items(), 1):
        rows.append(run_metrics(rd, with_lru=not args.no_lru))
        print(f"\r  analyzed {i}/{len(run_dirs)}", end="", flush=True)
    print()
    M = pd.DataFrame(rows)
    M.to_csv(out / "metrics.csv", index=False)
    C, notes = comparisons(M)
    C.to_csv(out / "comparisons.csv", index=False)
    fig_f1(M, out)
    fig_f2(M, run_dirs, out)
    fig_f3(M, out)
    fig_f4(M, out)

    checks = []
    bad_count = M[M["count_mismatch"] > 0]
    checks.append(f"edge/viewer count match: {len(M) - len(bad_count)}/{len(M)} runs")
    if "lru_bhr_diff" in M:
        far = M[M["lru_bhr_diff"].abs() > 0.03]
        checks.append(f"C7 LRU replay within 3 points: {len(M) - len(far)}/{len(M)} runs "
                      f"(max diff {M['lru_bhr_diff'].abs().max():.4f})")
    checks.append(f"failed runs: {int((M['status'] != 'ok').sum())}")
    text = "\n".join(["# Results summary", "", "## Checks", *[f"- {c}" for c in checks],
                      "", "## Findings", *[f"- {n}" for n in notes]])
    (out / "summary.md").write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
