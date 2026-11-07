"""Analyzer outputs on a synthetic metrics table: paired comparisons, H1/H2
verdicts, RQ3 best settings, and that F1, F3, F4 are drawn."""
import numpy as np
import pandas as pd

from abrlab.analyze import comparisons, fig_f1, fig_f3, fig_f4, mean_ci, paired, pareto_best


def synthetic():
    rows = []
    rng = np.random.default_rng(0)
    for seed in range(1, 6):
        for d, b in ((1, 0.60), (3, 0.50), (5, 0.45), (7, 0.40)):
            rows.append(dict(grid="t2_depth", status="ok", seed=seed, depth=d, seg_len=4, pattern="stable",
                             policy="A", cache_basis="d1", cache_frac=0.5, bhr=b + rng.normal(0, 0.005),
                             req_hr=b - 0.05, avg_bitrate_kbps=2000, origin_seg_bytes=1e9 * (1 - b)))
        for s, p95 in ((2, 3.0), (4, 4.5), (6, 6.0), (10, 9.0)):
            for pat in ("stable", "drop", "changing"):
                rows.append(dict(grid="t3_seglen", status="ok", seed=seed, depth=5, seg_len=s, pattern=pat,
                                 policy="A", cache_basis="d1", cache_frac=0.5,
                                 bhr=0.45 + 0.002 * s + rng.normal(0, 0.003),
                                 sw_p95=np.nan if pat == "stable" else p95, sw_mean=p95 / 2))
    return pd.DataFrame(rows)


def test_mean_ci_and_paired():
    mu, lo, hi, n = mean_ci([1.0, 2.0, 3.0])
    assert mu == 2.0 and n == 3 and lo < 2.0 < hi
    M = synthetic()
    r = paired(M[M.grid == "t2_depth"], {"depth": 7}, {"depth": 3}, "bhr")
    assert r["n"] == 5 and r["ci_hi"] < 0


def test_pareto_best():
    pts = {2: (0.40, 3.0), 4: (0.41, 4.0), 6: (0.39, 6.0)}
    assert pareto_best(pts) == [2, 4]        # 6 is worse than 2 on both


def test_comparisons_and_figures(tmp_path):
    M = synthetic()
    C, notes = comparisons(M)
    assert any(n.startswith("H1") and n.endswith("-> supported") for n in notes)
    assert any(n.startswith("H2 BHR part") and "holds" in n for n in notes)
    assert any(n.startswith("RQ3") for n in notes)
    fig_f1(M, tmp_path)
    fig_f3(M, tmp_path)
    fig_f4(M, tmp_path)   # no T4 runs -> no figure, no error
    assert (tmp_path / "F1_bhr_vs_depth.png").exists() and (tmp_path / "F3_bhr_vs_delay.png").exists()
