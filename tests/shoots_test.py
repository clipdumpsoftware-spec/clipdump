"""Checks shoot names: an automatic date plus an optional title, using 14 synthetic clips.

Run it with:   .venv/bin/python tests/shoots_test.py

The rules (see Scanner.regroup / _name_sessions in scanner.py and clean_title() in organiser.py):
  - A shoot's name is "{date} {title}", or "{date} Shoot" ("Shoot 1", "Shoot 2" on a busy date)
    with no title. The date comes from the first clip, so a shoot that runs past midnight keeps
    the day it started. Typing never changes the date.
  - Two shoots that would get the same name: the later one gets " 2" (then " 3" …), in date order.
  - Titles are made safe for a folder name: slashes and colons become "-", "&" and emoji stay,
    dots at the ends go, and they're cut to 60 characters. An unusable title means no title.
  - A title stays with a shoot that starts with the same first clip after a regroup or a rescan;
    the others are reported as dropped.
  - The folder tree, the {shoot} token, both CSVs, the undo log and Settings › History all use the
    final name, and presets never store a title.

It never touches your real footage or Clipdump's real settings: everything happens in a temporary
folder, which is deleted at the end.
"""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-shoots-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
os.environ["TZ"] = "UTC"  # the capture times below are read exactly as written
time.tzset()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import organiser, presets  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []

# 4 shoots: two on 7 November (10:00 and 15:00), one from 23:40 on 8 November to 00:20 on the 9th,
# and one on 10 November
TIMES = (["2026-11-07T10:%02d:00" % m for m in (0, 4, 8, 12)]
         + ["2026-11-07T15:%02d:00" % m for m in (0, 5, 10)]
         + ["2026-11-08T23:40:00", "2026-11-08T23:55:00", "2026-11-09T00:10:00", "2026-11-09T00:20:00"]
         + ["2026-11-10T09:%02d:00" % m for m in (0, 6, 12)])


def check(label: str, ok: bool, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return ok


def make_source(folder: Path) -> None:
    folder.mkdir(parents=True)
    for i, t in enumerate(TIMES):
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=25:duration=2.2,hue=h={i * 23}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", f"creation_time={t}Z",
                        str(folder / f"C{i:03d}.mov")], check=True)


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": api.settings.get("gap_hours", 2.0)}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def names(api: Api) -> list[str]:
    return [s["name"] for s in api.scanner.sessions]


def title(api: Api, i: int, text: str) -> dict:
    """What typing in shoot i's title box does (Review and Organise both call this)."""
    return api.update_session(api.scanner.sessions[i]["id"], title=text)


def run(api: Api, dest: Path, action: str) -> dict:
    api.settings.update(destination=str(dest), action=action)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


def top_folders(dest: Path) -> list[str]:
    return sorted(p.name for p in dest.iterdir() if p.is_dir() and not p.name.startswith("."))


def csv_column(path: str, column: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return [row[column] for row in csv.DictReader(f)]


def main() -> int:
    print(f"Making synthetic clips in {TMP} …")
    src = TMP / "source"
    make_source(src)
    api = Api()
    api.settings.update(gap_hours=2.0, geocode=False, skip_duplicates=True, rename_files=False)
    scan(api, src)

    print("\nNo titles: the automatic names, as before")
    check("4 shoots", len(api.scanner.sessions) == 4, names(api))
    check("two on one date are Shoot 1 and Shoot 2, the others just Shoot",
          names(api) == ["2026-11-07 Shoot 1", "2026-11-07 Shoot 2", "2026-11-08 Shoot", "2026-11-10 Shoot"], names(api))
    s3 = api.scanner.sessions[2]
    check("the shoot that runs past midnight keeps the day it started (8 Nov, ends on the 9th)",
          s3["date"] == "2026-11-08" and s3["end"].startswith("2026-11-09"), (s3["date"], s3["end"]))
    check("every shoot starts with no title", all(s["title"] == "" for s in api.scanner.sessions))

    print("\nOne title, then titles on only some shoots")
    r = title(api, 0, "Cars & Coffee")
    check("“Cars & Coffee” → “2026-11-07 Cars & Coffee” (the & stays)", r["session"]["name"] == "2026-11-07 Cars & Coffee", r["session"]["name"])
    check("the date didn't change", r["session"]["date"] == "2026-11-07")
    check("the other shoot that day keeps its automatic name", names(api)[1] == "2026-11-07 Shoot 2", names(api))
    title(api, 3, "Studio")
    check("titles on some shoots only", names(api) == ["2026-11-07 Cars & Coffee", "2026-11-07 Shoot 2", "2026-11-08 Shoot", "2026-11-10 Studio"], names(api))
    r = title(api, 3, "   ")
    check("an empty title goes back to the automatic name", r["session"]["name"] == "2026-11-10 Shoot" and r["session"]["title"] == "", r["session"])

    print("\nTwo shoots on the same date with the same name")
    title(api, 1, "Cars & Coffee")
    check("the later one gets “ 2”", names(api)[:2] == ["2026-11-07 Cars & Coffee", "2026-11-07 Cars & Coffee 2"], names(api))
    check("…and says so (name_suffix 2)", api.scanner.sessions[1]["name_suffix"] == 2 and api.scanner.sessions[0]["name_suffix"] == 0)
    before = names(api)
    api.scanner._name_sessions(); api.scanner._name_sessions()
    check("the numbers are stable when names are worked out again", names(api) == before)
    title(api, 1, "CARS & coffee")
    check("macOS ignores upper/lower case, so a differently-cased title also gets “ 2”", names(api)[1] == "2026-11-07 CARS & coffee 2", names(api))
    title(api, 0, "")
    check("clearing the first one's title: the second needs no number any more", names(api)[:2] == ["2026-11-07 Shoot 1", "2026-11-07 CARS & coffee"], names(api))
    title(api, 1, "Shoot 1")
    check("a title that matches the automatic name of the other shoot that day gets “ 2”", names(api)[:2] == ["2026-11-07 Shoot 1", "2026-11-07 Shoot 1 2"], names(api))
    title(api, 1, "")
    title(api, 2, "Cars & Coffee"); title(api, 0, "Cars & Coffee")
    check("the same title on different dates needs no number", names(api)[0] == "2026-11-07 Cars & Coffee" and names(api)[2] == "2026-11-08 Cars & Coffee", names(api))
    title(api, 2, "")

    print("\nTitles that need tidying")
    r = title(api, 3, "A/B: Day 1")
    check("slashes and colons become “-”", r["session"]["title"] == "A-B- Day 1", r["session"]["title"])
    check("…with a note saying so", "“/”" in r["note"] and "“:”" in r["note"], r["note"])
    r = title(api, 3, "🚗 Meet & Greet 🚗")
    check("emoji and & are kept, with no note", r["session"]["title"] == "🚗 Meet & Greet 🚗" and r["note"] == "", r)
    r = title(api, 3, "...hidden")
    check("a dot at the start is removed (it would hide the folder)", r["session"]["title"] == "hidden" and "Dots" in r["note"], r)
    r = title(api, 3, "x" * 300)
    check("a very long title is cut to 60 characters, with a note", len(r["session"]["title"]) == 60 and "60" in r["note"], len(r["session"]["title"]))
    r = title(api, 3, "🎬" * 80)
    check("…and to a safe number of bytes when it's all emoji", len(r["session"]["title"].encode()) <= organiser.TITLE_MAX_BYTES, len(r["session"]["title"].encode()))
    r = title(api, 3, "/// :: ..")
    check("a title with nothing usable means no title (never an empty or dot-led folder)",
          r["session"]["title"] == "" and r["session"]["name"] == "2026-11-10 Shoot" and r["note"], r)
    check("every name is a safe folder name already", all(organiser.safe_name(n) == n for n in names(api)), names(api))

    print("\nThe folder tree, {shoot}, both CSVs, the undo log and History: a Copy run")
    title(api, 0, "Cars & Coffee"); title(api, 1, "Cars & Coffee"); title(api, 3, "Studio: B/W")
    expected = ["2026-11-07 Cars & Coffee", "2026-11-07 Cars & Coffee 2", "2026-11-08 Shoot", "2026-11-10 Studio- B-W"]
    check("names before the run", names(api) == expected, names(api))
    dest = TMP / "dest"
    dest.mkdir()
    api.settings.update(levels=["shoot"])
    p = api.preview({"destination": str(dest)})
    check("the preview's top folders are the shoot names", sorted(p["tree"]) == sorted(expected), sorted(p["tree"]))
    res = run(api, dest, "copy")
    check("the folders on disk are the shoot names", top_folders(dest) == sorted(expected), top_folders(dest))
    check("…with the right number of clips in each", [len(list((dest / n).glob("*.mov"))) for n in expected] == [4, 3, 4, 3])
    scenes = csv_column(res["exports"]["resolve"], "Scene")
    shoots = csv_column(res["exports"]["catalogue"], "Shoot")
    check("Resolve CSV “Scene” = the shoot names", sorted(set(scenes)) == sorted(expected), sorted(set(scenes)))
    check("Catalogue CSV “Shoot” = the same names, row for row", shoots == scenes and len(shoots) == 14, shoots[:3])
    hist = api.history(str(dest))[0]
    check("the undo log and Settings › History record the shoots", hist["shoots"] == expected, hist["shoots"])
    api.settings.update(rename_files=True, name_template="{shoot}_{seq}", seq_scope="job")
    p = api.preview({"destination": str(TMP / "dest-names")})
    check("{shoot} in a file name uses the final name too", p["examples"][0]["name"].startswith("2026-11-07 Cars & Coffee_0001"), p["examples"][0]["name"])
    api.settings.update(rename_files=False)
    check("presets never store a shoot title (only folder and naming settings)",
          not any("title" in k or "session" in k or "shoot" in k for k in presets.PRESET_KEYS), presets.PRESET_KEYS)

    print("\nRegroup after naming")
    before_ids = {s["first_id"]: s["title"] for s in api.scanner.sessions}
    r = api.regroup(0.1)  # 6 minutes: the midnight shoot's clips are 10-15 min apart, so it splits in 4; the rest stay
    check("regroup made 7 shoots", len(r["sessions"]) == 7, len(r["sessions"]))
    check("shoots that still start with the same clip keep their titles",
          all(before_ids.get(s["first_id"], s["title"]) == s["title"] for s in r["sessions"]), names(api))
    check("no titles were dropped", r["dropped_titles"] == [], r["dropped_titles"])
    check("the split-off part of the midnight shoot is dated by its own first clip (9 Nov)",
          any(s["date"] == "2026-11-09" for s in r["sessions"]), names(api))
    r = api.regroup(30)  # 30 hours: the two shoots on 7 November merge into one
    check("regroup made 3 shoots", len(r["sessions"]) == 3, names(api))
    check("the merged shoot starts with the first one's clip, so it keeps “Cars & Coffee”", names(api)[0] == "2026-11-07 Cars & Coffee", names(api))
    check("the second one's title had nowhere to go and is reported as dropped",
          r["dropped_titles"] == ["2026-11-07 Cars & Coffee 2"], r["dropped_titles"])
    api.regroup(2.0)
    check("back to 4 shoots; the second one starts with no title (it was dropped)",
          names(api) == ["2026-11-07 Cars & Coffee", "2026-11-07 Shoot 2", "2026-11-08 Shoot", "2026-11-10 Studio- B-W"], names(api))

    print("\nRescan the same folder")
    title(api, 1, "Track day")
    before = names(api)
    scan(api, src)
    check("identical shoots keep their titles after a rescan", names(api) == before, names(api))

    print("\nMove run, then undo")
    dest2 = TMP / "dest-move"
    dest2.mkdir()
    res = run(api, dest2, "move")
    check("the folders are the shoot names", top_folders(dest2) == sorted(names(api)), top_folders(dest2))
    check("every clip left the source", not list(src.glob("*.mov")))
    hist = api.history(str(dest2))[0]
    check("History records the shoots of the Move", hist["shoots"] == names(api), hist["shoots"])
    u = api.undo(res["manifest"])
    check("undo puts all 14 clips back", u["ok"] and len(list(src.glob("*.mov"))) == 14, u)
    check("titles are unchanged by the run and the undo", names(api) == before, names(api))

    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
