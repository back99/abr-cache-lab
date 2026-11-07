"""Bitrate ladders and the viewer's level rule.

Level index -> bitrate (kbps). Smaller ladders are subsets of the 7-level ladder,
so a segment URL is the same object no matter which ladder uses it.
"""

LEVEL_KBPS = {1: 200, 2: 400, 3: 800, 4: 1200, 5: 2000, 6: 3500, 7: 6000}

LEVEL_RES = {
    1: (320, 180),
    2: (480, 270),
    3: (640, 360),
    4: (768, 432),
    5: (960, 540),
    6: (1280, 720),
    7: (1920, 1080),
}

# d=1 is a reference (no splitting). d>=3 share the lowest (0.2) and highest (6.0) level.
LADDERS = {
    1: [4],
    3: [1, 4, 7],
    5: [1, 3, 4, 6, 7],
    7: [1, 2, 3, 4, 5, 6, 7],
}

POLICY_B_TOP_FRACTION = 0.2  # top 20% of clips get the full ladder


def pick_level(levels, bw_kbps):
    """Highest level whose bitrate is below 80% of the bandwidth, else the lowest.

    Integer math so that the boundary is exact: 1500 kbps -> 80% is 1200, and
    1200 is not *below* 1200.
    """
    fits = [lv for lv in levels if LEVEL_KBPS[lv] * 10 < bw_kbps * 8]
    if fits:
        return max(fits, key=LEVEL_KBPS.get)
    return min(levels, key=LEVEL_KBPS.get)


def ladder_for_clip(depth, policy, clip, n_clips):
    """Levels a clip offers. Policy A: same ladder for all clips.
    Policy B: full ladder for the most popular 20% of clips, d=3 for the rest.
    Clip 0 is the most popular (Zipf rank 1)."""
    if policy == "A":
        return LADDERS[depth]
    if policy == "B":
        n_top = max(1, round(n_clips * POLICY_B_TOP_FRACTION))
        return LADDERS[7] if clip < n_top else LADDERS[3]
    raise ValueError(f"unknown policy {policy}")


def master_name(levels):
    """File name of the master playlist for a set of levels."""
    for d, lv in LADDERS.items():
        if lv == list(levels):
            return f"master_d{d}.m3u8"
    raise ValueError(f"no master playlist for levels {levels}")


def seg_url(seg_len, clip, level, idx):
    return f"/s{seg_len}/clip{clip:02d}/l{level}/seg{idx:03d}.ts"


def media_url(seg_len, clip, level):
    return f"/s{seg_len}/clip{clip:02d}/l{level}/index.m3u8"


def master_url(seg_len, clip, levels):
    return f"/s{seg_len}/clip{clip:02d}/{master_name(levels)}"
