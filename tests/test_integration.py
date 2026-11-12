"""테스트 C1, C4, C5: 실제 Docker(원본 + 엣지)를 띄워서 확인한다.

- C1: 같은 URL을 두 번 → MISS 다음 HIT, 원본 로그에는 1줄
- C4: 10MB 캐시에 1MB 파일 15개 → 캐시가 한 번도 10.1MB를 넘지 않고, 1번은 지워져서 MISS, 15번은 HIT
- C5: 60초 실행 중 30초에 원본을 끔 → 5xx가 기록되고, 프로그램은 안 죽고, 실행은 실패로 표시

실험용 컨테이너, 포트, 폴더와 섞이지 않게 따로(abrtest, 18090, tests/_work) 쓴다.
실행 방법:  make test-integration
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "tests" / "_work"
PORT = 18090

pytestmark = pytest.mark.integration


def _docker_ok():
    try:
        return subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


if not _docker_ok():
    pytest.skip("Docker is not running", allow_module_level=True)


@pytest.fixture(scope="module")
def stack():
    if WORK.exists():
        shutil.rmtree(WORK)
    (WORK / "content" / "c").mkdir(parents=True)
    for i in range(1, 16):  # 서로 다른 1MB 파일 15개
        (WORK / "content" / "c" / f"seg{i:03d}.ts").write_bytes(os.urandom(1_000_000))
    os.environ.update({"COMPOSE_PROJECT_NAME": "abrtest", "STATE_DIR": str(WORK / "state"),
                       "CONTENT_DIR": str(WORK / "content"), "EDGE_PORT": str(PORT)})
    from abrlab.runner import Stack
    s = Stack()
    s.prepare_dirs()
    yield s
    s.compose("down", "-t", "1", check=False, capture=True)


def get(path, rid):
    """엣지에 요청 하나를 보낸다. 출력: (상태 코드, X-Cache 값)"""
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"X-Req-Id": rid})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
            return r.status, r.headers.get("X-Cache")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("X-Cache")


def origin_lines(stack, rid):
    """원본 로그에서 이 요청 ID가 나온 줄 수 (= 원본까지 간 횟수)"""
    p = stack.state / "origin_logs" / "origin.log"
    if not p.exists():
        return 0
    count = 0
    for line in p.read_text().splitlines():
        if f" {rid} " in line:
            count = count + 1
    return count


def fresh(stack, max_bytes):
    """주어진 캐시 크기로 빈 엣지를 새로 띄운다."""
    stack.write_edge_conf(max_bytes)
    stack.ensure_origin()
    stack.fresh_edge()


def test_c1_miss_then_hit(stack):
    fresh(stack, 100 * 2**20)
    assert get("/c/seg001.ts", "c1-a") == (200, "MISS")
    assert get("/c/seg001.ts", "c1-b") == (200, "HIT")
    time.sleep(0.5)
    assert origin_lines(stack, "c1-a") == 1 and origin_lines(stack, "c1-b") == 0


def test_c4_size_limit_evicts_oldest(stack):
    fresh(stack, 10 * 2**20)  # 10 MB
    for i in range(1, 16):
        assert get(f"/c/seg{i:03d}.ts", f"c4-{i}")[0] == 200
    time.sleep(2)
    lines = (stack.state / "edge_logs" / "cache_size.log").read_text().splitlines()
    max_kb = 0
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and int(parts[1]) > max_kb:
            max_kb = int(parts[1])
    assert max_kb * 1024 <= 10.1 * 2**20, max_kb   # 끝에서만이 아니라 한 번도 제한을 넘지 않았다
    assert get("/c/seg001.ts", "c4-again-1")[1] == "MISS"
    assert get("/c/seg015.ts", "c4-again-15")[1] == "HIT"


def test_c5_origin_stops_mid_run(stack):
    small = WORK / "content_small"
    env = dict(os.environ, CONTENT_DIR=str(small), PYTHONPATH=str(ROOT / "src"))
    subprocess.run([sys.executable, "-m", "abrlab.content", "--config", "tests/content_tiny.yaml",
                    "--fake", "--out", str(small)], cwd=ROOT, check=True, capture_output=True, env=env)
    stack.compose("rm", "-sf", "origin", capture=True)  # 원본이 새 영상 폴더를 보도록 다시 만든다
    p = subprocess.run([sys.executable, "-m", "abrlab.runner", "--grid", "tests/fault.yaml",
                        "--runs-dir", "tests/_work/runs", "--content", str(small),
                        "--stop-origin-at", "30"], cwd=ROOT, env=env, capture_output=True, text=True)
    print(p.stdout[-3000:], p.stderr[-3000:])
    run_dir = next((WORK / "runs" / "fault").glob("*"))
    result = json.loads((run_dir / "run.json").read_text())
    assert result["viewer_exit"] == 0                    # 프로그램이 죽지 않았다
    assert result["status"] == "failed"                  # 오류가 1%를 넘어 실패로 표시됐다
    rows = (run_dir / "requests.csv").read_text().splitlines()
    # 원본이 꺼진 뒤의 MISS는 5xx(Varnish는 503)를 받고, 기록에 남아 있어야 한다
    found = False
    for r in rows:
        if "MISS" in r and (",502," in r or ",503," in r or ",504," in r):
            found = True
    assert found
