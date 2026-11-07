"""C6 (normal, M4): a 2 Mbps viewer downloads a 1,000,000-byte HIT segment in 4.0 s +-10%."""
import asyncio

import aiohttp
from aiohttp import web

from abrlab.viewer import throttled_get

BODY = b"x" * 1_000_000


async def _serve_and_fetch():
    async def handler(request):
        return web.Response(body=BODY, headers={"X-Cache": "HIT"})
    app = web.Application()
    app.router.add_get("/seg.ts", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as s:
            return await throttled_get(s, f"http://127.0.0.1:{port}/seg.ts", 2000)
    finally:
        await runner.cleanup()


def test_c6_two_mbps_one_megabyte():
    r = asyncio.run(_serve_and_fetch())
    took = r["t_done"] - r["t_req"]
    assert r["bytes"] == 1_000_000 and r["x_cache"] == "HIT"
    assert 3.6 <= took <= 4.4, took
