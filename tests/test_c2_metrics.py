"""테스트 C2 (정상, M6): 손으로 만든 10줄 로그로 hit rate 계산을 확인한다.

만든 로그 (warm-up = 120초)
- 1~2번 줄: 10초, 20초 → warm-up 안이라 빠져야 한다
- 3~6번 줄: HIT, 200KB씩 4개
- 7~10번 줄: MISS, 100KB씩 4개
정답: 남는 요청 8개, request hit rate = 4/8 = 0.5, BHR = 800KB / 1200KB = 0.667
"""
import csv
import json

from abrlab.analyze import run_metrics
from abrlab.viewer import REQ_FIELDS


def test_c2_hand_made_log(tmp_path):
    # (요청 시간, HIT/MISS, 바이트)
    plan = [(10, "MISS", 100_000), (20, "HIT", 200_000)]
    for i in range(4):
        plan.append((130 + i, "HIT", 200_000))
    for i in range(4):
        plan.append((140 + i, "MISS", 100_000))

    # 시청자 기록(requests.csv)과 엣지 로그(edge.log)를 같은 요청 ID로 만든다
    rows = []
    edge_lines = []
    for i, (t, cache, b) in enumerate(plan):
        rid = f"r{i}"
        url = f"/s4/clip00/l4/seg{i:03d}.ts"
        rows.append({"req_id": rid, "viewer": 0, "clip": 0, "kind": "seg", "level": 4, "seg": i,
                     "url": url, "bw_kbps": 5000, "t_sched": t, "t_req": t,
                     "t_first": t, "t_done": t + 1, "bytes": b, "status": 200, "x_cache": cache,
                     "stall_s": 0, "startup_s": "", "error": ""})
        edge_lines.append(f"{1000 + t}.000 {rid} {url} {cache} 200 {b} 1.000")

    with open(tmp_path / "requests.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=REQ_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    (tmp_path / "edge.log").write_text("\n".join(edge_lines) + "\n")
    (tmp_path / "config.json").write_text(json.dumps(
        {"run_id": "c2", "grid": "test", "seed": 1, "warmup": 120, "duration": 600, "depth": 1,
         "seg_len": 4, "pattern": "stable", "policy": "A", "cache_frac": 0.5, "cache_basis": "d1",
         "viewers": 1}))

    m = run_metrics(tmp_path, with_lru=False)
    assert m["n_seg"] == 8                          # 1~2번 줄이 빠졌다
    assert abs(m["req_hr"] - 4 / 8) < 1e-9
    assert abs(m["bhr"] - 800 / 1200) < 1e-9
    assert m["count_mismatch"] == 0                 # 시청자 10줄 = 엣지 10줄
