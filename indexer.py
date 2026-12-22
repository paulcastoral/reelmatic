# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = [
#   "torch>=2.2",
#   "torchvision",
#   "open_clip_torch>=2.32",
#   "timm>=1.0",
#   "faster-whisper>=1.0",
#   "mlx-whisper>=0.4; sys_platform == 'darwin' and platform_machine == 'arm64'",
#   "opencv-python-headless>=4.8",
#   "numpy",
#   "pillow",
# ]
# ///
"""
Reelmatic indexer — makes a video searchable. Runs as a helper process next to picker.py.

    uv run indexer.py --serve           # JSON lines on stdin/stdout (what the picker uses)
    uv run indexer.py --index FILE      # index one video from the command line, for testing

Passes (pick any):
    looks    one frame per second → MobileCLIP2 embeddings: search by description ("neon at night",
             "underwater", "close-up of eyes") and "find more like this frame"
    speech   Whisper transcript with word times: search what's said, jump to the line. On Apple Silicon
             this is mlx-whisper (large-v3-turbo on the GPU); elsewhere faster-whisper on the CPU
    faces    faces found with OpenCV's YuNet, recognised with SFace, grouped into people you can name
             (works on live action; drawn characters usually aren't detected as faces)

Everything is saved in the video's cache folder under index/, so searching later is instant and
search can run across every indexed video at once.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import types
import unicodedata
import urllib.request
from pathlib import Path

import numpy as np

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")   # anything the Mac GPU can't run falls back to the CPU

VERSION = 1
OLD_LAG = 0.48          # indexes made before Dec 21 2026 noted each frame about half a second early
CLIP_MODEL, CLIP_TAG = os.environ.get("VP_CLIP_MODEL", "MobileCLIP2-S2"), os.environ.get("VP_CLIP_TAG", "dfndr2b")
WHISPER_MODEL = os.environ.get("VP_WHISPER_MODEL", "small")     # CPU fallback (faster-whisper), same as the Sample Picker
MLX_MODEL = os.environ.get("VP_MLX_WHISPER", "mlx-community/whisper-large-v3-turbo")   # Apple Silicon GPU, ~1.6 GB
FPS = 1.0                                                          # frames per second looked at
MODELS = Path(os.environ.get("VP_MODELS", "~/.cache/videopicker/models")).expanduser()
FACE_URLS = {
    "yunet": "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
    "sface": "https://huggingface.co/opencv/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
}

OUT_LOCK = threading.Lock()
MODEL_LOCK = threading.RLock()
_M: dict = {}


def emit(**ev) -> None:
    with OUT_LOCK:
        sys.stdout.write(json.dumps(ev, default=float) + "\n")
        sys.stdout.flush()


class Cancelled(Exception):
    pass


def write_json(p: Path, data) -> None:
    """Write beside the file, then swap it in: the picker reads these while we work, and we may be stopped any time."""
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, default=float))
    tmp.replace(p)


def read_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- models (loaded once, on first use)
def device() -> str:
    import torch
    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def clip():
    with MODEL_LOCK:
        if "clip" not in _M:
            import open_clip
            import torch
            m, _, pre = open_clip.create_model_and_transforms(CLIP_MODEL, pretrained=CLIP_TAG)
            dev = device()
            m = m.to(dev).eval()
            _M["clip"] = (m, pre, open_clip.get_tokenizer(CLIP_MODEL), dev, torch)
        return _M["clip"]


def face_models():
    """A fresh detector + recogniser for each job: they hold a picture size, so an index run and a cast match
    going on at the same time would trip each other up if they shared one."""
    import cv2
    with MODEL_LOCK:
        MODELS.mkdir(parents=True, exist_ok=True)
        paths = {}
        for k, url in FACE_URLS.items():
            p = MODELS / url.rsplit("/", 1)[1]
            if not p.exists():
                tmp = p.with_suffix(".part")
                urllib.request.urlretrieve(url, tmp)
                tmp.replace(p)
            paths[k] = str(p)
    return (cv2.FaceDetectorYN.create(paths["yunet"], "", (320, 320), 0.8, 0.3, 5000),
            cv2.FaceRecognizerSF.create(paths["sface"], ""))


def use_mlx() -> bool:
    """mlx-whisper on Apple Silicon unless VP_NO_MLX is set; anything else (or a failed import) uses faster-whisper."""
    if "mlx_ok" not in _M:
        ok = False
        if not os.environ.get("VP_NO_MLX") and (sys.platform == "darwin" or os.environ.get("VP_FORCE_MLX")):
            try:
                import mlx_whisper  # noqa: F401
                ok = True
            except Exception as e:  # noqa: BLE001
                print(f"mlx-whisper unavailable, using faster-whisper: {e}", file=sys.stderr, flush=True)
        _M["mlx_ok"] = ok
    return _M["mlx_ok"]


def mlx_cached() -> bool:
    hub = Path(os.environ.get("HF_HUB_CACHE") or Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub")
    d = hub / ("models--" + MLX_MODEL.replace("/", "--")) / "snapshots"
    return any(d.glob("*/weights.*")) if d.exists() else False


# audio-track language tags (ISO 639-2) → Whisper's codes; saves guessing from the opening, which is often music
LANG3 = {"eng": "en", "spa": "es", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "ita": "it", "jpn": "ja",
         "kor": "ko", "chi": "zh", "zho": "zh", "cmn": "zh", "yue": "yue", "por": "pt", "rus": "ru", "dut": "nl", "nld": "nl",
         "swe": "sv", "dan": "da", "nor": "no", "nob": "no", "fin": "fi", "pol": "pl", "tur": "tr", "hin": "hi",
         "ara": "ar", "heb": "he", "tha": "th", "cze": "cs", "ces": "cs", "hun": "hu", "gre": "el", "ell": "el",
         "ukr": "uk", "vie": "vi", "ind": "id", "ron": "ro", "rum": "ro", "tgl": "tl", "fil": "tl", "per": "fa", "fas": "fa"}


def audio_language(path: str) -> str | None:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream_tags=language",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
        return LANG3.get(r.stdout.strip().lower()[:3])
    except Exception:  # noqa: BLE001
        return None


def mlx_language(audio: np.ndarray) -> str:
    """Untagged audio: vote over three 30 s windows from the middle of the film instead of Whisper's default
    (the first 30 s, usually titles and music)."""
    import mlx.core as mx
    from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
    from mlx_whisper.transcribe import ModelHolder
    model = ModelHolder.get_model(MLX_MODEL, mx.float16)
    if not model.is_multilingual:
        return "en"
    votes: dict = {}
    for frac in (0.3, 0.5, 0.7) if len(audio) > 3 * N_SAMPLES else (0.0,):
        a = audio[int(len(audio) * frac):][:N_SAMPLES]
        mel = pad_or_trim(log_mel_spectrogram(a, n_mels=model.dims.n_mels, padding=N_SAMPLES), N_FRAMES, axis=-2)
        _, probs = model.detect_language(mel.astype(mx.float16))
        for k, v in probs.items():
            votes[k] = votes.get(k, 0.0) + float(v)
    return max(votes, key=votes.get)


def whisper():
    with MODEL_LOCK:
        if "whisper" not in _M:
            if sys.platform == "darwin" and "av" not in sys.modules:
                # faster-whisper imports PyAV just to read files, which we do with ffmpeg. PyAV and OpenCV each bring
                # their own copy of the same video library, and having both loaded can crash on a Mac.
                sys.modules["av"] = types.ModuleType("av")
            from faster_whisper import WhisperModel
            _M["whisper"] = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        return _M["whisper"]


def encode_images(frames: list[np.ndarray]) -> np.ndarray:
    from PIL import Image
    m, pre, _, dev, torch = clip()
    batch = torch.stack([pre(Image.fromarray(f)) for f in frames]).to(dev)
    with MODEL_LOCK, torch.no_grad():
        e = m.encode_image(batch).float()
    e = e / e.norm(dim=-1, keepdim=True)
    return e.cpu().numpy().astype(np.float16)


def encode_text(q: str) -> np.ndarray:
    m, _, tok, dev, torch = clip()
    prompts = [q, f"a photo of {q}", f"a still from a film showing {q}"]
    with MODEL_LOCK, torch.no_grad():
        e = m.encode_text(tok(prompts).to(dev)).float()
    e = e / e.norm(dim=-1, keepdim=True)
    v = e.mean(0)
    return (v / v.norm()).cpu().numpy().astype(np.float32)


# ---------------------------------------------------------------- indexing
def probe_size(path: str) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:stream_side_data=rotation", "-of", "json", path],
                         capture_output=True, text=True).stdout
    s = json.loads(out)["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    rot = next((int(d.get("rotation", 0)) for d in s.get("side_data_list", []) if "rotation" in d), 0)
    return (h, w) if abs(rot) % 180 == 90 else (w, h)


def frame_pass(job: dict, want_looks: bool, want_faces: bool, cancel: threading.Event) -> dict:
    """One decode of the video at FPS frames per second, feeding both the looks and faces passes."""
    import cv2
    play, dur = job["play"], float(job["duration"] or 0)
    w, h = probe_size(play)
    W = 640 if w >= h else int(round(640 * w / h / 2) * 2)
    H = int(round(W * h / w / 2) * 2)
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", play, "-an", "-sn",
                          "-vf", f"fps={FPS}:round=up,scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],      # round=up: frame n is exactly n seconds in
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = W * H * 3
    times, embs, batch, bt = [], [], [], []
    faces = []                     # (t, box[4] normalised, score, emb[128])
    if want_faces:
        det, rec = face_models()
        det.setInputSize((W, H))
    if want_looks:
        clip()
    total = max(1, int(dur * FPS))
    i = 0
    try:
        while True:
            if cancel.is_set():
                raise Cancelled()
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            rgb = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            t = i / FPS
            if want_looks:
                batch.append(rgb.copy()); bt.append(t)
                if len(batch) == 32:
                    embs.append(encode_images(batch)); times += bt; batch, bt = [], []
            if want_faces:
                bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                _, found = det.detect(bgr)
                for f in (found if found is not None else []):
                    x, y, fw, fh, score = f[0], f[1], f[2], f[3], f[14]
                    if fw < 28 or fh < 28 or score < 0.85:
                        continue
                    feat = rec.feature(rec.alignCrop(bgr, f)).flatten()
                    feat = feat / (np.linalg.norm(feat) + 1e-9)
                    faces.append((t, [x / W, y / H, fw / W, fh / H], float(score), feat.astype(np.float32)))
            i += 1
            if i % 10 == 0:
                emit(ev="progress", id=job["id"], step="frames", f=min(1.0, i / total),
                     msg=f"Looking at frames… {int(min(1, i / total) * 100)}%")
        if batch:
            embs.append(encode_images(batch)); times += bt
        if not i:
            raise RuntimeError("Couldn't read any pictures from this video")
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
    return {"times": np.array(times, np.float32), "emb": np.concatenate(embs) if embs else np.zeros((0, 512), np.float16),
            "faces": faces, "size": (W, H)}


def cluster_faces(faces: list, play: str, out: Path) -> dict:
    """Group faces into people: greedy assignment to running centroids, then merge close groups."""
    if not faces:
        return {"people": [], "n_faces": 0}
    E = np.stack([f[3] for f in faces])
    cents, members = [], []
    for i, e in enumerate(E):
        if cents:
            sims = np.array([c @ e / (np.linalg.norm(c) + 1e-9) for c in cents])
            j = int(sims.argmax())
            if sims[j] > 0.42:                              # SFace's same-person threshold is ~0.36
                cents[j] = cents[j] + e; members[j].append(i)
                continue
        cents.append(e.copy()); members.append([i])
    merged = True
    while merged:                                           # join groups that turned out to be one person
        merged = False
        for a in range(len(cents)):
            for b in range(a + 1, len(cents)):
                ca, cb = cents[a] / np.linalg.norm(cents[a]), cents[b] / np.linalg.norm(cents[b])
                if ca @ cb > 0.5:
                    cents[a] = cents[a] + cents[b]; members[a] += members[b]
                    del cents[b], members[b]
                    merged = True
                    break
            if merged:
                break
    min_n = max(2, int(FPS * 2))                            # someone on screen for under ~2 s isn't a "person" yet
    groups = sorted([m for m in members if len(m) >= min_n], key=len, reverse=True)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("p*.jpg"):
        old.unlink()
    people = []
    for k, idx in enumerate(groups):
        ts = sorted(faces[i][0] for i in idx)
        ranges, a, b = [], ts[0], ts[0]
        for t in ts[1:]:
            if t - b <= 1.6 / FPS:
                b = t
            else:
                ranges.append([a, b + 1 / FPS]); a = b = t
        ranges.append([a, b + 1 / FPS])
        best = max(idx, key=lambda i: faces[i][1][2] * faces[i][1][3] * faces[i][2])
        pid = f"p{k + 1}"
        save_face(play, faces[best][0], faces[best][1], out / f"{pid}.jpg")
        c = cents[members.index(idx)] if idx in members else E[idx].sum(0)
        people.append({"id": pid, "n": len(idx), "seconds": round(sum(b - a for a, b in ranges), 1),
                       "first": ts[0], "ranges": [[round(a, 2), round(b, 2)] for a, b in ranges],
                       "centroid": (c / np.linalg.norm(c)).round(5).tolist()})
    return {"people": people, "n_faces": len(faces)}


def save_face(play: str, t: float, box: list, out: Path) -> None:
    import cv2
    w, h = probe_size(play)
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", play,
                        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return
    H, W = img.shape[:2]
    x, y, bw, bh = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    cx, cy, s = x + bw / 2, y + bh / 2, max(bw, bh) * 1.7
    x0, y0 = int(max(0, cx - s / 2)), int(max(0, cy - s / 2))
    x1, y1 = int(min(W, cx + s / 2)), int(min(H, cy + s / 2))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    crop = cv2.resize(img[y0:y1, x0:x1], (160, 160), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(out), crop, [cv2.IMWRITE_JPEG_QUALITY, 88])


def speech_pass(job: dict, cancel: threading.Event) -> dict:
    dur = float(job["duration"] or 0) or 1
    emit(ev="progress", id=job["id"], step="speech", f=0, msg="Reading the soundtrack…")
    # decode with ffmpeg (16 kHz mono) rather than the models' own readers: works with any file ffmpeg can read
    pcm = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", job["play"], "-map", "0:a:0",
                          "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True).stdout
    audio = np.frombuffer(pcm, np.float32)
    if not len(audio):
        return {"language": None, "segments": [], "model": None}
    lang = audio_language(job["play"])

    def tick(f: float) -> None:
        if cancel.is_set():
            raise Cancelled()
        emit(ev="progress", id=job["id"], step="speech", f=min(1.0, f), msg=f"Listening for dialogue… {int(min(1, f) * 100)}%")

    if use_mlx():
        try:
            return speech_mlx(job, audio, lang, tick)
        except Cancelled:
            raise
        except Exception:  # noqa: BLE001  — never lose the pass to a GPU hiccup: fall back to the CPU model
            print("mlx-whisper failed, falling back to faster-whisper:\n" + traceback.format_exc(), file=sys.stderr, flush=True)
            emit(ev="progress", id=job["id"], step="speech", f=0, msg="Switching to the CPU speech model…")
    model = whisper()
    segs, info = model.transcribe(audio, word_timestamps=True, vad_filter=True, beam_size=5, language=lang)
    out = []
    for s in segs:
        words = [{"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3)} for w in (s.words or []) if w.word.strip()]
        out.append({"s": round(s.start, 3), "e": round(s.end, 3), "text": s.text.strip(), "words": words})
        tick(s.end / dur)
    return {"language": info.language, "segments": out, "model": f"faster-whisper/{WHISPER_MODEL}"}


def speech_mlx(job: dict, audio: np.ndarray, lang: str | None, tick) -> dict:
    import mlx_whisper
    T = sys.modules["mlx_whisper.transcribe"]       # the module (the package re-exports a function of the same name)
    if not mlx_cached():
        emit(ev="progress", id=job["id"], step="speech", f=0, msg="Downloading the speech model (about 1.6 GB, first time only)…")
    else:
        emit(ev="progress", id=job["id"], step="speech", f=0, msg="Loading the speech model…")
    if not lang:
        lang = mlx_language(audio)
    tick(0)

    class Bar:                                      # stands in for mlx-whisper's tqdm bar: progress + Cancel
        def __init__(self, total=0, **_):
            self.total, self.n = total or 1, 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def update(self, k=1):
            self.n += k
            tick(self.n / self.total)

    real = T.tqdm
    T.tqdm = type("tqdm_shim", (), {"tqdm": Bar})
    try:
        r = mlx_whisper.transcribe(audio, path_or_hf_repo=MLX_MODEL, language=lang, verbose=False,
                                   word_timestamps=True,
                                   condition_on_previous_text=False,       # stops one misheard line snowballing
                                   hallucination_silence_threshold=2.0)    # skip invented lines over long silences
    finally:
        T.tqdm = real
    out = []
    for s in r.get("segments", []):
        text = (s.get("text") or "").strip()
        if not text:
            continue
        words = [{"w": w["word"].strip(), "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3)}
                 for w in s.get("words") or [] if w.get("word", "").strip()]
        out.append({"s": round(float(s["start"]), 3), "e": round(float(s["end"]), 3), "text": text, "words": words})
    return {"language": r.get("language") or lang, "segments": out, "model": "mlx-whisper/" + MLX_MODEL.rsplit("/", 1)[-1]}


def free_speech() -> None:
    """Give the speech model's memory back (it's the biggest one, and only needed while transcribing)."""
    _M.pop("whisper", None)
    if "mlx_whisper" in sys.modules:
        try:
            import mlx.core as mx
            from mlx_whisper.transcribe import ModelHolder
            ModelHolder.model = ModelHolder.model_path = None
            gc.collect()
            mx.clear_cache()
        except Exception as e:  # noqa: BLE001
            print(f"couldn't free the speech model: {e}", file=sys.stderr, flush=True)


def carry_names(old: dict, new: dict, names: dict) -> dict:
    """People are numbered by time on screen, so a re-index can renumber them: move each name to whoever has that face now."""
    out, used = {}, set()
    cents = {p["id"]: np.array(p["centroid"], np.float32) for p in new.get("people", [])}
    for p in old.get("people", []):
        n = names.get(p["id"])
        if not n or not cents:
            continue
        c = np.array(p["centroid"], np.float32)
        pid = max(cents, key=lambda k: float(cents[k] @ c))
        if float(cents[pid] @ c) > 0.5 and pid not in used:
            used.add(pid); out[pid] = n
    return out


def run_index(job: dict, cancel: threading.Event) -> None:
    idx = Path(job["cache"]) / "index"
    idx.mkdir(parents=True, exist_ok=True)
    meta_p = idx / "meta.json"
    meta = read_json(meta_p, {})
    if meta.get("stamp") != job.get("stamp") or meta.get("version") != VERSION:
        meta = {"version": VERSION, "stamp": job.get("stamp"), "passes": {}}
    meta["duration"] = job.get("duration")
    passes = set(job["passes"])
    t0 = time.time()
    if passes & {"looks", "faces"}:
        emit(ev="progress", id=job["id"], step="frames", f=0, msg="Loading models…")
        r = frame_pass(job, "looks" in passes, "faces" in passes, cancel)
        if "looks" in passes:
            np.savez(idx / "looks.tmp.npz", times=r["times"], emb=r["emb"], exact=True)
            (idx / "looks.tmp.npz").replace(idx / "looks.npz")
            meta["passes"]["looks"] = {"model": f"{CLIP_MODEL}/{CLIP_TAG}", "n": int(len(r["times"])), "fps": FPS, "at": time.time()}
        if "faces" in passes:
            emit(ev="progress", id=job["id"], step="faces", f=0.95, msg="Grouping faces into people…")
            res = cluster_faces(r["faces"], job["play"], idx / "faces")
            res["exact"] = True
            names = read_json(idx / "people.json", {})
            if names:
                write_json(idx / "people.json", carry_names(read_json(idx / "faces.json", {}), res, names))
            write_json(idx / "faces.json", res)
            meta["passes"]["faces"] = {"n_faces": res["n_faces"], "n_people": len(res["people"]), "at": time.time()}
        write_json(meta_p, meta)
    if "speech" in passes:
        emit(ev="progress", id=job["id"], step="speech", f=0, msg="Loading the speech model…")
        try:
            res = speech_pass(job, cancel)
        finally:
            free_speech()
        write_json(idx / "speech.json", res)
        meta["passes"]["speech"] = {"model": res.pop("model", None) or WHISPER_MODEL, "n_lines": len(res["segments"]), "language": res["language"], "at": time.time()}
        write_json(meta_p, meta)
    meta["seconds"] = round(time.time() - t0, 1)
    write_json(meta_p, meta)
    emit(ev="done", id=job["id"], meta=meta)


# ---------------------------------------------------------------- search
_LOOKS: dict = {}


def load_looks(cache: str):
    p = Path(cache) / "index" / "looks.npz"
    if not p.exists():
        return None
    key = (str(p), p.stat().st_mtime)
    if key not in _LOOKS:
        d = np.load(p)
        if len(_LOOKS) > 64:
            _LOOKS.clear()
        times = d["times"]
        if "exact" not in d.files:                  # an older index: its frames were really about half a second later
            times = np.where(times > 0, times + OLD_LAG, times)
        _LOOKS[key] = (times, d["emb"].astype(np.float32))
    return _LOOKS[key]


LOOSE_MARGIN = 0.01        # how far a frame has to beat a plain "a frame from a video" to count as a real match
_NULL: list = []


def null_text() -> np.ndarray:
    if not _NULL:
        _NULL.append(encode_text("a frame from a video"))
    return _NULL[0]


def moments(vid: str, times: np.ndarray, scores: np.ndarray, k: int, skip: tuple | None = None,
            margin: np.ndarray | None = None) -> list:
    """Best-scoring frames, one per moment: neighbours within 4 s of a pick are skipped.
    With a margin, frames that don't clearly beat a neutral caption come back marked loose."""
    order = np.argsort(-scores)
    if margin is not None:                          # clear matches first, so a loose neighbour can't crowd one out
        order = np.concatenate([order[margin[order] > LOOSE_MARGIN], order[margin[order] <= LOOSE_MARGIN]])
    taken, out = [], []
    for i in order:
        t = float(times[i])
        if skip and skip[0] <= t <= skip[1]:
            continue
        if any(abs(t - u) < 4 for u in taken):
            continue
        taken.append(t)
        r = {"vid": vid, "kind": "looks", "t": t, "t0": max(0.0, t - 1.5), "t1": t + 2.5, "score": float(scores[i])}
        if margin is not None and margin[i] <= LOOSE_MARGIN:
            r["loose"] = True
        out.append(r)
        if len(out) >= k:
            break
    return out


def search_looks(items: list, q: np.ndarray, limit: int, skip: dict | None = None, gate: bool = False) -> list:
    """gate=True (text searches): CLIP always ranks *something* first, so a frame only counts as a match when
    the query fits it better than a neutral caption does; the rest come back as a few 'loose' extras."""
    res = []
    nv = null_text() if gate else None
    for it in items:
        L = load_looks(it["cache"])
        if L is None or not len(L[0]):
            continue
        times, emb = L
        s = emb @ q
        margin = s - emb @ nv if gate else None
        res += moments(it["id"], times, s, limit, (skip or {}).get(it["id"]), margin)
    res.sort(key=lambda r: -r["score"])
    sure = [r for r in res if not r.get("loose")][:limit]
    loose = [r for r in res if r.get("loose")][:15]
    return sure + loose


def fold(s: str) -> str:
    """Lower case, no accents, straight apostrophes: "Irena Kriauzaitė" is found by "kriauzaite"."""
    s = unicodedata.normalize("NFKD", s.replace("’", "'"))
    return unicodedata.normalize("NFC", "".join(c for c in s if not unicodedata.combining(c))).casefold()


def norm_words(s: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", fold(s))


NO_SPACES = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0e7f]")       # Japanese, Chinese, Thai: words aren't spaced


def search_speech(items: list, q: str, limit: int) -> list:
    qw = norm_words(q)
    if not qw:
        return []
    joined = bool(NO_SPACES.search(q))
    res = []
    for it in items:
        segs = read_json(Path(it["cache"]) / "index" / "speech.json", {}).get("segments", [])
        hit_segs = set()
        if joined:
            needle = "".join(qw)
            for s in segs:
                if needle in "".join(norm_words(s["text"])):
                    res.append({"vid": it["id"], "kind": "speech", "t": s["s"], "t0": s["s"], "t1": s["e"],
                                "text": s["text"], "match": q.strip(), "score": 1.0})
            continue
        words = [(nw, w, si) for si, s in enumerate(segs) for w in s["words"] for nw in norm_words(w["w"])]
        toks = [x[0] for x in words]
        for i in range(len(toks) - len(qw) + 1):           # exact phrase (the last word may be a prefix)
            if toks[i:i + len(qw) - 1] == qw[:-1] and toks[i + len(qw) - 1].startswith(qw[-1]):
                a, b = words[i][1], words[i + len(qw) - 1][1]
                si = words[i][2]
                hit_segs.add(si)
                said = list({id(w[1]): w[1]["w"] for w in words[i:i + len(qw)]}.values())
                res.append({"vid": it["id"], "kind": "speech", "t": a["s"], "t0": a["s"], "t1": b["e"],
                            "text": segs[si]["text"], "match": " ".join(said), "score": 1.0})
        for si, s in enumerate(segs):                     # every word somewhere in the line
            if si in hit_segs:
                continue
            sw = norm_words(s["text"])
            if all(any(x.startswith(w) for x in sw) for w in qw):
                res.append({"vid": it["id"], "kind": "speech", "t": s["s"], "t0": s["s"], "t1": s["e"],
                            "text": s["text"], "match": "", "score": 0.6})
    res.sort(key=lambda r: (-r["score"], r["vid"], r["t"]))
    return res[:limit]


def search_people(items: list, q: str, limit: int) -> list:
    ql = fold(q).strip()
    res = []
    for it in items:
        names = it.get("names") or {}
        faces = read_json(Path(it["cache"]) / "index" / "faces.json", {})
        if not ql:
            continue
        lag = 0 if faces.get("exact") else OLD_LAG
        for person in faces.get("people", []):
            nm = fold(names.get(person["id"]) or "")
            if nm and re.search(r"(?<!\w)" + re.escape(ql), nm):
                for a, b in person["ranges"]:
                    a, b = round(a + lag, 2), round(b + lag, 2)
                    res.append({"vid": it["id"], "kind": "person", "t": a, "t0": a, "t1": b, "person": person["id"],
                                "name": names.get(person["id"]), "score": 0.9})
    res.sort(key=lambda r: (r["vid"], r["t"]))
    return res[:limit]


def frame_at(play: str, t: float) -> np.ndarray | None:
    import cv2
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, t):.3f}", "-i", play,
                        "-frames:v", "1", "-vf", "scale=640:-2", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
    return None if img is None else cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


# What the "On screen" keywords can be. Concrete, visual, useful for finding footage; nothing generic like "a person".
THEMES_VERSION = 1
THEMES = """
castle|a castle|a church interior|a graveyard|a crypt|a dungeon|a ballroom|a bedroom|a kitchen|a bar or saloon|a nightclub|a diner|
an office|a classroom|a hospital|a laboratory|a library|a theater stage|a courtroom|a prison cell|a factory|a warehouse|a mansion|
a cabin in the woods|a farm|a barn|a village street|a city street|a city skyline|a rooftop|a subway|a train|a train station|an airport|
a highway|a parking lot|a gas station|a motel|a shopping mall|a supermarket|a swimming pool|a beach|the ocean|a ship at sea|a harbor|
a lake|a river|a waterfall|underwater|a forest|a jungle|a desert|mountains|snow|a cave|outer space|a spaceship interior|a planet surface|
a garden|a field of flowers|a cemetery at night|a carnival|a circus|a concert|a dance floor|a stadium|a race track|a battlefield|
night|sunset|sunrise|rain|fog|lightning storm|fire|smoke|explosion|candlelight|neon lights|disco lights|strobe lights|moonlight|
silhouettes|shadows on a wall|mirrors|stained glass|fireworks|
horses|a horse-drawn carriage|cars|a car chase|motorcycles|bicycles|airplanes|helicopters|boats|trains|robots|computers|television screens|
telephones|guns|swords|knives|blood|skulls|masks|costumes|wigs|uniforms|soldiers|police|nuns|priests|witches|vampires|zombies|monsters|
ghosts|aliens|dinosaurs|dogs|cats|birds|snakes|insects|sharks|
dancing|fighting|a sword fight|kissing|running|swimming|driving|singing|playing music|a guitar|drums|a piano|a microphone|eating a meal|
drinking|smoking|a party|a wedding|a funeral|a crowd|a parade|a chase on foot|a fistfight|a shootout|a ritual|a séance|hypnosis|
a close-up of eyes|a screaming face|laughing|crying|a kiss on the lips|hands|feet|
black and white film|sepia tones|bright saturated colors|psychedelic visuals|gothic horror|film noir|science fiction|western|
cartoon animation|stop-motion animation|puppets|a documentary interview|archival newsreel footage|old home movies|VHS video|
title text on screen|credits text|a map|a book or letter|a newspaper|a poster|a painting|a statue|
""".replace("\n", "").split("|")
THEMES = [t.strip() for t in THEMES if t.strip()]
# everyday frames land on these instead of being forced into an odd theme; they're never shown as keywords
SINKS = ["a portrait of a person's face", "a man talking", "a woman talking", "two people talking", "people in a room",
         "a person standing", "an ordinary indoor scene", "an ordinary outdoor scene", "a blurry frame", "a dark frame"]


def theme_label(t: str) -> str:
    return re.sub(r"^(a|an|the) ", "", t)


def film_themes(cmd: dict) -> dict:
    """The visual themes that run through a film: each frame votes for its closest theme; the ones that
    cover a real share of the film come back, with how much of it they cover and their best moment."""
    d = Path(cmd["cache"]) / "index"
    L = load_looks(cmd["cache"])
    if L is None or not len(L[0]):
        return {"visual": []}
    lp = d / "looks.npz"
    cache_p = d / "themes.json"
    stamp = f"{lp.stat().st_mtime}-{THEMES_VERSION}-{len(THEMES)}-{len(SINKS)}"
    if cache_p.exists():
        c = read_json(cache_p, {})
        if c.get("stamp") == stamp:
            return {"visual": c["visual"]}
    times, emb = L
    m, _, tok, dev, torch = clip()
    with MODEL_LOCK, torch.no_grad():
        T = m.encode_text(tok([f"a film still of {t}" for t in THEMES + SINKS]).to(dev)).float()
    T = (T / T.norm(dim=-1, keepdim=True)).cpu().numpy()
    S = emb @ T.T                                          # frames × themes
    z = S * 100.0
    P = np.exp(z - z.max(1, keepdims=True)); P /= P.sum(1, keepdims=True)
    top = P.argmax(1)
    conf = P[np.arange(len(P)), top]
    out = []
    n = len(times)
    for k, t in enumerate(THEMES):
        sel = (top == k) & (conf > 0.2)
        cnt = int(sel.sum())
        if cnt < max(3, n * 0.004):                        # needs a real presence: ≥ 0.4 % of the film
            continue
        best = int(np.argmax(np.where(sel, S[:, k], -1)))
        out.append({"term": theme_label(t), "share": round(cnt / n, 4), "frames": cnt, "t": float(times[best])})
    out.sort(key=lambda x: -x["share"])
    out = out[:16]
    write_json(cache_p, {"stamp": stamp, "visual": out})
    return {"visual": out}


def match_cast(cmd: dict) -> dict:
    """Put names on face groups: compare each cast member's TMDB headshot with every person found."""
    import cv2
    p = Path(cmd["cache"]) / "index" / "faces.json"
    if not p.exists():
        return {"matches": []}
    people = json.loads(p.read_text())["people"]
    if not people:
        return {"matches": []}
    det, rec = face_models()
    C = np.array([pp["centroid"] for pp in people], np.float32)
    pairs = []
    for ci, c in enumerate(cmd["cast"]):
        img = cv2.imread(c["img"]) if c.get("img") else None
        if img is None:
            continue
        h, w = img.shape[:2]
        det.setInputSize((w, h))
        _, found = det.detect(img)
        if found is None or not len(found):
            continue
        f = max(found, key=lambda r: r[2] * r[3] * r[14])
        e = rec.feature(rec.alignCrop(img, f)).flatten()
        e = e / (np.linalg.norm(e) + 1e-9)
        for pi, s in enumerate(C @ e):
            pairs.append((float(s), pi, ci))
    used_p, used_c, out = set(), set(), []
    for s, pi, ci in sorted(pairs, reverse=True):          # best pairs first, one name per person
        if s < 0.40 or pi in used_p or ci in used_c:
            continue
        used_p.add(pi); used_c.add(ci)
        c = cmd["cast"][ci]
        out.append({"pid": people[pi]["id"], "name": c["name"], "character": c.get("character", ""), "score": round(s, 3)})
    return {"matches": out}


def handle_search(cmd: dict) -> dict:
    items, limit = cmd["items"], int(cmd.get("limit", 40))
    kinds = set(cmd.get("kinds") or ["looks", "speech", "people"])
    if cmd["cmd"] == "similar":
        img = frame_at(cmd["play"], float(cmd["t"]))
        if img is None:
            return {"results": [], "error": "Couldn't read that frame"}
        q = encode_images([img])[0].astype(np.float32)
        skip = {cmd["vid"]: (float(cmd["t"]) - 3, float(cmd["t"]) + 3)}
        return {"results": search_looks(items, q, limit, skip)}
    q = cmd.get("q", "").strip()
    out = []
    if "speech" in kinds:
        out += search_speech(items, q, limit)
    if "people" in kinds:
        out += search_people(items, q, limit)
    if "looks" in kinds and q and any((Path(i["cache"]) / "index" / "looks.npz").exists() for i in items):
        out += search_looks(items, encode_text(q), limit, gate=True)
    return {"results": out}


# ---------------------------------------------------------------- serve
def serve() -> None:
    jobs: list = []
    cv = threading.Condition()
    current = {"id": None, "cancel": None}

    def index_worker():
        while True:
            with cv:
                while not jobs:
                    cv.wait()
                job = jobs.pop(0)
                cancel = threading.Event()
                current.update(id=job["id"], cancel=cancel)
            try:
                run_index(job, cancel)
            except Cancelled:
                emit(ev="cancelled", id=job["id"])
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                emit(ev="error", id=job["id"], msg=f"{type(e).__name__}: {e}")
            finally:
                current.update(id=None, cancel=None)

    def answer(cmd):
        try:
            emit(ev="result", req=cmd["req"], **handle_search(cmd))
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            emit(ev="result", req=cmd["req"], results=[], error=f"{type(e).__name__}: {e}")

    threading.Thread(target=index_worker, daemon=True).start()
    emit(ev="ready", version=VERSION, device=None)
    for line in sys.stdin:
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        c = cmd.get("cmd")
        if c == "index":
            with cv:
                jobs.append(cmd); cv.notify()
            emit(ev="queued", id=cmd["id"])
        elif c == "cancel":
            with cv:
                jobs[:] = [j for j in jobs if j["id"] != cmd["id"]]
            if current["id"] == cmd["id"] and current["cancel"]:
                current["cancel"].set()
        elif c in ("search", "similar"):
            threading.Thread(target=answer, args=(cmd,), daemon=True).start()
        elif c in ("match_cast", "themes"):
            def mc(cmd=cmd):
                try:
                    emit(ev="result", req=cmd["req"], **(match_cast(cmd) if cmd["cmd"] == "match_cast" else film_themes(cmd)))
                except Exception as e:
                    traceback.print_exc(file=sys.stderr)
                    emit(ev="result", req=cmd["req"], matches=[], error=f"{type(e).__name__}: {e}")
            threading.Thread(target=mc, daemon=True).start()
        elif c == "warm":                       # load the search model ahead of the first query
            threading.Thread(target=lambda: (clip(), emit(ev="warm", device=device())), daemon=True).start()
        elif c == "quit":
            break


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--index")
    ap.add_argument("--cache")
    ap.add_argument("--passes", default="looks,speech,faces")
    a = ap.parse_args()
    if a.serve:
        return serve()
    if a.index:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", a.index],
                                   capture_output=True, text=True).stdout or 0)
        run_index({"id": "cli", "src": a.index, "play": a.index, "cache": a.cache or ".", "duration": dur,
                   "stamp": None, "passes": a.passes.split(",")}, threading.Event())


if __name__ == "__main__":
    main()
