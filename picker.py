# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "scenedetect>=0.6.4",
#   "opencv-python-headless>=4.8",
#   "numpy",
#   "pywebview>=5.0; sys_platform == 'darwin'",
# ]
# ///
"""
Reelmatic — scrub through a video in your browser and grab stills and clips.

    uv run picker.py                     # opens the picker
    uv run picker.py film.mkv other.mp4  # opens the picker with these videos loaded
    uv run picker.py film.mkv            # (if it's already open, the video is added to that window)

Runs a small server on http://127.0.0.1:8766 (only reachable from this Mac).
Grabs land in ~/Movies/Video Bits/<video name>/stills and /clips, the same place as the
right-click "Grab Video Bits" action. Settings live in ~/Movies/Video Bits/.picker/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vidgrab as vg  # noqa: E402
import finder  # noqa: E402

PORT = int(os.environ.get("VIDEO_PICKER_PORT", 8766))
OUT = Path(os.environ.get("VIDEO_BITS_OUT", "~/Movies/Video Bits")).expanduser()
HOME = OUT / ".picker"
CACHE = HOME / "cache"
HERE = Path(__file__).resolve().parent

DEFAULTS = {
    # clip output
    "mode": "visuals", "width": 1920, "height": 1080, "fps": 30, "fit": "crop",
    "pingpong": False, "prores": False, "best": False,
    # stills
    "still_format": "png",
    # grab buttons
    "clip_lengths": [5, 10], "anchor": "start",
    # auto-pick
    "stills": 24, "clips": 12, "min_clip": 2.0, "max_clip": 8.0, "min_dist": 0.12,
    "threshold": 3.0, "all": False,
    "autopick": False,          # suggested stills/clips (amber marks) — off by default
    "tmdb_key": "",             # TMDB API key or read-access token (film info, cast names)
    "index_passes": ["looks", "speech", "faces", "tmdb"],   # what "Index" does by default
    "scrub": "fast",            # fast: repackage MKVs etc. when possible · small: always re-encode a smaller copy
    # audio grabs
    "audio_format": "wav", "audio_bits": 24, "audio_rate": "source", "audio_channels": "stereo",
    "audio_fade": 5, "audio_normalize": False,
    # how the window was left (kept here because the app window forgets its own browser storage)
    "ui_pane": "grabs", "ui_side": True, "ui_pip": True,
}
# numbers from the settings form are kept inside these, so a cleared box can't break an export
LIMITS = {"width": (64, 7680), "height": (64, 7680), "fps": (1, 240), "stills": (0, 500), "clips": (0, 500),
          "min_clip": (0.2, 60), "max_clip": (0.5, 120), "min_dist": (0.0, 2.0), "threshold": (0.5, 12), "audio_fade": (0, 2000)}
SAMPLER = Path.home() / "Library/Application Support/SampleSlicer/open-picker.sh"
WAVE_RATE = 50                  # waveform peaks per second

LOCK = threading.RLock()
VIDEOS: dict[str, dict] = {}       # id -> video record
JOBS: Queue = Queue()
SETTINGS: dict = {}
MISSING: list[str] = []            # library videos that aren't there right now (a drive that's unplugged): kept, not forgotten
SAVE_LOCK = threading.Lock()


# ---------------------------------------------------------------- persistence
def load_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with SAVE_LOCK:                 # exports and clicks can save the same file at the same moment
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, default=float))
        tmp.replace(p)


def clean_setting(k: str, val):
    """A setting as it should be stored, or None to leave the old value alone."""
    if k in LIMITS:
        try:
            n = float(val)
        except (TypeError, ValueError):
            return None
        if n != n or (n <= 0 and LIMITS[k][0] > 0):         # an emptied box: keep what was there
            return None
        n = min(LIMITS[k][1], max(LIMITS[k][0], n))
        return n if isinstance(DEFAULTS[k], float) else int(n)
    return val.strip() if isinstance(val, str) else val


def public_settings() -> dict:
    d = {**DEFAULTS, **SETTINGS}
    k = d.get("tmdb_key") or ""
    d["tmdb_key"] = ("••••" + k[-4:]) if k else ""
    return d


FRAME_SLOTS = threading.BoundedSemaphore(4)      # frames pulled at once, so a long result list doesn't swamp the Mac


def frame_jpg(v: dict, t: float) -> Path:
    """A small picture of the exact frame at t, made once and kept (filmstrip thumbs are keyframes, so they lag)."""
    t = round(max(0.0, t), 1)
    out = Path(v["cache"]) / "at" / f"{t:.1f}.jpg"
    if not out.exists():
        out.parent.mkdir(exist_ok=True)
        src = v.get("play") or v["path"]
        tmp = out.with_name(f"{t:.1f}.{threading.get_ident()}.part.jpg")    # never serve a half-written picture
        try:
            with FRAME_SLOTS:
                if not out.exists():
                    vg.run_ff(["-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=288:-2", "-q:v", "5", str(tmp)])
                    tmp.replace(out)
        except Exception:
            tmp.unlink(missing_ok=True)
            return thumb_at(v, t)
    return out if out.exists() else thumb_at(v, t)


def thumb_at(v: dict, t: float) -> Path:
    tdir = Path(v["cache"]) / "thumbs"
    n = load_json(Path(v["cache"]) / "thumbs.json", {}).get("n") or len(list(tdir.glob("*.jpg"))) or 1
    dur = (v.get("info") or {}).get("duration") or load_json(Path(v["cache"]) / "index" / "meta.json", {}).get("duration") or 1
    return tdir / f"{max(1, min(n, int(t / dur * n) + 1)):04d}.jpg"


def save_settings() -> None:
    save_json(HOME / "settings.json", SETTINGS)


def save_library() -> None:
    with LOCK:
        lib = [{"path": v["path"]} for v in VIDEOS.values()] + [{"path": p} for p in MISSING]
    save_json(HOME / "library.json", lib)


def save_grabs(v: dict) -> None:
    with LOCK:
        grabs = [dict(g) for g in v["grabs"]]
    save_json(Path(v["cache"]) / "grabs.json", grabs)


def ns(overrides: dict | None = None) -> argparse.Namespace:
    d = {**DEFAULTS, **SETTINGS, **(overrides or {})}
    d.update(out=str(OUT), keep=True)
    for k in ("width", "height", "fps", "stills", "clips"):
        d[k] = int(d[k])
    for k in ("min_clip", "max_clip", "min_dist", "threshold"):
        d[k] = float(d[k])
    d["width"] -= d["width"] % 2
    d["height"] -= d["height"] % 2
    return argparse.Namespace(**d)


# ---------------------------------------------------------------- videos
def vid_id(path: Path) -> str:
    return hashlib.sha1(str(path).encode()).hexdigest()[:10]


def public(v: dict, full: bool = False) -> dict:
    keys = ["id", "name", "path", "status", "msg", "progress", "info", "play", "play_kind", "thumbs", "wave", "outdir"]  # (not "proc")
    d = {k: v.get(k) for k in keys}
    d["n_grabs"] = len(v["grabs"])
    try:
        d["ix"] = finder.status(v)
    except Exception:
        d["ix"] = {"state": "idle"}
    if full:
        d["shots"] = [{"start": c[0], "end": c[1]} for c in v.get("cuts") or []]
        d["suggest"] = v.get("suggest")
        d["grabs"] = v["grabs"]
    return d


class Cancelled(Exception):
    """The video was removed from the list while it was being prepared."""


OPENED = {"id": None, "n": 0}       # the video you opened last (the window switches to it)
PREP: list[str] = []                 # videos waiting to be prepared, one at a time, in this order
PREP_CV = threading.Condition(LOCK)


def set_status(v: dict, status: str, msg: str = "", progress: float | None = None) -> None:
    if v.get("removed"):
        raise Cancelled()
    with LOCK:
        v["status"], v["msg"] = status, msg
        v["progress"] = progress


def want_prep(v: dict, front: bool = False) -> None:
    with PREP_CV:
        if v.get("removed") or v["status"] not in ("idle", "queued", "error"):
            return
        v["status"], v["msg"], v["progress"] = "queued", "", None
        if v["id"] in PREP:
            PREP.remove(v["id"])
        PREP.insert(0, v["id"]) if front else PREP.append(v["id"])
        PREP_CV.notify()


def prep_worker() -> None:
    while True:
        with PREP_CV:
            while not PREP:
                PREP_CV.wait()
            v = VIDEOS.get(PREP.pop(0))
        if v and not v.get("removed"):
            try:
                prepare(v)
            except Exception:                    # removed at just the wrong moment: carry on with the next one
                if not v.get("removed"):
                    traceback.print_exc()


def remove_video(i: str) -> None:
    with LOCK:
        v = VIDEOS.pop(i, None)
        if i in PREP:
            PREP.remove(i)
    if not v:
        return
    v["removed"] = True
    finder.cancel(v)
    proc = v.get("proc")
    if proc and proc.poll() is None:
        proc.kill()                       # ff_progress sees it end and cleans up


def open_video(path: Path, prep: bool = True, front: bool = True) -> str | None:
    path = path.expanduser().resolve()
    if path.is_dir():
        last = None
        for f in sorted(path.iterdir()):
            if f.suffix.lower() in vg.VIDEO_EXTS:
                last = open_video(f, prep, front=False) or last
        if last and prep:
            OPENED.update(id=last, n=OPENED["n"] + 1)
        return last
    if not path.exists():
        return None
    i = vid_id(path)
    with LOCK:
        if i in VIDEOS:
            if prep:
                want_prep(VIDEOS[i], front)
                if front:
                    OPENED.update(id=i, n=OPENED["n"] + 1)
            return i
        cache = CACHE / i
        cache.mkdir(parents=True, exist_ok=True)
        VIDEOS[i] = {"id": i, "name": path.name, "path": str(path), "cache": str(cache),
                     "outdir": str(OUT / path.stem), "status": "idle", "msg": "", "progress": None,
                     "info": None, "play": None, "thumbs": 0, "wave": None, "cuts": None, "shots": None, "suggest": None,
                     "grabs": load_json(cache / "grabs.json", [])}
    if str(path) in MISSING:
        MISSING.remove(str(path))
    save_library()
    for g in VIDEOS[i]["grabs"]:          # finish exports that were cut off when the picker last closed
        if g["status"] in ("queued", "working"):
            g["status"] = "queued"
            JOBS.put(("grab", i, g["id"]))
    if prep:
        want_prep(VIDEOS[i], front)
        if front:
            OPENED.update(id=i, n=OPENED["n"] + 1)
    return i


def ff_progress(args: list[str], dur: float, cb, v: dict | None = None) -> None:
    """Run ffmpeg, reporting 0..1 progress from its -progress output."""
    errs = tempfile.TemporaryFile(mode="w+", errors="replace")     # a file, not a pipe: a damaged video can print
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-progress", "pipe:1", "-nostats", *args],
                         stdout=subprocess.PIPE, stderr=errs, text=True)     # enough errors to jam a pipe for good
    if v is not None:
        v["proc"] = p
    try:
        for line in p.stdout:
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    cb(min(1.0, int(line.split("=")[1]) / 1e6 / max(dur, 0.1)))
                except ValueError:
                    pass
    except BaseException:
        p.kill()
        p.wait()
        raise
    finally:
        if v is not None:
            v["proc"] = None
    if v is not None and v.get("removed"):
        p.wait()
        raise Cancelled()
    if p.wait():
        errs.seek(0)
        raise RuntimeError(errs.read().strip()[-500:])


def streams(path: Path) -> dict:
    """Codec details for the first video and audio stream."""
    try:
        d = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                       "stream=codec_type,codec_name,pix_fmt,codec_tag_string", "-of", "json", str(path)],
                                      capture_output=True, text=True).stdout or "{}")
    except Exception:
        return {}
    vs = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), {})
    au = next((x for x in d.get("streams", []) if x.get("codec_type") == "audio"), {})
    return {"vcodec": vs.get("codec_name"), "pix": vs.get("pix_fmt"), "tag": vs.get("codec_tag_string"),
            "acodec": au.get("codec_name"), "has_audio": bool(au)}


H264_PIX = ("yuv420p", "yuvj420p")
HEVC_PIX = ("yuv420p", "yuvj420p", "yuv420p10le")


def playback_plan(path: Path, st: dict) -> str:
    """direct: play the file as is · remux: repackage into MP4 (seconds, no quality change)
    · encode: make a smaller re-encoded scrub copy (slow)."""
    mp4ish = path.suffix.lower() in (".mp4", ".m4v", ".mov")
    v, pix = st.get("vcodec"), st.get("pix")
    audio_ok = not st.get("has_audio") or st.get("acodec") in ("aac", "mp3")
    if v == "h264" and pix in H264_PIX:
        return "direct" if mp4ish and audio_ok else "remux"
    if v == "hevc" and pix in HEVC_PIX:
        return "direct" if mp4ish and audio_ok and st.get("tag") == "hvc1" else "remux"
    return "encode"


def prepare(v: dict) -> None:
    src, cache = Path(v["path"]), Path(v["cache"])
    try:
        set_status(v, "probing", "Reading video…")
        info = vg.probe(src)
        with LOCK:
            v["info"] = info
        dur = info["duration"]
        stamp = f"{src.stat().st_size}-{int(src.stat().st_mtime)}"

        # 1. something the player can show (and seek in)
        proxy = cache / "proxy.mp4"
        st = streams(src)
        plan = playback_plan(src, st)
        if load_json(cache / "needs_encode.json", {}).get("stamp") == stamp:
            plan = "encode"                     # the window couldn't play the repackaged copy last time
        if SETTINGS.get("scrub", DEFAULTS["scrub"]) == "small" and plan == "remux":
            plan = "encode"
        meta = load_json(cache / "proxy.json", {})
        if plan == "direct":
            play = src
        elif proxy.exists() and meta.get("stamp") == stamp and (meta.get("kind", "encode") == plan or plan == "remux"):
            play = proxy                        # already made (an older full scrub copy is fine too)
        else:
            tmp = Path(str(proxy) + ".tmp.mp4")
            done = False
            if plan == "remux":
                msg = "Repackaging for the player (no re-encode)…"
                set_status(v, "proxy", msg, 0)
                vtag = ["-tag:v", "hvc1"] if st.get("vcodec") == "hevc" else []
                aud = (["-c:a", "copy"] if st.get("acodec") in ("aac", "mp3")
                       else ["-c:a", "aac", "-b:a", "192k", "-ac", "2"])
                try:
                    ff_progress(["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", *vtag, *aud,
                                 "-movflags", "+faststart", str(tmp)],
                                dur, lambda f: set_status(v, "proxy", msg, f), v)
                    done = True
                except Cancelled:
                    raise
                except Exception as e:              # odd streams, full disk… fall back to a re-encode
                    print(f"remux failed for {src.name}, re-encoding instead: {e}")
                    tmp.unlink(missing_ok=True)
                    plan = "encode"
            if not done:
                msg = "Making a scrub copy (re-encoding)…"
                set_status(v, "proxy", msg, 0)
                w = min(1280, info["width"]) // 2 * 2
                ff_progress(["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale={w}:-2,format=yuv420p",
                             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-g", "12",
                             "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", str(tmp)],
                            dur, lambda f: set_status(v, "proxy", msg, f), v)
            tmp.replace(proxy)
            save_json(cache / "proxy.json", {"stamp": stamp, "kind": plan})
            play = proxy
        if load_json(cache / "at.json", {}).get("stamp") != stamp:       # the file changed: its saved frames are out of date
            if (cache / "at.json").exists():
                shutil.rmtree(cache / "at", ignore_errors=True)
            save_json(cache / "at.json", {"stamp": stamp})
        with LOCK:
            v["play"] = str(play)
            v["play_kind"] = "direct" if play == src else load_json(cache / "proxy.json", {}).get("kind", "encode")

        # 2. filmstrip
        tdir = cache / "thumbs"
        meta = load_json(cache / "thumbs.json", {})
        n = int(min(240, max(40, dur / 4))) if dur > 0 else 60
        if meta.get("stamp") != stamp or not tdir.exists():
            set_status(v, "thumbs", "Building the filmstrip…", 0)
            tdir.mkdir(exist_ok=True)
            for f in tdir.glob("*.jpg"):
                f.unlink()
            ff_progress(["-skip_frame", "nokey", "-i", str(play), "-an", "-vf",
                         f"fps={n / max(dur, 0.1):.6f},scale=192:-2", "-fps_mode", "vfr", "-q:v", "5",
                         str(tdir / "%04d.jpg")],
                        dur, lambda f: set_status(v, "thumbs", "Building the filmstrip…", f), v)
            n = len(list(tdir.glob("*.jpg")))
            save_json(cache / "thumbs.json", {"stamp": stamp, "n": n})
        else:
            n = meta["n"]
        with LOCK:
            v["thumbs"] = n

        # 3. waveform
        build_wave(v, play, stamp, dur)

        # 4. shots + suggestions
        analyze(v, stamp)
        set_status(v, "ready", "")
    except (Exception, SystemExit) as e:                # (vidgrab raises SystemExit for a file with no video in it)
        (cache / "proxy.mp4.tmp.mp4").unlink(missing_ok=True)
        if isinstance(e, Cancelled) or v.get("removed"):
            return
        traceback.print_exc()
        why = str(e)
        if isinstance(e, subprocess.CalledProcessError):
            why = (e.stderr or "").strip().splitlines()[-1] if (e.stderr or "").strip() else "ffmpeg couldn't read this file"
        set_status(v, "error", why)


def build_wave(v: dict, play: Path, stamp: str, dur: float) -> None:
    """Loudness peaks (WAVE_RATE per second, 0–255) for the timeline's waveform lane."""
    import numpy as np
    cache = Path(v["cache"])
    meta = load_json(cache / "wave.json", {})
    if meta.get("stamp") == stamp and (cache / "wave.bin").exists():
        with LOCK:
            v["wave"] = meta["n"]
        return
    if not (v.get("info") or {}).get("has_audio"):
        with LOCK:
            v["wave"] = 0
        return
    sr, per = 4000, 4000 // WAVE_RATE
    msg = "Drawing the waveform…"
    set_status(v, "wave", msg, 0)
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(play), "-map", "0:a:0", "-vn",
                          "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    v["proc"] = p
    peaks, left, got, want = [], b"", 0, max(1, dur * sr * 2)
    try:
        while True:
            chunk = p.stdout.read(per * 2 * 2000)
            if not chunk:
                break
            got += len(chunk)
            buf = left + chunk
            usable = len(buf) // (per * 2) * (per * 2)
            if usable:
                a = np.abs(np.frombuffer(buf[:usable], dtype="<i2").astype(np.int32)).reshape(-1, per)
                peaks.append(a.max(axis=1))
            left = buf[usable:]
            set_status(v, "wave", msg, min(1.0, got / want))
    except BaseException:
        p.kill()
        p.wait()
        raise
    finally:
        v["proc"] = None
    p.wait()
    if v.get("removed"):
        raise Cancelled()
    pk = np.concatenate(peaks) if peaks else np.zeros(0, dtype=np.int32)
    top = max(1, int(np.percentile(pk, 99.5)) if len(pk) else 1)       # ignore the odd click when scaling
    q = np.clip(pk / top * 255, 0, 255).astype(np.uint8)
    (cache / "wave.bin").write_bytes(q.tobytes())
    save_json(cache / "wave.json", {"stamp": stamp, "n": int(len(q)), "rate": WAVE_RATE})
    with LOCK:
        v["wave"] = int(len(q))


def analyze(v: dict, stamp: str | None = None, force: bool = False) -> None:
    src, cache = Path(v["path"]), Path(v["cache"])
    if stamp is None:
        stamp = f"{src.stat().st_size}-{int(src.stat().st_mtime)}"
    thr = float(SETTINGS.get("threshold", DEFAULTS["threshold"]))
    a = load_json(cache / "analysis.json", {})
    if force or a.get("stamp") != stamp or a.get("threshold") != thr or "cuts" not in a:
        set_status(v, "shots", "Finding cuts…", 0)
        raw = vg.detect_shots(src, v["info"], thr, progress=lambda f: set_status(v, "shots", "Finding cuts…", f), split=False)
        a = {"stamp": stamp, "threshold": thr, "cuts": [[round(x, 3), round(y, 3)] for x, y in raw]}
        save_json(cache / "analysis.json", a)
    with LOCK:
        v["cuts"] = a["cuts"]
    if SETTINGS.get("autopick", DEFAULTS["autopick"]):
        if "shots" not in a:
            set_status(v, "shots", "Looking for auto-picks…", 0)
            shots = vg.analyze_shots(src, vg.split_long([tuple(c) for c in a["cuts"]]),
                                     progress=lambda f: set_status(v, "shots", "Looking for auto-picks…", f))
            for x in shots:
                x["hist"] = [float(h) for h in x["hist"]]
            a["shots"] = shots
            save_json(cache / "analysis.json", a)
        with LOCK:
            v["shots"] = a["shots"]
        suggest(v)
    else:
        with LOCK:
            v["shots"], v["suggest"] = a.get("shots"), None


def np_shots(v):
    import numpy as np
    return [{**s, "hist": np.array(s["hist"], dtype=np.float32)} for s in v["shots"] or []]


def suggest(v: dict) -> None:
    if not SETTINGS.get("autopick", DEFAULTS["autopick"]):
        with LOCK:
            v["suggest"] = None
        return
    shots = np_shots(v)
    if not shots:
        with LOCK:
            v["suggest"] = {"stills": [], "clips": []}
        return
    a = ns()
    si, ci = vg.choose(shots, a)
    clips = []
    for i in ci:
        w = vg.clip_window(shots[i], a.min_clip, a.max_clip)
        if w:
            clips.append([round(w[0], 3), round(w[1], 3)])
    with LOCK:
        v["suggest"] = {"stills": [round(shots[i]["still_t"], 3) for i in si], "clips": clips}


# ---------------------------------------------------------------- grabbing
def fname_time(t: float) -> str:
    m, s = divmod(round(t, 2), 60)               # round first, or 59.998 becomes "60.00"
    h, m = divmod(int(m), 60)
    return (f"{h}h" if h else "") + f"{m:02d}m{s:05.2f}s"


def unique(p: Path) -> Path:
    if not p.exists():
        return p
    for n in range(2, 999):
        q = p.with_name(f"{p.stem}_{n}{p.suffix}")
        if not q.exists():
            return q
    return p


def thumb_for(src: Path, t: float, out: Path) -> None:
    vg.run_ff(["-ss", f"{max(0, t):.3f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(out)])


AUDIO_CODECS = {("wav", 16): ["-c:a", "pcm_s16le"], ("wav", 24): ["-c:a", "pcm_s24le"],
                ("aiff", 16): ["-c:a", "pcm_s16be"], ("aiff", 24): ["-c:a", "pcm_s24be"]}
AUDIO_EXT = {"wav": "wav", "aiff": "aif", "mp3": "mp3"}


def export_audio(src: Path, t0: float, t1: float, out: Path, a) -> None:
    dur = t1 - t0
    pre = max(0.0, t0 - 2.0)      # jump near the start fast, then trim to the exact sample
    trim = f"atrim=start={t0 - pre:.5f}:duration={dur:.5f},asetpts=PTS-STARTPTS"
    af = [trim]
    if a.audio_normalize:          # loudest peak to -0.3 dB
        r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", f"{pre:.3f}", "-i", str(src), "-map", "0:a:0",
                            "-af", f"{trim},volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        m = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stderr)
        if m:
            af.append(f"volume={-float(m.group(1)) - 0.3:.2f}dB")
    fade = min(float(a.audio_fade) / 1000, dur / 4)
    if fade > 0:                   # tiny fades so the sample doesn't click
        af += [f"afade=t=in:st=0:d={fade:.5f}", f"afade=t=out:st={dur - fade:.5f}:d={fade:.5f}"]
    fmt = a.audio_format if a.audio_format in AUDIO_EXT else "wav"
    codec = ["-c:a", "libmp3lame", "-b:a", "320k"] if fmt == "mp3" else AUDIO_CODECS[(fmt, 24 if int(a.audio_bits) == 24 else 16)]
    vg.run_ff(["-ss", f"{pre:.3f}", "-i", str(src), "-map", "0:a:0", "-vn", "-map_metadata", "-1",
               "-af", ",".join(af),
               *(["-ac", "1"] if a.audio_channels == "mono" else []),
               *([] if str(a.audio_rate) == "source" else ["-ar", str(a.audio_rate)]),
               *codec, str(out)])


def add_grab(v: dict, kind: str, t0: float, t1: float | None = None, auto: bool = False, opts: dict | None = None) -> dict:
    snap = {k: SETTINGS.get(k, DEFAULTS[k]) for k in
            ("mode", "width", "height", "fps", "fit", "pingpong", "prores", "best", "still_format",
             "audio_format", "audio_bits", "audio_rate", "audio_channels", "audio_fade", "audio_normalize")}
    g = {"id": hashlib.sha1(f"{time.time()}{t0}{kind}".encode()).hexdigest()[:8], "kind": kind,
         "t0": round(t0, 3), "t1": round(t1, 3) if t1 is not None else None, "status": "queued",
         "file": None, "thumb": None, "auto": auto, "msg": "", "opts": {**snap, **(opts or {})}}
    with LOCK:
        v["grabs"].append(g)
    save_grabs(v)
    JOBS.put(("grab", v["id"], g["id"]))
    return g


def do_grab(v: dict, g: dict) -> None:
    src = Path(v["path"])
    outdir = Path(v["outdir"])
    a = ns(g.get("opts"))
    g["status"] = "working"
    pre = "auto_" if g["auto"] else ""

    def finish(out: Path, make) -> Path:
        part = out.with_name(f".{g['id']}.part{out.suffix}")
        try:
            make(part)
            if not part.exists() or not part.stat().st_size:
                raise RuntimeError("Nothing came out — there may be no picture or sound at that point")
            if v.get("removed") or g["status"] == "deleted":
                return out
            out = unique(out)
            part.replace(out)
            return out
        finally:
            part.unlink(missing_ok=True)
    if g["kind"] == "still":
        (outdir / "stills").mkdir(parents=True, exist_ok=True)
        out = finish(outdir / "stills" / f"{pre}{fname_time(g['t0'])}.{a.still_format}",
                     lambda p: vg.export_still(src, g["t0"], p, a.still_format))
    elif g["kind"] == "audio":
        (outdir / "audio").mkdir(parents=True, exist_ok=True)
        ext = AUDIO_EXT.get(a.audio_format, "wav")
        out = finish(outdir / "audio" / f"{pre}{fname_time(g['t0'])}_{g['t1'] - g['t0']:.1f}s.{ext}",
                     lambda p: export_audio(src, g["t0"], g["t1"], p, a))
    else:
        (outdir / "clips").mkdir(parents=True, exist_ok=True)
        ext = "mov" if (a.mode == "edit" and a.prores) else "mp4"
        tag = "_pingpong" if a.mode == "visuals" and a.pingpong else ("" if a.mode == "visuals" else "_edit")
        out = finish(outdir / "clips" / f"{pre}{fname_time(g['t0'])}_{g['t1'] - g['t0']:.1f}s{tag}.{ext}",
                     lambda p: vg.export_clip(src, g["t0"], g["t1"], p, a, v.get("info") or {}))
    if not out.exists():                             # deleted from the list while it was exporting
        return
    th = Path(v["cache"]) / "grab_thumbs" / f"{g['id']}.jpg"
    th.parent.mkdir(exist_ok=True)
    try:
        if g["kind"] == "audio":     # a picture of the sample's waveform
            vg.run_ff(["-i", str(out), "-filter_complex",
                       "aformat=channel_layouts=mono,showwavespic=s=320x180:colors=0x6f8dff:scale=sqrt",
                       "-frames:v", "1", "-q:v", "4", str(th)])
        else:
            thumb_for(src, g["t0"] if g["kind"] == "still" else (g["t0"] + g["t1"]) / 2, th)
        g["thumb"] = th.name
    except Exception:
        pass
    g["file"], g["status"] = str(out), "done"


def worker() -> None:
    while True:
        job = JOBS.get()
        try:
            if job[0] == "grab":
                _, vid, gid = job
                v = VIDEOS.get(vid)
                g = next((x for x in v["grabs"] if x["id"] == gid), None) if v else None
                if g and g["status"] != "deleted":
                    try:
                        do_grab(v, g)
                    except Exception as e:
                        if g["status"] != "deleted":
                            g["status"], g["msg"] = "error", str(e)[-300:]
                    save_grabs(v)
            elif job[0] in ("rescan", "analyze"):
                v = VIDEOS.get(job[1])
                if v and v.get("info"):
                    try:
                        analyze(v, force=job[0] == "rescan")
                        set_status(v, "ready", "")
                    except Cancelled:
                        pass
                    except Exception as e:
                        if not v.get("removed"):
                            set_status(v, "error", str(e))
        except Exception:
            traceback.print_exc()


def autopick(v: dict) -> int:
    """Queue every current suggestion as a grab (skipping ones already grabbed)."""
    sug = v.get("suggest") or {}
    have = {(g["kind"], round(g["t0"], 2)) for g in v["grabs"] if g["status"] != "error"}
    n = 0
    for t in sug.get("stills", []):
        if ("still", round(t, 2)) not in have:
            add_grab(v, "still", t, auto=True); n += 1
    for a, b in sug.get("clips", []):
        if ("clip", round(a, 2)) not in have:
            add_grab(v, "clip", a, b, auto=True); n += 1
    return n


def choose_files() -> list[str]:
    if sys.platform != "darwin":
        return []
    script = ('set fs to choose file with prompt "Pick videos for Reelmatic" with multiple selections allowed\n'
              'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out')
    r = subprocess.run(["osascript", "-e", 'tell application "System Events" to activate', "-e", script],
                       capture_output=True, text=True)
    return [x for x in r.stdout.splitlines() if x.strip()]


# ---------------------------------------------------------------- http
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
        ".json": "application/json", ".wav": "audio/wav", ".aif": "audio/aiff", ".mp3": "audio/mpeg",
        ".bin": "application/octet-stream", ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code: int, obj) -> None:
        body = json.dumps(obj, default=float).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def trusted(self) -> bool:
        """Only this window may talk to the picker: any web page you visit can send requests to 127.0.0.1."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        origin = self.headers.get("Origin")
        return host in ("127.0.0.1", "localhost") and (
            not origin or origin in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"))

    def json_body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def file(self, p: Path, cache: bool = True) -> None:
        if not p.exists():
            return self.send(404, {"error": "missing"})
        size = p.stat().st_size
        ctype = MIME.get(p.suffix.lower(), "application/octet-stream")
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and (m := re.match(r"bytes=(\d*)-(\d*)", rng)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:                                   # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_HEAD(self):
        return self.do_GET()

    def do_GET(self):
        try:
            if not self.trusted():
                return self.send(403, {"error": "Not allowed"})
            u = urlparse(self.path)
            parts = [unquote(x) for x in u.path.strip("/").split("/") if x]
            if not parts:
                return self.file(HERE / "picker.html", cache=False)
            if parts == ["api", "state"]:
                with LOCK:
                    vids = [public(v) for v in VIDEOS.values()]
                busy = sum(1 for v in VIDEOS.values() for g in v["grabs"] if g["status"] in ("queued", "working"))
                return self.send(200, {"videos": vids, "settings": public_settings(), "busy": busy,
                                       "out": str(OUT), "opened": OPENED})
            if len(parts) == 3 and parts[:2] == ["api", "video"]:
                v = VIDEOS.get(parts[2])
                if not v:
                    return self.send(404, {"error": "unknown video"})
                with LOCK:
                    return self.send(200, public(v, full=True))
            if len(parts) == 4 and parts[:2] == ["api", "video"] and parts[3] in ("people", "film", "keywords"):
                v = VIDEOS.get(parts[2])
                if not v:
                    return self.send(404, {"error": "unknown video"})
                fn = {"people": finder.people, "film": finder.film_info, "keywords": finder.keywords}[parts[3]]
                return self.send(200, fn(v))
            if parts[0] == "fonts" and len(parts) == 2 and re.fullmatch(r"[\w.-]+\.woff2", parts[1]):
                return self.file(HERE / "fonts" / parts[1])
            if parts[0] == "media" and len(parts) >= 3:
                v = VIDEOS.get(parts[1])
                if not v:
                    return self.send(404, {"error": "unknown video"})
                if parts[2] == "play" and v.get("play"):
                    return self.file(Path(v["play"]))
                if parts[2] == "thumb" and len(parts) == 4:
                    n = int(re.sub(r"\D", "", parts[3]) or 1)
                    return self.file(Path(v["cache"]) / "thumbs" / f"{n:04d}.jpg")
                if parts[2] == "wave":
                    return self.file(Path(v["cache"]) / "wave.bin", cache=False)
                if parts[2] == "at" and len(parts) == 4:              # the exact frame at a time (search results)
                    return self.file(frame_jpg(v, float(parts[3])))
                if parts[2] == "face" and len(parts) == 4 and re.fullmatch(r"p\d+\.jpg", parts[3]):
                    return self.file(Path(v["cache"]) / "index" / "faces" / parts[3], cache=False)   # changes on re-index
                if parts[2] == "tmdb" and len(parts) == 4 and re.fullmatch(r"(poster|cast\d\d)\.jpg", parts[3]):
                    return self.file(Path(v["cache"]) / "index" / "tmdb" / parts[3], cache=False)
                if parts[2] == "file" and len(parts) == 4:          # a finished grab, for auditioning
                    g = next((x for x in v["grabs"] if x["id"] == parts[3] and x.get("file")), None)
                    return self.file(Path(g["file"])) if g else self.send(404, {"error": "no such grab"})
                if parts[2] == "grab" and len(parts) == 4 and re.fullmatch(r"[0-9a-f]{8}\.jpg", parts[3]):
                    return self.file(Path(v["cache"]) / "grab_thumbs" / parts[3])
            self.send(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        try:
            parts = [x for x in urlparse(self.path).path.strip("/").split("/") if x]
            b = self.json_body()                # (read it even when refusing, or it's taken for the next request)
            if not self.trusted():
                return self.send(403, {"error": "Not allowed"})
            if parts == ["api", "open"]:
                i = open_video(Path(b["path"].strip().strip("'\"")))
                return self.send(200 if i else 404, {"id": i} if i else {"error": "File not found"})
            if parts == ["api", "choose"]:
                ids = [open_video(Path(p)) for p in choose_files()]
                return self.send(200, {"ids": [i for i in ids if i]})
            if parts == ["api", "settings"]:
                for k, val in b.items():
                    if k == "tmdb_key" and isinstance(val, str) and val.startswith("••"):
                        continue                                    # the masked value came back unchanged
                    if k in DEFAULTS and (val := clean_setting(k, val)) is not None:
                        SETTINGS[k] = val
                save_settings()
                if not set(b) & {"autopick", "stills", "clips", "min_clip", "max_clip", "min_dist", "all"}:
                    return self.send(200, public_settings())
                for v in list(VIDEOS.values()):                     # refresh suggestions with new pick settings
                    if v.get("status") != "ready":
                        continue
                    if "autopick" in b and b["autopick"] and v.get("shots") is None:
                        JOBS.put(("analyze", v["id"]))              # fingerprint shots the first time
                    else:
                        threading.Thread(target=suggest, args=(v,), daemon=True).start()
                return self.send(200, public_settings())
            if parts == ["api", "search"]:
                return self.send(200, finder.search(b.get("q", ""), b.get("scope", "video"), b.get("vid"), b.get("kinds")))
            if parts == ["api", "tmdb", "test"]:
                try:
                    finder.tmdb_get("/configuration")
                    return self.send(200, {"ok": True})
                except Exception as e:
                    return self.send(200, {"ok": False, "error": str(e)})
            if parts == ["api", "warm"]:
                finder.warm()
                return self.send(200, {"ok": True})
            if parts == ["api", "reveal"]:
                p = Path(b["path"])
                if sys.platform == "darwin" and p.exists():
                    subprocess.Popen(["open", "-R", str(p)] if p.is_file() else ["open", str(p)])
                return self.send(200, {"ok": True})
            if parts == ["api", "browse"]:           # the app window can't open web pages itself
                if re.match(r"https://(www\.)?themoviedb\.org/", b.get("url", "")):
                    webbrowser.open(b["url"])
                return self.send(200, {"ok": True})
            if parts == ["api", "storage"]:
                if b.get("clear"):
                    clear_unused()
                return self.send(200, storage())
            if parts == ["api", "clear"]:
                keep = b.get("keep")
                MISSING.clear()
                for i in [i for i in list(VIDEOS) if i != keep]:
                    remove_video(i)
                save_library()
                return self.send(200, {"ok": True})
            if parts == ["api", "focus"]:
                return self.send(200, {"window": focus_window()})
            if parts == ["api", "quit"]:
                self.send(200, {"ok": True})
                threading.Thread(target=shut_down, daemon=True).start()
                return
            if len(parts) >= 3 and parts[:2] == ["api", "video"]:
                v = VIDEOS.get(parts[2])
                if not v:
                    return self.send(404, {"error": "unknown video"})
                act = parts[3] if len(parts) > 3 else ""
                dur = (v.get("info") or {}).get("duration") or 0
                if act == "grab":
                    kind = b.get("kind", "still")
                    t0 = max(0.0, float(b["t0"]))
                    if kind == "still":
                        g = add_grab(v, "still", min(t0, max(0, dur - 0.05)))
                    else:
                        if kind == "audio" and not (v.get("info") or {}).get("has_audio"):
                            return self.send(400, {"error": "This video has no sound"})
                        t1 = min(float(b["t1"]), dur) if dur else float(b["t1"])
                        if t1 - t0 < (0.02 if kind == "audio" else 0.2):
                            return self.send(400, {"error": "Too short"})
                        g = add_grab(v, "audio" if kind == "audio" else "clip", t0, t1)
                    return self.send(200, g)
                if act == "delete":
                    keep_file = bool(b.get("keep_file"))
                    with LOCK:
                        g = next((x for x in v["grabs"] if x["id"] == b["grab"]), None)
                        if g:
                            v["grabs"].remove(g)
                            g["status"] = "deleted"
                    if g and g.get("file") and not keep_file:
                        try:
                            Path(g["file"]).unlink()
                        except OSError:
                            pass
                    save_grabs(v)
                    return self.send(200, {"ok": True})
                if act == "index":               # make it searchable
                    passes = b.get("passes") or SETTINGS.get("index_passes") or DEFAULTS["index_passes"]
                    if not any(finder.have(v)[p] for p in ("looks", "speech", "faces")):
                        SETTINGS["index_passes"] = passes       # your usual picks; topping up a video doesn't change them
                        save_settings()
                    return self.send(200, finder.start(v, passes))
                if act == "index-cancel":
                    finder.cancel(v)
                    return self.send(200, {"ok": True})
                if act == "similar":
                    return self.send(200, finder.similar(v, float(b["t"]), b.get("scope", "video")))
                if act == "name":
                    finder.set_name(v, b["pid"], b.get("name", ""))
                    return self.send(200, finder.people(v))
                if act == "tmdb-search":
                    try:
                        return self.send(200, {"results": finder.tmdb_candidates(b["q"], b.get("year"))})
                    except Exception as e:
                        return self.send(200, {"results": [], "error": str(e)})
                if act == "tmdb-pick":
                    try:
                        p = finder.parse_name(v["name"])
                        info = finder.fetch(v, b["kind"], int(b["id"]), p.get("season"), p.get("episode"))
                        return self.send(200, {"info": info})
                    except Exception as e:
                        return self.send(200, {"error": str(e)})
                if act == "keywords":           # your own keywords, or hide a generated one
                    finder.save_keywords(v, b.get("custom"), b.get("hide"), bool(b.get("unhide_all")))
                    return self.send(200, finder.keywords(v))
                if act == "tmdb-forget":
                    finder.forget_film(v)
                    return self.send(200, {"ok": True})
                if act == "sampler":             # open an audio grab in the Sample Picker
                    g = next((x for x in v["grabs"] if x["id"] == b.get("grab") and x.get("file")), None)
                    if not g:
                        return self.send(404, {"error": "That grab isn't finished yet"})
                    if not SAMPLER.exists():
                        return self.send(400, {"error": "The Sample Picker isn't installed on this Mac"})
                    subprocess.Popen(["/bin/zsh", str(SAMPLER), g["file"]], start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return self.send(200, {"ok": True})
                if act == "autopick":
                    return self.send(200, {"queued": autopick(v)})
                if act == "rescan":
                    set_status(v, "shots", "Finding cuts…", 0)
                    JOBS.put(("rescan", v["id"]))
                    return self.send(200, {"ok": True})
                if act == "remove":
                    remove_video(v["id"])
                    save_library()
                    return self.send(200, {"ok": True})
                if act == "reencode":            # the window couldn't play the repackaged copy
                    if v.get("play_kind") in ("remux", "direct"):
                        src = Path(v["path"])
                        save_json(Path(v["cache"]) / "needs_encode.json",
                                  {"stamp": f"{src.stat().st_size}-{int(src.stat().st_mtime)}"})
                        with LOCK:
                            v["play"], v["status"] = None, "idle"
                        want_prep(v, front=True)
                    return self.send(200, {"ok": True})
                if act == "prepare":             # you clicked it: get it ready next
                    want_prep(v, front=True)
                    return self.send(200, {"ok": True})
            self.send(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send(500, {"error": f"{type(e).__name__}: {e}"})


def storage() -> dict:
    """What the scrub copies take up, and how much of that is for videos no longer in the list."""
    keep = set(VIDEOS) | {vid_id(Path(p)) for p in MISSING}
    size = {True: 0, False: 0}
    for p in CACHE.glob("*/proxy.mp4*"):
        try:
            size[p.parent.name in keep] += p.stat().st_size
        except OSError:
            pass
    return {"used": size[True], "unused": size[False]}


def clear_unused() -> None:
    """Delete scrub copies of videos that aren't in the list. Search indexes, grabs and originals stay."""
    keep = set(VIDEOS) | {vid_id(Path(p)) for p in MISSING}
    for p in CACHE.glob("*/proxy.mp4*"):
        if p.parent.name not in keep:
            p.unlink(missing_ok=True)


def stop_server() -> None:
    """Stop answering and give the port back at once, so opening the app again right away works."""
    SERVER.shutdown()
    SERVER.server_close()


def shut_down() -> None:
    time.sleep(0.2)                         # let the reply to "quit" get out
    if WINDOW is not None:
        try:
            WINDOW.destroy()                # closing the window ends the app (see run_window)
            return
        except Exception:
            pass
    stop_server()                           # the search helper is stopped on the way out (atexit)


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return          # the player cancels requests all the time while scrubbing
        super().handle_error(request, client_address)


SERVER: ThreadingHTTPServer | None = None
WINDOW = None


def focus_window() -> bool:
    if WINDOW is None:
        return False
    try:
        from AppKit import NSApplication
        from PyObjCTools import AppHelper
        WINDOW.restore()
        AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
    except Exception:
        pass
    return True


def run_window(url: str) -> bool:
    """Show the picker in its own Mac window. Returns False if that isn't available."""
    global WINDOW
    try:
        import webview
    except Exception:
        return False
    try:   # name it in the menu bar and Dock instead of "Python", with its own icon
        from Foundation import NSBundle
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = "Reelmatic"
        from AppKit import NSApplication, NSImage
        icon = HERE / "icon.png"
        if icon.exists():
            NSApplication.sharedApplication().setApplicationIconImage_(NSImage.alloc().initWithContentsOfFile_(str(icon)))
    except Exception:
        pass
    WINDOW = webview.create_window("Reelmatic", url, width=1500, height=950, min_size=(1100, 700),
                                   background_color="#0e0e11", text_select=False)
    webview.start(private_mode=False)          # blocks until the window is closed; the green button makes it full screen
    if SERVER is not None:
        stop_server()
    return True


def already_running() -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state", timeout=1)
        return True
    except Exception:
        return False


def main():
    global SERVER
    files = [Path(x) for x in sys.argv[1:] if not x.startswith("--")]
    no_browser = "--no-browser" in sys.argv
    app = "--app" in sys.argv
    url = f"http://127.0.0.1:{PORT}/"
    def post(path, body=None, timeout=10):
        req = urllib.request.Request(f"{url}{path}", data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read() or b"{}")

    if already_running() and app:
        focused = False
        try:
            focused = post("api/focus", timeout=3).get("window", False)
        except Exception:
            pass
        if not focused:
            # an older copy is running in a browser tab — close it and open the app window instead
            print("Replacing a picker that was running in the browser with the app window")
            try:
                post("api/quit", timeout=3)
            except Exception:
                pass
            for _ in range(50):
                if not already_running():
                    break
                time.sleep(0.2)
    if already_running():
        for f in files:
            try:
                post("api/open", {"path": str(f.expanduser().resolve())})
            except Exception as e:
                print(f"couldn't add {f}: {e}")
        focused = False
        if app:   # bring the open window to the front
            try:
                focused = post("api/focus", timeout=3).get("window", False)
            except Exception:
                pass
        if not no_browser and not focused:
            webbrowser.open(url)
        print(f"Reelmatic is already open at {url}")
        return
    HOME.mkdir(parents=True, exist_ok=True)
    SETTINGS.update(load_json(HOME / "settings.json", {}))
    for item in load_json(HOME / "library.json", []):
        if not Path(item["path"]).exists():
            MISSING.append(item["path"])
    for item in load_json(HOME / "library.json", []):
        if item["path"] not in MISSING:
            open_video(Path(item["path"]), prep=False)
    for f in files:
        open_video(f)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=prep_worker, daemon=True).start()
    finder.init(VIDEOS=VIDEOS, LOCK=LOCK, SETTINGS=SETTINGS, OUT=OUT, HERE=HERE, load_json=load_json, save_json=save_json)
    import atexit
    atexit.register(finder.W.stop)                  # the indexer helper goes away with the picker
    for attempt in range(20):                       # the last copy may still be closing
        try:
            SERVER = QuietServer(("127.0.0.1", PORT), Handler)
            break
        except OSError:
            if attempt == 19:
                raise
            time.sleep(0.5)
    print(f"Reelmatic running at {url}  (Ctrl-C or the Quit button to stop)")
    if app:
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()
        if run_window(url):
            return
        print("  (couldn't open its own window — using the browser instead)")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
