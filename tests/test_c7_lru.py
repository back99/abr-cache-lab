"""C7 (normal, M6): LRU replay. Unit test of the LRU, and the real check on runs
that exist (nginx BHR and replay BHR within 3 points)."""
from pathlib import Path

import pytest

from abrlab.lru import LRUCache, disk_size, replay

ROOT = Path(__file__).resolve().parents[1]


def test_lru_evicts_least_recent():
    c = LRUCache(3 * disk_size(1000))
    for k in "abc":
        assert not c.request(k, 1000)
    assert c.request("a", 1000)          # a is now most recent
    assert not c.request("d", 1000)      # evicts b
    assert c.request("a", 1000) and c.request("c", 1000)
    assert not c.request("b", 1000)


def test_replay_measures_after_warmup():
    trace = [(0, "x", 100, True), (1, "x", 100, True), (2, "y", 100, True)]
    bhr, rhr = replay(trace, 10**6, measure_from=1)
    assert rhr == 0.5 and bhr == 0.5


def _real_runs():
    return sorted(p.parent for p in (ROOT / "runs").glob("*/*/edge.log")) if (ROOT / "runs").exists() else []


@pytest.mark.skipif(not _real_runs(), reason="no runs yet (run `make pilot` first)")
def test_c7_replay_matches_nginx_on_real_runs():
    from abrlab.analyze import run_metrics
    for rd in _real_runs()[:3]:
        m = run_metrics(rd)
        assert abs(m["lru_bhr_diff"]) <= 0.03, (rd.name, m["bhr"], m["lru_bhr"])
