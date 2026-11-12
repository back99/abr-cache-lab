"""화질 단계, 비트레이트 사다리, 시청자의 화질 선택 규칙.

이 파일이 하는 일
- 화질 단계 7개(번호 1~7)의 비트레이트와 해상도를 정한다.
- 사다리 4종류(d = 1, 3, 5, 7)가 어떤 단계를 쓰는지 정한다.
- 시청자가 대역폭을 보고 화질 단계를 고르는 규칙(pick_level)을 제공한다.
- 세그먼트, 플레이리스트의 URL을 만든다.

작은 사다리는 7단계 사다리의 부분집합이다. 그래서 같은 단계의 같은 세그먼트는
어느 사다리에서 쓰든 같은 URL, 같은 파일(캐시 입장에서 같은 객체)이다.
"""

# 화질 단계 번호 -> 비트레이트(kbps). URL의 l5에서 5가 이 번호다.
# 1번이 가장 낮은 화질(0.2 Mbps), 7번이 가장 높은 화질(6.0 Mbps).
LEVEL_KBPS = {1: 200, 2: 400, 3: 800, 4: 1200, 5: 2000, 6: 3500, 7: 6000}

# 화질 단계 번호 -> 해상도(가로, 세로). 영상을 만들 때(content.py)만 쓴다.
LEVEL_RES = {
    1: (320, 180),
    2: (480, 270),
    3: (640, 360),
    4: (768, 432),
    5: (960, 540),
    6: (1280, 720),
    7: (1920, 1080),
}

# 사다리 깊이 d -> 그 사다리가 쓰는 화질 단계 번호 목록.
# d=1은 기준선(단계가 하나라 시청자가 나뉘지 않음).
# d=3, 5, 7은 모두 최저(1번, 0.2 Mbps)와 최고(7번, 6.0 Mbps)가 같다.
# 그래서 hit rate 차이는 "최고 화질 차이"가 아니라 "단계 수 차이"에서 나온다.
LADDERS = {
    1: [4],
    3: [1, 4, 7],
    5: [1, 3, 4, 6, 7],
    7: [1, 2, 3, 4, 5, 6, 7],
}

# Policy B(T5)에서 전체 사다리를 받는 인기 영상의 비율: 상위 20%
POLICY_B_TOP_FRACTION = 0.2


def pick_level(levels, bw_kbps):
    """시청자가 화질 단계를 고르는 규칙.

    하는 일: 대역폭의 80%보다 "낮은" 단계 중에서 가장 높은 단계를 고른다.
             맞는 단계가 하나도 없으면 가장 낮은 단계를 고른다.
    입력:
        levels  - 이 영상의 사다리(단계 번호 목록). 예: [1, 3, 4, 6, 7]
        bw_kbps - 시청자의 대역폭(kbps, 정수). 예: 5000
    출력:
        고른 단계 번호(정수). 예: 6 (3.5 Mbps)

    80%와 비교할 때 소수(0.8)를 쓰지 않고 양변에 10을 곱해 정수로 계산한다.
    그래야 경계가 정확하다: 1500 kbps의 80%는 정확히 1200이고,
    1200은 1200보다 "낮지" 않으므로 1.2 Mbps 단계는 고르지 않는다 (테스트 C3).
    """
    # 1) 후보 목록 만들기: 비트레이트가 대역폭의 80%보다 낮은 단계만 넣는다
    fits = []
    for lv in levels:                          # 사다리의 단계를 하나씩 꺼내서
        if LEVEL_KBPS[lv] * 10 < bw_kbps * 8:  # 그 비트레이트가 대역폭의 80%보다 작으면
            fits.append(lv)                    # 후보 목록에 넣는다

    # 2) 후보가 하나도 없으면(대역폭이 아주 낮으면): 사다리에서 가장 낮은 단계를 고른다
    if len(fits) == 0:
        lowest = levels[0]
        for lv in levels:
            if LEVEL_KBPS[lv] < LEVEL_KBPS[lowest]:
                lowest = lv
        return lowest

    # 3) 후보가 있으면: 후보 중에서 비트레이트가 가장 높은 단계를 고른다
    best = fits[0]
    for lv in fits:
        if LEVEL_KBPS[lv] > LEVEL_KBPS[best]:
            best = lv
    return best


def ladder_for_clip(depth, policy, clip, n_clips):
    """영상 하나가 제공하는 사다리를 정한다.

    하는 일:
        Policy A - 모든 영상이 같은 사다리(depth)를 쓴다. (T2, T3, T4)
        Policy B - 인기 상위 20% 영상은 7단계, 나머지는 3단계를 쓴다. (T5)
    입력:
        depth   - 사다리 깊이 d (1, 3, 5, 7). Policy A에서만 쓴다.
        policy  - "A" 또는 "B"
        clip    - 영상 번호. 0번이 가장 인기 있는 영상(Zipf 1등)이다.
        n_clips - 전체 영상 수 (30)
    출력:
        단계 번호 목록. 예: [1, 4, 7]
    """
    if policy == "A":
        return LADDERS[depth]

    if policy == "B":
        n_top = round(n_clips * POLICY_B_TOP_FRACTION)  # 인기 상위 영상 수. 30개면 6개
        if n_top < 1:
            n_top = 1
        if clip < n_top:          # 0~5번 영상 (인기 상위 20%)
            return LADDERS[7]     # 7단계 사다리
        else:                     # 나머지 영상
            return LADDERS[3]     # 3단계 사다리

    raise ValueError(f"unknown policy {policy}")


def master_name(levels):
    """사다리에 맞는 master playlist 파일 이름을 돌려준다.

    입력: levels - 단계 번호 목록. 예: [1, 4, 7]
    출력: 파일 이름. 예: "master_d3.m3u8"
    """
    for d, lv in LADDERS.items():
        if lv == list(levels):
            return f"master_d{d}.m3u8"
    raise ValueError(f"no master playlist for levels {levels}")


def seg_url(seg_len, clip, level, idx):
    """세그먼트 URL을 만든다. 이 URL이 캐시 키다.

    입력: seg_len - 세그먼트 길이(초), clip - 영상 번호, level - 단계 번호, idx - 몇 번째 조각
    출력: 예: seg_url(4, 7, 5, 12) -> "/s4/clip07/l5/seg012.ts"
    """
    return f"/s{seg_len}/clip{clip:02d}/l{level}/seg{idx:03d}.ts"


def media_url(seg_len, clip, level):
    """한 화질 단계의 media playlist(조각 목록) URL을 만든다.

    출력: 예: media_url(4, 7, 5) -> "/s4/clip07/l5/index.m3u8"
    """
    return f"/s{seg_len}/clip{clip:02d}/l{level}/index.m3u8"


def master_url(seg_len, clip, levels):
    """영상의 master playlist(화질 목록) URL을 만든다. 시청자가 영상을 시작할 때 가장 먼저 받는다.

    출력: 예: master_url(4, 7, [1, 4, 7]) -> "/s4/clip07/master_d3.m3u8"
    """
    return f"/s{seg_len}/clip{clip:02d}/{master_name(levels)}"
