"""M1 영상 만들기 (Content generator).

이 파일이 하는 일
1) 인코딩: 영상 30개를 화질 7단계로 한 번씩 인코딩한다 (FFmpeg).
   - GOP(키프레임 간격)를 2초로 고정하고, 장면 전환 키프레임은 끈다.
     그래서 2, 4, 6, 10초 어디서 잘라도 조각이 키프레임으로 시작한다.
   - CBR(고정 비트레이트)로 인코딩해서 각 단계의 크기가 목표에 가깝게 한다.
2) 자르기: 같은 인코딩 파일을 2, 4, 6, 10초 HLS 세그먼트로 자른다 (재인코딩 없이 복사만).
3) master playlist를 사다리(d=1, 3, 5, 7)마다 만든다.
4) sizes.json: 모든 세그먼트의 바이트 수와, 사다리별 전체 바이트를 기록한다.
   (실행기가 캐시 크기를 계산할 때 쓴다)
5) 검사: 비트레이트가 목표의 10% 안인지, 세그먼트 길이가 정확한지, 키프레임으로 시작하는지.

실행 방법:
    python -m abrlab.content --config configs/content.yaml
    python -m abrlab.content --config configs/content_small.yaml --fake   # 가짜 바이트 (FFmpeg 없이, 테스트용)
"""

import argparse
import concurrent.futures as cf
import json
import os
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

import yaml

from .ladder import LADDERS, LEVEL_KBPS, LEVEL_RES, master_name

# MPEG-TS 파일은 영상 데이터 말고도 추가 바이트가 붙는다 (약 26 kbps + 2.8%, 테스트 인코딩으로 측정).
# 그래서 목표보다 조금 낮게 인코딩해야 파일 크기가 목표 비트레이트에 맞는다.
TS_OVERHEAD_KBPS = 25.8
TS_OVERHEAD_FACTOR = 1.028


def encode_kbps(level):
    """화질 단계를 인코딩할 때 FFmpeg에 줄 비트레이트(kbps).

    입력: level - 단계 번호. 예: 4 (목표 1200 kbps)
    출력: 인코딩 비트레이트. 예: 1142 (TS 추가 바이트를 빼고 계산)
    """
    return int((LEVEL_KBPS[level] - TS_OVERHEAD_KBPS) / TS_OVERHEAD_FACTOR)


def load_config(path):
    """영상 설정 파일(YAML)을 읽는다.

    입력: path - 예: "configs/content.yaml"
    출력: 설정 딕셔너리. seg_lens는 {세그먼트 길이(정수): [단계 번호(정수), ...]}로 바꿔 둔다.
    """
    with open(path) as f:
        cfg = yaml.safe_load(f)
    seg_lens = {}
    for seg_len, levels in cfg["seg_lens"].items():
        level_list = []
        for x in levels:
            level_list.append(int(x))
        seg_lens[int(seg_len)] = level_list
    cfg["seg_lens"] = seg_lens
    return cfg


def run(cmd):
    """명령어 하나(FFmpeg 등)를 실행한다. 실패하면 오류 메시지와 함께 멈춘다.

    입력: cmd - 명령어 목록. 예: ["ffmpeg", "-i", "a.mp4", ...]
    출력: 명령어가 화면에 출력한 내용(문자열)
    """
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{p.stderr[-2000:]}")
    return p.stdout


def encode_one(cfg, work, clip, level):
    """영상 하나를 화질 하나로 인코딩한다 → work/clipCC_lL.mp4

    하는 일: FFmpeg 테스트 화면(testsrc2)으로 영상을 만든다.
             영상마다 색(hue)과 노이즈 씨앗을 다르게 해서 서로 다른 영상이 되게 한다.
             이미 만들어진 파일이 있으면 건너뛴다 (중간에 멈췄다 다시 실행해도 된다).
    입력:
        cfg   - 영상 설정 (fps, gop_s, duration_s, preset 등)
        work  - 인코딩 파일을 둘 폴더
        clip  - 영상 번호 (0~29)
        level - 화질 단계 번호 (1~7)
    출력: 만든 파일의 경로
    """
    out = work / f"clip{clip:02d}_l{level}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out

    w, h = LEVEL_RES[level]
    fps = cfg["fps"]
    dur = cfg["duration_s"]
    kbps = encode_kbps(level)
    gop = fps * cfg["gop_s"]          # 키프레임 간격(프레임 수). 25fps x 2초 = 50

    # 입력 영상: 테스트 화면 + 영상마다 다른 색 + 영상마다 다른 노이즈
    src = (
        f"testsrc2=size={w}x{h}:rate={fps}:duration={dur},"
        f"hue=h={(clip * 37) % 360},noise=alls=12:allf=t:all_seed={clip + 1}"
    )

    tmp = out.with_suffix(".tmp.mp4")     # 다 만든 뒤에 이름을 바꿔서, 반쯤 만든 파일이 남지 않게 한다
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", src,
        "-c:v", "libx264", "-preset", cfg.get("preset", "veryfast"), "-pix_fmt", "yuv420p",
        # CBR: 평균, 최소, 최대 비트레이트를 모두 같게
        "-b:v", f"{kbps}k", "-minrate", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps}k",
        # nal-hrd=cbr: 진짜 고정 비트레이트, keyint=min-keyint: GOP 고정, scenecut=0: 장면 전환 키프레임 끔
        "-x264-params", f"nal-hrd=cbr:force-cfr=1:keyint={gop}:min-keyint={gop}:scenecut=0",
        "-threads", str(cfg.get("threads_per_job", 2)),
        "-an", "-movflags", "+faststart", str(tmp),
    ])
    tmp.rename(out)
    return out


def segment_one(cfg, work, out_dir, clip, level, seg_len):
    """인코딩 파일 하나를 seg_len초 HLS 세그먼트로 자른다 (재인코딩 없이 복사).

    결과: out_dir/s{길이}/clip{번호}/l{단계}/seg000.ts, seg001.ts, ..., index.m3u8
    이미 index.m3u8이 있으면 건너뛴다.
    """
    d = out_dir / f"s{seg_len}" / f"clip{clip:02d}" / f"l{level}"
    if (d / "index.m3u8").exists():
        return
    d.mkdir(parents=True, exist_ok=True)
    src = work / f"clip{clip:02d}_l{level}.mp4"
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-c", "copy",                                  # 복사만 (화질 변화 없음)
        "-f", "hls", "-hls_time", str(seg_len),        # seg_len초마다 자르기
        "-hls_list_size", "0", "-hls_playlist_type", "vod", "-start_number", "0",
        "-hls_segment_filename", str(d / "seg%03d.ts"), str(d / "index.m3u8.tmp"),
    ])
    (d / "index.m3u8.tmp").rename(d / "index.m3u8")


def fake_one(cfg, out_dir, clip, level, seg_len, rng):
    """가짜 세그먼트를 만든다 (테스트용, FFmpeg 없이). 크기만 진짜와 같게 한다.

    하는 일: 세그먼트 크기 = 비트레이트 x 길이 / 8 바이트로 채운 파일과 playlist를 만든다.
    입력: cfg, out_dir, clip(영상 번호), level(단계), seg_len(초), rng(사용 안 함)
    """
    d = out_dir / f"s{seg_len}" / f"clip{clip:02d}" / f"l{level}"
    d.mkdir(parents=True, exist_ok=True)
    n = cfg["duration_s"] // seg_len                     # 세그먼트 수
    size = LEVEL_KBPS[level] * 1000 * seg_len // 8       # 세그먼트 하나의 바이트

    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{seg_len}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for i in range(n):
        p = d / f"seg{i:03d}.ts"
        if not p.exists() or p.stat().st_size != size:
            p.write_bytes(bytes([clip, level]) * (size // 2) + b"\0" * (size % 2))
        lines.append(f"#EXTINF:{seg_len:.6f},")
        lines.append(f"seg{i:03d}.ts")
    lines.append("#EXT-X-ENDLIST")
    (d / "index.m3u8").write_text("\n".join(lines) + "\n")


def ladder_fits(ladder_levels, available_levels):
    """사다리의 모든 단계가 이 세그먼트 길이에 만들어져 있으면 True."""
    for lv in ladder_levels:
        if lv not in available_levels:
            return False
    return True


def write_masters(cfg, out_dir):
    """영상마다, 세그먼트 길이마다, 사다리마다 master playlist(화질 목록)를 만든다.

    결과 예: out_dir/s4/clip07/master_d3.m3u8 (1, 4, 7번 단계가 적힌 목록)
    그 길이에 만들어진 단계로 만들 수 있는 사다리만 만든다. (2초는 d=5까지만)
    """
    for seg_len, levels in cfg["seg_lens"].items():
        for clip in range(cfg["clips"]):
            clip_dir = out_dir / f"s{seg_len}" / f"clip{clip:02d}"
            for d, ladder_levels in LADDERS.items():
                if not ladder_fits(ladder_levels, levels):
                    continue
                lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
                for level in ladder_levels:
                    w, h = LEVEL_RES[level]
                    lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={LEVEL_KBPS[level] * 1000},RESOLUTION={w}x{h}")
                    lines.append(f"l{level}/index.m3u8")
                (clip_dir / master_name(ladder_levels)).write_text("\n".join(lines) + "\n")


def write_sizes(cfg, out_dir):
    """sizes.json을 쓴다: 모든 세그먼트의 바이트 수, 그리고 합계.

    합계(totals)의 이름:
        "s4_l5" - 4초 세그먼트, 5번 단계, 영상 전체의 바이트 합
        "s4_d3" - 4초 세그먼트, d=3 사다리(1, 4, 7번 단계)의 바이트 합
    실행기는 "s4_d1"(1단계 사다리 전체 바이트)의 50%를 기본 캐시 크기로 쓴다.
    출력: sizes.json에 쓴 내용(딕셔너리)
    """
    # 1) 세그먼트 파일마다 바이트 수
    files = {}
    for p in sorted(out_dir.glob("s*/clip*/l*/seg*.ts")):
        files[p.relative_to(out_dir).as_posix()] = p.stat().st_size

    # 2) 합계
    totals = {}
    for seg_len, levels in cfg["seg_lens"].items():
        per_level = {}
        for level in levels:
            total = 0
            for name, nbytes in files.items():
                if name.startswith(f"s{seg_len}/") and f"/l{level}/" in name:
                    total = total + nbytes
            per_level[level] = total

        for d, ladder_levels in LADDERS.items():
            if ladder_fits(ladder_levels, levels):
                ladder_total = 0
                for lv in ladder_levels:
                    ladder_total = ladder_total + per_level[lv]
                totals[f"s{seg_len}_d{d}"] = ladder_total

        for level, total in per_level.items():
            totals[f"s{seg_len}_l{level}"] = total

    config_part = {}
    for key in ("clips", "duration_s", "fps", "gop_s"):
        config_part[key] = cfg[key]
    out = {"config": config_part, "totals": totals, "files": files}
    (out_dir / "sizes.json").write_text(json.dumps(out, indent=0, sort_keys=True))
    return out


def check_bitrates(cfg, sizes, tol=0.10):
    """단계마다 실제 비트레이트(파일 크기로 계산)가 목표의 10% 안인지 확인한다.

    출력: (모두 통과했는지 True/False,
           [(단계, 목표 kbps, 실제 kbps, 오차 %), ...])
    """
    rows = []
    ok = True
    if 4 in cfg["seg_lens"]:
        seg_len = 4
    else:
        seg_len = min(cfg["seg_lens"])

    for level in cfg["seg_lens"][seg_len]:
        total = sizes["totals"][f"s{seg_len}_l{level}"]
        seconds = cfg["clips"] * cfg["duration_s"]          # 전체 영상 길이(초)
        kbps = total * 8 / seconds / 1000                   # 바이트 → kbps
        err = kbps / LEVEL_KBPS[level] - 1                  # 예: 0.02 = 2% 높음
        if abs(err) > tol:
            ok = False
        rows.append((level, LEVEL_KBPS[level], round(kbps, 1), round(100 * err, 1)))
    return ok, rows


def segment_size_spread(sizes, seg_len=4):
    """단계마다 세그먼트 크기가 얼마나 들쭉날쭉한지 (변동계수 = 표준편차 / 평균).

    합성 영상은 실제 영상보다 크기가 균일하다 (계획서의 한계 2). 그 정도를 숫자로 보여준다.
    출력: {단계: 변동계수}. 예: {1: 0.0389, 2: 0.0132, ...}
    """
    out = {}
    for level in range(1, 8):
        values = []
        for name, nbytes in sizes["files"].items():
            if name.startswith(f"s{seg_len}/") and f"/l{level}/" in name:
                values.append(nbytes)
        if len(values) > 1:
            out[level] = round(statistics.pstdev(values) / statistics.mean(values), 4)
    return out


def first_frame_is_keyframe(path):
    """세그먼트 파일의 첫 프레임이 키프레임이면 True (ffprobe로 확인)."""
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
               "-show_entries", "frame=key_frame", "-of", "csv=p=0", str(path)])
    lines = out.strip().splitlines()
    if len(lines) == 0:
        return False
    return lines[0].split(",")[0].strip() == "1"


def check_keyframes(out_dir, sample=None):
    """모든 세그먼트가 키프레임으로 시작하는지 확인한다.

    입력: sample - 숫자를 주면 그 개수만 무작위로 검사 (없으면 전부)
    출력: (검사한 수, 키프레임으로 시작하지 않는 파일 목록)
    """
    segs = sorted(out_dir.glob("s*/clip*/l*/seg*.ts"))
    if sample:
        random.Random(0).shuffle(segs)
        segs = segs[:sample]

    bad = []
    # ffprobe를 여러 개 동시에 돌린다 (CPU 수만큼)
    with cf.ThreadPoolExecutor(os.cpu_count() or 2) as ex:
        results = ex.map(first_frame_is_keyframe, segs)
        for path, ok in zip(segs, results):
            if not ok:
                bad.append(str(path))
    return len(segs), bad


def check_durations(cfg, out_dir):
    """모든 playlist의 모든 세그먼트 길이가 정확히 seg_len초인지 확인한다 (오차 0.05초).

    출력: 틀린 것 목록 (비어 있으면 통과)
    """
    bad = []
    for seg_len in cfg["seg_lens"]:
        for playlist in out_dir.glob(f"s{seg_len}/clip*/l*/index.m3u8"):
            for line in playlist.read_text().splitlines():
                if line.startswith("#EXTINF:"):
                    dur = float(line[8:].split(",")[0])    # "#EXTINF:4.000000," → 4.0
                    if abs(dur - seg_len) > 0.05:
                        bad.append(f"{playlist}: {dur}")
    return bad


def main(argv=None):
    """명령줄 실행: 인코딩 → 자르기 → master playlist → sizes.json → 검사.

    출력: 0(모든 검사 통과) 또는 1(실패)
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="configs/content.yaml")
    ap.add_argument("--out", default=None, help="output folder (default: out_dir in config)")
    ap.add_argument("--fake", action="store_true", help="dummy bytes with the right sizes, no FFmpeg")
    ap.add_argument("--jobs", type=int, default=None)
    ap.add_argument("--keyframe-sample", type=int, default=0, help="0 = check every segment")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.out:
        out_dir = Path(args.out)
    else:
        out_dir = Path(cfg["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    # 동시에 돌릴 인코딩 수 = CPU 수 / 인코딩 하나당 스레드 수
    if args.jobs:
        jobs = args.jobs
    else:
        jobs = (os.cpu_count() or 2) // cfg.get("threads_per_job", 2)
        if jobs < 1:
            jobs = 1
    t0 = time.time()

    # 어느 길이에서든 쓰이는 단계 전부
    all_levels_set = set()
    for levels in cfg["seg_lens"].values():
        for lv in levels:
            all_levels_set.add(lv)
    all_levels = sorted(all_levels_set)

    if args.fake:
        rng = random.Random(0)
        for seg_len, levels in cfg["seg_lens"].items():
            for clip in range(cfg["clips"]):
                for level in levels:
                    fake_one(cfg, out_dir, clip, level, seg_len, rng)
    else:
        work = out_dir / "_encodes"
        work.mkdir(exist_ok=True)

        # 1) 인코딩: (영상, 단계) 조합 전부. 오래 걸리는 높은 화질부터.
        tasks = []
        for lv in sorted(all_levels, reverse=True):
            for c in range(cfg["clips"]):
                tasks.append((c, lv))
        print(f"encoding {len(tasks)} clip-levels with {jobs} jobs ...", flush=True)
        with cf.ThreadPoolExecutor(jobs) as ex:
            futures = []
            for c, lv in tasks:
                futures.append(ex.submit(encode_one, cfg, work, c, lv))
            finished = 0
            for f in cf.as_completed(futures):
                f.result()             # 인코딩 중 오류가 있었으면 여기서 멈춘다
                finished = finished + 1
                if finished % 10 == 0 or finished == len(futures):
                    print(f"  encoded {finished}/{len(futures)}  ({time.time() - t0:.0f} s)", flush=True)

        # 2) 자르기: (영상, 단계, 길이) 조합 전부
        seg_tasks = []
        for s, levels in cfg["seg_lens"].items():
            for lv in levels:
                for c in range(cfg["clips"]):
                    seg_tasks.append((c, lv, s))
        print(f"segmenting {len(seg_tasks)} playlists ...", flush=True)

        def segment_task(task):
            c, lv, s = task
            segment_one(cfg, work, out_dir, c, lv, s)

        with cf.ThreadPoolExecutor(os.cpu_count() or 2) as ex:
            list(ex.map(segment_task, seg_tasks))

    # 3) master playlist, 4) sizes.json
    write_masters(cfg, out_dir)
    sizes = write_sizes(cfg, out_dir)

    # 5) 검사
    ok, rows = check_bitrates(cfg, sizes)
    print("level  target_kbps  real_kbps  error_%")
    for r in rows:
        print("  l%d   %6d      %8.1f   %+5.1f" % r)
    if ok:
        print("bitrate check:", "PASS")
    else:
        print("bitrate check:", "FAIL (a level is more than 10% off)")
    print("segment size spread (CV per level, s=4):", segment_size_spread(sizes))

    bad_dur = check_durations(cfg, out_dir)
    if not bad_dur:
        print("duration check:", "PASS")
    else:
        print("duration check:", f"FAIL {bad_dur[:5]}")

    report = {"bitrates": rows, "bitrate_ok": ok, "duration_bad": bad_dur[:20],
              "size_cv": segment_size_spread(sizes), "seconds": round(time.time() - t0)}

    if not args.fake:
        n, bad = check_keyframes(out_dir, args.keyframe_sample or None)
        if not bad:
            verdict = "PASS"
        else:
            verdict = f"FAIL {bad[:5]}"
        print(f"keyframe check: {n - len(bad)}/{n} segments start with a keyframe", verdict)
        report["keyframe_checked"] = n
        report["keyframe_bad"] = bad[:20]
        ok = ok and not bad

    (out_dir / "content_report.json").write_text(json.dumps(report, indent=1))
    total_gb = sum(sizes["files"].values()) / 1e9
    print(f"done: {len(sizes['files'])} segments, {total_gb:.2f} GB, {time.time() - t0:.0f} s")
    if ok and not bad_dur:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
