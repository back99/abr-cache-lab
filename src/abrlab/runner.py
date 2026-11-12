"""M5 실험 실행기 (Experiment runner).

이 파일이 하는 일 (설정 파일의 "설정 x seed" 하나하나에 대해)
1) 이번 실행의 캐시 크기를 계산한다.
2) 그 크기로 엣지(Varnish) 컨테이너를 새로 띄운다 → 캐시가 빈 상태로 시작한다.
3) 엣지가 준비됐는지 확인한다 (/health).
4) 시청자 프로그램(viewer.py)을 tools 컨테이너에서 실행한다.
5) 엣지 로그, 원본 로그 등을 실행 폴더 하나(runs/<grid>/<run_id>/)에 모은다.
6) 요청의 1% 넘게 실패했으면 실패로 표시하고, 한 번 더 실행한다.
이미 성공한 실행은 건너뛴다. 그래서 중간에 멈췄다가 같은 명령으로 이어서 할 수 있다.

실행 방법:
    python -m abrlab.runner --grid configs/t2_depth.yaml
    python -m abrlab.runner --grid configs/t2_depth.yaml --list      # 실행 목록만 보여주고 끝
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]   # 프로젝트 폴더 (abr-cache-lab)
ERROR_LIMIT = 0.01                           # 실패한 요청이 1%를 넘으면 실행 실패


def all_combinations(vary):
    """여러 설정 값의 모든 조합을 만든다.

    입력: vary - {설정 이름: [값, ...]}. 예: {"seg_len": [2, 4], "pattern": ["drop", "changing"]}
    출력: 조합 목록. 예: [{"seg_len": 2, "pattern": "drop"}, {"seg_len": 2, "pattern": "changing"},
                         {"seg_len": 4, "pattern": "drop"}, {"seg_len": 4, "pattern": "changing"}]
          (앞에 있는 설정이 바깥쪽 반복이다)
    """
    combos = [{}]
    for key, values in vary.items():
        new_combos = []
        for combo in combos:
            for value in values:
                extended = dict(combo)
                extended[key] = value
                new_combos.append(extended)
        combos = new_combos
    return combos


def expand_grid(grid):
    """설정 파일(YAML) 내용을 실행 목록으로 바꾼다.

    설정 파일 구조:
        name   - 실험 이름 (예: t2_depth)
        seeds  - seed 목록 (예: [1, 2, 3, 4, 5])
        fixed  - 모든 실행에 공통인 설정
        blocks - 묶음 목록. 묶음마다 set(고정으로 바꿀 값)과 vary(바꿔가며 돌릴 값)
    입력: grid - 설정 파일을 읽은 딕셔너리
    출력: 실행 설정 목록. 각 실행에 seed, grid, run_id가 들어간다. seed가 가장 안쪽 반복이다.
          예: t2_depth는 사다리 4개 x seed 5개 = 20개
    """
    runs = []
    blocks = grid.get("blocks", [{}])
    for block in blocks:
        vary = block.get("vary", {})
        for combo in all_combinations(vary):
            for seed in grid["seeds"]:
                cfg = dict(grid["fixed"])        # 공통 설정을 복사하고
                cfg.update(block.get("set", {}))  # 묶음의 고정 값으로 덮어쓰고
                cfg.update(combo)                # 이번 조합 값으로 덮어쓴다
                cfg["seed"] = seed
                cfg["grid"] = grid["name"]
                cfg["run_id"] = run_id(cfg)
                runs.append(cfg)

    # 같은 이름의 실행이 두 번 나오면 설정 파일이 잘못된 것
    seen = set()
    duplicates = set()
    for r in runs:
        if r["run_id"] in seen:
            duplicates.add(r["run_id"])
        seen.add(r["run_id"])
    if duplicates:
        raise ValueError(f"duplicate runs in grid: {sorted(duplicates)[:3]}")
    return runs


def run_id(cfg):
    """실행의 이름(폴더 이름)을 만든다.

    입력: cfg - 실행 설정
    출력: 예: "d7_s4_stable_c50d1_polA_seed1"
          d7=사다리 깊이 7, s4=세그먼트 4초, stable=대역폭 패턴,
          c50d1=캐시 50%(1단계 사다리 기준), polA=Policy A, seed1=seed 1.
          시청자가 200명이 아니면 v100처럼 붙는다.
    """
    cache_part = f"c{int(round(cfg['cache_frac'] * 100))}{cfg['cache_basis']}"
    parts = [f"d{cfg['depth']}", f"s{cfg['seg_len']}", cfg["pattern"], cache_part, f"pol{cfg['policy']}"]
    if cfg.get("viewers") != 200:
        parts.append(f"v{cfg['viewers']}")
    if cfg.get("warmup_tag"):
        parts.append(cfg["warmup_tag"])
    parts.append(f"seed{cfg['seed']}")
    return "_".join(parts)


def cache_bytes(cfg, sizes):
    """이번 실행의 캐시 크기(바이트)를 계산한다.

    하는 일:
        대안 A (cache_basis = "d1"): 모든 사다리에 같은 크기.
            = cache_frac x (1단계 사다리, 4초 세그먼트의 전체 바이트). 기본 50% → 약 269MB
        대안 B (cache_basis = "own"): 사다리마다 자기 크기에 비례.
            = cache_frac x (이 사다리, 이 세그먼트 길이의 전체 바이트)
    입력:
        cfg   - 실행 설정 (cache_basis, cache_frac, depth, seg_len, clips, policy)
        sizes - 영상의 sizes.json 내용
    출력: 캐시 크기(바이트, 정수)
    """
    if sizes["config"]["clips"] != cfg["clips"]:
        raise ValueError(f"content has {sizes['config']['clips']} clips, run wants {cfg['clips']}")
    totals = sizes["totals"]

    if cfg["cache_basis"] == "d1":
        base = totals["s4_d1"]
    elif cfg["cache_basis"] == "own":
        if cfg["policy"] != "A":
            raise ValueError("cache_basis own is only defined for policy A")
        base = totals[f"s{cfg['seg_len']}_d{cfg['depth']}"]
    else:
        raise ValueError(f"unknown cache_basis {cfg['cache_basis']}")

    return int(base * cfg["cache_frac"])


class Stack:
    """docker compose를 부르는 도우미. origin, edge, tools 컨테이너를 다룬다.

    가지고 있는 값:
        state - 로그를 모아두는 폴더 (기본: 프로젝트/state)
        port  - 노트북에서 엣지에 접속하는 포트 (기본 8080)
        env   - docker compose에 넘길 환경 변수 (캐시 크기 CACHE_KB 등)
    """

    def __init__(self):
        self.state = Path(os.environ.get("STATE_DIR", ROOT / "state"))
        self.port = int(os.environ.get("EDGE_PORT", "8080"))
        self.env = dict(os.environ)
        self.env.setdefault("STATE_DIR", str(self.state))

    def compose(self, *args, check=True, capture=False):
        """docker compose 명령 하나를 실행한다.

        입력:
            args    - compose 뒤에 붙일 것. 예: "up", "-d", "origin"
            check   - True면 실패할 때 멈춘다
            capture - True면 출력을 화면에 안 보이고 돌려준다
        출력: 실행 결과 (subprocess.CompletedProcess)
        """
        files = ["-f", str(ROOT / "docker-compose.yml")]
        if self.env.get("ORIGIN_IMPL", "nginx") == "python":
            # 위험 R1 대비: netem이 안 되면 Python 원본으로 바꾸는 설정 파일을 추가한다
            files = files + ["-f", str(ROOT / "docker-compose.pyorigin.yml")]
        cmd = ["docker", "compose"] + files + list(args)

        if capture:
            out = subprocess.PIPE
        else:
            out = None
        p = subprocess.run(cmd, cwd=ROOT, env=self.env, text=True, stdout=out, stderr=out)
        if check and p.returncode != 0:
            raise RuntimeError(f"failed: {' '.join(cmd)}\n{p.stderr or ''}")
        return p

    def kill_orphans(self):
        """이전 실행에서 남은 시청자 컨테이너를 지운다.

        왜 필요한가: 실행기를 Ctrl+C로 멈춰도 시청자 컨테이너는 계속 돌 수 있다.
                    그러면 다음 실행의 엣지에 요청을 보내서 결과가 섞인다.
        출력: 지운 컨테이너 수
        """
        project = self.env.get("COMPOSE_PROJECT_NAME") or ROOT.name.lower().replace(" ", "")
        found = subprocess.run(["docker", "ps", "-aq",
                                "--filter", f"label=com.docker.compose.project={project}",
                                "--filter", "label=com.docker.compose.service=tools"],
                               capture_output=True, text=True)
        ids = found.stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f"] + ids, capture_output=True)
        return len(ids)

    def prepare_dirs(self):
        """로그 폴더를 만든다 (state/edge_logs, state/origin_logs)."""
        for name in ("edge_logs", "origin_logs"):
            (self.state / name).mkdir(parents=True, exist_ok=True)

    def write_edge_conf(self, max_bytes):
        """다음에 띄울 엣지의 캐시 크기를 정한다.

        입력: max_bytes - 캐시 크기(바이트)
        compose 파일이 CACHE_KB 환경 변수를 엣지 컨테이너에 넘기고,
        엣지 시작 스크립트가 Varnish에 "-s file,...,{CACHE_KB}k"로 준다.
        """
        self.env["CACHE_KB"] = str(max_bytes // 1024)

    def ensure_origin(self):
        """원본(nginx) 컨테이너를 켜고, netem 지연이 걸렸는지 확인한다.

        출력: netem 상태 문자열. 예: "netem ok: qdisc netem ... delay 50ms rate 1Gbit"
        netem이 실패했으면 멈춘다 (그때는 ORIGIN_IMPL=python으로 실행).
        """
        self.compose("up", "-d", "--no-build", "origin")
        netem = self.state / "origin_logs" / "netem.txt"
        for _ in range(30):                     # 최대 15초 기다린다
            if netem.exists() and netem.read_text().strip():
                break
            time.sleep(0.5)

        if netem.exists():
            text = netem.read_text().strip()
        else:
            text = "no netem.txt"
        if "FAILED" in text:
            raise RuntimeError("origin could not set up netem delay: " + text)
        return text

    def fresh_edge(self):
        """엣지 컨테이너를 지우고 새로 띄운다 → 캐시가 빈 상태가 된다.

        하는 일: 엣지 삭제 → 이전 엣지 로그 삭제 → 엣지 시작 → /health가 200을 줄 때까지 기다림 (최대 30초)
        """
        self.compose("rm", "-sf", "edge", capture=True)
        for f in (self.state / "edge_logs").glob("*"):
            f.unlink()
        self.compose("up", "-d", "--no-build", "--no-deps", "edge")

        url = f"http://127.0.0.1:{self.port}/health"
        for _ in range(60):
            try:
                with urllib.request.urlopen(url, timeout=1) as r:
                    if r.status == 200:
                        return
            except OSError:
                pass               # 아직 안 켜졌다. 조금 뒤에 다시
            time.sleep(0.5)
        raise RuntimeError("edge health check failed")

    def truncate_origin_log(self):
        """원본 로그를 비운다 (이번 실행의 요청만 남게). 파일은 그대로 두고 내용만 지운다."""
        p = self.state / "origin_logs" / "origin.log"
        if p.exists():
            with open(p, "w"):
                pass      # "w"로 열면 내용이 지워진다. nginx는 같은 파일에 계속 쓴다.

    def run_viewers(self, cfg_path, out_dir):
        """tools 컨테이너 안에서 시청자 프로그램(viewer.py)을 실행하고 끝날 때까지 기다린다.

        컨테이너 안에서는 프로젝트 폴더가 /work라서, 경로를 프로젝트 기준 상대 경로로 바꿔 넘긴다.
        시청자는 compose 네트워크 안에서 엣지를 "http://edge"로 부른다.
        출력: 시청자 프로그램의 종료 코드 (0이면 정상)
        """
        rel_cfg = Path(cfg_path).resolve().relative_to(ROOT)
        rel_out = Path(out_dir).resolve().relative_to(ROOT)
        p = self.compose("run", "--rm", "-T", "--no-deps", "tools", "python", "-m", "abrlab.viewer",
                         "--config", rel_cfg.as_posix(), "--out", rel_out.as_posix(),
                         "--base-url", "http://edge", check=False)
        return p.returncode

    def versions(self):
        """실행에 쓴 프로그램 버전을 모은다 (재현성 기록용, config.json에 저장)."""
        def output_of(*args):
            p = self.compose(*args, check=False, capture=True)
            return ((p.stdout or "") + (p.stderr or "")).strip()

        return {
            "varnish_edge": output_of("exec", "-T", "edge", "varnishd", "-V").splitlines()[:1],
            "nginx_origin": output_of("exec", "-T", "origin", "sh", "-c", "nginx -v 2>&1 || python --version"),
            "python_tools": output_of("run", "--rm", "-T", "--no-deps", "tools", "python", "--version"),
            "ffmpeg_tools": output_of("run", "--rm", "-T", "--no-deps", "tools", "sh", "-c",
                                      "ffmpeg -version | head -1"),
            "pip_freeze": output_of("run", "--rm", "-T", "--no-deps", "tools", "pip", "freeze").splitlines(),
        }


def host_info():
    """노트북 정보 (OS, CPU, 메모리). 재현성 기록용."""
    info = {"platform": platform.platform(), "machine": platform.machine(), "cpus": os.cpu_count(),
            "python_host": sys.version.split()[0]}
    try:
        if sys.platform == "darwin":        # 맥
            info["mem_bytes"] = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"]).strip())
            info["cpu_model"] = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"],
                                                        text=True).strip()
        else:                               # 리눅스
            with open("/proc/meminfo") as f:
                info["mem_bytes"] = int(f.readline().split()[1]) * 1024
    except Exception:
        pass
    return info


def git_version():
    """지금 코드의 git 커밋 번호. 커밋 안 한 수정이 있으면 뒤에 "-dirty"를 붙인다."""
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        changes = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"],
                                          cwd=ROOT, text=True).strip()
        if changes:
            return commit + "-dirty"
        return commit
    except Exception:
        return "unknown"


def one_run(stack, cfg, sizes, run_dir, meta, fault=None):
    """실행 한 번을 처음부터 끝까지 한다.

    하는 일:
        1) 캐시 크기 계산, config.json 저장
        2) 남은 시청자 컨테이너 정리, 원본 확인, 빈 캐시로 엣지 새로 띄우기, 원본 로그 비우기
        3) (테스트 C5일 때만) 정해진 시간 뒤에 원본을 끄는 타이머 시작
        4) 시청자 실행 (약 10분)
        5) 로그를 실행 폴더로 복사
        6) 오류율을 보고 ok / failed 판정, run.json 저장
    입력:
        stack   - Stack (docker 도우미)
        cfg     - 실행 설정
        sizes   - sizes.json 내용
        run_dir - 결과 폴더. 예: runs/t2_depth/d7_s4_stable_c50d1_polA_seed1
        meta    - 공통 기록 (코드 버전, 노트북 정보, 프로그램 버전)
        fault   - 장애 테스트 설정. 예: {"stop_origin_at": 30}
    출력: {"status": "ok" 또는 "failed", "viewer_exit", "error_rate", "requests", "elapsed_s"}
    """
    # 1)
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = dict(cfg)
    cfg["cache_bytes"] = cache_bytes(cfg, sizes)
    cfg_path = run_dir / "config.json"
    record = dict(cfg)
    record.update(meta)
    cfg_path.write_text(json.dumps(record, indent=1))

    # 2)
    stack.kill_orphans()
    stack.write_edge_conf(cfg["cache_bytes"])
    stack.ensure_origin()
    stack.fresh_edge()
    stack.truncate_origin_log()

    # 3)
    stopper = None
    if fault and fault.get("stop_origin_at"):
        def stop_later():
            time.sleep(fault["stop_origin_at"])
            stack.compose("stop", "origin", capture=True)
        stopper = threading.Thread(target=stop_later, daemon=True)
        stopper.start()

    # 4)
    t0 = time.time()
    rc = stack.run_viewers(cfg_path, run_dir)
    elapsed = time.time() - t0
    time.sleep(2)  # 엣지와 원본이 마지막 로그 줄을 쓸 시간

    # 5)
    copies = [(stack.state / "edge_logs" / "edge.log", "edge.log"),
              (stack.state / "edge_logs" / "cache_size.log", "cache_size.log"),
              (stack.state / "origin_logs" / "origin.log", "origin.log"),
              (stack.state / "origin_logs" / "netem.txt", "netem.txt")]
    for src, name in copies:
        if src.exists():
            shutil.copy(src, run_dir / name)
    if stopper:
        stopper.join(timeout=5)
        stack.compose("start", "origin", capture=True, check=False)   # 원본을 다시 켠다

    # 6)
    summary_path = run_dir / "viewer_summary.json"
    if summary_path.exists():
        summary = json.loads(summary_path.read_text())
    else:
        summary = {"requests": 0, "errors": 0}
    err_rate = summary["errors"] / max(1, summary["requests"])
    if rc == 0 and summary["requests"] > 0 and err_rate <= ERROR_LIMIT:
        status = "ok"
    else:
        status = "failed"
    result = {"status": status, "viewer_exit": rc, "error_rate": round(err_rate, 5),
              "requests": summary["requests"], "elapsed_s": round(elapsed, 1)}
    (run_dir / "run.json").write_text(json.dumps(result, indent=1))
    return result


def main(argv=None):
    """명령줄 실행: 설정 파일을 읽고 실행 목록을 하나씩 돌린다.

    출력: 0(모두 성공), 2(실패한 실행이 있음), 130(Ctrl+C로 멈춤)
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", required=True)                   # 실험 설정 파일
    ap.add_argument("--runs-dir", default="runs")              # 결과 폴더
    ap.add_argument("--content", default=os.environ.get("CONTENT_DIR", "content"))   # 영상 폴더
    ap.add_argument("--list", action="store_true", help="print the runs and stop")
    ap.add_argument("--only", type=int, default=0, help="run at most N runs (for trials)")
    ap.add_argument("--retries", type=int, default=1)          # 실패하면 몇 번 더 할지
    ap.add_argument("--stop-origin-at", type=float, default=0, help="fault test: stop origin after N s")
    args = ap.parse_args(argv)

    grid = yaml.safe_load(open(args.grid))
    runs = expand_grid(grid)
    per_run = grid["fixed"]["duration"] + 40          # 실행 하나 예상 시간(초)
    print(f"{grid['name']}: {len(runs)} runs, about {len(runs) * per_run / 3600:.1f} h")
    if args.list:
        for r in runs:
            print(" ", r["run_id"])
        return 0

    # 영상 폴더와 sizes.json
    content = Path(args.content)
    if not content.is_absolute():
        content = ROOT / content
    sizes = json.loads((content / "sizes.json").read_text())
    os.environ.setdefault("CONTENT_DIR", str(content))

    # 원본과 엣지를 한 번 띄우고, 버전 정보를 모은다
    stack = Stack()
    stack.env["CONTENT_DIR"] = str(content)
    stack.prepare_dirs()
    stack.write_edge_conf(cache_bytes(runs[0], sizes))
    print("origin:", stack.ensure_origin())
    stack.fresh_edge()
    meta = {"code_version": git_version(), "host": host_info(), "versions": stack.versions(),
            "content_dir": str(content)}

    fault = None
    if args.stop_origin_at:
        fault = {"stop_origin_at": args.stop_origin_at}

    out_root = Path(args.runs_dir)
    if not out_root.is_absolute():
        out_root = ROOT / out_root
    out_root = out_root / grid["name"]

    if args.only:
        todo = runs[: args.only]
    else:
        todo = runs

    try:
        n_fail = run_all(stack, todo, out_root, sizes, meta, fault, args.retries)
    except KeyboardInterrupt:
        print("\nstopped by user; removing viewer containers")
        stack.kill_orphans()
        return 130

    print(f"finished: {len(todo) - n_fail} ok, {n_fail} failed")
    if n_fail == 0:
        return 0
    return 2


def run_all(stack, todo, out_root, sizes, meta, fault, retries):
    """실행 목록을 순서대로 돌린다. 이미 성공한 것은 건너뛰고, 실패하면 retries번 더 한다.

    출력: 끝까지 실패한 실행 수
    """
    n_fail = 0
    total = len(todo)
    number = 0
    for cfg in todo:
        number = number + 1
        run_dir = out_root / cfg["run_id"]
        done_file = run_dir / "run.json"
        if done_file.exists() and json.loads(done_file.read_text()).get("status") == "ok":
            print(f"[{number}/{total}] {cfg['run_id']}: already done")
            continue

        # 장애 테스트는 일부러 실패시키는 것이라 다시 하지 않는다
        if fault:
            attempts = 1
        else:
            attempts = 1 + retries

        for attempt in range(attempts):
            print(f"[{number}/{total}] {cfg['run_id']} (attempt {attempt + 1}) ...", flush=True)
            res = one_run(stack, cfg, sizes, run_dir, meta, fault)
            print(f"    {res}", flush=True)
            if res["status"] == "ok":
                break

        if res["status"] != "ok":
            n_fail = n_fail + 1
    return n_fail


if __name__ == "__main__":
    sys.exit(main())
