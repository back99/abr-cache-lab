"""크기 제한이 있는 간단한 LRU 캐시. 실행의 요청 기록을 다시 재생할 때 쓴다 (테스트 C7).

이 파일이 하는 일
- 엣지 캐시(Varnish)와 같은 크기의 LRU 캐시를 Python으로 직접 만든다.
- 실제 실행에서 시청자가 보낸 요청을 순서대로 이 캐시에 넣어보고 hit rate를 계산한다.
- 이 값이 Varnish의 hit rate와 거의 같으면, Varnish가 우리 생각대로
  "크기가 고정된 LRU 캐시"로 동작했다는 증거가 된다.

LRU (Least Recently Used): 캐시가 꽉 차면 "가장 오래 안 쓴 것"부터 지운다.
"""

from collections import OrderedDict

BLOCK = 4096    # 캐시 파일은 4KB 단위로 저장 공간을 차지한다
HEADER = 1024   # 캐시는 파일마다 작은 머리 정보를 같이 저장한다 (약 1KB로 잡음)


def disk_size(nbytes):
    """파일 하나가 캐시에서 실제로 차지하는 크기를 계산한다.

    하는 일: (파일 크기 + 머리 정보)를 4KB 단위로 올림한다.
    입력: nbytes - 파일 크기(바이트). 예: 1000
    출력: 차지하는 크기(바이트). 예: 4096
    """
    total = nbytes + HEADER
    blocks = total // BLOCK          # 4KB 블록 몇 개가 꽉 차는지
    if total % BLOCK != 0:           # 남는 부분이 있으면 블록 하나 더
        blocks = blocks + 1
    return blocks * BLOCK


class LRUCache:
    """크기 제한이 있는 LRU 캐시.

    가지고 있는 값:
        capacity - 최대 크기(바이트)
        used     - 지금 쓰고 있는 크기(바이트)
        items    - 저장된 파일들. {키(URL): 차지하는 크기}
                   OrderedDict는 넣은 순서를 기억하는 딕셔너리다.
                   맨 앞 = 가장 오래 안 쓴 것, 맨 뒤 = 가장 최근에 쓴 것.
    """

    def __init__(self, capacity_bytes):
        self.capacity = capacity_bytes
        self.used = 0
        self.items = OrderedDict()

    def request(self, key, nbytes):
        """파일 하나를 요청한다.

        하는 일:
            캐시에 있으면 HIT: 그 파일을 "가장 최근에 씀"으로 옮긴다.
            캐시에 없으면 MISS: 파일을 저장하고, 크기를 넘으면 가장 오래 안 쓴 파일부터 지운다.
        입력:
            key    - 파일의 URL. 예: "/s4/clip07/l5/seg012.ts"
            nbytes - 파일 크기(바이트)
        출력:
            True(HIT) 또는 False(MISS)
        """
        if key in self.items:
            self.items.move_to_end(key)      # 맨 뒤(가장 최근)로 옮긴다
            return True

        size = disk_size(nbytes)
        self.items[key] = size               # 맨 뒤에 새로 넣는다
        self.used = self.used + size

        # 크기를 넘으면 맨 앞(가장 오래 안 쓴 것)부터 지운다. 방금 넣은 하나는 남긴다.
        while self.used > self.capacity and len(self.items) > 1:
            oldest_key, oldest_size = self.items.popitem(last=False)   # 맨 앞 하나를 꺼낸다
            self.used = self.used - oldest_size
        return False


def replay(trace, capacity_bytes, measure_from=0.0):
    """요청 기록을 LRU 캐시에 순서대로 넣어보고 hit rate를 계산한다.

    하는 일: 모든 요청을 캐시에 넣되, hit rate는 세그먼트 요청 중 measure_from 이후 것만 센다.
             (warm-up 구간의 요청도 캐시에는 넣어야 그 뒤 상태가 실제와 같아진다.)
    입력:
        trace          - 요청 목록. 각 항목은 (요청 시간, URL, 바이트, 세그먼트인지 True/False). 시간 순서.
        capacity_bytes - 캐시 크기(바이트)
        measure_from   - 이 시간(초)부터 센다 (보통 warm-up 120초)
    출력:
        (byte hit rate, request hit rate). 센 요청이 없으면 nan
    """
    cache = LRUCache(capacity_bytes)
    hit_bytes = 0
    total_bytes = 0
    hit_count = 0
    total_count = 0

    for t, key, nbytes, is_seg in trace:
        hit = cache.request(key, nbytes)
        if is_seg and t >= measure_from:
            total_count = total_count + 1
            total_bytes = total_bytes + nbytes
            if hit:
                hit_count = hit_count + 1
                hit_bytes = hit_bytes + nbytes

    if total_bytes > 0:
        byte_hit_rate = hit_bytes / total_bytes
    else:
        byte_hit_rate = float("nan")
    if total_count > 0:
        request_hit_rate = hit_count / total_count
    else:
        request_hit_rate = float("nan")
    return byte_hit_rate, request_hit_rate
