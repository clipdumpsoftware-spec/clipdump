"""Checks the scan screen's progress and time-left estimate, using synthetic clips.

Run it with:   .venv/bin/python tests/scan_eta_test.py

It never touches your real footage or Clipdump's real settings and caches: everything happens
in a temporary folder, which is deleted at the end. Steps are slowed down on purpose (SLOW_*)
so a small set of clips takes long enough for the estimate to appear.

It prints the estimate over time for a fresh scan, then checks:
  - a full rescan (everything cached) says it'll be quick and shows no estimate
  - a partly cached scan only counts the new files as work
  - Cancel works in every step, and the next scan starts cleanly
  - a folder with no media finishes with a friendly message
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# Give Clipdump a temporary home BEFORE importing it, so its Application Support folder
# (settings, caches, thumbnails) is a throwaway one.
TMP = Path(tempfile.mkdtemp(prefix="clipsort-eta-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import metadata, preview, scanner, speech  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

CLIPS = 90                # enough files for several ExifTool groups of 40
SLOW_EXIFTOOL = 1.2       # extra seconds per ExifTool group
SLOW_ANALYSIS = 0.35      # extra seconds per clip analysed
SLOW_FILMSTRIP = 0.15     # extra seconds per filmstrip
SLOW_DISCOVER = 0.3       # extra seconds per "found so far" update


def make_clips(folder: Path, count: int, start: int = 0) -> None:
    """Short, different-looking test clips with a tone, made with the bundled ffmpeg."""
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(start, start + count):
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration=2.5,hue=h={i * 7}",
                        "-f", "lavfi", "-i", f"sine=frequency={200 + i * 5}:duration=2.5",
                        "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(folder / f"T{i:03d}.mov")], check=True)


def slow_everything_down() -> None:
    real_run, real_speech, real_strip, real_discover = metadata.run, speech.analyse, preview.make_filmstrip, scanner.discover

    def slow_run(cmd, *a, **k):
        time.sleep(SLOW_EXIFTOOL)
        return real_run(cmd, *a, **k)

    def slow_speech(*a, **k):
        time.sleep(SLOW_ANALYSIS)
        return real_speech(*a, **k)

    def slow_strip(*a, **k):
        time.sleep(SLOW_FILMSTRIP)
        return real_strip(*a, **k)

    def slow_discover(source, exclude=None, progress=None):
        def report(n):
            time.sleep(SLOW_DISCOVER)
            return progress(n) if progress else True
        return real_discover(source, exclude, report)

    metadata.run, speech.analyse, preview.make_filmstrip, scanner.discover = slow_run, slow_speech, slow_strip, slow_discover


def run_scan(folder: Path, settings=None, cancel_in: str | None = None, watch: bool = False):
    """Scan in the background like the app does, polling the progress every 0.5 s."""
    s = scanner.Scanner()
    s.reset_progress()
    t = threading.Thread(target=s.scan, args=(str(folder), settings or {"geocode": False}, []))
    t.start()
    timeline, cancelled_at = [], None
    while t.is_alive():
        p = s.snapshot()
        timeline.append(p)
        if cancel_in and p["phase"] == cancel_in and cancelled_at is None:
            cancelled_at = p["phase"]
            s.cancel()
        time.sleep(0.5)
    t.join()
    return s, timeline, cancelled_at


def show_timeline(timeline: list[dict]) -> None:
    print(f"  {'time':>5}  {'step':8} {'phase':26} {'done':>9}  {'estimate':>9}")
    for p in timeline:
        eta = "-" if p["eta"] is None else f"{p['eta']:.0f} s"
        step = f"{p['step']}/{p['steps']}" if p["steps"] else ""
        print(f"  {p['elapsed'] or 0:5.1f}  {step:8} {p['phase'][:26]:26} {p['done']:>4}/{p['total']:<4}  {eta:>9}"
              + ("  (quick)" if p["quick"] else ""))


def check(label: str, ok: bool) -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}")
    return ok


def main() -> int:
    print(f"Making {CLIPS} synthetic clips in {TMP} …")
    clips = TMP / "clips"
    make_clips(clips, CLIPS)
    slow_everything_down()
    results = []

    print("\n1. Fresh scan: the estimate over time")
    s, tl, _ = run_scan(clips)
    show_timeline(tl)
    total = tl[-1]["elapsed"] or 0
    first = next((p for p in tl if p["eta"] is not None), None)
    results.append(check("scan finished", s.progress["state"] == "done" and len(s.clips) == CLIPS))
    results.append(check("no estimate while finding media", all(p["eta"] is None for p in tl if p["phase"] == "Finding media")))
    if first:
        actual_left = total - first["elapsed"]
        print(f"  first estimate {first['eta']:.0f} s at {first['elapsed']:.1f} s; actually took {actual_left:.0f} s more")
    etas = [p["eta"] for p in tl if p["eta"] is not None]
    jumps = [b - a for a, b in zip(etas, etas[1:])]
    print(f"  biggest rise between polls: {max(jumps, default=0):.0f} s, biggest drop: {-min(jumps, default=0):.0f} s")

    print("\n2. Full rescan: everything cached")
    s, tl, _ = run_scan(clips)
    show_timeline(tl[:4])
    results.append(check("says it'll be quick and shows no estimate",
                         all(p["eta"] is None for p in tl) and any(p["quick"] for p in tl)))

    print("\n3. Partly cached: 12 new clips added")
    make_clips(clips, 12, start=CLIPS)
    s, tl, _ = run_scan(clips)
    meta = [p for p in tl if p["phase"] == "Reading metadata"]
    results.append(check("only the 12 new files count as work (12 + 12 video re-reads = 24)",
                         s._work["Reading metadata"] == 24 and s._work["Analysing clips"] == 12))
    results.append(check("not marked quick", not any(p["quick"] for p in tl)))

    print("\n4. Cancel in every step (each on fresh clips so the step has work to do)")
    for n, phase in enumerate(["Finding media", "Reading metadata", "Analysing clips", "Building filmstrips"]):
        folder = TMP / f"cancel{n}"
        make_clips(folder, 45)
        s, tl, at = run_scan(folder, cancel_in=phase)
        results.append(check(f"cancel during {phase}: stopped as cancelled",
                             at == phase and s.progress["state"] == "cancelled"))
    folder = TMP / "cancel_tags"
    make_clips(folder, 20)
    s, tl, at = run_scan(folder, {"geocode": False, "autotag": True}, cancel_in="Suggesting content tags")
    results.append(check("cancel during Suggesting content tags: stopped as cancelled",
                         at == "Suggesting content tags" and s.progress["state"] == "cancelled"))
    s, tl, _ = run_scan(TMP / "cancel1")
    results.append(check("a scan after a cancel starts cleanly and finishes",
                         s.progress["state"] == "done" and tl[0]["step"] in (0, 1) and not tl[0]["quick"]))

    print("\n5. A folder with no media")
    empty = TMP / "empty"
    empty.mkdir()
    (empty / "notes.txt").write_text("not media")
    s, tl, _ = run_scan(empty)
    results.append(check("finishes with a friendly message", s.progress["state"] == "done" and "No video" in s.progress["message"]))

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{sum(results)} of {len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
