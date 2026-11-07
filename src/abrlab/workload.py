"""Viewer workload: start times, Zipf clip choice, bandwidth patterns.

Everything is drawn from the seed only, never from timing, so two runs with the
same seed get the same viewers (same start, bandwidth and clips). This is what
makes the paired comparison between settings valid.
"""

from dataclasses import dataclass, field

import numpy as np

KBPS_MIN = 300     # 0.3 Mbps
KBPS_MAX = 10000   # 10 Mbps
START_WINDOW_S = 60
CHANGE_EVERY_S = 60
MAX_CLIPS_PER_VIEWER = 50


def zipf_probs(n, alpha):
    """Clip 0 has rank 1 (most popular)."""
    w = 1.0 / np.arange(1, n + 1) ** alpha
    return w / w.sum()


@dataclass
class ViewerPlan:
    vid: int
    start: float
    bw: list = field(default_factory=list)      # [(time_s, kbps)], sorted, first at time 0
    clips: list = field(default_factory=list)   # clip ids in watch order

    def bw_at(self, t):
        cur = self.bw[0][1]
        for ts, kbps in self.bw:
            if ts <= t:
                cur = kbps
            else:
                break
        return cur

    def last_change_before(self, t):
        """Time of the most recent bandwidth change at or before t (0 if none)."""
        last = 0.0
        for ts, _ in self.bw[1:]:
            if ts <= t:
                last = ts
        return last


def make_plans(seed, viewers, clips, alpha, pattern, duration, warmup):
    probs = zipf_probs(clips, alpha)
    plans = []
    for v in range(viewers):
        r_base = np.random.default_rng([seed, v, 0])
        r_clip = np.random.default_rng([seed, v, 1])
        r_pat = np.random.default_rng([seed, v, 2])
        start = float(r_base.uniform(0, START_WINDOW_S))
        bw0 = int(r_base.integers(KBPS_MIN, KBPS_MAX + 1))
        bw = [(0.0, bw0)]
        if pattern == "stable":
            pass
        elif pattern == "drop":
            # one drop to half, inside the measured window
            lo = max(start + 30, warmup)
            t = float(r_pat.uniform(lo, max(lo + 1, duration - 60)))
            bw.append((t, max(1, bw0 // 2)))
        elif pattern == "changing":
            # random phase, so changes do not line up with clip ends (clips are 120 s)
            t = start + float(r_pat.uniform(30, 30 + CHANGE_EVERY_S))
            while t < duration:
                bw.append((t, int(r_pat.integers(KBPS_MIN, KBPS_MAX + 1))))
                t += CHANGE_EVERY_S
        else:
            raise ValueError(f"unknown pattern {pattern}")
        seq = [int(c) for c in r_clip.choice(clips, size=MAX_CLIPS_PER_VIEWER, p=probs)]
        plans.append(ViewerPlan(vid=v, start=start, bw=bw, clips=seq))
    return plans
