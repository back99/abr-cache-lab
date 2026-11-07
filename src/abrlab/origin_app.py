"""Fallback origin (risk R1): used only when tc/netem does not work in Docker.

Serves the same files as the nginx origin and waits ORIGIN_DELAY_MS before each
response, so a MISS still costs at least 50 ms. It writes the same log format as
the nginx origin. Unlike netem it does not slow down the TCP transfer itself.

    ORIGIN_IMPL=python make pilot
"""

import asyncio
import os
import time
from pathlib import Path

from aiohttp import web

ROOT = Path(os.environ.get("ORIGIN_ROOT", "/content")).resolve()
LOG_DIR = Path(os.environ.get("ORIGIN_LOG_DIR", "/logs"))
DELAY = float(os.environ.get("ORIGIN_DELAY_MS", "50")) / 1000
TYPES = {".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl"}


async def handle(request):
    t0 = time.time()
    if request.path == "/health":
        return web.Response(text="ok\n")
    rid = request.headers.get("X-Req-Id", "-")
    path = (ROOT / request.path.lstrip("/")).resolve()
    await asyncio.sleep(DELAY)
    if ROOT not in path.parents or not path.is_file():
        status, size, resp = 404, 0, web.Response(status=404)
    else:
        size = path.stat().st_size
        status = 200
        resp = web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400",
                                               "Content-Type": TYPES.get(path.suffix, "application/octet-stream")})
    request.app["log"].write(f"{time.time():.3f} {rid} {request.path_qs} {status} {size} {time.time() - t0:.3f}\n")
    return resp


def main():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / "netem.txt").write_text(f"python origin, app delay {DELAY * 1000:.0f} ms\n")
    app = web.Application()
    app["log"] = open(LOG_DIR / "origin.log", "a", buffering=1)
    app.router.add_get("/{tail:.*}", handle)
    web.run_app(app, host="0.0.0.0", port=80, access_log=None, print=None)


if __name__ == "__main__":
    main()
