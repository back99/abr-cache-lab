"""A small byte-limited LRU cache, used to replay a run's request trace (test C7).

If the replay's byte hit rate is close to nginx's, the nginx cache is doing what
we think it does (size-limited LRU on the URI).
"""

from collections import OrderedDict

BLOCK = 4096
HEADER = 1024  # nginx stores a small header with each cached file


def disk_size(nbytes):
    """Bytes a cached file takes on disk (rounded up to 4 KiB blocks)."""
    return -(-(nbytes + HEADER) // BLOCK) * BLOCK


class LRUCache:
    def __init__(self, capacity_bytes):
        self.capacity = capacity_bytes
        self.used = 0
        self.items = OrderedDict()

    def request(self, key, nbytes):
        """Returns True on a hit. On a miss the object is stored and old objects
        are evicted until the cache fits."""
        if key in self.items:
            self.items.move_to_end(key)
            return True
        size = disk_size(nbytes)
        self.items[key] = size
        self.used += size
        while self.used > self.capacity and len(self.items) > 1:
            _, s = self.items.popitem(last=False)
            self.used -= s
        return False


def replay(trace, capacity_bytes, measure_from=0.0):
    """trace: iterable of (t, key, nbytes, is_segment) in request order.
    Returns (byte hit rate, request hit rate) over segments with t >= measure_from."""
    c = LRUCache(capacity_bytes)
    hb = tb = hr = tr = 0
    for t, key, nbytes, is_seg in trace:
        hit = c.request(key, nbytes)
        if is_seg and t >= measure_from:
            tr += 1
            tb += nbytes
            if hit:
                hr += 1
                hb += nbytes
    return (hb / tb if tb else float("nan")), (hr / tr if tr else float("nan"))
