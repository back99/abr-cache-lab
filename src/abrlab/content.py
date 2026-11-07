"""M1 Content generator.

Encodes every clip at all 7 levels once (fixed 2 s GOP, no scene-cut keyframes,
CBR), then cuts the same encodes into HLS segments of each length with stream
copy. Writes master playlists per ladder and sizes.json (bytes of every file).

    python -m abrlab.content --config configs/content.yaml
    python -m abrlab.content --config configs/content_small.yaml --fake   # dummy bytes, no FFmpeg
"""

import argparse
import concurrent.futures as cf
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import yaml

from .ladder import LADDERS, LEVEL_KBPS, LEVEL_RES, master_name

# MPEG-TS adds overhead (about 26 kbps plus 2.8%, measured on test encodes).
# Encode a bit lower so the bytes on disk land close to each level's target.
TS_OVERHEAD_KBPS = 25.8
TS_OVERHEAD_FACTOR = 1.028


def encode_kbps(level):
    return int((LEVEL_KBPS[level] - TS_OVERHEAD_KBPS) / TS_OVERHEAD_FACTOR)


def load_config(path):
    with open(path) as f:
        cfg = yaml.safe_load(f)
    cfg["seg_lens"] = {int(k): [int(x) for x in v] for k, v in cfg["seg_lens"].items()}
    return cfg


def run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{p.stderr[-2000:]}")
    return p.stdout


def encode_one(cfg, work, clip, level):
    """One clip at one level -> work/clipCC_lL.mp4."""
    out = work / f"clip{clip:02d}_l{level}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    w, h = LEVEL_RES[level]
    fps, gop_s, dur = cfg["fps"], cfg["gop_s"], cfg["duration_s"]
    kbps = encode_kbps(level)
    gop = fps * gop_s
    # Each clip looks different: own hue and own noise seed.
    src = (
        f"testsrc2=size={w}x{h}:rate={fps}:duration={dur},"
        f"hue=h={(clip * 37) % 360},noise=alls=12:allf=t:all_seed={clip + 1}"
    )
    tmp = out.with_suffix(".tmp.mp4")
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", src,
        "-c:v", "libx264", "-preset", cfg.get("preset", "veryfast"), "-pix_fmt", "yuv420p",
        "-b:v", f"{kbps}k", "-minrate", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps}k",
        "-x264-params", f"nal-hrd=cbr:force-cfr=1:keyint={gop}:min-keyint={gop}:scenecut=0",
        "-threads", str(cfg.get("threads_per_job", 2)),
        "-an", "-movflags", "+faststart", str(tmp),
    ])
    tmp.rename(out)
    return out


def segment_one(cfg, work, out_dir, clip, level, seg_len):
    """Cut one encode into HLS segments of seg_len seconds (stream copy)."""
    d = out_dir / f"s{seg_len}" / f"clip{clip:02d}" / f"l{level}"
    if (d / "index.m3u8").exists():
        return
    d.mkdir(parents=True, exist_ok=True)
    src = work / f"clip{clip:02d}_l{level}.mp4"
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-c", "copy", "-f", "hls", "-hls_time", str(seg_len), "-hls_list_size", "0",
        "-hls_playlist_type", "vod", "-start_number", "0",
        "-hls_segment_filename", str(d / "seg%03d.ts"), str(d / "index.m3u8.tmp"),
    ])
    (d / "index.m3u8.tmp").rename(d / "index.m3u8")


def fake_one(cfg, out_dir, clip, level, seg_len, rng):
    """Dummy segments with the right sizes (for tests and dry runs, no FFmpeg)."""
    d = out_dir / f"s{seg_len}" / f"clip{clip:02d}" / f"l{level}"
    d.mkdir(parents=True, exist_ok=True)
    n = cfg["duration_s"] // seg_len
    size = LEVEL_KBPS[level] * 1000 * seg_len // 8
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{seg_len}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for i in range(n):
        p = d / f"seg{i:03d}.ts"
        if not p.exists() or p.stat().st_size != size:
            p.write_bytes(bytes([clip, level]) * (size // 2) + b"\0" * (size % 2))
        lines += [f"#EXTINF:{seg_len:.6f},", f"seg{i:03d}.ts"]
    lines.append("#EXT-X-ENDLIST")
    (d / "index.m3u8").write_text("\n".join(lines) + "\n")


def write_masters(cfg, out_dir):
    for seg_len, levels in cfg["seg_lens"].items():
        for clip in range(cfg["clips"]):
            cdir = out_dir / f"s{seg_len}" / f"clip{clip:02d}"
            for d, lv in LADDERS.items():
                if not set(lv) <= set(levels):
                    continue
                lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
                for level in lv:
                    w, h = LEVEL_RES[level]
                    lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={LEVEL_KBPS[level] * 1000},RESOLUTION={w}x{h}")
                    lines.append(f"l{level}/index.m3u8")
                (cdir / master_name(lv)).write_text("\n".join(lines) + "\n")


def write_sizes(cfg, out_dir):
    """sizes.json: bytes of every segment, plus total bytes per (seg_len, depth)."""
    files = {}
    for p in sorted(out_dir.glob("s*/clip*/l*/seg*.ts")):
        files[p.relative_to(out_dir).as_posix()] = p.stat().st_size
    totals = {}
    for seg_len, levels in cfg["seg_lens"].items():
        per_level = {}
        for level in levels:
            per_level[level] = sum(v for k, v in files.items()
                                   if k.startswith(f"s{seg_len}/") and f"/l{level}/" in k)
        for d, lv in LADDERS.items():
            if set(lv) <= set(levels):
                totals[f"s{seg_len}_d{d}"] = sum(per_level[x] for x in lv)
        totals.update({f"s{seg_len}_l{k}": v for k, v in per_level.items()})
    out = {"config": {k: cfg[k] for k in ("clips", "duration_s", "fps", "gop_s")},
           "totals": totals, "files": files}
    (out_dir / "sizes.json").write_text(json.dumps(out, indent=0, sort_keys=True))
    return out


def check_bitrates(cfg, sizes, tol=0.10):
    """Each level's real bitrate (bytes on disk) must be within 10% of its target."""
    rows, ok = [], True
    seg_len = 4 if 4 in cfg["seg_lens"] else min(cfg["seg_lens"])
    for level in cfg["seg_lens"][seg_len]:
        total = sizes["totals"][f"s{seg_len}_l{level}"]
        kbps = total * 8 / (cfg["clips"] * cfg["duration_s"]) / 1000
        err = kbps / LEVEL_KBPS[level] - 1
        ok &= abs(err) <= tol
        rows.append((level, LEVEL_KBPS[level], round(kbps, 1), round(100 * err, 1)))
    return ok, rows


def segment_size_spread(sizes, seg_len=4):
    """Coefficient of variation of segment sizes per level (limitation 2 in the plan)."""
    import statistics
    out = {}
    for level in range(1, 8):
        v = [b for k, b in sizes["files"].items() if k.startswith(f"s{seg_len}/") and f"/l{level}/" in k]
        if len(v) > 1:
            out[level] = round(statistics.pstdev(v) / statistics.mean(v), 4)
    return out


def check_keyframes(out_dir, sample=None):
    """Every segment must start with a keyframe (ffprobe on its first frame)."""
    segs = sorted(out_dir.glob("s*/clip*/l*/seg*.ts"))
    if sample:
        random.Random(0).shuffle(segs)
        segs = segs[:sample]

    def first_is_key(p):
        out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
                   "-show_entries", "frame=key_frame", "-of", "csv=p=0", str(p)])
        lines = out.strip().splitlines()
        return bool(lines) and lines[0].split(",")[0].strip() == "1"

    bad = []
    with cf.ThreadPoolExecutor(os.cpu_count() or 2) as ex:
        for p, ok in zip(segs, ex.map(first_is_key, segs)):
            if not ok:
                bad.append(str(p))
    return len(segs), bad


def check_durations(cfg, out_dir):
    """Every segment in every media playlist must have exactly seg_len seconds."""
    bad = []
    for seg_len in cfg["seg_lens"]:
        for pl in out_dir.glob(f"s{seg_len}/clip*/l*/index.m3u8"):
            for line in pl.read_text().splitlines():
                if line.startswith("#EXTINF:"):
                    dur = float(line[8:].split(",")[0])
                    if abs(dur - seg_len) > 0.05:
                        bad.append(f"{pl}: {dur}")
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="configs/content.yaml")
    ap.add_argument("--out", default=None, help="output folder (default: out_dir in config)")
    ap.add_argument("--fake", action="store_true", help="dummy bytes with the right sizes, no FFmpeg")
    ap.add_argument("--jobs", type=int, default=None)
    ap.add_argument("--keyframe-sample", type=int, default=0, help="0 = check every segment")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    out_dir = Path(args.out or cfg["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = args.jobs or max(1, (os.cpu_count() or 2) // cfg.get("threads_per_job", 2))
    t0 = time.time()
    all_levels = sorted({lv for v in cfg["seg_lens"].values() for lv in v})

    if args.fake:
        rng = random.Random(0)
        for seg_len, levels in cfg["seg_lens"].items():
            for clip in range(cfg["clips"]):
                for level in levels:
                    fake_one(cfg, out_dir, clip, level, seg_len, rng)
    else:
        work = out_dir / "_encodes"
        work.mkdir(exist_ok=True)
        tasks = [(c, lv) for lv in sorted(all_levels, reverse=True) for c in range(cfg["clips"])]
        print(f"encoding {len(tasks)} clip-levels with {jobs} jobs ...", flush=True)
        with cf.ThreadPoolExecutor(jobs) as ex:
            futs = [ex.submit(encode_one, cfg, work, c, lv) for c, lv in tasks]
            for i, f in enumerate(cf.as_completed(futs), 1):
                f.result()
                if i % 10 == 0 or i == len(futs):
                    print(f"  encoded {i}/{len(futs)}  ({time.time() - t0:.0f} s)", flush=True)
        seg_tasks = [(c, lv, s) for s, levels in cfg["seg_lens"].items()
                     for lv in levels for c in range(cfg["clips"])]
        print(f"segmenting {len(seg_tasks)} playlists ...", flush=True)
        with cf.ThreadPoolExecutor(os.cpu_count() or 2) as ex:
            list(ex.map(lambda t: segment_one(cfg, work, out_dir, *t), seg_tasks))

    write_masters(cfg, out_dir)
    sizes = write_sizes(cfg, out_dir)
    ok, rows = check_bitrates(cfg, sizes)
    print("level  target_kbps  real_kbps  error_%")
    for r in rows:
        print("  l%d   %6d      %8.1f   %+5.1f" % r)
    print("bitrate check:", "PASS" if ok else "FAIL (a level is more than 10% off)")
    print("segment size spread (CV per level, s=4):", segment_size_spread(sizes))
    bad_dur = check_durations(cfg, out_dir)
    print("duration check:", "PASS" if not bad_dur else f"FAIL {bad_dur[:5]}")
    report = {"bitrates": rows, "bitrate_ok": ok, "duration_bad": bad_dur[:20],
              "size_cv": segment_size_spread(sizes), "seconds": round(time.time() - t0)}
    if not args.fake:
        n, bad = check_keyframes(out_dir, args.keyframe_sample or None)
        print(f"keyframe check: {n - len(bad)}/{n} segments start with a keyframe",
              "PASS" if not bad else f"FAIL {bad[:5]}")
        report.update(keyframe_checked=n, keyframe_bad=bad[:20])
        ok = ok and not bad
    (out_dir / "content_report.json").write_text(json.dumps(report, indent=1))
    total_gb = sum(sizes["files"].values()) / 1e9
    print(f"done: {len(sizes['files'])} segments, {total_gb:.2f} GB, {time.time() - t0:.0f} s")
    return 0 if (ok and not bad_dur) else 1


if __name__ == "__main__":
    sys.exit(main())
