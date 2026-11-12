"""대체 원본 서버 (위험 R1 대비). Docker에서 tc/netem이 안 될 때만 쓴다.

이 파일이 하는 일
- nginx 원본과 같은 파일을 보내주는 작은 Python 웹 서버다.
- 응답하기 전에 ORIGIN_DELAY_MS(기본 50ms)만큼 기다린다. 그래서 MISS는 최소 50ms가 걸린다.
- nginx 원본과 같은 형식으로 로그를 남긴다.
- netem과 다른 점: netem은 전송 자체도 느리게 하지만, 이건 응답 시작만 늦춘다.

실행 방법:
    ORIGIN_IMPL=python make pilot
"""

import asyncio
import os
import time
from pathlib import Path

from aiohttp import web

ROOT = Path(os.environ.get("ORIGIN_ROOT", "/content")).resolve()     # 영상 폴더
LOG_DIR = Path(os.environ.get("ORIGIN_LOG_DIR", "/logs"))            # 로그 폴더
DELAY = float(os.environ.get("ORIGIN_DELAY_MS", "50")) / 1000        # 지연(초)
TYPES = {".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl"}


async def handle(request):
    """요청 하나를 처리한다.

    하는 일: /health면 바로 "ok". 아니면 DELAY만큼 기다린 뒤 파일을 보낸다 (없으면 404).
             요청마다 로그 한 줄: 시간, 요청 ID, URL, 상태 코드, 바이트, 걸린 시간
    입력: request - 들어온 HTTP 요청
    출력: HTTP 응답
    """
    t0 = time.time()
    if request.path == "/health":
        return web.Response(text="ok\n")

    rid = request.headers.get("X-Req-Id", "-")
    path = (ROOT / request.path.lstrip("/")).resolve()
    await asyncio.sleep(DELAY)

    # 영상 폴더 밖의 파일이나 없는 파일은 404 (예: /../../etc/passwd 같은 요청 막기)
    if ROOT not in path.parents or not path.is_file():
        status = 404
        size = 0
        resp = web.Response(status=404)
    else:
        size = path.stat().st_size
        status = 200
        content_type = TYPES.get(path.suffix, "application/octet-stream")
        resp = web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400",
                                               "Content-Type": content_type})

    request.app["log"].write(f"{time.time():.3f} {rid} {request.path_qs} {status} {size} {time.time() - t0:.3f}\n")
    return resp


def main():
    """서버를 80번 포트로 시작한다. 시작할 때 netem.txt에 "python origin"이라고 적는다 (실행기가 확인)."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / "netem.txt").write_text(f"python origin, app delay {DELAY * 1000:.0f} ms\n")
    app = web.Application()
    app["log"] = open(LOG_DIR / "origin.log", "a", buffering=1)      # 한 줄마다 바로 파일에 쓴다
    app.router.add_get("/{tail:.*}", handle)                          # 모든 GET 요청을 handle로
    web.run_app(app, host="0.0.0.0", port=80, access_log=None, print=None)


if __name__ == "__main__":
    main()
