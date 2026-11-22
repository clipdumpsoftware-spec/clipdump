"""Scans a folder, analyses every media file, and groups clips into shoots."""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import autotag, geocode, logprofiles, metadata, preview, scenes, speech, thumbs
from .errors import missing_drive, plain_error
from .paths import app_support_dir, thumbs_dir

CACHE_VERSION = 8  # bumped: speech.analyse() records crowd-vs-talker measurements (speech.FEATURE_KEYS)
# Colour-profile rule changes do NOT bump this (that would redo speech, thumbnails and tags for
# every clip). They bump logprofiles.RULES_VERSION instead: see _recheck_profile().
_CACHE_FILE = app_support_dir() / "analysis_cache.json"
SKIP_DIRS = {".Trashes", ".Spotlight-V100", ".fseventsd", ".TemporaryItems", ".clipdump", ".clipsort", "$RECYCLE.BIN",
             "System Volume Information", "CACHE", "Proxy", "Proxies", "Optimized Media", "CacheClip"}
MISFIRE_SECONDS = 2.0

# ----------------------------------------------------------------------------- time left
# The scan screen shows "Step 2 of 5" and roughly how long until you can start reviewing.
#
# How the estimate works, in plain English:
# 1. Before a step starts, clipdump only has these rough guesses: seconds of work per file for
#    each step. They were measured on an M4 Mac scanning 4K LUMIX footage from a Samsung T7.
# 2. Once a step has done at least ETA_MIN_ITEMS files and run for ETA_MIN_SECONDS, it measures
#    the real speed. The time left in this step = time per file so far x files left. (While
#    analysing clips, it also works it out by size, because a 2 GB clip takes longer than a
#    20 MB one, and uses the average of the two.)
# 3. For the steps that decode video (analysing, filmstrips, tags), the measured speed is
#    compared with the guess: "this Mac and footage are 1.8x slower than the guess", and the
#    video steps still to come use their guess x 1.8. Reading metadata is a different kind of
#    work (ExifTool reading file headers), so its speed says nothing about the video steps.
# 4. The number shown doesn't leap to each new answer: it drifts towards it over a few seconds
#    (ETA_SETTLE_SECONDS), so it doesn't jump about. Between updates it simply counts down.
# Cached files skip most steps, so they count as no work.
STEP_GUESS_SECONDS = {
    "Reading metadata": 0.3,          # per file read by ExifTool (videos are read twice)
    "Analysing clips": 2.0,           # per new file: MediaInfo, speech, thumbnail
    "Building filmstrips": 2.2,       # per video without a filmstrip yet
    "Suggesting content tags": 1.5,   # per video not yet tagged (only when auto-tagging is on; not measured yet)
}
VIDEO_STEPS = {"Analysing clips", "Building filmstrips", "Suggesting content tags"}
ETA_MIN_ITEMS = 3        # files done in a step before its speed is trusted
ETA_MIN_SECONDS = 4.0    # ... and seconds spent on it
ETA_SETTLE_SECONDS = 3.0  # the shown estimate catches up with a new measurement over about this long


class TimeLeft:
    """Keeps a calm estimate of how long the rest of the scan will take, in seconds."""

    def __init__(self):
        self.later: list[tuple[str, int]] = []  # (step, files of work) for steps after this one
        self.speed: float | None = None         # measured / guessed time; None until measured
        self.step = ""
        self.started = 0.0
        self.items = self.done = 0
        self.bytes_total = self.bytes_done = 0
        self.shown: float | None = None         # the estimate on screen, in seconds
        self.shown_at = 0.0

    def start(self, step: str, items: int, later: list[tuple[str, int]], total_bytes: int = 0) -> None:
        """A new step begins with this many files of work; `later` lists the steps still to come."""
        self.step, self.items, self.later = step, items, later
        self.started, self.done = time.monotonic(), 0
        self.bytes_total, self.bytes_done = total_bytes, 0
        self._update()

    def advance(self, items: int = 1, nbytes: int = 0) -> None:
        self.done += items
        self.bytes_done += nbytes
        self._update()

    def _guess(self, step: str, items: int) -> float:
        speed = (self.speed or 1.0) if step in VIDEO_STEPS else 1.0
        return STEP_GUESS_SECONDS.get(step, 0.0) * items * speed

    def _update(self) -> None:
        now = time.monotonic()
        elapsed = now - self.started
        left_in_step = None
        if self.done >= ETA_MIN_ITEMS and elapsed >= ETA_MIN_SECONDS:
            per_file = elapsed / self.done
            left_in_step = per_file * (self.items - self.done)
            if self.bytes_total and self.bytes_done:
                by_size = elapsed / self.bytes_done * (self.bytes_total - self.bytes_done)
                left_in_step = (left_in_step + by_size) / 2
            guess = STEP_GUESS_SECONDS.get(self.step)
            if guess and self.step in VIDEO_STEPS:  # how this Mac compares, within sensible limits
                self.speed = min(5.0, max(0.2, per_file / guess))
        elif self.speed is not None or self.shown is not None:
            # Not enough of this step done yet, but there's already an estimate: use the guess
            # for this step (scaled if an earlier video step measured the speed).
            left_in_step = self._guess(self.step, self.items - self.done)
        if left_in_step is None:
            return  # still working it out
        raw = left_in_step + sum(self._guess(step, n) for step, n in self.later)
        current = self.seconds_left()
        if current is None:
            self.shown = raw
        else:
            # The longer since the last update, the further it moves (all the way after ~3x settle time).
            weight = 1 - math.exp(-(now - self.shown_at) / ETA_SETTLE_SECONDS)
            self.shown = current + weight * (raw - current)
        self.shown_at = now

    def seconds_left(self) -> float | None:
        """The estimate, counting down between updates. None while there isn't enough data."""
        if self.shown is None:
            return None
        return max(0.0, self.shown - (time.monotonic() - self.shown_at))


def _needs_tags(entry: dict, scene_ready: bool) -> bool:
    """Does this clip still need auto-tagging work? (People check outdated, or a scene model
    is downloaded that hasn't looked at it yet.)"""
    people_outdated = (entry.get("autotag") or {}).get("version") != autotag.ANALYSIS_VERSION
    scene_missing = scene_ready and (entry.get("scene") or {}).get("model") != scenes.MODEL_ID
    return people_outdated or scene_missing


def _recheck_profile(entry: dict) -> bool:
    """Re-run the colour-profile rules on a cached clip from its saved evidence (no file access).
    Returns False when the clip has no saved evidence, so its metadata has to be read again."""
    evidence = entry.get("profile_evidence")
    if not evidence:
        return False
    entry["profile"], entry["profile_source"] = logprofiles.detect_from_evidence(evidence)
    entry["profile_rules"] = logprofiles.RULES_VERSION
    return True


def _decide_roll(clip: dict) -> None:
    """Set roll_auto, roll_confidence and roll_needs_check from the clip's saved speech measurements.

    It reads no file, so cached clips are re-decided on every scan: changing the thresholds in
    speech.py takes effect without re-analysing (the same idea as content tags in autotag.decide)."""
    measured = clip.get("speech") or {}
    clip["roll_auto"], clip["roll_confidence"], clip["roll_needs_check"] = speech.classify_roll(clip["media_type"], measured)
    # Why a clip full of "speech" is B-Roll anyway, for the inspector's quiet note (not a warning)
    clip["roll_note"] = "ambient" if clip["media_type"] == "video" and speech.is_clear_ambient(measured) else ""


def _load_cache() -> dict:
    try:
        data = json.loads(_CACHE_FILE.read_text())
        if data.get("_v") == CACHE_VERSION:
            return data
    except Exception:
        pass
    return {"_v": CACHE_VERSION}


def _save_cache(cache: dict) -> None:
    try:
        tmp = _CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache))
        os.replace(tmp, _CACHE_FILE)
    except OSError:
        pass


def discover(source: Path, exclude: list[Path] | None = None, progress=None) -> list[Path]:
    """Every media file under source. progress (optional) is called as progress(found_so_far)
    every 25 files and per folder; if it returns False, the search stops (used for Cancel)."""
    exclude = [p.resolve() for p in (exclude or []) if p]
    found: list[Path] = []
    for root, dirs, files in os.walk(source):
        if progress and progress(len(found)) is False:
            return found
        rp = Path(root).resolve()
        if any(rp == e or e in rp.parents for e in exclude):
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(files):
            if f.startswith("."):  # includes macOS '._' AppleDouble files on exFAT drives
                continue
            p = Path(root) / f
            if not p.is_file():  # a broken alias/symlink, e.g. to a card that's no longer plugged in
                continue
            if metadata.media_type_for(p):
                found.append(p)
                if progress and len(found) % 25 == 0 and progress(len(found)) is False:
                    return found
    return found


def _quick_hash(path: str, size: int) -> str:
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    chunk = 1024 * 1024
    with open(path, "rb") as fh:
        h.update(fh.read(chunk))
        if size > chunk * 2:
            fh.seek(size // 2)
            h.update(fh.read(chunk))
            fh.seek(-chunk, os.SEEK_END)
            h.update(fh.read(chunk))
    return h.hexdigest()


class Scanner:
    def __init__(self):
        self.lock = threading.Lock()
        self.progress = self._fresh_progress("idle")
        self.time_left = TimeLeft()
        self._started = 0.0
        self.clips: list[dict] = []
        self.sessions: list[dict] = []
        self.dropped_titles: list[str] = []  # shoot titles the last regroup had nowhere to put
        self.source: str | None = None
        self._cancel = False

    # ------------------------------------------------------------------ progress
    @staticmethod
    def _fresh_progress(state: str) -> dict:
        # step/steps: "Step 2 of 5". quick: everything is cached, so no time estimate is needed.
        return {"state": state, "phase": "", "done": 0, "total": 0, "current": "", "message": "",
                "step": 0, "steps": 0, "quick": False}

    def reset_progress(self) -> None:
        """Start the progress (and time estimate) from scratch for a new scan."""
        with self.lock:
            self.progress = self._fresh_progress("scanning")
            self.progress["phase"] = "Starting"
        self.time_left = TimeLeft()
        self._started = time.monotonic()

    def _set(self, **kw):
        with self.lock:
            self.progress.update(kw)

    def snapshot(self) -> dict:
        """What the scan screen shows: progress plus time left and time elapsed (seconds)."""
        with self.lock:
            p = dict(self.progress)
        scanning = p["state"] == "scanning"
        p["eta"] = self.time_left.seconds_left() if scanning and not p.get("quick") else None
        p["elapsed"] = time.monotonic() - self._started if scanning and self._started else None
        return p

    def _cancelled(self) -> bool:
        """True (and the screen says so) if Cancel was pressed."""
        if self._cancel:
            self._set(state="cancelled", phase="Cancelled")
        return self._cancel

    def cancel(self):
        self._cancel = True

    # ------------------------------------------------------------------ scanning
    def scan(self, source: str, settings: dict, exclude: list[str] | None = None) -> None:
        self._cancel = False
        self.source = source
        if self.progress.get("phase") != "Starting":  # the server normally resets it already
            self.reset_progress()
        try:
            self._scan(Path(source), settings, [Path(e) for e in (exclude or []) if e])
        except Exception as e:  # never leave the UI spinning
            self._set(state="error", message=plain_error(e))
            raise

    def _scan(self, source: Path, settings: dict, exclude: list[Path]) -> None:
        tagging = bool(settings.get("autotag") and autotag.available())
        steps = ["Finding media", "Reading metadata", "Analysing clips", "Building filmstrips"]
        steps += ["Suggesting content tags"] if tagging else []
        steps += ["Finishing up"]  # duplicates and shoots: quick

        def step(phase: str, total: int, done: int = 0, label: str | None = None):
            self._set(phase=phase, step=steps.index(label or phase) + 1, steps=len(steps),
                      done=done, total=total, current="")

        # 1. Finding media: no estimate, just a live count of what's been found.
        step("Finding media", 0)
        self._set(current=str(source))

        def found_so_far(n: int) -> bool:
            self._set(done=n)
            return not self._cancel

        files = discover(source, exclude, found_so_far)
        if self._cancelled():
            return
        if not files:
            self.clips, self.sessions = [], []
            self._set(state="done", phase="Done", message="No video, photo or audio files found in that folder.")
            return

        # 2. Which files need work? Anything in the analysis cache is skipped.
        cache = _load_cache()
        todo: list[Path] = []
        reread: list[Path] = []  # cached clips whose colour profile needs re-checking from the file
        results: dict[str, dict] = {}
        sizes: dict[Path, int] = {}
        strips_needed = tags_needed = 0
        scene_ready = scenes.is_ready()
        gone: set[Path] = set()  # found a moment ago, but deleted, moved or unplugged since
        for p in files:
            try:
                st = p.stat()
            except OSError:
                gone.add(p)
                continue
            key = thumbs.thumb_key(str(p), st.st_size, st.st_mtime)
            is_video = metadata.media_type_for(p) == "video"
            if is_video and not (thumbs_dir() / preview.strip_name(key)).exists():
                strips_needed += 1
            if key in cache:
                results[key] = cache[key]
                if tagging and is_video and _needs_tags(cache[key], scene_ready):
                    tags_needed += 1
                if is_video and cache[key].get("profile_rules") != logprofiles.RULES_VERSION:
                    if not _recheck_profile(cache[key]):
                        reread.append(p)  # scanned before evidence was saved: read its metadata again
            else:
                todo.append(p)
                sizes[p] = st.st_size
                tags_needed += tagging and is_video
        if gone:
            files = [p for p in files if p not in gone]
        videos_todo = sum(metadata.media_type_for(p) == "video" for p in todo)
        # How many files each step will actually have to work on (cached ones need nothing).
        planned = {"Reading metadata": len(todo) + videos_todo + 2 * len(reread), "Analysing clips": len(todo),
                   "Building filmstrips": strips_needed, "Suggesting content tags": tags_needed}
        self._work = planned  # kept for tests: how much work each step was expected to have
        if not any(planned.values()):
            self._set(quick=True)  # everything's cached: the screen just says it'll be quick

        def later(after: str) -> list[tuple[str, int]]:
            names = [s for s in steps if s in planned]
            return [(n, planned[n]) for n in names[names.index(after) + 1:]]

        # 3. Reading metadata (ExifTool), with progress after every 40 files.
        step("Reading metadata", planned["Reading metadata"])
        self.time_left.start("Reading metadata", planned["Reading metadata"], later("Reading metadata"))

        def metadata_progress(done: int, total: int) -> bool:
            self.time_left.advance(done - self.progress["done"])
            self._set(done=done, total=total)
            return not self._cancel

        exif = metadata.exiftool_batch(todo + reread, metadata_progress) if todo or reread else {}
        if self._cancelled():
            return
        # Clips already analysed but scanned with older colour-profile rules: only their profile
        # is worked out again. Speech, thumbnails and content tags are kept as they are.
        for p in reread:
            try:
                fresh = metadata.probe(p, exif.get(os.path.normpath(str(p))))
            except Exception:
                continue  # unreadable now: keep what we had, and try again next scan
            entry = results[thumbs.thumb_key(str(p), fresh["size"], fresh["mtime"])]
            for k in ("matrix", "profile", "profile_source", "profile_evidence", "profile_rules"):
                entry[k] = fresh.get(k)
        if reread:
            _save_cache(cache)
        done = len(results)
        # The ring counts every file (cached ones are already done); the estimate counts new work.
        step("Analysing clips", len(files), done=done)
        self.time_left.start("Analysing clips", len(todo), later("Analysing clips"), total_bytes=sum(sizes.values()))

        def work(p: Path) -> dict:
            info = metadata.probe(p, exif.get(os.path.normpath(str(p))))
            key = thumbs.thumb_key(info["path"], info["size"], info["mtime"])
            info["id"] = key
            if info["media_type"] in ("video", "audio"):
                info["speech"] = speech.analyse(info["path"], info["duration"], info["has_audio"])
            else:
                info["speech"] = {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}
            _decide_roll(info)
            info["thumb"] = thumbs.make_thumb(info["path"], key, info["media_type"], info["duration"])
            return info

        workers = max(2, min(6, (os.cpu_count() or 4) - 1))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(work, p): p for p in todo}
            for fut in as_completed(futures):
                if self._cancelled():
                    pool.shutdown(cancel_futures=True)
                    return
                p = futures[fut]
                self.time_left.advance(1, sizes.get(p, 0))
                try:
                    info = fut.result()
                    results[info["id"]] = info
                    cache[info["id"]] = info
                except Exception as e:  # unreadable/corrupt file: keep going
                    st = p.stat()
                    key = thumbs.thumb_key(str(p), st.st_size, st.st_mtime)
                    results[key] = self._broken(p, key, str(e))
                done += 1
                self._set(done=done, current=p.name)
                if done % 25 == 0:
                    _save_cache(cache)
        _save_cache(cache)

        clips = sorted(results.values(), key=lambda c: (c["created"], c["name"]))
        clips = [dict(c) for c in clips]
        for c in clips:  # cached clips too: the roll rule may have changed since they were analysed
            if not c.get("error"):
                _decide_roll(c)
        # Rescanning keeps your exclusions: a clip excluded in the last scan stays excluded when it's
        # found again. The id comes from the file's path, size and date, so it's the same file.
        # (Only kept in memory, for as long as clipdump is open.)
        was_excluded = {c["id"] for c in self.clips if c.get("excluded")}
        for c in clips:
            c.setdefault("roll_override", None)
            c.setdefault("profile_override", None)
            c.setdefault("tag_override", None)
            c["excluded"] = c["id"] in was_excluded
            c["misfire"] = c["media_type"] == "video" and (c.get("duration") or 0) < MISFIRE_SECONDS
            c["duplicate_of"] = None

        self.time_left.start("Building filmstrips", planned["Building filmstrips"], later("Building filmstrips"))
        step("Building filmstrips", 0)
        if not self._build_filmstrips(clips, workers):
            return

        if tagging:
            self.time_left.start("Suggesting content tags", planned["Suggesting content tags"], [])
            step("Suggesting content tags", 0)
            if not self._suggest_tags(clips, cache, workers):
                return
            _save_cache(cache)

        if self._cancelled():
            return
        step("Checking for duplicates", 0, label="Finishing up")
        self._find_duplicates(clips)

        if self._cancelled():
            return
        # The drive was unplugged part-way through: what was read can't be trusted, so keep the
        # previous results and say what happened rather than showing half-read clips.
        drive = missing_drive(source)
        if drive:
            self._set(state="error", message=f"The drive “{drive}” was disconnected during the scan. Plug it back in and scan again.")
            return
        if not source.is_dir():
            self._set(state="error", message="The folder was moved or deleted during the scan. Choose it again from where it is now.")
            return
        self.clips = clips
        step("Grouping shoots", 0, label="Finishing up")
        self.regroup(settings.get("gap_hours", 2.0), settings.get("geocode", False))
        self._set(state="done", phase="Done", done=len(files), total=len(files), current="")

    def _suggest_tags(self, clips: list[dict], cache: dict, workers: int) -> bool:
        """Auto-tagging (only runs when it's switched on). Returns False if cancelled.

        Looking at a clip (faces, steadiness) is slow, so the result is kept in the analysis cache
        under "autotag". Switching the feature off just skips this step: the cached results stay,
        so switching it back on doesn't redo the work. The tag itself is re-decided from the saved
        signals every time, so changing a threshold in autotag.py takes effect without re-analysing.
        """
        scene_ready = scenes.is_ready()  # scene tags only once the model has been downloaded

        def needs_people(c):
            return (c.get("autotag") or {}).get("version") != autotag.ANALYSIS_VERSION

        def needs_scene(c):
            return scene_ready and (c.get("scene") or {}).get("model") != scenes.MODEL_ID

        videos = [c for c in clips if c["media_type"] == "video" and not c.get("error")]
        todo = [c for c in videos if _needs_tags(c, scene_ready)]
        self._set(done=0, total=len(todo))
        with ThreadPoolExecutor(max_workers=max(1, workers // 2)) as pool:  # each one uses 2 threads
            futures = {pool.submit(autotag.analyse_clip, c, needs_people(c), needs_scene(c)): c for c in todo}
            for n, fut in enumerate(as_completed(futures), 1):
                if self._cancelled():
                    pool.shutdown(cancel_futures=True)
                    return False
                c = futures[fut]
                self.time_left.advance()
                try:
                    people, scene = fut.result()
                except Exception as e:  # one unreadable clip shouldn't stop the scan
                    people = {"version": autotag.ANALYSIS_VERSION, "signals": None, "error": str(e)}
                    scene = None
                for key, value in (("autotag", people), ("scene", scene)):
                    if value is not None:
                        c[key] = value
                        if c["id"] in cache:
                            cache[c["id"]][key] = value
                self._set(done=n, current=c["name"])
        for c in videos:
            autotag.decide(c)
        return True

    def _build_filmstrips(self, clips: list[dict], workers: int) -> bool:
        """Give every video a 20-frame filmstrip for hover-skimming. Returns False if cancelled.

        Strips are cached in Application Support, so a re-scan only makes the missing ones.
        """
        videos = [c for c in clips if c["media_type"] == "video" and not c.get("error")]
        missing = {c["id"] for c in videos if not (thumbs_dir() / preview.strip_name(c["id"])).exists()}
        self._set(done=0, total=len(videos))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(preview.make_filmstrip, c["path"], c["id"], c.get("duration")): c for c in videos}
            for n, fut in enumerate(as_completed(futures), 1):
                if self._cancelled():
                    pool.shutdown(cancel_futures=True)
                    return False
                c = futures[fut]
                if c["id"] in missing:  # only newly made strips count towards the time estimate
                    self.time_left.advance()
                try:
                    c["strip"] = fut.result()
                except Exception:
                    c["strip"] = None  # skimming just won't be available for this clip
                self._set(done=n, current=c["name"])
        return True

    @staticmethod
    def _broken(p: Path, key: str, err: str) -> dict:
        st = p.stat()
        return {
            "id": key, "name": p.name, "path": str(p), "folder": str(p.parent), "ext": p.suffix.lower().lstrip("."),
            "size": st.st_size, "mtime": st.st_mtime, "media_type": metadata.media_type_for(p),
            "created": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%dT%H:%M:%S"),
            "camera": "Unknown camera", "orientation": None, "resolution": None, "fps_label": None,
            "profile": None, "duration": None, "gps": None, "thumb": None, "roll_auto": "B-Roll",
            "roll_confidence": 0, "roll_needs_check": False, "roll_note": "", "speech": {}, "error": err,
        }

    def _find_duplicates(self, clips: list[dict]) -> None:
        by_size = defaultdict(list)
        for c in clips:
            if c.get("size"):
                by_size[c["size"]].append(c)
        for group in by_size.values():
            if len(group) < 2:
                continue
            seen: dict[str, dict] = {}
            for c in sorted(group, key=lambda x: x["path"]):
                try:
                    h = _quick_hash(c["path"], c["size"])
                except OSError:
                    continue
                if h in seen:
                    c["duplicate_of"] = seen[h]["id"]
                else:
                    seen[h] = c

    # ------------------------------------------------------------------ shoots
    def regroup(self, gap_hours: float, use_geocode: bool = False) -> None:
        """Split clips into shoots wherever there's a gap longer than `gap_hours`.

        Each shoot has a `date` (its first clip's capture date, so a shoot that runs past midnight
        keeps the day it started) and an optional `title` you type. A title (and a location you
        typed) only carries over to a new shoot that starts with the same first clip, which is
        what happens after a rescan of the same folder or a regroup that leaves that shoot alone.
        Titles that had nowhere to go are listed in self.dropped_titles ("2026-11-07 Cars & Coffee")."""
        old_names = {s["first_id"]: s for s in self.sessions if s.get("custom")}
        sessions: list[dict] = []
        current: list[dict] = []
        last_t = None
        gap = gap_hours * 3600
        for c in sorted(self.clips, key=lambda x: x["created"]):
            t = datetime.fromisoformat(c["created"]).timestamp()
            if current and (t - last_t > gap):
                sessions.append(current)
                current = []
            current.append(c)
            last_t = t
        if current:
            sessions.append(current)

        out = []
        per_day = defaultdict(int)
        for i, members in enumerate(sessions, 1):
            sid = f"S{i}"
            date = members[0]["created"][:10]
            per_day[date] += 1
            gps = [m["gps"] for m in members if m.get("gps")]
            centre = None
            location = None
            if gps:
                centre = (round(sum(g[0] for g in gps) / len(gps), 5), round(sum(g[1] for g in gps) / len(gps), 5))
                location = geocode.place_name(*centre, online=use_geocode)
                if not location:
                    location = f"{centre[0]:.3f}, {centre[1]:.3f}"
            for m in members:
                m["session_id"] = sid
            s = {
                "id": sid,
                "first_id": members[0]["id"],
                "date": date,
                "start": members[0]["created"],
                "end": members[-1]["created"],
                "count": len(members),
                "gps": centre,
                "location": location,
                "gps_shared": bool(gps) and len(gps) < len(members),
                "custom": False,  # you typed a title or a location
                "title": "",
            }
            prev = old_names.get(s["first_id"])
            if prev:
                s["title"], s["location"], s["custom"] = prev.get("title", ""), prev.get("location"), True
            out.append(s)

        # What a shoot is called without a title: "2026-11-02 South Bank" (the place, when it was
        # found) or "2026-11-02 Shoot", numbered "Shoot 1", "Shoot 2" when a date has several
        day_index = defaultdict(int)
        for s in out:
            day_index[s["date"]] += 1
            loc = s["location"] or ""
            short_loc = loc.split(",")[0].strip() if loc and not loc[0].isdigit() and loc[0] != "-" else ""
            if short_loc:
                s["auto_name"] = short_loc
            elif per_day[s["date"]] > 1:
                s["auto_name"] = f"Shoot {day_index[s['date']]}"
            else:
                s["auto_name"] = "Shoot"
        kept = {s["first_id"] for s in out}
        self.dropped_titles = [s["name"] for s in old_names.values() if s.get("title") and s["first_id"] not in kept]
        self.sessions = out
        self._name_sessions()

    def _name_sessions(self) -> None:
        """Builds every shoot's final `name`, the one used for its folder, the {shoot} token, the CSVs
        and the run history: "{date} {title}", or "{date} {auto_name}" with no title. When two
        shoots would get the same name (macOS ignores upper/lower case), the later ones get " 2",
        " 3"… in date order, so the same shoots always get the same numbers; `name_suffix` says
        which number was added (0 = none)."""
        from .organiser import name_key, safe_name  # organiser imports this module, so not at the top
        used: set[str] = set()
        for s in self.sessions:
            base = f"{s['date']} {s.get('title') or safe_name(s.get('auto_name') or 'Shoot')}"
            name, n = base, 1
            while name_key(name) in used:
                n += 1
                name = f"{base} {n}"
            used.add(name_key(name))
            s["name"], s["name_suffix"] = name, (n if n > 1 else 0)

    # ------------------------------------------------------------------ edits from the UI
    def clip(self, cid: str) -> dict | None:
        return next((c for c in self.clips if c["id"] == cid), None)

    def update_clips(self, ids: list[str], changes: dict) -> None:
        allowed = {"roll_override", "profile_override", "tag_override", "excluded"}
        for c in self.clips:
            if c["id"] in ids:
                for k, v in changes.items():
                    if k in allowed:
                        c[k] = v

    def update_session(self, sid: str, title: str | None = None, location: str | None = None) -> None:
        """A shoot's title (already made safe by organiser.clean_title; "" = the automatic name)
        or its location. The date is never typed: it always comes from the clips."""
        for s in self.sessions:
            if s["id"] == sid:
                if title is not None:
                    s["title"] = title
                if location is not None:
                    s["location"] = location.strip() or None
                s["custom"] = True
        self._name_sessions()  # another shoot's " 2" may come or go too

    def session(self, sid: str) -> dict | None:
        return next((s for s in self.sessions if s["id"] == sid), None)


def effective(clip: dict) -> dict:
    """The clip's values after any manual overrides."""
    return {
        "roll": clip.get("roll_override") or clip.get("roll_auto") or "B-Roll",
        "profile": clip.get("profile_override") or clip.get("profile"),
        "content": content_tag(clip),
    }


def content_tag(clip: dict) -> str | None:
    """The clip's content tag: your choice if you made one, otherwise the suggestion (if any).

    tag_override is None when you haven't chosen, "" when you chose "no tag", or a tag name.
    Only meaningful when auto-tagging is switched on; callers check the setting.
    """
    if clip.get("tag_override") is not None:
        return clip["tag_override"] or None
    return (clip.get("autotag") or {}).get("tag")
