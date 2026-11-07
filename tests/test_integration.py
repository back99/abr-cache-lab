"""C1, C4, C5: tests against the real Docker stack (origin + edge).

They use their own compose project, port and folders, so they do not touch the
experiment state. Run with:  make test-integration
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
    for i in range(1, 16):  # 15 different 1 MB segments
        (WORK / "content" / "c" / f"seg{i:03d}.ts").write_bytes(os.urandom(1_000_000))
    os.environ.update({"COMPOSE_PROJECT_NAME": "abrtest", "STATE_DIR": str(WORK / "state"),
                       "CONTENT_DIR": str(WORK / "content"), "EDGE_PORT": str(PORT)})
    from abrlab.runner import Stack
    s = Stack()
    s.prepare_dirs()
    yield s
    s.compose("down", "-t", "1", check=False, capture=True)


def get(path, rid):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"X-Req-Id": rid})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
            return r.status, r.headers.get("X-Cache")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("X-Cache")


def origin_lines(stack, rid):
    p = stack.state / "origin_logs" / "origin.log"
    return sum(1 for ln in p.read_text().splitlines() if f" {rid} " in ln) if p.exists() else 0


def fresh(stack, max_bytes):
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
    max_kb = max(int(ln.split()[1]) for ln in lines if len(ln.split()) == 2)
    assert max_kb * 1024 <= 10.1 * 2**20, max_kb   # never above the limit, not only at the end
    assert get("/c/seg001.ts", "c4-again-1")[1] == "MISS"
    assert get("/c/seg015.ts", "c4-again-15")[1] == "HIT"


def test_c5_origin_stops_mid_run(stack):
    small = WORK / "content_small"
    env = dict(os.environ, CONTENT_DIR=str(small), PYTHONPATH=str(ROOT / "src"))
    subprocess.run([sys.executable, "-m", "abrlab.content", "--config", "tests/content_tiny.yaml",
                    "--fake", "--out", str(small)], cwd=ROOT, check=True, capture_output=True, env=env)
    stack.compose("rm", "-sf", "origin", capture=True)  # origin must see the new content folder
    p = subprocess.run([sys.executable, "-m", "abrlab.runner", "--grid", "tests/fault.yaml",
                        "--runs-dir", "tests/_work/runs", "--content", str(small),
                        "--stop-origin-at", "30"], cwd=ROOT, env=env, capture_output=True, text=True)
    print(p.stdout[-3000:], p.stderr[-3000:])
    run_dir = next((WORK / "runs" / "fault").glob("*"))
    result = json.loads((run_dir / "run.json").read_text())
    assert result["viewer_exit"] == 0                    # no crash
    assert result["status"] == "failed"                  # marked failed (> 1% errors)
    rows = (run_dir / "requests.csv").read_text().splitlines()
    # MISSes get a 5xx (Varnish answers 503 when the origin is gone) and are logged
    assert any(any(f",{c}," in r for c in (502, 503, 504)) and "MISS" in r for r in rows)
