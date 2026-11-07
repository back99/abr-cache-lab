# Design changes found while building T1

## 1. Edge cache: Varnish instead of nginx proxy_cache

**What I saw.** Smoke run on small content (6 clips, 40 viewers, 120 s), cache
limit 26 MB (`max_size=26358k`). The cache folder size, logged every second,
went up and down with a period of exactly 10 s:

```
t(s):  20   25   29 | 30   35   39 | 40   45   49 | 50   55   59 | 60
MB:    25   54   81 | 25   77  115 | 26   97  145 | 24  102  156 | 25
```

nginx's cache manager checks `max_size` only when it wakes up, and it sleeps
up to 10 s between checks. Between checks the cache can grow by 10 s of miss
traffic. Here the peak was 156 to 167 MB, six times the limit.

**Why it matters.** The extra space gives extra hits: nginx byte hit rate was
21.2%, but a strict LRU of 26 MB replayed on the same trace (test C7) gave 4.5%.
The overshoot depends on the miss traffic, and the miss traffic depends on the
ladder, so the "same cache size for every ladder" rule (Section 6 of the plan)
would not hold. Test C4 in the plan only passed because it waited 12 s.

**Change.** The edge is now Varnish 7.1 with file storage of a fixed size.
When the storage is full, Varnish evicts least recently used objects before it
stores the new one (`lru_interval=0` so every hit moves the object). Request
coalescing (many viewers asking for one new segment -> one origin request) is
built in, like `proxy_cache_lock`. Fastly's CDN is also built on Varnish.

**Check after the change.**

| Run | Limit | Max used | BHR | LRU replay BHR |
|---|---|---|---|---|
| smoke, 40 viewers, 120 s | 26.99 MB | 26.92 MB | 4.25% | 4.25% |
| stress, 200 viewers, 600 s | 26.99 MB | 26.91 MB | 6.93% | 6.33% |

C4 now checks that the cache is never above its limit (every second), not only
at the end.

## 2. Fallback origin for risk R1

The cloud test machine has no `sch_netem` kernel module, so `tc netem` fails
there. `ORIGIN_IMPL=python` replaces the nginx origin with a small Python server
(`src/abrlab/origin_app.py`) that waits 50 ms before each response. netem also
slows the TCP transfer itself (50 ms RTT); the Python origin does not, so a MISS
download is a little faster. On a laptop where netem works, the nginx origin
is used.

## 3. "Changing" bandwidth pattern

Clips are 120 s and changes come every 60 s. If the first change came exactly
60 s after the viewer starts, every second change would fall on a clip end and
the viewer would just start the next clip at the new level (no switch event).
The first change now comes at a random time 30 to 90 s after the start, then
every 60 s.

## 4. Load check (200 viewers, 600 s, 2-core cloud VM)

32,590 requests, 0 errors, viewer CPU max 29%, event-loop lag p95 1.2 ms,
request send delay p95 2.5 ms. Edge and viewer request counts matched exactly.
