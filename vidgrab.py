# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "scenedetect>=0.6.4",
#   "opencv-python-headless>=4.8",
#   "numpy",
# ]
# ///
"""
Video Bits — scan a video and pull the stills and short clips that stand out most.

    uv run vidgrab.py movie.mp4                    # visuals mode (default)
    uv run vidgrab.py movie.mp4 --mode edit        # full quality, audio kept
    uv run vidgrab.py movie.mp4 --stills 40 --clips 20
    uv run vidgrab.py movie.mp4 --all              # every shot, no picking

Modes
    visuals   silent, loop-friendly H.264 clips at one consistent size and frame rate
              (default 1080p / 30 fps), short keyframe spacing so they scrub and trigger
              cleanly. --pingpong adds a forward-then-reverse seamless loop of each clip.
    edit      clips at the source size and frame rate with audio kept, high-quality
              H.264 + AAC. --prores writes ProRes 422 HQ .mov files instead.

How it picks: it finds every shot (camera cut), samples frames from each one, scores them
for sharpness and exposure, fingerprints each shot's colour, brightness, detail and motion,
then keeps the set that is most different from each other. Near-copies are skipped, so a
repetitive video gives fewer picks. Stills come from the sharpest frame of a shot; clips
start and end inside one shot, so there are no cuts in the middle.

What you get (inside <out>/<video name>/):
    stills/       01_00m12s_shot004.png …   numbered in pick order
    clips/        01_00m12s_shot004_4.0s.mp4 …
    contact.jpg   contact sheet of every still
    picks.txt     what each pick is, where it came from, why it was picked
    report.json   video info, every shot found, pick details
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".m4v", ".avi", ".webm", ".mpg", ".mpeg", ".wmv", ".flv", ".ts", ".mts", ".m2ts"}


def log(msg: str) -> None:
    print(msg, flush=True)


def tc(sec: float) -> str:
    """00m12s or 1h02m03s — safe in file names."""
    s = int(round(sec))
    h, m, s = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m:02d}m{s:02d}s"


def hms(sec: float) -> str:
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


# ---------------------------------------------------------------- probe
def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    if v is None:
        raise SystemExit(f"No video stream in {path.name}")
    num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    if not (1 < fps < 241):
        fps = 30.0
    dur = float(d["format"].get("duration") or v.get("duration") or 0)
    w, h = int(v["width"]), int(v["height"])
    # honour rotation metadata (phone videos)
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) % 180 == 90:
        w, h = h, w
    return {"duration": dur, "fps": fps, "width": w, "height": h,
            "has_audio": any(s.get("codec_type") == "audio" for s in d["streams"]),
            "codec": v.get("codec_name")}


# ---------------------------------------------------------------- shots
def split_long(scenes, most: float = 20) -> list[tuple[float, float]]:
    """Very long unbroken shots (one-take footage, screen recordings, slow ambient video) are split into
    ~20 s chunks so they still offer more than one pick."""
    out = []
    for a, b in scenes:
        n = max(1, int((b - a) // most))
        step = (b - a) / n
        out += [(a + i * step, a + (i + 1) * step) for i in range(n)]
    return out


def detect_shots(path: Path, info: dict, threshold: float, progress=None, split: bool = True) -> list[tuple[float, float]]:
    from scenedetect import AdaptiveDetector, ContentDetector, SceneManager, open_video
    video = open_video(str(path))
    sm = SceneManager()
    msl = int(info["fps"] * 0.6)
    sm.add_detector(AdaptiveDetector(adaptive_threshold=threshold, min_scene_len=msl))   # hard cuts
    sm.add_detector(ContentDetector(threshold=9 * threshold, min_scene_len=msl))       # big changes it can miss
    sm.auto_downscale = True
    dur_total = info["duration"] or 0
    if progress and dur_total > 0:
        t = 0.0
        while t < dur_total:
            t = min(dur_total, t + 30)
            sm.detect_scenes(video, end_time=t, show_progress=False)
            progress(t / dur_total)
        sm.detect_scenes(video, show_progress=False)          # anything past the probed duration
    else:
        sm.detect_scenes(video, show_progress=False)
    secs = lambda t: t.seconds if hasattr(type(t), "seconds") and not callable(getattr(t, "seconds")) else t.get_seconds()
    scenes = [(secs(a), secs(b)) for a, b in sm.get_scene_list()]
    dur = info["duration"] or (scenes[-1][1] if scenes else 0)
    if not scenes:
        scenes = [(0.0, dur)]
    return split_long(scenes) if split else scenes


# ---------------------------------------------------------------- fingerprint
def read_at(cap, sec: float, max_w: int = 320):
    cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000)
    ok, frame = cap.read()
    if not ok or frame is None:
        return None
    h, w = frame.shape[:2]
    if w > max_w:
        frame = cv2.resize(frame, (max_w, int(h * max_w / w)), interpolation=cv2.INTER_AREA)
    return frame


def frame_stats(f) -> dict:
    gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
    b, g, r = [c.astype(np.float32) for c in cv2.split(f)]
    rg, yb = r - g, 0.5 * (r + g) - b
    return {
        "sharp": float(cv2.Laplacian(gray, cv2.CV_64F).var()),
        "bright": float(gray.mean() / 255),
        "contrast": float(gray.std() / 128),
        "color": float((np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2)) / 100),
        "detail": float((cv2.Canny(gray, 80, 160) > 0).mean()),
        "hist": cv2.normalize(cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256]), None).flatten(),
        "gray": cv2.resize(gray, (64, 36)).astype(np.float32),
    }


def analyze_shots(path: Path, shots, samples: int = 5, progress=None) -> list[dict]:
    cap = cv2.VideoCapture(str(path))
    res = []
    for i, (a, b) in enumerate(shots):
        if progress and i % 10 == 0:
            progress(i / max(1, len(shots)))
        L = b - a
        pad = min(0.25, L * 0.1)       # stay clear of the cut itself
        ts = np.linspace(a + pad, b - pad, samples) if L > 0.4 else [a + L / 2]
        frames = [(t, read_at(cap, t)) for t in ts]
        frames = [(t, f) for t, f in frames if f is not None]
        if not frames:
            continue
        stats = [(t, frame_stats(f)) for t, f in frames]
        # motion: mean change between consecutive samples, scaled per second
        motion = 0.0
        if len(stats) > 1:
            diffs = [np.abs(stats[k + 1][1]["gray"] - stats[k][1]["gray"]).mean() / 255 for k in range(len(stats) - 1)]
            gap = max((stats[-1][0] - stats[0][0]) / (len(stats) - 1), 0.05)
            motion = float(np.mean(diffs) / gap)

        def frame_score(s):    # sharp, well exposed, not a black/white flash
            expo = 1 - min(1, abs(s["bright"] - 0.45) / 0.45) ** 2
            return np.log1p(s["sharp"]) * (0.35 + expo) * (0.6 + min(s["contrast"], 1))

        bt, bs = max(stats, key=lambda x: frame_score(x[1]))
        lit = [t for t, st in stats if st["bright"] >= 0.04]
        step = (ts[1] - ts[0]) if len(ts) > 1 else L
        ua = max(a, lit[0] - step / 2) if lit and lit[0] != stats[0][0] else a
        ub = min(b, lit[-1] + step / 2) if lit and lit[-1] != stats[-1][0] else b
        hist = np.mean([s["hist"] for _, s in stats], axis=0)
        res.append({
            "index": i, "start": a, "end": b, "length": L,
            "still_t": float(bt), "sharp": bs["sharp"], "bright": bs["bright"],
            "contrast": bs["contrast"], "color": bs["color"], "detail": bs["detail"],
            "motion": motion, "hist": hist, "use_start": float(ua), "use_end": float(ub),
        })
    cap.release()
    return res


def features(shots: list[dict]) -> np.ndarray:
    H = np.array([s["hist"] for s in shots], dtype=np.float32)
    H /= (np.linalg.norm(H, axis=1, keepdims=True) + 1e-9)
    scal = np.array([[s["bright"], s["contrast"], s["color"], s["detail"] * 4, min(s["motion"], 2) / 2]
                     for s in shots], dtype=np.float32)
    return np.hstack([H, scal * 0.8])


def quality(s: dict) -> float:
    if s["bright"] < 0.06 or s["bright"] > 0.97:      # black or white frames
        return 0.05
    q = np.log1p(s["sharp"]) / 7
    q *= 0.5 + min(s["contrast"], 1) * 0.5
    q *= 0.7 + min(s["color"], 1) * 0.3
    return float(min(q, 1.5))


def pick_distinct(shots, k, feats, min_dist, weight_fn):
    """Greedy farthest-point picking, nudged by quality; skips near-copies."""
    if not shots:
        return []
    w = np.array([weight_fn(s) for s in shots])
    chosen = [int(np.argmax(w))]
    d = np.linalg.norm(feats - feats[chosen[0]], axis=1)
    while len(chosen) < k:
        score = d * (0.4 + w)
        score[chosen] = -1
        j = int(np.argmax(score))
        if score[j] <= 0 or d[j] < min_dist:
            break
        chosen.append(j)
        d = np.minimum(d, np.linalg.norm(feats - feats[j], axis=1))
    return chosen


def why(s: dict, others: list[dict]) -> str:
    tags = []
    def pct(key):
        vals = np.array([o[key] for o in others])
        return (vals < s[key]).mean()
    if pct("motion") > 0.8: tags.append("lots of movement")
    elif pct("motion") < 0.2: tags.append("very still")
    if pct("color") > 0.8: tags.append("vivid colour")
    elif s["color"] < 0.08: tags.append("near monochrome")
    if pct("bright") > 0.85: tags.append("bright")
    elif pct("bright") < 0.15: tags.append("dark/moody")
    if pct("detail") > 0.85: tags.append("busy/detailed")
    elif pct("detail") < 0.15: tags.append("clean/simple")
    if pct("sharp") > 0.8: tags.append("very sharp")
    return ", ".join(tags) or "distinct look"


# ---------------------------------------------------------------- export
def run_ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-600:])


def export_still(src: Path, t: float, out: Path, fmt: str) -> None:
    q = ["-q:v", "2"] if fmt == "jpg" else []
    for back in (0, 0.05, 0.2, 0.6):              # past the very last frame there's nothing: step back to it
        run_ff(["-ss", f"{max(0, t - back):.3f}", "-i", str(src), "-frames:v", "1", *q, str(out)])
        if out.exists():
            return


def clip_window(s: dict, min_len: float, max_len: float) -> tuple[float, float] | None:
    pad = min(0.15, s["length"] * 0.05)
    a, b = max(s["start"] + pad, s["use_start"]), min(s["end"] - pad, s["use_end"])
    L = b - a
    if L < min_len:
        return None
    if L <= max_len:
        return a, b
    mid = s["still_t"]                    # centre on the best-looking moment
    a2 = min(max(a, mid - max_len / 2), b - max_len)
    return a2, a2 + max_len


def export_clip(src: Path, a: float, b: float, out: Path, a_: argparse.Namespace, info: dict) -> None:
    dur = b - a
    base = ["-ss", f"{a:.3f}", "-i", str(src), "-t", f"{dur:.3f}", "-map", "0:v:0"]
    if a_.mode == "visuals":
        W, H = a_.width, a_.height
        if a_.fit == "crop":
            vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
        else:
            vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black"
        vf += f",fps={a_.fps},setsar=1,format=yuv420p"
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", str(max(1, a_.fps // 2)),
               "-bf", "0", "-movflags", "+faststart", "-an"]
        if a_.pingpong:
            fc = f"[0:v]{vf},split[f][r0];[r0]reverse[r];[f][r]concat=n=2:v=1[v]"
            run_ff(["-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-filter_complex", fc, "-map", "[v]", *enc, str(out)])
        else:
            run_ff([*base, "-vf", vf, *enc, str(out)])
    else:
        aud = ["-map", "0:a:0?"]
        if a_.prores:
            enc = ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le", "-c:a", "pcm_s16le"]
        else:
            enc = ["-c:v", "libx264", "-preset", "slow" if a_.best else "veryfast", "-crf", "14",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart"]
        run_ff([*base, *aud, *enc, str(out)])


def contact_sheet(paths: list[Path], labels: list[str], out: Path, cols: int = 6, tw: int = 320) -> None:
    tiles = []
    for p, lab in zip(paths, labels):
        im = cv2.imread(str(p))
        if im is None:
            continue
        h, w = im.shape[:2]
        im = cv2.resize(im, (tw, int(h * tw / w)), interpolation=cv2.INTER_AREA)
        th = int(tw * 9 / 16)
        if im.shape[0] > th:                       # letter/pillar-box to one tile shape
            y = (im.shape[0] - th) // 2
            im = im[y:y + th]
        else:
            im = cv2.copyMakeBorder(im, (th - im.shape[0]) // 2, th - im.shape[0] - (th - im.shape[0]) // 2, 0, 0, cv2.BORDER_CONSTANT)
        cv2.rectangle(im, (0, th - 22), (tw, th), (0, 0, 0), -1)
        cv2.putText(im, lab, (6, th - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (240, 240, 240), 1, cv2.LINE_AA)
        tiles.append(cv2.copyMakeBorder(im, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=(24, 24, 24)))
    if not tiles:
        return
    rows = []
    blank = np.full_like(tiles[0], 24)
    for i in range(0, len(tiles), cols):
        row = tiles[i:i + cols] + [blank] * (cols - len(tiles[i:i + cols]))
        rows.append(np.hstack(row))
    cv2.imwrite(str(out), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 88])


# ---------------------------------------------------------------- main
def choose(shots: list[dict], a) -> tuple[list[int], list[int]]:
    """Which shots become stills and which become clips."""
    F = features(shots)
    if a.all:
        still_idx = list(range(len(shots)))
        clip_idx = [i for i in still_idx if clip_window(shots[i], a.min_clip, a.max_clip)]
    else:
        ok = [i for i, s in enumerate(shots) if 0.035 <= s["bright"] <= 0.98]   # skip black / white-out shots
        sub = pick_distinct([shots[i] for i in ok], a.stills, F[ok], a.min_dist, quality) if ok else []
        still_idx = [ok[j] for j in sub]
        cand = [i for i in ok if clip_window(shots[i], a.min_clip, a.max_clip)]
        def clip_w(s):   # clips: favour movement and a usable length, plus looks
            return quality(s) * (0.5 + min(s["motion"], 1.5)) * (0.7 + min(s["length"], a.max_clip) / a.max_clip * 0.3)
        sub = pick_distinct([shots[i] for i in cand], a.clips, F[cand], a.min_dist, clip_w) if cand else []
        clip_idx = [cand[j] for j in sub]
    return still_idx, clip_idx


def clear_last_run(outdir: Path) -> None:
    """Remove what an earlier automatic run made, and only that: Reelmatic saves your own grabs in the same folders."""
    for f in [*outdir.glob("stills/*"), *outdir.glob("clips/*")]:
        if re.match(r"\d{2,}_(\d+h)?\d+m\d+s_shot\d+", f.name):
            f.unlink()
    for name in ("contact.jpg", "picks.txt", "report.json"):
        (outdir / name).unlink(missing_ok=True)


def process(src: Path, a: argparse.Namespace) -> Path:
    info = probe(src)
    log(f"▶ {src.name}  {info['width']}x{info['height']} {info['fps']:.2f}fps {hms(info['duration'])}")
    outdir = Path(a.out).expanduser() / src.stem
    if outdir.exists() and not a.keep:
        clear_last_run(outdir)
    (outdir / "stills").mkdir(parents=True, exist_ok=True)
    if a.clips:
        (outdir / "clips").mkdir(exist_ok=True)

    log("  finding shots…")
    raw = detect_shots(src, info, a.threshold)
    log(f"  {len(raw)} shots — fingerprinting…")
    shots = analyze_shots(src, raw)
    if not shots:
        raise SystemExit("Couldn't read any frames from this video.")

    still_idx, clip_idx = choose(shots, a)

    lines = [f"Video Bits — {src.name}", f"{info['width']}x{info['height']}  {info['fps']:.2f} fps  {hms(info['duration'])}  "
             f"{len(shots)} shots found  mode: {a.mode}", ""]
    report = {"source": str(src), "info": info, "mode": a.mode, "shots": [], "stills": [], "clips": []}
    for s in shots:
        report["shots"].append({k: (round(v, 3) if isinstance(v, float) else v) for k, v in s.items()
                                if k != "hist"})

    sp, sl = [], []
    if still_idx:
        log(f"  writing {len(still_idx)} stills…")
        lines.append("STILLS")
    for n, i in enumerate(still_idx, 1):
        s = shots[i]
        name = f"{n:02d}_{tc(s['still_t'])}_shot{s['index'] + 1:03d}.{a.still_format}"
        export_still(src, s["still_t"], outdir / "stills" / name, a.still_format)
        sp.append(outdir / "stills" / name); sl.append(f"{n:02d}  {tc(s['still_t'])}")
        reason = why(s, shots)
        lines.append(f"  {name:38s} at {hms(s['still_t'])}  — {reason}")
        report["stills"].append({"file": name, "time": round(s["still_t"], 3), "shot": s["index"] + 1, "why": reason})

    if clip_idx:
        log(f"  writing {len(clip_idx)} clips ({a.mode})…")
        lines += ["", "CLIPS"]
    ext = "mov" if (a.mode == "edit" and a.prores) else "mp4"
    for n, i in enumerate(clip_idx, 1):
        s = shots[i]
        w = clip_window(s, a.min_clip, a.max_clip)
        if not w:
            continue
        t0, t1 = w
        name = f"{n:02d}_{tc(t0)}_shot{s['index'] + 1:03d}_{t1 - t0:.1f}s{'_pingpong' if a.mode == 'visuals' and a.pingpong else ''}.{ext}"
        try:
            export_clip(src, t0, t1, outdir / "clips" / name, a, info)
        except RuntimeError as e:
            log(f"  ! clip {name} failed: {e}")
            continue
        reason = why(s, shots)
        lines.append(f"  {name:46s} {hms(t0)} → {hms(t1)}  — {reason}")
        report["clips"].append({"file": name, "start": round(t0, 3), "end": round(t1, 3), "shot": s["index"] + 1, "why": reason})

    contact_sheet(sp, sl, outdir / "contact.jpg")
    if not a.all and len(still_idx) < a.stills:
        lines += ["", f"(Only {len(still_idx)} stills were distinct enough — the rest would have been near-copies.)"]
    (outdir / "picks.txt").write_text("\n".join(lines) + "\n")
    (outdir / "report.json").write_text(json.dumps(report, indent=1, default=float))
    log(f"✓ {len(report['stills'])} stills, {len(report['clips'])} clips → {outdir}")
    return outdir


def main(argv=None):
    p = argparse.ArgumentParser(description="Pull the stills and short clips that stand out most from a video.")
    p.add_argument("videos", nargs="+", help="video files (or folders of videos)")
    p.add_argument("--mode", choices=["visuals", "edit"], default="visuals",
                   help="visuals: silent loop-friendly clips at one size/fps (default). edit: source quality with audio")
    p.add_argument("--out", default="~/Movies/Video Bits", help="output folder (default ~/Movies/Video Bits)")
    p.add_argument("--stills", type=int, default=24, help="how many stills to pick (default 24)")
    p.add_argument("--clips", type=int, default=12, help="how many clips to pick (default 12, 0 = none)")
    p.add_argument("--min-clip", type=float, default=2.0, help="shortest clip in seconds (default 2)")
    p.add_argument("--max-clip", type=float, default=8.0, help="longest clip in seconds (default 8)")
    p.add_argument("--all", action="store_true", help="export every shot instead of picking")
    p.add_argument("--still-format", choices=["png", "jpg"], default="png")
    p.add_argument("--min-dist", type=float, default=0.12, help="how different picks must be (higher = stricter)")
    p.add_argument("--threshold", type=float, default=3.0, help="cut-detection sensitivity (lower = more cuts)")
    g = p.add_argument_group("visuals mode")
    g.add_argument("--width", type=int, default=1920)
    g.add_argument("--height", type=int, default=1080)
    g.add_argument("--fps", type=int, default=30)
    g.add_argument("--fit", choices=["crop", "pad"], default="crop",
                   help="crop: fill the frame (default). pad: keep the whole picture with black bars")
    g.add_argument("--pingpong", action="store_true", help="forward-then-reverse seamless loops")
    g = p.add_argument_group("edit mode")
    g.add_argument("--prores", action="store_true", help="ProRes 422 HQ .mov instead of H.264 .mp4")
    g.add_argument("--best", action="store_true", help="slower, higher-efficiency H.264 encode")
    p.add_argument("--keep", action="store_true", help="keep the results of an earlier automatic run too")
    a = p.parse_args(argv)

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} not found — install it with:  brew install ffmpeg")

    files = []
    for v in a.videos:
        q = Path(v).expanduser()
        if q.is_dir():
            files += sorted(f for f in q.iterdir() if f.suffix.lower() in VIDEO_EXTS)
        elif q.exists():
            files.append(q)
        else:
            log(f"! not found: {v}")
    if not files:
        raise SystemExit("No video files given.")
    last, failed = None, 0
    for f in files:
        try:
            last = process(f, a)
        except Exception as e:  # keep going on a batch
            failed += 1
            log(f"✗ {f.name}: {e}")
    if last:
        print(f"OUTDIR\t{last}", flush=True)
    sys.exit(1 if failed == len(files) else 0)


if __name__ == "__main__":
    main()
