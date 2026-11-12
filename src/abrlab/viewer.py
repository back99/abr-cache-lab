"""M4 시청자 시뮬레이터: HLS 시청자 여러 명을 프로그램 하나(asyncio)로 동시에 돌린다.

이 파일이 하는 일
- 시청자마다 계획(workload.py의 ViewerPlan)대로 영상을 본다.
  1) master playlist(화질 목록)를 받는다
  2) 대역폭에 맞는 화질을 고른다 (ladder.py의 pick_level)
  3) 그 화질의 media playlist(조각 목록)를 받는다
  4) 세그먼트를 0번부터 하나씩 받는다. 자기 대역폭보다 빨리 받지 않는다.
  5) 대역폭이 바뀌면 다음 세그먼트부터 화질을 바꾼다 (화질 전환, switch)
  6) 영상이 끝나면 목록의 다음 영상으로 넘어간다
- 요청 하나하나를 기록한다 (requests.csv). 요청마다 X-Req-Id 헤더를 붙여서
  나중에 엣지 로그와 한 줄씩 맞춰볼 수 있게 한다.
- 화질 전환마다 기록한다 (switches.csv).

asyncio란?
- 시청자 200명을 스레드 200개로 돌리지 않고, 프로그램 하나에서 번갈아 돌리는 방법이다.
- "await"가 붙은 곳에서 기다리는 동안(다운로드, 잠자기) 다른 시청자가 일을 한다.
- "async def"로 만든 함수는 이렇게 기다릴 수 있는 함수다.

실행 방법:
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

CHUNK = 16384   # 한 번에 읽는 크기 (16KB)

# requests.csv의 열 이름 (요청 하나 = 한 줄)
REQ_FIELDS = ["req_id",     # 요청 ID (X-Req-Id 헤더 값)
              "viewer",     # 시청자 번호
              "clip",       # 영상 번호
              "kind",       # 요청 종류: master / media / seg
              "level",      # 화질 단계 번호 (master는 빈칸)
              "seg",        # 세그먼트 번호 (seg만)
              "url",        # 요청한 URL
              "bw_kbps",    # 요청할 때의 대역폭
              "t_sched",    # 보내려고 했던 시간 (seg만)
              "t_req",      # 실제로 보낸 시간
              "t_first",    # 첫 데이터를 받은 시간
              "t_done",     # 다 받은 시간
              "bytes",      # 받은 바이트
              "status",     # HTTP 상태 코드 (200 등)
              "x_cache",    # 엣지가 붙인 HIT / MISS
              "stall_s",    # 끊김(버퍼링) 시간 (seg만)
              "startup_s",  # 영상 시작까지 걸린 시간 (영상의 첫 seg만)
              "error"]      # 연결 오류 이름 (없으면 빈칸)

# switches.csv의 열 이름 (화질 전환 하나 = 한 줄)
SW_FIELDS = ["viewer", "clip", "seg",
             "old_level", "new_level",   # 바뀌기 전, 후의 화질 단계
             "t_change",                 # 대역폭이 바뀐 시간
             "t_edge",                   # 다음 세그먼트 경계 (새 화질을 요청한 시간)
             "t_done",                   # 새 화질 첫 세그먼트를 다 받은 시간
             "x_cache", "status"]        # 그 세그먼트의 HIT/MISS, 상태 코드


async def throttled_get(session, url, kbps, headers=None, keep_body=False):
    """URL 하나를 받는다. 단, kbps보다 빨리 받지 않는다 (시청자의 인터넷 속도 흉내).

    하는 일:
        16KB씩 읽으면서, "지금까지 받은 양 / 속도"보다 시간이 덜 지났으면 그만큼 잠깐 쉰다.
        그래서 2 Mbps 시청자가 1MB를 받으면 약 4초가 걸린다 (테스트 C6).
        속도는 요청을 시작할 때의 대역폭으로 고정한다.
    입력:
        session   - aiohttp 연결 묶음 (모든 시청자가 같이 쓴다)
        url       - 전체 URL. 예: "http://edge/s4/clip07/l5/seg012.ts"
        kbps      - 이 시청자의 대역폭
        headers   - 같이 보낼 헤더. 예: {"X-Req-Id": "..."}
        keep_body - True면 받은 내용을 돌려준다 (playlist를 읽을 때만 필요)
    출력:
        딕셔너리: t_req(보낸 시간), t_first(첫 데이터), t_done(끝), bytes, status,
                 x_cache, error, body
        오류가 나도 프로그램을 멈추지 않고 error에 이름을 적어 돌려준다.
    """
    bytes_per_second = kbps * 1000 / 8
    loop = asyncio.get_running_loop()
    t_req = loop.time()
    result = {"t_req": t_req, "t_first": None, "t_done": None, "bytes": 0,
              "status": None, "x_cache": "", "error": "", "body": b""}

    try:
        async with session.get(url, headers=headers) as response:
            result["status"] = response.status
            result["x_cache"] = response.headers.get("X-Cache", "")
            body_parts = []
            got = 0
            async for chunk in response.content.iter_chunked(CHUNK):
                if result["t_first"] is None:
                    result["t_first"] = loop.time()
                got = got + len(chunk)
                if keep_body:
                    body_parts.append(chunk)
                # 이만큼 받는 데 걸려야 하는 시간 - 실제로 지난 시간 = 더 기다릴 시간
                should_take = got / bytes_per_second
                elapsed = loop.time() - t_req
                wait = should_take - elapsed
                if wait > 0:
                    await asyncio.sleep(wait)
            result["bytes"] = got
            if keep_body:
                result["body"] = b"".join(body_parts)
    except Exception as e:
        # 연결 끊김, 시간 초과 등. 기록만 하고 계속한다.
        result["error"] = type(e).__name__

    result["t_done"] = loop.time()
    return result


class Run:
    """실행 한 번(시청자 전원)을 관리한다.

    가지고 있는 값:
        cfg       - 실행 설정 (config.json 내용)
        base      - 엣지 주소. 예: "http://edge"
        rows      - 요청 기록 목록 (requests.csv가 된다)
        switches  - 화질 전환 기록 목록 (switches.csv가 된다)
        monitor   - 1초마다의 CPU, 지연 기록 (monitor.csv가 된다)
        n         - 지금까지 보낸 요청 수 (요청 ID 번호로도 쓴다)
        active    - 지금 받는 중인 요청 수
        seg_n, seg_hits - 시연용 진행 표시에 쓰는 세그먼트 수, HIT 수
    """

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
        self.seg_n = 0
        self.seg_hits = 0

    def now(self):
        """실행 시작부터 지난 시간(초)."""
        return asyncio.get_running_loop().time() - self.t0

    async def sleep_until(self, t):
        """실행 시간 t(초)가 될 때까지 기다린다. 이미 지났으면 바로 넘어간다."""
        remaining = t - self.now()
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def get(self, plan, clip, kind, level, seg, path, t_sched=None, keep_body=False):
        """시청자 한 명의 요청 하나를 보내고 기록한다.

        하는 일: 요청 ID를 만들어 헤더에 붙이고, 대역폭만큼 천천히 받고, 한 줄 기록한다.
        입력:
            plan      - 이 시청자의 계획 (ViewerPlan)
            clip      - 영상 번호
            kind      - "master", "media", "seg" 중 하나
            level     - 화질 단계 번호 (master면 None)
            seg       - 세그먼트 번호 (seg가 아니면 None)
            path      - URL 경로. 예: "/s4/clip07/l5/seg012.ts"
            t_sched   - 원래 보내려던 시간 (seg만, 지연 측정용)
            keep_body - 받은 내용이 필요하면 True
        출력:
            (기록한 줄(딕셔너리), throttled_get의 결과)
        """
        self.n = self.n + 1
        req_id = f"{self.cfg['run_id']}-v{plan.vid}-{self.n}"   # 예: "d7_s4_..._seed1-v12-345"
        bw = plan.bw_at(self.now())

        self.active = self.active + 1
        r = await throttled_get(self.session, self.base + path, bw,
                                headers={"X-Req-Id": req_id}, keep_body=keep_body)
        self.active = self.active - 1

        # 시연용 진행 표시 숫자
        if kind == "seg" and r["status"] == 200:
            self.seg_n = self.seg_n + 1
            if r["x_cache"] == "HIT":
                self.seg_hits = self.seg_hits + 1

        # 기록할 한 줄. 값이 없는 칸은 빈칸("")으로 둔다.
        row = {"req_id": req_id, "viewer": plan.vid, "clip": clip, "kind": kind,
               "level": "", "seg": "", "url": path, "bw_kbps": bw,
               "t_sched": "", "t_req": round(r["t_req"] - self.t0, 4), "t_first": "",
               "t_done": round(r["t_done"] - self.t0, 4), "bytes": r["bytes"],
               "status": "", "x_cache": r["x_cache"], "stall_s": "", "startup_s": "",
               "error": r["error"]}
        if level is not None:
            row["level"] = level
        if seg is not None:
            row["seg"] = seg
        if t_sched is not None:
            row["t_sched"] = round(t_sched, 4)
        if r["t_first"]:
            row["t_first"] = round(r["t_first"] - self.t0, 4)
        if r["status"] is not None:
            row["status"] = r["status"]

        self.rows.append(row)
        return row, r

    @staticmethod
    def ok(row):
        """요청이 성공했는지: 상태 200이고 오류가 없으면 True."""
        return row["status"] == 200 and not row["error"]

    async def viewer(self, plan):
        """시청자 한 명이 실행 끝까지 영상을 본다.

        하는 일 (영상마다 반복):
            1) master playlist 받기 → 2) 화질 고르기 → 3) media playlist 받기
            4) 세그먼트를 하나씩 받기:
               - 받기 전에 대역폭을 다시 보고, 화질이 바뀌어야 하면 바꾼다 (전환 기록)
               - 다 받으면 재생 시간을 계산한다. 늦게 받았으면 그만큼 끊김(stall)
               - 이 세그먼트가 재생을 시작할 때까지 기다렸다가 다음 세그먼트를 요청한다
                 (= "재생 시간과 다운로드 끝 중 늦은 때"에 다음 요청)
            5) 영상이 끝나면 다음 영상
            실행 시간(duration)이 지나면 새 요청을 보내지 않고 끝낸다.
        입력: plan - 이 시청자의 계획 (ViewerPlan)
        출력: 없음 (self.rows, self.switches에 기록한다)
        """
        cfg = self.cfg
        s = self.seg_len
        await self.sleep_until(plan.start)

        for clip in plan.clips:
            if self.now() >= self.duration:
                return

            levels = ladder_for_clip(cfg["depth"], cfg["policy"], clip, cfg["clips"])
            t_clip = self.now()

            # 1) master playlist
            row, r = await self.get(plan, clip, "master", None, None, master_url(s, clip, levels))
            if not self.ok(row):
                await asyncio.sleep(1)      # 실패하면 1초 쉬고 다음 영상
                continue

            # 2) 화질 고르기, 3) media playlist
            level = pick_level(levels, plan.bw_at(self.now()))
            row, r = await self.get(plan, clip, "media", level, None, media_url(s, clip, level),
                                    keep_body=True)
            if not self.ok(row):
                await asyncio.sleep(1)
                continue

            # playlist에서 ".ts"로 끝나는 줄 수 = 세그먼트 수
            n_segs = 0
            for line in r["body"].decode().splitlines():
                if line.endswith(".ts"):
                    n_segs = n_segs + 1

            play_t = None     # 지금 세그먼트가 재생을 시작하는 시간
            t_sched = None    # 다음 요청을 보내려던 시간

            # 4) 세그먼트를 하나씩
            for k in range(n_segs):
                now = self.now()
                if now >= self.duration:
                    return

                # 대역폭이 바뀌어서 화질도 바뀌어야 하나?
                new_level = pick_level(levels, plan.bw_at(now))
                switch = None
                if new_level != level:
                    switch = {"viewer": plan.vid, "clip": clip, "seg": k,
                              "old_level": level, "new_level": new_level,
                              "t_change": round(plan.last_change_before(now), 4),
                              "t_edge": round(now, 4)}
                    level = new_level
                    # 새 화질의 media playlist를 받는다 (실제 플레이어도 이렇게 한다)
                    await self.get(plan, clip, "media", level, None, media_url(s, clip, level))

                row, r = await self.get(plan, clip, "seg", level, k, seg_url(s, clip, level, k),
                                        t_sched=t_sched)
                t_done = row["t_done"]

                if switch is not None:
                    # 전환 기록 완성: 새 화질 첫 세그먼트를 다 받은 시간과 HIT/MISS
                    switch["t_done"] = t_done
                    switch["x_cache"] = row["x_cache"]
                    switch["status"] = row["status"]
                    self.switches.append(switch)

                if play_t is None:
                    # 영상의 첫 세그먼트: 다 받자마자 재생 시작
                    play_t = t_done
                    row["startup_s"] = round(t_done - t_clip, 4)
                    row["stall_s"] = 0.0
                else:
                    # 이 세그먼트가 재생되어야 하는 시간 = 이전 세그먼트 재생 시작 + s초
                    due = play_t + s
                    stall = t_done - due              # 늦게 받았으면 양수 = 끊김
                    if stall < 0:
                        stall = 0.0
                    row["stall_s"] = round(stall, 4)
                    if t_done > due:
                        play_t = t_done               # 늦었으면 받은 순간 재생
                    else:
                        play_t = due                  # 제때 받았으면 원래 시간에 재생

                # 이 세그먼트가 재생을 시작할 때 다음 세그먼트를 요청한다
                t_sched = play_t
                await self.sleep_until(play_t)

            # 5) 마지막 세그먼트 재생이 끝날 때까지 기다린 뒤 다음 영상
            if play_t is not None:
                await self.sleep_until(play_t + s)

    async def watch(self):
        """1초마다 시청자 프로그램의 상태를 기록한다 (노트북 과부하 확인용).

        기록하는 것: CPU 사용률(%), 이벤트 루프 지연(ms, 1초 잠들었는데 실제로 얼마나 늦게 깼는지),
                    받는 중인 요청 수, 지금까지 요청 수.
        시연(progress 설정)일 때는 10초마다 진행 상황을 화면에 출력한다.
        """
        loop = asyncio.get_running_loop()
        last_cpu = time.process_time()
        last_t = loop.time()
        while True:
            t = loop.time()
            await asyncio.sleep(1)
            lag = loop.time() - t - 1
            cpu = time.process_time()
            nt = loop.time()
            self.monitor.append({"t": round(nt - self.t0, 2),
                                 "cpu_pct": round(100 * (cpu - last_cpu) / (nt - last_t), 1),
                                 "loop_lag_ms": round(lag * 1000, 1),
                                 "active": self.active,
                                 "requests": self.n})
            last_cpu = cpu
            last_t = nt

            if self.cfg.get("progress") and int(nt - self.t0) % 10 == 0:
                if self.seg_n > 0:
                    hit = self.seg_hits / self.seg_n
                else:
                    hit = 0
                print(f"  [{nt - self.t0:4.0f} s] requests {self.n:6d}  in flight {self.active:3d}  "
                      f"segment HIT so far {hit:5.1%}", flush=True)

    async def main(self):
        """시청자 전원을 동시에 시작하고, 모두 끝날 때까지 기다린다.

        출력: (시청자 계획 목록, 시간 안에 못 끝나서 중간에 멈춘 시청자 수)
        """
        cfg = self.cfg
        plans = make_plans(cfg["seed"], cfg["viewers"], cfg["clips"], cfg["zipf_alpha"],
                           cfg["pattern"], cfg["duration"], cfg["warmup"])

        conn = aiohttp.TCPConnector(limit=0, ttl_dns_cache=600)       # 연결 수 제한 없음
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=30)
        async with aiohttp.ClientSession(connector=conn, timeout=timeout) as self.session:
            self.t0 = asyncio.get_running_loop().time()   # 실행 시작 시간 (모든 시간의 기준)
            self.wall0 = time.time()

            monitor_task = asyncio.create_task(self.watch())
            tasks = []
            for p in plans:
                tasks.append(asyncio.create_task(self.viewer(p)))

            # 끝 시간 이후에는 새 요청이 없다. 이미 받는 중인 것은 끝까지 받는다 (최대 90초 더).
            done, pending = await asyncio.wait(tasks, timeout=self.duration + 90)
            for t in pending:
                t.cancel()
            monitor_task.cancel()
            for t in done:
                if t.exception():
                    print("viewer crashed:", repr(t.exception()), file=sys.stderr)

        return plans, len(pending)


def write_csv(path, fields, rows):
    """딕셔너리 목록을 CSV 파일로 쓴다. fields가 열 순서다."""
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    """명령줄 실행: 설정 파일을 읽고, 실행하고, 결과 파일 5개를 쓴다.

    결과 파일: requests.csv, switches.csv, monitor.csv, viewers.csv, viewer_summary.json
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)            # 실행 설정 (config.json)
    ap.add_argument("--out", required=True)               # 결과를 쓸 폴더
    ap.add_argument("--base-url", default="http://edge")  # 엣지 주소
    args = ap.parse_args(argv)
    cfg = json.load(open(args.config))

    # 시청자 200명이 동시에 연결하므로, 열 수 있는 파일(연결) 수를 늘린다
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (65536, 65536))
    except (ValueError, OSError):
        pass

    run = Run(cfg, args.base_url)
    plans, n_pending = asyncio.run(run.main())

    os.makedirs(args.out, exist_ok=True)
    write_csv(os.path.join(args.out, "requests.csv"), REQ_FIELDS, run.rows)
    write_csv(os.path.join(args.out, "switches.csv"), SW_FIELDS, run.switches)
    write_csv(os.path.join(args.out, "monitor.csv"),
              ["t", "cpu_pct", "loop_lag_ms", "active", "requests"], run.monitor)

    viewer_rows = []
    for p in plans:
        viewer_rows.append({"viewer": p.vid, "start": round(p.start, 3), "bw": json.dumps(p.bw)})
    write_csv(os.path.join(args.out, "viewers.csv"), ["viewer", "start", "bw"], viewer_rows)

    n_err = 0
    for r in run.rows:
        if not Run.ok(r):
            n_err = n_err + 1
    summary = {"requests": len(run.rows), "errors": n_err, "switches": len(run.switches),
               "viewers_cut_at_end": n_pending, "wall_start": run.wall0}
    json.dump(summary, open(os.path.join(args.out, "viewer_summary.json"), "w"), indent=1)
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
