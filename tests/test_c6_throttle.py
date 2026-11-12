"""테스트 C6 (정상, M4): 2 Mbps 시청자가 1,000,000바이트를 받으면 4.0초 ±10% 걸려야 한다.

계산: 1,000,000바이트 x 8 = 8,000,000비트 / 2,000,000비트/초 = 4초
노트북 안에 작은 웹 서버를 띄워서 실제로 받아본다.
"""
import asyncio

import aiohttp
from aiohttp import web

from abrlab.viewer import throttled_get

BODY = b"x" * 1_000_000


async def _serve_and_fetch():
    # 1MB를 X-Cache: HIT로 돌려주는 서버
    async def handler(request):
        return web.Response(body=BODY, headers={"X-Cache": "HIT"})

    app = web.Application()
    app.router.add_get("/seg.ts", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)       # 포트 0 = 빈 포트 아무거나
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as session:
            return await throttled_get(session, f"http://127.0.0.1:{port}/seg.ts", 2000)
    finally:
        await runner.cleanup()


def test_c6_two_mbps_one_megabyte():
    r = asyncio.run(_serve_and_fetch())
    took = r["t_done"] - r["t_req"]
    assert r["bytes"] == 1_000_000
    assert r["x_cache"] == "HIT"
    assert 3.6 <= took <= 4.4, took
