"""
Indexing, search, people and TMDB for Reelmatic.

picker.py calls into this module; the heavy work (AI models) happens in indexer.py, which runs as a
separate helper process so the picker itself stays light. Everything a video's index needs lives in
its cache folder under index/ (looks.npz, speech.json, faces.json, people.json, tmdb.json).

TMDB: "This product uses the TMDB API but is not endorsed or certified by TMDB."
"""
from __future__ import annotations

import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CTX: dict = {}          # VIDEOS, LOCK, SETTINGS, OUT, HERE, load_json, save_json (set by init)
PASSES = ("looks", "speech", "faces")
OLD_LAG = 0.48          # indexes made before Dec 21 2026 noted each frame about half a second early


def init(**kw) -> None:
    CTX.update(kw)


def ixdir(v: dict) -> Path:
    return Path(v["cache"]) / "index"


def stamp_of(path: str) -> str:
    st = Path(path).stat()
    return f"{st.st_size}-{int(st.st_mtime)}"


def log(msg: str) -> None:
    print(f"[finder] {msg}", flush=True)


# ---------------------------------------------------------------- the indexer helper process
class Worker:
    def __init__(self):
        self.p = None
        self.lock = threading.Lock()
        self.waits: dict = {}
        self.ids = itertools.count(1)
        self.ready = False
        self.device = None

    def ensure(self) -> None:
        with self.lock:
            if self.p and self.p.poll() is None:
                return
            here, out = CTX["HERE"], CTX["OUT"]
            uv = shutil.which("uv")
            script = str(here / "indexer.py")
            cmd = ([sys.executable, script, "--serve"] if os.environ.get("VP_INDEXER_PYTHON") or not uv
                   else [uv, "run", "--quiet", script, "--serve"])
            errlog = open(out / "indexer.log", "a")
            errlog.write(f"=== {time.ctime()} starting {' '.join(cmd)}\n"); errlog.flush()
            self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errlog,
                                      text=True, bufsize=1)
            self.ready = False
            threading.Thread(target=self._read, args=(self.p,), daemon=True).start()

    def send(self, obj: dict) -> None:
        for attempt in (1, 2):
            self.ensure()
            try:
                with self.lock:
                    self.p.stdin.write(json.dumps(obj) + "\n")
                    self.p.stdin.flush()
                return
            except (OSError, ValueError):        # it died a moment ago: start a new one and try once more
                self.p.kill(); self.p.wait()
                if attempt == 2:
                    raise RuntimeError("The search helper couldn't start — see Movies/Video Bits/indexer.log")

    def request(self, obj: dict, timeout: float = 600) -> dict:
        rid = next(self.ids)
        ev = threading.Event()
        self.waits[rid] = [ev, None]
        try:
            self.send({**obj, "req": rid})
        except RuntimeError as e:
            self.waits.pop(rid, None)
            return {"results": [], "error": str(e)}
        if not ev.wait(timeout):
            self.waits.pop(rid, None)
            return {"results": [], "error": "The search helper took too long to answer"}
        return self.waits.pop(rid)[1]

    def _read(self, p) -> None:
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            try:
                on_event(ev)
            except Exception:
                traceback.print_exc()
        if self.p is not p:
            return                                        # a newer helper has already taken over
        for v in list(CTX["VIDEOS"].values()):            # the helper ended: nothing is running any more
            ix = v.get("ix") or {}
            if ix.get("state") in ("queued", "running"):
                ix.update(state="error", msg="The indexer stopped — details are in Movies/Video Bits/indexer.log")
        for w in list(self.waits.values()):
            w[1] = {"results": [], "error": "The search helper stopped — see indexer.log"}
            w[0].set()

    def stop(self) -> None:
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.write('{"cmd": "quit"}\n'); self.p.stdin.flush()
                self.p.wait(3)
            except Exception:
                self.p.kill()


W = Worker()


def on_event(ev: dict) -> None:
    kind = ev.get("ev")
    if kind == "ready":
        W.ready = True
        return
    if kind == "warm":
        W.device = ev.get("device")
        return
    if kind == "result":
        w = W.waits.get(ev.get("req"))
        if w:
            w[1] = ev
            w[0].set()
        return
    v = CTX["VIDEOS"].get(ev.get("id"))
    if not v:
        return
    ix = v.setdefault("ix", {})
    if kind == "progress":
        ix.update(state="running", msg=ev.get("msg", ""), f=ev.get("f"), step=ev.get("step"))
    elif kind == "queued":
        ix.update(state="queued", msg="Waiting for another video to finish…" if ix.get("state") != "running" else ix.get("msg"))
    elif kind == "done":
        unfinished_path(v).unlink(missing_ok=True)
        if ix.pop("tmdb_after_faces", False) and match_people(v, wait=False):
            return                                        # names go on the faces first; that ends in "done" too
        ix.update(state="done", msg="", f=None, step=None)
    elif kind == "error":
        ix.pop("tmdb_after_faces", None)
        ix.update(state="error", msg=ev.get("msg", "Indexing failed"), f=None)
    elif kind == "cancelled":
        ix.pop("tmdb_after_faces", None)
        ix.update(state="idle", msg="", f=None)


# ---------------------------------------------------------------- status
def unfinished_path(v: dict) -> Path:
    return ixdir(v) / "unfinished.json"           # what an index run set out to do; gone once it's finished or stopped


def unfinished(v: dict, h: dict) -> list:
    """Parts of an index run that were cut off when the picker closed."""
    if (v.get("ix") or {}).get("state") in ("queued", "running"):
        return []
    left = CTX["load_json"](unfinished_path(v), {}).get("passes", [])
    return [p for p in left if p in PASSES and not h.get(p)]


def have(v: dict) -> dict:
    """Which kinds of index this video has (and that still match the file)."""
    d = ixdir(v)
    meta = CTX["load_json"](d / "meta.json", {})
    try:
        fresh = meta.get("stamp") in (None, stamp_of(v["path"]))
    except OSError:
        fresh = False
    passes = meta.get("passes", {}) if fresh else {}
    tm = CTX["load_json"](d / "tmdb.json", None)
    return {"looks": "looks" in passes, "speech": "speech" in passes, "faces": "faces" in passes,
            "tmdb": bool(tm), "film": ({"title": tm.get("title"), "year": tm.get("year"), "kind": tm.get("kind"),
                                         "episode": (tm.get("episode") or {}).get("label")} if tm else None),
            "people": (passes.get("faces") or {}).get("n_people"), "lines": (passes.get("speech") or {}).get("n_lines")}


def status(v: dict) -> dict:
    ix = v.get("ix") or {}
    h = have(v)
    return {"state": ix.get("state", "idle"), "msg": ix.get("msg", ""), "f": ix.get("f"), "want": ix.get("want", []),
            "step": ix.get("step"), "unfinished": unfinished(v, h), **h}


def start(v: dict, passes: list[str]) -> dict:
    if v.get("status") != "ready" or not v.get("play"):
        return {"error": "Wait until the video has finished loading"}
    want = [p for p in passes if p in PASSES]
    tm = "tmdb" in passes and bool(tmdb_key())
    ix = v.setdefault("ix", {})
    if not want and not tm:
        return {"error": "Add a TMDB key in Settings first" if "tmdb" in passes else "Pick at least one"}
    if ix.get("state") in ("queued", "running"):
        return {"error": "This video is already being indexed"}
    first = not W.p or W.p.poll() is not None
    ix.update(state="queued", f=None, want=passes,
              step=None, msg=("Starting the indexer… The first time after an install or update it downloads its "
                              "tools and models, which takes a few minutes." if first else "Starting…"))
    if tm:
        ix["tmdb_after_faces"] = "faces" in want
        threading.Thread(target=identify, args=(v, not want), daemon=True).start()
    if want:
        CTX["save_json"](unfinished_path(v), {"passes": want})
        W.send({"cmd": "index", "id": v["id"], "src": v["path"], "play": v["play"], "cache": v["cache"],
                "duration": (v.get("info") or {}).get("duration"), "stamp": stamp_of(v["path"]), "passes": want})
    return {"ok": True}


def cancel(v: dict) -> None:
    ix = v.get("ix") or {}
    if ix.get("state") in ("queued", "running") and W.p and W.p.poll() is None:
        W.send({"cmd": "cancel", "id": v["id"]})
        if not v.get("removed"):                     # taking a video off the list isn't giving up on its index
            unfinished_path(v).unlink(missing_ok=True)
        ix.pop("tmdb_after_faces", None)
        ix.update(state="idle", msg="", f=None)


# ---------------------------------------------------------------- people
def people(v: dict) -> dict:
    d = ixdir(v)
    faces = CTX["load_json"](d / "faces.json", None)
    names = CTX["load_json"](d / "people.json", {})
    if faces is None:
        return {"indexed": False, "people": []}
    out = []
    lag = 0 if faces.get("exact") else OLD_LAG
    for p in faces["people"]:
        nm = names.get(p["id"]) or {}
        p = {**p, "first": p["first"] + lag, "ranges": [[round(a + lag, 2), round(b + lag, 2)] for a, b in p["ranges"]]}
        out.append({k: p[k] for k in ("id", "n", "seconds", "first", "ranges")} |
                   {"name": nm.get("name", ""), "character": nm.get("character", ""), "auto": nm.get("auto", False)})
    return {"indexed": True, "people": out, "n_faces": faces.get("n_faces", 0)}


def set_name(v: dict, pid: str, name: str) -> None:
    p = ixdir(v) / "people.json"
    names = CTX["load_json"](p, {})
    name = name.strip()
    if name:
        names[pid] = {"name": name, "auto": False}
    else:
        names.pop(pid, None)
    CTX["save_json"](p, names)


def names_for(v: dict) -> dict:
    """pid → "Name (Character)" for searching."""
    out = {}
    for pid, nm in CTX["load_json"](ixdir(v) / "people.json", {}).items():
        out[pid] = " ".join(x for x in (nm.get("name"), nm.get("character")) if x)
    return out


def match_people(v: dict, wait: bool = True) -> bool:
    """After faces are found and TMDB knows the cast: put cast names on the faces that match a headshot.
    Returns whether there was anything to match."""
    d = ixdir(v)
    tm = CTX["load_json"](d / "tmdb.json", None)
    if not tm or not (d / "faces.json").exists():
        return False
    cast = [{"name": c["name"], "character": c.get("character", ""), "img": str(d / c["img"])}
            for c in tm.get("cast", []) if c.get("img") and (d / c["img"]).exists()]
    if not cast:
        return False
    if not wait:
        threading.Thread(target=match_people, args=(v,), daemon=True).start()
        v.setdefault("ix", {}).update(state="running", step="match", msg="Matching faces to the cast…", f=None)
        return True
    ix = v.setdefault("ix", {})
    ix.update(state="running", step="match", msg="Matching faces to the cast…", f=None)
    r = W.request({"cmd": "match_cast", "cache": v["cache"], "cast": cast})
    names = CTX["load_json"](d / "people.json", {})
    if not r.get("error"):                                   # start clean: drop guesses from an earlier match
        names = {k: n for k, n in names.items() if not n.get("auto")}
    for m in r.get("matches", []):
        if names.get(m["pid"], {}).get("auto", True):        # never overwrite a name you typed
            names[m["pid"]] = {"name": m["name"], "character": m["character"], "auto": True, "score": m["score"]}
    CTX["save_json"](d / "people.json", names)
    if ix.get("step") == "match":                            # (unless a new index run has started meanwhile)
        ix.update(state="done", msg="", f=None)
    return True


# ---------------------------------------------------------------- TMDB
TMDB = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"
JUNK = re.compile(r"\b(2160p|1080p|720p|480p|4k|uhd|bluray|blu ray|brrip|bdrip|web ?dl|webrip|web|hdtv|dvdrip|dvd|"
                  r"x264|x265|h264|h265|hevc|aac|ac3|dts|remux|multi|proper|repack|extended|unrated|hdr|10bit)\b", re.I)


def tmdb_key() -> str:
    return (CTX["SETTINGS"].get("tmdb_key") or "").strip()


def tmdb_get(path: str, **q) -> dict:
    key = tmdb_key()
    if not key:
        raise RuntimeError("Add a TMDB key in Settings first")
    headers = {"accept": "application/json"}
    if key.startswith("eyJ"):                          # API Read Access Token (v4)
        headers["Authorization"] = f"Bearer {key}"
    else:                                              # API Key (v3)
        q["api_key"] = key
    req = urllib.request.Request(f"{TMDB}{path}?{urllib.parse.urlencode(q)}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError("TMDB didn't accept the key — check it in Settings" if e.code == 401 else
                           "TMDB is busy — try again in a moment" if e.code == 429 else f"TMDB answered with an error ({e.code})") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("Couldn't reach TMDB — check the internet connection") from None


def parse_name(name: str) -> dict:
    """'Aladdin.1992.MULTi.1080p…' → title Aladdin, year 1992; 'She-Ra.Princess of Power.S01E03' → TV, s1 e3."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", name)
    s = re.sub(r"[._]+", " ", stem)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    tv = re.search(r"\bS(\d{1,2})\s?E(\d{1,3})\b", s, re.I) or re.search(r"\b(\d{1,2})x(\d{2})\b", s)
    # the year is the last one that could be: "Blade Runner 2049 2017", "2001 A Space Odyssey 1968", "1917 2019"
    this_year = time.localtime().tm_year
    yrs = [m for m in re.finditer(r"(?<![^\s(])(19\d\d|20\d\d)(?=[)\s]|$)", s) if m.start() > 0 and 1900 <= int(m.group(1)) <= this_year + 1]
    yr = yrs[-1] if yrs else None
    cut = tv or yr or JUNK.search(s)
    if tv and yr and yr.start() < tv.start():
        cut = yr
    title = s[:cut.start()] if cut else s
    if not tv and not yr:          # a loose clip: drop its number or size from the end
        title = re.sub(r"(\s+(\d+|\d+mb|-\d+(-\d+)*))+\s*$", "", " " + title.strip(), flags=re.I)
    title = re.sub(r"[\s(\-]+$", "", title).strip()
    return {"title": title, "year": int(yr.group(1)) if yr else None,
            "season": int(tv.group(1)) if tv else None, "episode": int(tv.group(2)) if tv else None}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def tmdb_candidates(q: str, year: int | None = None, kind: str | None = None) -> list:
    out = []
    kinds = [kind] if kind else ["movie", "tv"]
    for k in kinds:
        params = {"query": q, "include_adult": "false"}
        if year and k == "movie":
            params["year"] = year
        if year and k == "tv":
            params["first_air_date_year"] = year
        for r in tmdb_get(f"/search/{k}", **params).get("results", [])[:10]:
            title = r.get("title") or r.get("name")
            date = r.get("release_date") or r.get("first_air_date") or ""
            out.append({"kind": k, "id": r["id"], "title": title, "year": int(date[:4]) if date[:4].isdigit() else None,
                        "votes": r.get("vote_count", 0), "poster": f"{IMG}w92{r['poster_path']}" if r.get("poster_path") else None,
                        "overview": (r.get("overview") or "")[:220]})
    return out


def best(cands: list, p: dict) -> dict | None:
    def score(c):
        s = math.log1p(c["votes"])
        if _norm(c["title"]) == _norm(p["title"]):
            s += 6
        elif _norm(p["title"]) in _norm(c["title"]) or _norm(c["title"]) in _norm(p["title"]):
            s += 3
        if p["year"] and c["year"]:
            s += 4 if c["year"] == p["year"] else (2 if abs(c["year"] - p["year"]) == 1 else -2)
        if p["season"] and c["kind"] == "tv":
            s += 4
        return s
    if not cands:
        return None
    c = max(cands, key=score)
    exact = _norm(c["title"]) == _norm(p["title"])
    close = _norm(p["title"]) in _norm(c["title"]) or _norm(c["title"]) in _norm(p["title"])
    year_ok = bool(p["year"] and c["year"] and abs(c["year"] - p["year"]) <= 1)
    # only trust it on its own when the title matches exactly, or nearly and the year agrees
    return c if (exact and (year_ok or not p["year"] or p["season"])) or (close and year_ok) else None


def identify(v: dict, finish: bool = False) -> None:
    """Find this video on TMDB from its file name, then save the film's details and cast."""
    ix = v.setdefault("ix", {})
    try:
        p = parse_name(v["name"])
        cands = tmdb_candidates(p["title"], p["year"], "tv" if p["season"] else None)
        if not cands and p["year"]:
            cands = tmdb_candidates(p["title"], None, "tv" if p["season"] else None)
        if not cands and p["season"]:
            cands = tmdb_candidates(p["title"])
        c = best(cands, p)
        if not c:
            ix["tmdb_msg"] = f"Couldn't find “{p['title']}” on TMDB — use Film info → Find on TMDB"
            CTX["save_json"](ixdir(v) / "tmdb_miss.json", {"query": p})
        else:
            fetch(v, c["kind"], c["id"], p.get("season"), p.get("episode"))
    except Exception as e:
        traceback.print_exc()
        ix["tmdb_msg"] = f"TMDB: {e}"
    if finish and ix.get("state") in ("queued", "running"):
        ix.update(state="done", msg="", f=None)


def fetch(v: dict, kind: str, tid: int, season: int | None = None, episode: int | None = None) -> dict:
    d = ixdir(v)
    old = CTX["load_json"](d / "tmdb.json", None) or {}
    if (old.get("kind"), old.get("id"), bool(old)) != (kind, tid, True):     # another film: its poster and cast photos go
        shutil.rmtree(d / "tmdb", ignore_errors=True)
    (d / "tmdb").mkdir(parents=True, exist_ok=True)
    if kind == "movie":
        m = tmdb_get(f"/movie/{tid}", append_to_response="credits,keywords")
        cast = [{"name": c["name"], "character": c.get("character", ""), "profile": c.get("profile_path")}
                for c in m.get("credits", {}).get("cast", [])]
        crew = [c["name"] for c in m.get("credits", {}).get("crew", []) if c.get("job") == "Director"]
        info = {"kind": "movie", "id": tid, "title": m.get("title"), "year": int((m.get("release_date") or "0")[:4] or 0) or None,
                "overview": m.get("overview", ""), "genres": [g["name"] for g in m.get("genres", [])],
                "keywords": [k["name"] for k in m.get("keywords", {}).get("keywords", [])], "director": crew,
                "runtime": m.get("runtime"), "poster_path": m.get("poster_path"),
                "url": f"https://www.themoviedb.org/movie/{tid}"}
    else:
        m = tmdb_get(f"/tv/{tid}", append_to_response="aggregate_credits,keywords")
        cast = [{"name": c["name"], "character": ", ".join(r.get("character", "") for r in c.get("roles", [])[:2]),
                 "profile": c.get("profile_path")} for c in m.get("aggregate_credits", {}).get("cast", [])]
        info = {"kind": "tv", "id": tid, "title": m.get("name"), "year": int((m.get("first_air_date") or "0")[:4] or 0) or None,
                "overview": m.get("overview", ""), "genres": [g["name"] for g in m.get("genres", [])],
                "keywords": [k["name"] for k in m.get("keywords", {}).get("results", [])],
                "director": [c["name"] for c in m.get("created_by", [])], "poster_path": m.get("poster_path"),
                "url": f"https://www.themoviedb.org/tv/{tid}"}
        if season and episode:
            try:
                e = tmdb_get(f"/tv/{tid}/season/{season}/episode/{episode}", append_to_response="credits")
                info["episode"] = {"season": season, "episode": episode, "name": e.get("name"), "overview": e.get("overview", ""),
                                   "label": f"S{season:02d}E{episode:02d} · {e.get('name', '')}"}
                guests = [{"name": c["name"], "character": c.get("character", ""), "profile": c.get("profile_path")}
                          for c in e.get("guest_stars", [])]
                cast = guests + [c for c in cast if c["name"] not in {g["name"] for g in guests}]
                info["url"] += f"/season/{season}/episode/{episode}"
            except Exception:
                pass
    # pictures: poster + up to 24 cast headshots (used to recognise faces)
    if info.get("poster_path"):
        if _download(f"{IMG}w342{info['poster_path']}", d / "tmdb" / "poster.jpg"):
            info["poster"] = "tmdb/poster.jpg"
    out_cast = []
    for i, c in enumerate(cast[:40]):
        row = {"name": c["name"], "character": c["character"]}
        if c.get("profile") and i < 24:
            f = d / "tmdb" / f"cast{i:02d}.jpg"
            if _download(f"{IMG}w185{c['profile']}", f):
                row["img"] = f"tmdb/cast{i:02d}.jpg"
        out_cast.append(row)
    info["cast"] = out_cast
    info["fetched"] = time.time()
    CTX["save_json"](d / "tmdb.json", info)
    (d / "tmdb_miss.json").unlink(missing_ok=True)
    v.setdefault("ix", {}).pop("tmdb_msg", None)
    if (d / "faces.json").exists() and not (v.get("ix") or {}).get("tmdb_after_faces"):
        threading.Thread(target=match_people, args=(v,), daemon=True).start()
    return info


def _download(url: str, out: Path) -> bool:
    if out.exists():
        return True
    try:
        tmp = out.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=20) as r, open(tmp, "wb") as fh:
            shutil.copyfileobj(r, fh)
        tmp.replace(out)
        return True
    except Exception:
        return False


def film_info(v: dict) -> dict:
    d = ixdir(v)
    tm = CTX["load_json"](d / "tmdb.json", None)
    miss = CTX["load_json"](d / "tmdb_miss.json", None)
    guess = parse_name(v["name"])
    return {"has_key": bool(tmdb_key()), "info": tm, "guess": guess, "missed": bool(miss),
            "msg": (v.get("ix") or {}).get("tmdb_msg", "")}


def forget_film(v: dict) -> None:
    d = ixdir(v)
    (d / "tmdb.json").unlink(missing_ok=True)
    shutil.rmtree(d / "tmdb", ignore_errors=True)
    names = CTX["load_json"](d / "people.json", {})
    CTX["save_json"](d / "people.json", {k: n for k, n in names.items() if not n.get("auto")})


# ---------------------------------------------------------------- keywords
STOP = set("""a about above after again against all almost also am an and any are aren't as at away back be because been before
being below between both but by can can't cannot come could couldn't did didn't do does doesn't doing don't done down during each
even ever every few for from further get gets getting give go goes going gone good got gotta gonna had hadn't has hasn't have
haven't having he he'd he'll he's her here here's hers herself hey hi him himself his how how's i i'd i'll i'm i've if in into is
isn't it it's its itself just know let let's like look make many may maybe me might more most much must mustn't my myself need
never no nor not nothing now of off oh ok okay on once one only or other ought our ours ourselves out over own please put quite
rather really right said same say says see seem shall shan't she she'd she'll she's should shouldn't so some something still such
sure take tell than thank thanks that that's the their theirs them themselves then there there's these they they'd they'll
they're they've thing things think this those though through to too two under until up upon us very want wanna was wasn't way we
we'd we'll we're we've well were weren't what what's when when's where where's whether which while who who's whom why why's will
with without won't would wouldn't yeah yes yet you you'd you'll you're you've your yours yourself yourselves time come came
going gonna mean means okay alright uh um hmm mr mrs miss sir ma'am find found left heard told used ready around
anything everything someone anyone nobody everyone nothing here's there's tonight today tomorrow""".split())


def said_words(v: dict, n: int = 14) -> list:
    """Words the film says a lot that aren't everyday filler: names and places rank first."""
    sp = CTX["load_json"](ixdir(v) / "speech.json", None)
    if not sp:
        return []
    counts, caps, mid, first = {}, {}, {}, {}
    for s in sp["segments"]:
        for i, w in enumerate(s["words"]):
            raw = re.sub(r"[^\w'’-]", "", w["w"]).strip("'’-")
            low = raw.lower().replace("’", "'")
            if len(low) < 4 or low in STOP or low.isdigit():
                continue
            counts[low] = counts.get(low, 0) + 1
            first.setdefault(low, w["s"])
            if i > 0:                                       # judge names only mid-sentence, where capitals mean something
                mid[low] = mid.get(low, 0) + 1
                if raw[:1].isupper():
                    caps[low] = caps.get(low, 0) + 1
    is_name = lambda k: mid.get(k, 0) >= 1 and caps.get(k, 0) >= mid[k] * 0.6
    english = (sp.get("language") or "en") == "en"          # the filler list is English: elsewhere only names are safe
    ranked = sorted(counts, key=lambda k: -(counts[k] * (2.5 if is_name(k) else 1)))
    out = []
    for k in ranked:
        if counts[k] < 3:
            continue
        name = is_name(k)
        if not name and not english:
            continue
        out.append({"term": k.capitalize() if name else k, "n": counts[k], "name": name, "t": first[k]})
        if len(out) >= n:
            break
    return out


def keywords(v: dict) -> dict:
    d = ixdir(v)
    kw = CTX["load_json"](d / "keywords.json", {})
    hidden = set(x.lower() for x in kw.get("hidden", []))
    tm = CTX["load_json"](d / "tmdb.json", None) or {}
    visual = []
    if (d / "looks.npz").exists():
        r = W.request({"cmd": "themes", "cache": v["cache"]}, timeout=300)
        visual = r.get("visual", [])
    keep = lambda items, key: [x for x in items if x[key].lower() not in hidden]
    return {"tmdb": [x for x in tm.get("genres", []) + tm.get("keywords", []) if x.lower() not in hidden],
            "visual": keep(visual, "term"), "said": keep(said_words(v), "term"),
            "custom": kw.get("custom", []), "hidden": sorted(hidden),
            "has": {"tmdb": bool(tm), "looks": (d / "looks.npz").exists(), "speech": (d / "speech.json").exists()}}


def save_keywords(v: dict, custom: list | None = None, hide: str | None = None, unhide_all: bool = False) -> dict:
    p = ixdir(v) / "keywords.json"
    kw = CTX["load_json"](p, {})
    if custom is not None:
        seen, clean = set(), []
        for c in [x for item in custom for x in str(item).split(",")]:
            c = re.sub(r"\s+", " ", str(c)).strip()[:60]
            if c and c.lower() not in seen:
                seen.add(c.lower()); clean.append(c)
        kw["custom"] = clean
    if hide:
        kw["hidden"] = sorted(set(kw.get("hidden", [])) | {hide.lower()})
    if unhide_all:
        kw["hidden"] = []
    p.parent.mkdir(parents=True, exist_ok=True)
    CTX["save_json"](p, kw)
    return kw


def film_terms(cache: str) -> list:
    """Everything a film can be found by in "All videos": TMDB details, your keywords, saved themes and dialogue words."""
    d = Path(cache) / "index"
    tm = CTX["load_json"](d / "tmdb.json", None) or {}
    kw = CTX["load_json"](d / "keywords.json", {})
    th = CTX["load_json"](d / "themes.json", {})
    fields = [(tm.get("title") or "", "title"), (str(tm.get("year") or ""), "year")]
    fields += [(x, "genre") for x in tm.get("genres", [])] + [(x, "keyword") for x in tm.get("keywords", [])]
    fields += [(x, "director") for x in tm.get("director", [])]
    fields += [(c["name"], "cast") for c in tm.get("cast", [])[:15]] + [(c.get("character", ""), "character") for c in tm.get("cast", [])[:15]]
    fields += [(x, "your keyword") for x in kw.get("custom", [])]
    fields += [(x["term"], "on screen") for x in th.get("visual", [])]
    return [(f, why) for f, why in fields if f]


# ---------------------------------------------------------------- search
def items_for(scope: str, vid: str | None) -> list:
    vids = list(CTX["VIDEOS"].values()) if scope == "all" else [CTX["VIDEOS"][vid]] if vid in CTX["VIDEOS"] else []
    out = []
    for v in vids:
        h = have(v)
        if h["looks"] or h["speech"] or h["faces"] or h["tmdb"] or (ixdir(v) / "keywords.json").exists():
            out.append({"id": v["id"], "cache": v["cache"], "names": names_for(v), "has": h})
    return out


def search(q: str, scope: str, vid: str | None, kinds: list | None) -> dict:
    items = items_for(scope, vid)
    if not items:
        return {"results": [], "note": "not-indexed"}
    kinds = kinds or ["looks", "speech", "people"]
    if not any(it["has"]["looks"] for it in items):
        kinds = [k for k in kinds if k != "looks"]
    r = W.request({"cmd": "search", "q": q, "items": [{k: it[k] for k in ("id", "cache", "names")} for it in items],
                   "kinds": kinds, "limit": 60}) if kinds else {"results": []}
    res = r.get("results", [])
    if scope == "all" and q.strip():                # whole films by title, genre, keyword, cast or director
        ql = q.lower().strip()
        starts = re.compile(r"(?<!\w)" + re.escape(ql))        # from the start of a word: "car" isn't "Oscar"
        for it in items:
            terms = film_terms(it["cache"])
            hit = next(((f, why) for f, why in terms if starts.search(f.lower())), None)
            if hit:
                tm = CTX["load_json"](Path(it["cache"]) / "index" / "tmdb.json", None) or {}
                v = CTX["VIDEOS"].get(it["id"])
                title = f"{tm['title']} ({tm.get('year')})" if tm.get("title") else (v["name"] if v else "")
                res.append({"vid": it["id"], "kind": "film", "t": 0, "t0": 0, "t1": 0, "score": 2.0,
                            "text": title, "match": f"{hit[1]}: {hit[0]}"})
    for x in res:
        v = CTX["VIDEOS"].get(x["vid"])
        x["vname"] = v["name"] if v else ""
    return {"results": res, "error": r.get("error")}


def similar(v: dict, t: float, scope: str) -> dict:
    items = [it for it in items_for(scope, v["id"]) if it["has"]["looks"]]
    if not items:
        return {"results": [], "note": "not-indexed"}
    r = W.request({"cmd": "similar", "vid": v["id"], "t": t, "play": v["play"],
                   "items": [{k: it[k] for k in ("id", "cache")} for it in items], "limit": 40})
    for x in r.get("results", []):
        vv = CTX["VIDEOS"].get(x["vid"])
        x["vname"] = vv["name"] if vv else ""
    return {"results": r.get("results", []), "error": r.get("error")}


def warm() -> None:
    try:
        W.send({"cmd": "warm"})
    except Exception:
        pass
