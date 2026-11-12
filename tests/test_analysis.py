"""분석기 테스트: 가짜 지표 표로 짝지은 비교, H1/H2 판정, RQ3, 그림 F1, F3, F4를 확인한다."""
import numpy as np
import pandas as pd

from abrlab.analyze import comparisons, fig_f1, fig_f3, fig_f4, mean_ci, paired, pareto_best


def synthetic():
    """가짜 T2, T3 실행 결과. 깊이가 깊을수록 BHR이 낮고, 세그먼트 길이는 BHR을 거의 안 바꾼다."""
    rows = []
    rng = np.random.default_rng(0)
    for seed in range(1, 6):
        for d, b in ((1, 0.60), (3, 0.50), (5, 0.45), (7, 0.40)):
            rows.append(dict(grid="t2_depth", status="ok", seed=seed, depth=d, seg_len=4, pattern="stable",
                             policy="A", cache_basis="d1", cache_frac=0.5, bhr=b + rng.normal(0, 0.005),
                             req_hr=b - 0.05, avg_bitrate_kbps=2000, origin_seg_bytes=1e9 * (1 - b)))
        for s, p95 in ((2, 3.0), (4, 4.5), (6, 6.0), (10, 9.0)):
            for pat in ("stable", "drop", "changing"):
                if pat == "stable":
                    sw_p95 = np.nan          # stable은 전환이 없다
                else:
                    sw_p95 = p95
                rows.append(dict(grid="t3_seglen", status="ok", seed=seed, depth=5, seg_len=s, pattern=pat,
                                 policy="A", cache_basis="d1", cache_frac=0.5,
                                 bhr=0.45 + 0.002 * s + rng.normal(0, 0.003),
                                 sw_p95=sw_p95, sw_mean=p95 / 2))
    return pd.DataFrame(rows)


def test_mean_ci_and_paired():
    mu, lo, hi, n = mean_ci([1.0, 2.0, 3.0])
    assert mu == 2.0 and n == 3 and lo < 2.0 < hi
    M = synthetic()
    r = paired(M[M.grid == "t2_depth"], {"depth": 7}, {"depth": 3}, "bhr")
    assert r["n"] == 5
    assert r["ci_hi"] < 0                    # d=7이 d=3보다 확실히 낮다


def test_pareto_best():
    pts = {2: (0.40, 3.0), 4: (0.41, 4.0), 6: (0.39, 6.0)}
    assert pareto_best(pts) == [2, 4]        # 6은 2보다 BHR도 낮고 지연도 길다


def test_comparisons_and_figures(tmp_path):
    M = synthetic()
    C, notes = comparisons(M)
    found_h1 = False
    found_h2 = False
    found_rq3 = False
    for n in notes:
        if n.startswith("H1") and n.endswith("-> supported"):
            found_h1 = True
        if n.startswith("H2 BHR part") and "holds" in n:
            found_h2 = True
        if n.startswith("RQ3"):
            found_rq3 = True
    assert found_h1 and found_h2 and found_rq3

    fig_f1(M, tmp_path)
    fig_f3(M, tmp_path)
    fig_f4(M, tmp_path)   # T4가 없으면 그림을 안 그리고, 오류도 없어야 한다
    assert (tmp_path / "F1_bhr_vs_depth.png").exists()
    assert (tmp_path / "F3_bhr_vs_delay.png").exists()
