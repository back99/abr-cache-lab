"""테스트 C3 (경계값, M4): 화질 선택 규칙(pick_level)의 80% 경계.

d=7 사다리에서
- 100 kbps   : 맞는 단계가 없다 → 가장 낮은 0.2 Mbps
- 1500 kbps  : 80%가 정확히 1200이다. 1200은 1200보다 "낮지" 않다 → 1.2가 아니라 0.8 Mbps
- 10000 kbps : 80%가 8000 → 가장 높은 6.0 Mbps
"""
from abrlab.ladder import LADDERS, LEVEL_KBPS, ladder_for_clip, pick_level


def kbps(level):
    """단계 번호 → 비트레이트(kbps)"""
    return LEVEL_KBPS[level]


def test_c3_boundaries_d7():
    levels = LADDERS[7]
    assert kbps(pick_level(levels, 100)) == 200
    assert kbps(pick_level(levels, 1500)) == 800
    assert kbps(pick_level(levels, 10000)) == 6000


def test_ladders_are_nested_and_share_ends():
    """작은 사다리는 큰 사다리의 부분집합이고, d>=3은 최저(1번)와 최고(7번) 단계가 같다."""
    assert set(LADDERS[3]) <= set(LADDERS[5]) <= set(LADDERS[7])
    for d in (3, 5, 7):
        assert min(LADDERS[d]) == 1
        assert max(LADDERS[d]) == 7


def test_policy_b_top_20_percent():
    """Policy B: 영상 30개 중 인기 상위 6개(0~5번)만 7단계, 나머지는 3단계."""
    assert ladder_for_clip(7, "B", 0, 30) == LADDERS[7]
    assert ladder_for_clip(7, "B", 5, 30) == LADDERS[7]
    assert ladder_for_clip(7, "B", 6, 30) == LADDERS[3]
