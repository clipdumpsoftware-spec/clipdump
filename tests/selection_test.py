"""Checks how Review's selection and exclusion reach Organise, using 71 synthetic clips.

Run it with:   .venv/bin/python tests/selection_test.py

The rules (see renderContinue(), setExcluded() and keepOnlySelected() in ui/app.js):
  - The selection is temporary and only for bulk actions. What gets organised is decided by the
    `excluded` flag alone, and Continue never changes it.
  - Include only touches the excluded clips you selected, so it adds to what's already included.
  - X excludes the whole selection; only when all of it is already excluded does it include it.
    Shift-X always includes the whole selection.
  - Keep only selected excludes every other clip (and includes any selected clip that was excluded);
    its Undo puts back each clip's previous state exactly.
  - Exclusions survive regrouping and a rescan of the same folder (the same clip id).

The page does these through update_clips, so this test makes the same Api calls and checks:
  - the exact scenario: select 65 of 71, Exclude the other 6, continue, go back, select 3 of the
    excluded clips, Include, continue: 68 included
  - Keep only selected + Undo, a mixed selection with Include / Exclude / X / Shift-X, Select all excluded
  - regroup and rescan keep exclusions
  - the Continue button's count = the Organise summary = the preview = the run, in Copy and Move,
    with duplicates and misfires in the set, and excluded clips are never touched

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
                    "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=25:duration={seconds},hue=h={i * 23}",
                    "-f", "lavfi", "-i", f"sine=frequency={220 + i * 7}:duration={seconds}",
                    "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    "-metadata", f"creation_time=2026-03-14T{10 + i // 60:02d}:{i % 60:02d}:00Z", str(path)], check=True)


def make_source(folder: Path) -> None:
    """71 clips: 67 normal, 2 misfires (1 s) and 2 duplicates (byte-for-byte copies on a second card)."""
    for i in range(67):
        make_clip(folder / "CardA" / f"T{i:03d}.mov", i, 2.2)
    for i in range(67, 69):
        make_clip(folder / "CardA" / f"T{i:03d}.mov", i, 1.0)
    (folder / "CardB").mkdir()
    for i in range(2):
        shutil.copy2(folder / "CardA" / f"T{i:03d}.mov", folder / "CardB" / f"C{i:03d}.mov")


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


# ---- What the page's buttons and keys do, through the same Api calls ----

def excluded_ids(api: Api) -> set[str]:
    return {c["id"] for c in api.scanner.clips if c.get("excluded")}


def state(api: Api) -> dict:
    return {c["id"]: bool(c.get("excluded")) for c in api.scanner.clips}


def set_excluded(api: Api, ids, on: bool) -> list[str]:
    """setExcluded(): only the clips that actually change are touched. Returns them."""
    changed = [c["id"] for c in api.scanner.clips if c["id"] in set(ids) and bool(c.get("excluded")) != on]
    if changed:
        api.update_clips(changed, {"excluded": on})
    return changed


def x_key(api: Api, selected) -> list[str]:
    """X: exclude the whole selection, unless all of it is excluded already (then include it)."""
    all_excluded = all(api.scanner.clip(i).get("excluded") for i in selected)
    return set_excluded(api, selected, not all_excluded)


def keep_only(api: Api, selected: set[str]) -> dict:
    """Keep only selected (after the confirmation). Returns the 'before' states Undo restores."""
    exclude = [c["id"] for c in api.scanner.clips if c["id"] not in selected and not c.get("excluded")]
    include = [c["id"] for c in api.scanner.clips if c["id"] in selected and c.get("excluded")]
    before = {i: bool(api.scanner.clip(i).get("excluded")) for i in exclude + include}
    api.update_clips(exclude, {"excluded": True})
    api.update_clips(include, {"excluded": False})
    return before


def undo(api: Api, before: dict) -> None:
    """undoable()'s Undo: each clip goes back to the value it had."""
    for value in (True, False):
        ids = [i for i, v in before.items() if v == value]
        if ids:
            api.update_clips(ids, {"excluded": value})


def button_count(api: Api) -> int:
    """organiseCounts() in app.js: what "Continue with N of 71 clips" and the Organise summary say."""
    clips = api.scanner.clips
    excluded = sum(1 for c in clips if c.get("excluded"))
    dups = sum(1 for c in clips if not c.get("excluded") and c.get("duplicate_of")) if api.settings.get("skip_duplicates") else 0
    return len(clips) - excluded - dups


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
    dest = TMP / "dest"
    dest.mkdir()
    api.settings.update(skip_duplicates=True, separate_misfires=True, rename_files=False, verify=True)

    total = len(clips)
    dup_ids = {c["id"] for c in clips if c.get("duplicate_of")}
    misfire_ids = {c["id"] for c in clips if c.get("misfire")}
    normal = [i for i in ids if i not in dup_ids and i not in misfire_ids]
    print(f"\n{total} clips, {len(dup_ids)} duplicates, {len(misfire_ids)} misfires")
    check("the synthetic set has 71 clips, 2 duplicates and 2 misfires",
          total == 71 and len(dup_ids) == 2 and len(misfire_ids) == 2, f"{total}, {len(dup_ids)}, {len(misfire_ids)}")

    print("\nNothing excluded")
    c = counts(api, dest)
    check("69 of 71 go: 0 excluded, 2 duplicates", c == {"going": 69, "excluded": 0, "dups": 2}, c)
    check("Continue's count matches the preview", button_count(api) == c["going"], button_count(api))

    print("\nThe exact scenario: select 65 of 71, exclude the other 6, continue, go back, include 3 of them")
    six = normal[-6:]                      # the 6 left unselected (normal clips, so the counts are easy to follow)
    selected = set(ids) - set(six)         # 65 selected
    check("65 selected", len(selected) == 65)
    unchanged = state(api)
    # Continue with a selection does nothing to exclusions any more
    check("Continue with 65 selected (and nothing excluded) changes no clip", state(api) == unchanged)
    check("the selection alone leaves all 71 included", not excluded_ids(api))
    # Exclude the 6: select them, press Exclude
    changed = set_excluded(api, six, True)
    check("pressing Exclude on the 6 excludes exactly those 6", set(changed) == set(six) and excluded_ids(api) == set(six))
    before_continue = state(api)
    # Continue -> Organise -> back to Review: nothing changes
    check("Continue changes nothing", state(api) == before_continue)
    c = counts(api, dest)
    check("Organise: 65 included, 63 go (2 duplicates), 6 excluded",
          71 - len(excluded_ids(api)) == 65 and c == {"going": 63, "excluded": 6, "dups": 2}, c)
    check("Continue's count = preview (63)", button_count(api) == c["going"] == 63, button_count(api))
    # Back in Review: select 3 of the excluded clips and press Include
    three = six[:3]
    changed = set_excluded(api, three, False)
    check("Include touched only those 3", set(changed) == set(three))
    check("68 included: the 3 were added to the 65, nothing was replaced",
          71 - len(excluded_ids(api)) == 68 and excluded_ids(api) == set(six[3:]), len(excluded_ids(api)))
    c = counts(api, dest)
    check("Organise: 66 go (68 less 2 duplicates), 3 excluded", c == {"going": 66, "excluded": 3, "dups": 2}, c)
    check("Continue's count = preview (66)", button_count(api) == c["going"], button_count(api))
    api.settings["skip_duplicates"] = False
    c = counts(api, dest)
    check("with Skip duplicates off, 68 go", c["going"] == 68 == button_count(api), c)
    api.settings["skip_duplicates"] = True

    print("\nInclude is additive with a mixed selection")
    mixed = set(six[3:5]) | set(normal[:4])  # 2 excluded + 4 included
    snapshot = state(api)
    changed = set_excluded(api, mixed, False)
    check("Include on a mixed selection only changes the 2 excluded clips", set(changed) == set(six[3:5]))
    check("…and leaves every other clip alone", all(state(api)[i] == snapshot[i] for i in ids if i not in mixed))
    undo(api, {i: True for i in changed})
    check("Undo puts the 2 back as excluded", excluded_ids(api) == set(six[3:]))

    print("\nExclude and X on a mixed selection act on all of it")
    changed = set_excluded(api, mixed, True)
    check("Exclude on a mixed selection excludes the 4 included ones (all 6 now excluded)",
          set(changed) == set(normal[:4]) and mixed <= excluded_ids(api))
    undo(api, {i: False for i in changed})
    changed = x_key(api, mixed)
    check("X on a mixed selection (2 excluded, 4 included) excludes all 6", mixed <= excluded_ids(api) and len(changed) == 4)
    changed = x_key(api, mixed)
    check("X again, when all 6 are excluded, includes all 6", not (mixed & excluded_ids(api)) and len(changed) == 6)
    set_excluded(api, six[3:], True)
    changed = set_excluded(api, mixed, False)  # Shift-X
    check("Shift-X on a mixed selection includes all 6", not (mixed & excluded_ids(api)) and set(changed) == set(six[3:5]))
    set_excluded(api, six[3:], True)
    check("back to 3 excluded", excluded_ids(api) == set(six[3:]))

    print("\nSelect all excluded, then Include")
    sel_ex = excluded_ids(api)
    check("Select all excluded picks the 3 excluded clips", sel_ex == set(six[3:]))
    set_excluded(api, sel_ex, False)
    check("Include brings all 71 back", not excluded_ids(api))

    print("\nKeep only selected, then Undo")
    set_excluded(api, six[:2], True)                        # 2 excluded by hand first
    keep = set(normal[:10]) | {six[0]}                      # 10 included + 1 excluded selected
    before_state = state(api)
    others = [i for i in ids if i not in keep and not before_state[i]]
    check("the confirmation would say \"Exclude the other 59 clips?\"", len(others) == 59, len(others))
    before = keep_only(api, keep)
    check("only the 11 selected clips are included", set(ids) - excluded_ids(api) == keep)
    c = counts(api, dest)
    check("Organise takes 11 (none of them are duplicates of included clips)", c["going"] == 11 == button_count(api), c)
    undo(api, before)
    check("Undo restores every clip's previous state exactly (2 hand-excluded stay excluded)", state(api) == before_state)
    set_excluded(api, ids, False)

    print("\nExclusions survive regroup and rescan")
    set_excluded(api, six, True)
    api.regroup(0.01)
    check("regroup (shorter gap) keeps the 6 excluded", excluded_ids(api) == set(six), len(excluded_ids(api)))
    check("regroup made more shoots", len(api.scanner.sessions) > 1, len(api.scanner.sessions))
    api.regroup(2.0)
    r = api.results()
    check("results() reports the 6 excluded to the page", sum(1 for c in r["clips"] if c["excluded"]) == 6)
    scan(api, src)
    check("rescanning the same folder keeps the 6 excluded (same clip ids)", excluded_ids(api) == set(six), len(excluded_ids(api)))
    check("rescan found the same 71 clips", len(api.scanner.clips) == 71)
    other = TMP / "other"
    make_clip(other / "X001.mov", 1, 2.2)
    scan(api, other)
    check("scanning a different folder starts with nothing excluded", not excluded_ids(api))
    scan(api, src)
    check("…and those exclusions don't come back after scanning something else (memory only)", not excluded_ids(api))
    set_excluded(api, six, True)

    print("\nCopy: button = summary = preview = run")
    c = counts(api, dest)
    res = run(api, dest, "copy")
    check(f"button {button_count(api)}, preview {c['going']}, run copied {res['processed']}",
          button_count(api) == c["going"] == res["processed"] == 63, (button_count(api), c, res["processed"]))
    check("63 files in the destination", len(files_in(dest)) == 63, len(files_in(dest)))
    check("all 71 originals still in the source", len(files_in(src)) == 71)
    excluded_names = {api.scanner.clip(i)["name"] for i in six}
    check("no excluded clip was copied", not excluded_names & {Path(f).name for f in files_in(dest)})
    review = [f for f in files_in(dest) if f.startswith("_Review")]
    check("both misfires went to _Review / Misfires", len(review) == 2, review)

    print("\nMove: button = summary = preview = run, excluded clips untouched, undo puts them back")
    keep_only(api, set(normal[:5]) | misfire_ids)   # 5 normal + 2 misfires
    dest2 = TMP / "dest-move"
    dest2.mkdir()
    c = counts(api, dest2)
    src_before = files_in(src)
    res = run(api, dest2, "move")
    check(f"button {button_count(api)}, preview {c['going']}, run moved {res['processed']}",
          button_count(api) == c["going"] == res["processed"] == 7, (button_count(api), c, res["processed"]))
    check("64 files still in the source (every excluded clip stayed)", len(files_in(src)) == 64, len(files_in(src)))
    u = api.undo(res["manifest"])
    check("undo restores every moved file", u["ok"] and files_in(src) == src_before, u)

    print("\nExclusion is only a flag")
    set_excluded(api, ids, False)
    check("including everything again brings back 69 going", counts(api, dest2)["going"] == 69)

    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
