"""테스트 C7 (정상, M6): LRU 재생.

1) LRU 캐시 자체가 맞게 동작하는지 (가장 오래 안 쓴 것부터 지우는지)
2) 실제 실행이 있으면: Varnish의 BHR과 같은 요청을 LRU로 재생한 BHR의 차이가 3%p 이내인지
"""
from pathlib import Path

import pytest

from abrlab.lru import LRUCache, disk_size, replay

ROOT = Path(__file__).resolve().parents[1]


def test_lru_evicts_least_recent():
    cache = LRUCache(3 * disk_size(1000))     # 파일 3개만 들어가는 캐시
    for key in "abc":
        assert not cache.request(key, 1000)  # a, b, c: 처음이라 MISS
    assert cache.request("a", 1000)          # a: HIT, 이제 a가 가장 최근
    assert not cache.request("d", 1000)      # d: MISS, 가장 오래 안 쓴 b가 지워진다
    assert cache.request("a", 1000)
    assert cache.request("c", 1000)
    assert not cache.request("b", 1000)      # b는 지워졌으니 MISS


def test_replay_measures_after_warmup():
    # x(0초, warm-up이라 안 셈), x(1초, HIT), y(2초, MISS) → 센 것 2개 중 HIT 1개
    trace = [(0, "x", 100, True), (1, "x", 100, True), (2, "y", 100, True)]
    bhr, rhr = replay(trace, 10**6, measure_from=1)
    assert rhr == 0.5
    assert bhr == 0.5


def _real_runs():
    """실제 실행 폴더 목록 (edge.log가 있는 것). 없으면 빈 목록."""
    if not (ROOT / "runs").exists():
        return []
    folders = []
    for p in (ROOT / "runs").glob("*/*/edge.log"):
        folders.append(p.parent)
    return sorted(folders)


@pytest.mark.skipif(not _real_runs(), reason="no runs yet (run `make pilot` first)")
def test_c7_replay_matches_nginx_on_real_runs():
    from abrlab.analyze import run_metrics
    for folder in _real_runs()[:3]:
        m = run_metrics(folder)
        assert abs(m["lru_bhr_diff"]) <= 0.03, (folder.name, m["bhr"], m["lru_bhr"])
