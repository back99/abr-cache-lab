"""M5 Experiment runner.

For each setting and seed in a grid file: write the edge config with this run's
cache size, start a fresh edge (empty cache), wait for the health check, run the
viewers, collect the logs into one folder per run, and mark the run failed if
more than 1% of requests failed (a failed run is repeated once).

    python -m abrlab.runner --grid configs/t2_depth.yaml
    python -m abrlab.runner --grid configs/t2_depth.yaml --list      # show runs, do nothing
"""

import argparse
import itertools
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

ROOT = Path(__file__).resolve().parents[2]
ERROR_LIMIT = 0.01
SHORT = {"depth": "d", "seg_len": "s", "pattern": "p", "cache_frac": "c",
         "cache_basis": "b", "policy": "pol", "viewers": "v"}


def expand_grid(grid):
    """Grid file -> list of run settings (dicts), seeds innermost."""
    runs = []
    for block in grid.get("blocks", [{}]):
        vary = block.get("vary", {})
        keys = list(vary)
        for combo in itertools.product(*[vary[k] for k in keys]):
            for seed in grid["seeds"]:
                cfg = dict(grid["fixed"])
                cfg.update(block.get("set", {}))
                cfg.update(dict(zip(keys, combo)))
                cfg["seed"] = seed
                cfg["grid"] = grid["name"]
                cfg["run_id"] = run_id(cfg)
                runs.append(cfg)
    ids = [r["run_id"] for r in runs]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"duplicate runs in grid: {sorted(dup)[:3]}")
    return runs


def run_id(cfg):
    parts = [f"d{cfg['depth']}", f"s{cfg['seg_len']}", cfg["pattern"],
             f"c{int(round(cfg['cache_frac'] * 100))}{cfg['cache_basis']}", f"pol{cfg['policy']}"]
    if cfg.get("viewers") != 200:
        parts.append(f"v{cfg['viewers']}")
    if cfg.get("warmup_tag"):
        parts.append(cfg["warmup_tag"])
    parts.append(f"seed{cfg['seed']}")
    return "_".join(parts)


def cache_bytes(cfg, sizes):
    """Alternative A (basis d1): same GB for every ladder = frac x bytes of the
    1-level ladder at 4 s. Alternative B (basis own): frac x this ladder's own bytes."""
    if sizes["config"]["clips"] != cfg["clips"]:
        raise ValueError(f"content has {sizes['config']['clips']} clips, run wants {cfg['clips']}")
    t = sizes["totals"]
    if cfg["cache_basis"] == "d1":
        base = t["s4_d1"]
    elif cfg["cache_basis"] == "own":
        if cfg["policy"] != "A":
            raise ValueError("cache_basis own is only defined for policy A")
        base = t[f"s{cfg['seg_len']}_d{cfg['depth']}"]
    else:
        raise ValueError(f"unknown cache_basis {cfg['cache_basis']}")
    return int(base * cfg["cache_frac"])


class Stack:
    """Thin wrapper around `docker compose` for this project."""

    def __init__(self):
        self.state = Path(os.environ.get("STATE_DIR", ROOT / "state"))
        self.port = int(os.environ.get("EDGE_PORT", "8080"))
        self.env = dict(os.environ)
        self.env.setdefault("STATE_DIR", str(self.state))

    def compose(self, *args, check=True, capture=False):
        files = ["-f", str(ROOT / "docker-compose.yml")]
        if self.env.get("ORIGIN_IMPL", "nginx") == "python":  # fallback for risk R1
            files += ["-f", str(ROOT / "docker-compose.pyorigin.yml")]
        cmd = ["docker", "compose", *files, *args]
        p = subprocess.run(cmd, cwd=ROOT, env=self.env, text=True,
                           stdout=subprocess.PIPE if capture else None,
                           stderr=subprocess.PIPE if capture else None)
        if check and p.returncode != 0:
            raise RuntimeError(f"failed: {' '.join(cmd)}\n{p.stderr or ''}")
        return p

    def kill_orphans(self):
        """Remove viewer containers left over from an interrupted run, so they
        cannot send requests into the next run."""
        proj = self.env.get("COMPOSE_PROJECT_NAME") or ROOT.name.lower().replace(" ", "")
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={proj}",
                              "--filter", "label=com.docker.compose.service=tools"],
                             capture_output=True, text=True).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True)
        return len(ids)

    def prepare_dirs(self):
        for d in ("edge_logs", "origin_logs"):
            (self.state / d).mkdir(parents=True, exist_ok=True)

    def write_edge_conf(self, max_bytes):
        """Cache size for the next edge container (Varnish -s file,...,CACHE_KB k)."""
        self.env["CACHE_KB"] = str(max_bytes // 1024)

    def ensure_origin(self):
        self.compose("up", "-d", "--no-build", "origin")
        netem = self.state / "origin_logs" / "netem.txt"
        for _ in range(30):
            if netem.exists() and netem.read_text().strip():
                break
            time.sleep(0.5)
        text = netem.read_text().strip() if netem.exists() else "no netem.txt"
        if "FAILED" in text:
            raise RuntimeError("origin could not set up netem delay: " + text)
        return text

    def fresh_edge(self):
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
                pass
            time.sleep(0.5)
        raise RuntimeError("edge health check failed")

    def truncate_origin_log(self):
        p = self.state / "origin_logs" / "origin.log"
        if p.exists():
            with open(p, "w"):
                pass  # same file, nginx keeps appending

    def run_viewers(self, cfg_path, out_dir):
        rel_cfg = Path(cfg_path).resolve().relative_to(ROOT)
        rel_out = Path(out_dir).resolve().relative_to(ROOT)
        return self.compose("run", "--rm", "-T", "--no-deps", "tools", "python", "-m", "abrlab.viewer",
                            "--config", rel_cfg.as_posix(), "--out", rel_out.as_posix(),
                            "--base-url", "http://edge", check=False).returncode

    def versions(self):
        def out(*a):
            p = self.compose(*a, check=False, capture=True)
            return ((p.stdout or "") + (p.stderr or "")).strip()
        v = {
            "varnish_edge": out("exec", "-T", "edge", "varnishd", "-V").splitlines()[:1],
            "nginx_origin": out("exec", "-T", "origin", "sh", "-c", "nginx -v 2>&1 || python --version"),
            "python_tools": out("run", "--rm", "-T", "--no-deps", "tools", "python", "--version"),
            "ffmpeg_tools": out("run", "--rm", "-T", "--no-deps", "tools", "sh", "-c",
                                "ffmpeg -version | head -1"),
            "pip_freeze": out("run", "--rm", "-T", "--no-deps", "tools", "pip", "freeze").splitlines(),
        }
        return v


def host_info():
    info = {"platform": platform.platform(), "machine": platform.machine(), "cpus": os.cpu_count(),
            "python_host": sys.version.split()[0]}
    try:
        if sys.platform == "darwin":
            info["mem_bytes"] = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"]).strip())
            info["cpu_model"] = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"],
                                                        text=True).strip()
        else:
            with open("/proc/meminfo") as f:
                info["mem_bytes"] = int(f.readline().split()[1]) * 1024
    except Exception:
        pass
    return info


def git_version():
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"],
                                             cwd=ROOT, text=True).strip())
        return commit + ("-dirty" if dirty else "")
    except Exception:
        return "unknown"


def one_run(stack, cfg, sizes, run_dir, meta, fault=None):
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = dict(cfg)
    cfg["cache_bytes"] = cache_bytes(cfg, sizes)
    cfg_path = run_dir / "config.json"
    cfg_path.write_text(json.dumps({**cfg, **meta}, indent=1))

    stack.kill_orphans()
    stack.write_edge_conf(cfg["cache_bytes"])
    stack.ensure_origin()
    stack.fresh_edge()
    stack.truncate_origin_log()

    stopper = None
    if fault and fault.get("stop_origin_at"):
        def stop_later():
            time.sleep(fault["stop_origin_at"])
            stack.compose("stop", "origin", capture=True)
        stopper = threading.Thread(target=stop_later, daemon=True)
        stopper.start()

    t0 = time.time()
    rc = stack.run_viewers(cfg_path, run_dir)
    elapsed = time.time() - t0
    time.sleep(2)  # let nginx write the last log lines
    for src, name in [(stack.state / "edge_logs" / "edge.log", "edge.log"),
                      (stack.state / "edge_logs" / "cache_size.log", "cache_size.log"),
                      (stack.state / "origin_logs" / "origin.log", "origin.log"),
                      (stack.state / "origin_logs" / "netem.txt", "netem.txt")]:
        if src.exists():
            shutil.copy(src, run_dir / name)
    if stopper:
        stopper.join(timeout=5)
        stack.compose("start", "origin", capture=True, check=False)

    summ_p = run_dir / "viewer_summary.json"
    summary = json.loads(summ_p.read_text()) if summ_p.exists() else {"requests": 0, "errors": 0}
    err_rate = summary["errors"] / max(1, summary["requests"])
    status = "ok" if (rc == 0 and summary["requests"] > 0 and err_rate <= ERROR_LIMIT) else "failed"
    result = {"status": status, "viewer_exit": rc, "error_rate": round(err_rate, 5),
              "requests": summary["requests"], "elapsed_s": round(elapsed, 1)}
    (run_dir / "run.json").write_text(json.dumps(result, indent=1))
    return result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", required=True)
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--content", default=os.environ.get("CONTENT_DIR", "content"))
    ap.add_argument("--list", action="store_true", help="print the runs and stop")
    ap.add_argument("--only", type=int, default=0, help="run at most N runs (for trials)")
    ap.add_argument("--retries", type=int, default=1)
    ap.add_argument("--stop-origin-at", type=float, default=0, help="fault test: stop origin after N s")
    args = ap.parse_args(argv)

    grid = yaml.safe_load(open(args.grid))
    runs = expand_grid(grid)
    per_run = grid["fixed"]["duration"] + 40
    print(f"{grid['name']}: {len(runs)} runs, about {len(runs) * per_run / 3600:.1f} h")
    if args.list:
        for r in runs:
            print(" ", r["run_id"])
        return 0

    content = Path(args.content)
    content = content if content.is_absolute() else ROOT / content
    sizes = json.loads((content / "sizes.json").read_text())
    os.environ.setdefault("CONTENT_DIR", str(content))
    stack = Stack()
    stack.env["CONTENT_DIR"] = str(content)
    stack.prepare_dirs()
    stack.write_edge_conf(cache_bytes(runs[0], sizes))
    print("origin:", stack.ensure_origin())
    stack.fresh_edge()
    meta = {"code_version": git_version(), "host": host_info(), "versions": stack.versions(),
            "content_dir": str(content)}
    fault = {"stop_origin_at": args.stop_origin_at} if args.stop_origin_at else None

    out_root = Path(args.runs_dir)
    out_root = (out_root if out_root.is_absolute() else ROOT / out_root) / grid["name"]
    todo = runs[: args.only] if args.only else runs
    try:
        n_fail = run_all(stack, todo, out_root, sizes, meta, fault, args.retries)
    except KeyboardInterrupt:
        print("\nstopped by user; removing viewer containers")
        stack.kill_orphans()
        return 130
    print(f"finished: {len(todo) - n_fail} ok, {n_fail} failed")
    return 0 if n_fail == 0 else 2


def run_all(stack, todo, out_root, sizes, meta, fault, retries):
    n_fail = 0
    for i, cfg in enumerate(todo, 1):
        run_dir = out_root / cfg["run_id"]
        done = run_dir / "run.json"
        if done.exists() and json.loads(done.read_text()).get("status") == "ok":
            print(f"[{i}/{len(todo)}] {cfg['run_id']}: already done")
            continue
        for attempt in range(1 + (0 if fault else retries)):
            print(f"[{i}/{len(todo)}] {cfg['run_id']} (attempt {attempt + 1}) ...", flush=True)
            res = one_run(stack, cfg, sizes, run_dir, meta, fault)
            print(f"    {res}", flush=True)
            if res["status"] == "ok":
                break
        n_fail += res["status"] != "ok"
    return n_fail


if __name__ == "__main__":
    sys.exit(main())
