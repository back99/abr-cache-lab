"""C2 (normal, M6): hit rates on a hand-made log of 10 lines."""
import csv
import json

from abrlab.analyze import run_metrics
from abrlab.viewer import REQ_FIELDS


def test_c2_hand_made_log(tmp_path):
    rows, edge = [], []
    plan = [(10, "MISS", 100_000), (20, "HIT", 200_000)]            # lines 1-2: warm-up
    plan += [(130 + i, "HIT", 200_000) for i in range(4)]            # 4 HIT of 200 KB
    plan += [(140 + i, "MISS", 100_000) for i in range(4)]           # 4 MISS of 100 KB
    for i, (t, cache, b) in enumerate(plan):
        rid = f"r{i}"
        rows.append({"req_id": rid, "viewer": 0, "clip": 0, "kind": "seg", "level": 4, "seg": i,
                     "url": f"/s4/clip00/l4/seg{i:03d}.ts", "bw_kbps": 5000, "t_sched": t, "t_req": t,
                     "t_first": t, "t_done": t + 1, "bytes": b, "status": 200, "x_cache": cache,
                     "stall_s": 0, "startup_s": "", "error": ""})
        edge.append(f"{1000 + t}.000 {rid} /s4/clip00/l4/seg{i:03d}.ts {cache} 200 {b} 1.000")
    with open(tmp_path / "requests.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REQ_FIELDS)
        w.writeheader()
        w.writerows(rows)
    (tmp_path / "edge.log").write_text("\n".join(edge) + "\n")
    (tmp_path / "config.json").write_text(json.dumps(
        {"run_id": "c2", "grid": "test", "seed": 1, "warmup": 120, "duration": 600, "depth": 1,
         "seg_len": 4, "pattern": "stable", "policy": "A", "cache_frac": 0.5, "cache_basis": "d1",
         "viewers": 1}))
    m = run_metrics(tmp_path, with_lru=False)
    assert m["n_seg"] == 8                      # lines 1-2 dropped
    assert abs(m["req_hr"] - 4 / 8) < 1e-9
    assert abs(m["bhr"] - 800 / 1200) < 1e-9
    assert m["count_mismatch"] == 0
