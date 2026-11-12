"""M4 Viewer simulator: many scripted HLS viewers in one asyncio process.

Each viewer starts at a random time in the first 60 s, picks clips by Zipf
popularity, and has a bandwidth from 0.3 to 10 Mbps. It picks the highest level
below 80% of its bandwidth, limits its own download speed to its bandwidth, and
asks for the next segment at the later of its play time and the end of the last
download. On a bandwidth change it switches at the next segment edge.

    python -m abrlab.viewer --config runs/x/config.json --out runs/x --base-url http://edge
"""

import argparse
import asyncio
import csv
import json
import os
import resource
import sys
import time

import aiohttp

from .ladder import LEVEL_KBPS, ladder_for_clip, master_url, media_url, pick_level, seg_url
from .workload import make_plans

CHUNK = 16384
REQ_FIELDS = ["req_id", "viewer", "clip", "kind", "level", "seg", "url", "bw_kbps",
              "t_sched", "t_req", "t_first", "t_done", "bytes", "status", "x_cache",
              "stall_s", "startup_s", "error"]
SW_FIELDS = ["viewer", "clip", "seg", "old_level", "new_level", "t_change", "t_edge",
             "t_done", "x_cache", "status"]


async def throttled_get(session, url, kbps, headers=None, keep_body=False):
    """GET url and read it no faster than kbps. Returns a dict with timing.
    The limit is the bandwidth at request start (a change during one download
    takes effect from the next request)."""
    rate = kbps * 1000 / 8  # bytes per second
    loop = asyncio.get_running_loop()
    t_req = loop.time()
    res = {"t_req": t_req, "t_first": None, "t_done": None, "bytes": 0,
           "status": None, "x_cache": "", "error": "", "body": b""}
    try:
        async with session.get(url, headers=headers) as r:
            res["status"] = r.status
            res["x_cache"] = r.headers.get("X-Cache", "")
            body = []
            got = 0
            async for chunk in r.content.iter_chunked(CHUNK):
                if res["t_first"] is None:
                    res["t_first"] = loop.time()
                got += len(chunk)
                if keep_body:
                    body.append(chunk)
                wait = got / rate - (loop.time() - t_req)
                if wait > 0:
                    await asyncio.sleep(wait)
            res["bytes"] = got
            if keep_body:
                res["body"] = b"".join(body)
    except Exception as e:  # logged, never dropped
        res["error"] = type(e).__name__
    res["t_done"] = loop.time()
    return res


class Run:
    def __init__(self, cfg, base_url):
        self.cfg = cfg
        self.base = base_url.rstrip("/")
        self.duration = cfg["duration"]
        self.seg_len = cfg["seg_len"]
        self.rows = []
        self.switches = []
        self.monitor = []
        self.n = 0
        self.active = 0
        self.seg_n = 0      # for the live progress line (demo)
        self.seg_hits = 0

    def now(self):
        return asyncio.get_running_loop().time() - self.t0

    async def sleep_until(self, t):
        d = t - self.now()
        if d > 0:
            await asyncio.sleep(d)

    async def get(self, plan, clip, kind, level, seg, path, t_sched=None, keep_body=False):
        self.n += 1
        req_id = f"{self.cfg['run_id']}-v{plan.vid}-{self.n}"
        bw = plan.bw_at(self.now())
        self.active += 1
        r = await throttled_get(self.session, self.base + path, bw,
                                headers={"X-Req-Id": req_id}, keep_body=keep_body)
        self.active -= 1
        if kind == "seg" and r["status"] == 200:
            self.seg_n += 1
            self.seg_hits += r["x_cache"] == "HIT"
        row = {"req_id": req_id, "viewer": plan.vid, "clip": clip, "kind": kind,
               "level": level if level is not None else "", "seg": seg if seg is not None else "",
               "url": path, "bw_kbps": bw,
               "t_sched": round(t_sched, 4) if t_sched is not None else "",
               "t_req": round(r["t_req"] - self.t0, 4),
               "t_first": round(r["t_first"] - self.t0, 4) if r["t_first"] else "",
               "t_done": round(r["t_done"] - self.t0, 4), "bytes": r["bytes"],
               "status": r["status"] if r["status"] is not None else "",
               "x_cache": r["x_cache"], "stall_s": "", "startup_s": "", "error": r["error"]}
        self.rows.append(row)
        return row, r

    @staticmethod
    def ok(row):
        return row["status"] == 200 and not row["error"]

    async def viewer(self, plan):
        cfg, s = self.cfg, self.seg_len
        await self.sleep_until(plan.start)
        for clip in plan.clips:
            if self.now() >= self.duration:
                return
            levels = ladder_for_clip(cfg["depth"], cfg["policy"], clip, cfg["clips"])
            t_clip = self.now()
            row, _ = await self.get(plan, clip, "master", None, None, master_url(s, clip, levels))
            if not self.ok(row):
                await asyncio.sleep(1)
                continue
            level = pick_level(levels, plan.bw_at(self.now()))
            row, r = await self.get(plan, clip, "media", level, None, media_url(s, clip, level),
                                    keep_body=True)
            if not self.ok(row):
                await asyncio.sleep(1)
                continue
            n_segs = sum(1 for ln in r["body"].decode().splitlines() if ln.endswith(".ts"))
            play_t = None
            t_sched = None
            for k in range(n_segs):
                now = self.now()
                if now >= self.duration:
                    return
                new = pick_level(levels, plan.bw_at(now))
                switch = None
                if new != level:
                    switch = {"viewer": plan.vid, "clip": clip, "seg": k, "old_level": level,
                              "new_level": new, "t_change": round(plan.last_change_before(now), 4),
                              "t_edge": round(now, 4)}
                    level = new
                    await self.get(plan, clip, "media", level, None, media_url(s, clip, level))
                row, _ = await self.get(plan, clip, "seg", level, k, seg_url(s, clip, level, k),
                                        t_sched=t_sched)
                t_done = row["t_done"]
                if switch:
                    switch.update(t_done=t_done, x_cache=row["x_cache"], status=row["status"])
                    self.switches.append(switch)
                if play_t is None:
                    play_t = t_done
                    row["startup_s"] = round(t_done - t_clip, 4)
                    row["stall_s"] = 0.0
                else:
                    due = play_t + s
                    row["stall_s"] = round(max(0.0, t_done - due), 4)
                    play_t = max(due, t_done)
                # next request when this segment starts playing (or now, if late)
                t_sched = play_t
                await self.sleep_until(play_t)
            if play_t is not None:
                await self.sleep_until(play_t + s)

    async def watch(self):
        """Every second: process CPU %, event-loop lag, requests in flight."""
        loop = asyncio.get_running_loop()
        last_cpu, last_t = time.process_time(), loop.time()
        while True:
            t = loop.time()
            await asyncio.sleep(1)
            lag = loop.time() - t - 1
            cpu, nt = time.process_time(), loop.time()
            self.monitor.append({"t": round(nt - self.t0, 2),
                                 "cpu_pct": round(100 * (cpu - last_cpu) / (nt - last_t), 1),
                                 "loop_lag_ms": round(lag * 1000, 1), "active": self.active,
                                 "requests": self.n})
            last_cpu, last_t = cpu, nt
            if self.cfg.get("progress") and int(nt - self.t0) % 10 == 0:
                hit = self.seg_hits / self.seg_n if self.seg_n else 0
                print(f"  [{nt - self.t0:4.0f} s] requests {self.n:6d}  in flight {self.active:3d}  "
                      f"segment HIT so far {hit:5.1%}", flush=True)

    async def main(self):
        cfg = self.cfg
        plans = make_plans(cfg["seed"], cfg["viewers"], cfg["clips"], cfg["zipf_alpha"],
                           cfg["pattern"], cfg["duration"], cfg["warmup"])
        conn = aiohttp.TCPConnector(limit=0, ttl_dns_cache=600)
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=30)
        async with aiohttp.ClientSession(connector=conn, timeout=timeout) as self.session:
            self.t0 = asyncio.get_running_loop().time()
            self.wall0 = time.time()
            mon = asyncio.create_task(self.watch())
            tasks = [asyncio.create_task(self.viewer(p)) for p in plans]
            # requests already started may finish after the end; nothing new starts
            done, pending = await asyncio.wait(tasks, timeout=self.duration + 90)
            for t in pending:
                t.cancel()
            mon.cancel()
            for t in done:
                if t.exception():
                    print("viewer crashed:", repr(t.exception()), file=sys.stderr)
        return plans, len(pending)


def write_csv(path, fields, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--base-url", default="http://edge")
    args = ap.parse_args(argv)
    cfg = json.load(open(args.config))
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (65536, 65536))
    except (ValueError, OSError):
        pass
    run = Run(cfg, args.base_url)
    plans, n_pending = asyncio.run(run.main())
    os.makedirs(args.out, exist_ok=True)
    write_csv(os.path.join(args.out, "requests.csv"), REQ_FIELDS, run.rows)
    write_csv(os.path.join(args.out, "switches.csv"), SW_FIELDS, run.switches)
    write_csv(os.path.join(args.out, "monitor.csv"), ["t", "cpu_pct", "loop_lag_ms", "active", "requests"],
              run.monitor)
    write_csv(os.path.join(args.out, "viewers.csv"), ["viewer", "start", "bw"],
              [{"viewer": p.vid, "start": round(p.start, 3), "bw": json.dumps(p.bw)} for p in plans])
    n_err = sum(1 for r in run.rows if not Run.ok(r))
    summary = {"requests": len(run.rows), "errors": n_err, "switches": len(run.switches),
               "viewers_cut_at_end": n_pending, "wall_start": run.wall0}
    json.dump(summary, open(os.path.join(args.out, "viewer_summary.json"), "w"), indent=1)
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
