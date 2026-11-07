"""C3 (boundary, M4): level choice at the 80% rule."""
from abrlab.ladder import LADDERS, LEVEL_KBPS, ladder_for_clip, pick_level


def kbps(level):
    return LEVEL_KBPS[level]


def test_c3_boundaries_d7():
    lv = LADDERS[7]
    assert kbps(pick_level(lv, 100)) == 200      # nothing fits -> lowest
    assert kbps(pick_level(lv, 1500)) == 800     # 80% = 1200 exactly, not below -> 0.8
    assert kbps(pick_level(lv, 10000)) == 6000


def test_ladders_are_nested_and_share_ends():
    assert set(LADDERS[3]) <= set(LADDERS[5]) <= set(LADDERS[7])
    for d in (3, 5, 7):
        assert min(LADDERS[d]) == 1 and max(LADDERS[d]) == 7


def test_policy_b_top_20_percent():
    assert ladder_for_clip(7, "B", 0, 30) == LADDERS[7]
    assert ladder_for_clip(7, "B", 5, 30) == LADDERS[7]
    assert ladder_for_clip(7, "B", 6, 30) == LADDERS[3]
