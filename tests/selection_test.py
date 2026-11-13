"""Checks the Review -> Organise counts with excluded clips, duplicates and misfires, using synthetic clips.

Run it with:   .venv/bin/python tests/selection_test.py

"Continue with N selected" in Review marks the clips you didn't select as Excluded (the same flag as
the X key) through update_clips. This test does what the app does through the same Api calls, and checks:
  - no selection / select all: everything goes (minus duplicates)
  - a partial selection: only the selected clips go, the rest are skipped as "Excluded"
  - invert: the other half goes instead
  - a selection that includes duplicates and misfires: duplicates are still skipped, misfires still
    go into _Review / Misfires (under 2s)
  - Undo (including the clips again) brings the count back
  - Copy and Move: the Organise preview's count = what the run copies or moves, excluded clips are
    never touched, and undoing the move puts every file back

It never touches your real footage or ClipSort's real settings: everything happens in a temporary
folder, which is deleted at the end.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-selection-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import organiser  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return ok


def make_clip(path: Path, i: int, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds},hue=h={i * 23}",
                    "-f", "lavfi", "-i", f"sine=frequency={220 + i * 30}:duration={seconds}",
                    "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    "-metadata", f"creation_time=2026-03-14T10:{10 + i:02d}:00Z", str(path)], check=True)


def make_source(folder: Path) -> None:
    """8 normal clips, 2 misfires (1 s) and 2 duplicates (byte-for-byte copies on a second card)."""
    for i in range(8):
        make_clip(folder / "CardA" / f"T{i:03d}.mov", i, 2.5)
    for i in range(8, 10):
        make_clip(folder / "CardA" / f"T{i:03d}.mov", i, 1.0)
    (folder / "CardB").mkdir()
    for i in range(2):
        shutil.copy2(folder / "CardA" / f"T{i:03d}.mov", folder / "CardB" / f"C{i:03d}.mov")


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def continue_with(api: Api, selected: set[str]) -> list[str]:
    """What the Continue button does with 2+ clips selected: exclude the unselected clips that
    are still included, and return them (that list is what Undo includes again)."""
    if len(selected) < 2 or len(selected) >= len(api.scanner.clips):
        return []
    leave_out = [c["id"] for c in api.scanner.clips if c["id"] not in selected and not c.get("excluded")]
    if leave_out:
        api.update_clips(leave_out, {"excluded": True})
    return leave_out


def include_all(api: Api) -> None:
    api.update_clips([c["id"] for c in api.scanner.clips], {"excluded": False})


def counts(api: Api, dest: Path) -> dict:
    p = api.preview({"destination": str(dest)})
    assert p["ok"], p
    reasons = [s["reason"] for s in p["skipped"]]
    return {"going": p["count"], "excluded": reasons.count("Excluded"), "dups": reasons.count("Duplicate")}


def run(api: Api, dest: Path, action: str) -> dict:
    api.settings.update(destination=str(dest), action=action)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


def files_in(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*.mov"))


def main() -> int:
    print(f"Making synthetic clips in {TMP} …")
    src = TMP / "source"
    make_source(src)
    api = Api()
    scan(api, src)
    clips = api.scanner.clips
    ids = [c["id"] for c in clips]
    by_name = {c["name"]: c for c in clips}
    dest = TMP / "dest"
    dest.mkdir()
    api.settings.update(skip_duplicates=True, separate_misfires=True, rename_files=False, verify=True)

    total = len(clips)
    dup_ids = {c["id"] for c in clips if c.get("duplicate_of")}
    misfire_ids = {c["id"] for c in clips if c.get("misfire")}
    print(f"\n{total} clips, {len(dup_ids)} duplicates, {len(misfire_ids)} misfires")
    check("the synthetic set has 12 clips, 2 duplicates and 2 misfires",
          total == 12 and len(dup_ids) == 2 and len(misfire_ids) == 2, f"{total}, {len(dup_ids)}, {len(misfire_ids)}")

    print("\nNo selection")
    check("Continue changes nothing", continue_with(api, set()) == [])
    c = counts(api, dest)
    check("10 of 12 go: 0 excluded, 2 duplicates", c == {"going": 10, "excluded": 0, "dups": 2}, c)

    print("\nOne clip selected (just the last one clicked, so not a choice)")
    check("Continue changes nothing", continue_with(api, {ids[0]}) == [])

    print("\nSelect all")
    check("Continue changes nothing", continue_with(api, set(ids)) == [])
    check("still 10 going", counts(api, dest)["going"] == 10)

    print("\nPartial selection: the first 4 normal clips")
    normal = [c["id"] for c in clips if c["id"] not in dup_ids and c["id"] not in misfire_ids]
    sel = set(normal[:4])
    left = continue_with(api, sel)
    c = counts(api, dest)
    check("8 unselected clips excluded", len(left) == 8, len(left))
    check("4 of 12 go: 8 excluded, 0 duplicates (they were unselected, so excluded)",
          c == {"going": 4, "excluded": 8, "dups": 0}, c)
    p = api.preview({"destination": str(dest)})
    check("exactly the selected clips are planned", {e["id"] for e in p["examples"]} == sel)

    print("\nUndo")
    api.update_clips(left, {"excluded": False})
    check("back to 10 going", counts(api, dest) == {"going": 10, "excluded": 0, "dups": 2})

    print("\nInvert (the other 8 clips, which include the duplicates and misfires)")
    inverted = set(ids) - sel
    left = continue_with(api, inverted)
    c = counts(api, dest)
    check("4 excluded; duplicates still skipped; 6 go", c == {"going": 6, "excluded": 4, "dups": 2}, c)
    p = api.preview({"destination": str(dest)})
    review = [e for e in p["examples"] if e["rel"].startswith("_Review")]
    check("both misfires go to _Review / Misfires (under 2s)", len(review) == 2, [e["rel"] for e in review])

    print("\nA clip excluded by hand stays excluded when it's selected")
    include_all(api)
    api.update_clips([normal[0]], {"excluded": True})
    left = continue_with(api, set(normal[:3]))
    c = counts(api, dest)
    check("only 2 go: the hand-excluded clip isn't silently included", c["going"] == 2, c)
    check("Undo list doesn't include the hand-excluded clip", normal[0] not in left)
    include_all(api)

    print("\nCopy: preview = run, with a partial selection")
    continue_with(api, set(normal[:5]))
    before = counts(api, dest)
    res = run(api, dest, "copy")
    check(f"preview said {before['going']}, run copied {res['processed']}", res["processed"] == before["going"], res)
    check("5 files in the destination", len(files_in(dest)) == 5, files_in(dest))
    check("all 12 originals still in the source", len(files_in(src)) == 12)

    print("\nMove: preview = run, excluded clips untouched, undo puts them back")
    include_all(api)
    dest2 = TMP / "dest-move"
    dest2.mkdir()
    sel = set(normal[5:]) | misfire_ids   # 3 normal + 2 misfires
    continue_with(api, sel)
    before = counts(api, dest2)
    src_before = files_in(src)
    res = run(api, dest2, "move")
    check(f"preview said {before['going']}, run moved {res['processed']}",
          res["processed"] == before["going"] == 5, (before, res["processed"]))
    moved_names = {by_name[n]["name"] for n in by_name if by_name[n]["id"] in sel}
    still_there = set(Path(p).name for p in files_in(src))
    check("only the selected clips left the source", still_there == set(Path(p).name for p in src_before) - moved_names,
          sorted(still_there))
    u = api.undo(res["manifest"])
    check("undo restores every moved file", u["ok"] and files_in(src) == src_before, u)

    print("\nExclusion is only a flag")
    include_all(api)
    check("including everything again brings back 10 going", counts(api, dest2)["going"] == 10)

    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
