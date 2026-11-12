"""시청자 만들기: 시작 시간, 볼 영상(Zipf 인기도), 대역폭 패턴.

이 파일이 하는 일
- 시청자 한 명 한 명의 "계획"(ViewerPlan)을 만든다.
  언제 시작하는지, 대역폭이 언제 얼마인지, 어떤 영상을 어떤 순서로 보는지.
- 모든 값은 seed(난수 씨앗)로만 정해진다. 실행 중의 시간이나 속도와는 상관없다.
  그래서 seed가 같으면 설정(사다리 깊이, 세그먼트 길이)이 달라도 똑같은 시청자가 나온다.
  이것 덕분에 설정끼리 "같은 시청자"로 짝지어(paired) 비교할 수 있다.
"""

import numpy as np

KBPS_MIN = 300               # 시청자 대역폭의 최솟값 (0.3 Mbps)
KBPS_MAX = 10000             # 시청자 대역폭의 최댓값 (10 Mbps)
START_WINDOW_S = 60          # 시청자는 실행 시작 후 0~60초 사이의 아무 때나 시작한다
CHANGE_EVERY_S = 60          # "changing" 패턴: 대역폭이 60초마다 바뀐다
MAX_CLIPS_PER_VIEWER = 50    # 시청자 한 명이 볼 영상 목록의 길이 (10분 안에 다 못 볼 만큼 넉넉히)


def zipf_probs(n, alpha):
    """영상마다 선택될 확률(Zipf 분포)을 만든다.

    하는 일: 인기 순위가 k등인 영상의 확률을 1 / k^alpha 에 비례하게 만든다.
             0번 영상이 1등(가장 인기), 1번이 2등, ... 이다.
    입력:
        n     - 영상 수 (30)
        alpha - Zipf 지수 (0.8). 클수록 인기 영상에 더 몰린다.
    출력:
        길이 n의 확률 배열 (합이 1). 예: [0.12, 0.07, 0.05, ...]
    """
    ranks = np.arange(1, n + 1)        # [1, 2, 3, ..., n]
    weights = 1.0 / ranks ** alpha     # 순위별 가중치: 1/1^0.8, 1/2^0.8, ...
    return weights / weights.sum()     # 합이 1이 되도록 나눈다


class ViewerPlan:
    """시청자 한 명의 계획.

    가지고 있는 값:
        vid   - 시청자 번호 (0, 1, 2, ...)
        start - 시작 시간(초). 실행 시작 후 이 시간에 첫 영상을 요청한다.
        bw    - 대역폭 일정. [(시간, kbps), ...] 형태이고 시간 순서로 정렬되어 있다.
                첫 항목은 항상 시간 0이다. 예: [(0.0, 5000), (250.3, 2500)]
        clips - 볼 영상 번호 목록 (보는 순서대로). 예: [0, 3, 0, 12, ...]
    """

    def __init__(self, vid, start, bw, clips):
        self.vid = vid
        self.start = start
        self.bw = bw
        self.clips = clips

    def bw_at(self, t):
        """시간 t(초)에 이 시청자의 대역폭(kbps)을 돌려준다.

        하는 일: 대역폭 일정에서 t 이전의 마지막 값을 찾는다.
        입력: t - 실행 시작부터의 시간(초)
        출력: 대역폭(kbps). 예: 5000
        """
        current = self.bw[0][1]
        for change_time, kbps in self.bw:
            if change_time <= t:
                current = kbps
            else:
                break        # 일정이 시간 순서라 더 볼 필요가 없다
        return current

    def last_change_before(self, t):
        """시간 t(초) 이전에 대역폭이 마지막으로 바뀐 시간을 돌려준다.

        하는 일: 화질 전환 지연(switch delay)을 잴 때 "대역폭이 바뀐 순간"으로 쓴다.
        입력: t - 실행 시작부터의 시간(초)
        출력: 마지막 변경 시간(초). 한 번도 안 바뀌었으면 0.0
        """
        last = 0.0
        for change_time, kbps in self.bw[1:]:    # 첫 항목(시간 0)은 "변경"이 아니라서 뺀다
            if change_time <= t:
                last = change_time
        return last


def make_plans(seed, viewers, clips, alpha, pattern, duration, warmup):
    """시청자 전원의 계획을 만든다.

    하는 일: 시청자마다 시작 시간, 처음 대역폭, 대역폭 변화, 볼 영상 목록을 정한다.
    입력:
        seed     - 난수 씨앗 (1~5)
        viewers  - 시청자 수 (200)
        clips    - 영상 수 (30)
        alpha    - Zipf 지수 (0.8)
        pattern  - 대역폭 패턴: "stable"(그대로), "drop"(한 번 절반으로), "changing"(60초마다 새 값)
        duration - 실행 길이(초) (600)
        warmup   - 분석에서 버리는 처음 구간(초) (120)
    출력:
        ViewerPlan 목록 (길이 = viewers)
    """
    probs = zipf_probs(clips, alpha)
    plans = []

    for v in range(viewers):
        # 시청자마다, 용도마다 따로 난수 생성기를 쓴다.
        # 그래서 예를 들어 패턴을 바꿔도 시작 시간과 영상 목록은 그대로다.
        r_base = np.random.default_rng([seed, v, 0])   # 시작 시간, 처음 대역폭
        r_clip = np.random.default_rng([seed, v, 1])   # 볼 영상 목록
        r_pat = np.random.default_rng([seed, v, 2])    # 대역폭 변화

        start = float(r_base.uniform(0, START_WINDOW_S))           # 0~60초 중 아무 때
        bw0 = int(r_base.integers(KBPS_MIN, KBPS_MAX + 1))         # 300~10000 kbps 중 아무 값
        bw = [(0.0, bw0)]

        if pattern == "stable":
            # 대역폭이 끝까지 그대로
            pass

        elif pattern == "drop":
            # 한 번만 절반으로 떨어진다. 떨어지는 시간은 측정 구간(warm-up 이후) 안에서 고른다.
            earliest = start + 30
            if earliest < warmup:
                earliest = warmup
            latest = duration - 60
            if latest < earliest + 1:
                latest = earliest + 1
            t = float(r_pat.uniform(earliest, latest))
            half = bw0 // 2
            if half < 1:
                half = 1
            bw.append((t, half))

        elif pattern == "changing":
            # 첫 변화는 시작 후 30~90초 중 아무 때, 그 뒤로는 60초마다 새 대역폭.
            # 첫 변화 시간을 무작위로 해서, 변화가 영상(120초)이 끝나는 순간과 겹치지 않게 한다.
            t = start + float(r_pat.uniform(30, 30 + CHANGE_EVERY_S))
            while t < duration:
                new_kbps = int(r_pat.integers(KBPS_MIN, KBPS_MAX + 1))
                bw.append((t, new_kbps))
                t = t + CHANGE_EVERY_S

        else:
            raise ValueError(f"unknown pattern {pattern}")

        # 볼 영상 목록: Zipf 확률로 50개를 뽑는다 (같은 영상이 여러 번 나올 수 있다)
        picked = r_clip.choice(clips, size=MAX_CLIPS_PER_VIEWER, p=probs)
        clip_list = []
        for c in picked:
            clip_list.append(int(c))

        plans.append(ViewerPlan(vid=v, start=start, bw=bw, clips=clip_list))

    return plans
