"""Checks the rename from ClipSort to clipdump keeps everything people already have.

Run it with:   .venv/bin/python tests/rename_test.py

It never touches your real settings or footage: it uses a throwaway home folder and small
synthetic clips made with the bundled ffmpeg, all in a temporary folder deleted at the end.

What it checks:
  - App Support: the old ClipSort folder is copied to clipdump once (settings, presets, caches,
    thumbnails and the scene model; not the preview copies) and is never changed itself.
    Old folder only, new folder only, both, a copy that fails part-way, and running it twice.
  - The app really starts from the copied settings (Api reads them from the clipdump folder).
  - Undo logs: new runs write to <destination>/.clipdump/. A run recorded in the old .clipsort/
    folder is still listed in History, still counts as "already copied" for the next run, and
    can still be undone, where it is. Nothing ever creates, renames or moves a .clipsort folder.
  - Card offload records are found in both folders.
  - Exported presets say "clipdump_preset"; files with the old "clipsort_preset" still import.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipdump-rename-test-"))
HOME = TMP / "home"
SUPPORT = HOME / "Library" / "Application Support"
os.environ["HOME"] = str(HOME)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Before anything imports the app: a pre-rename ClipSort folder in the throwaway home, as an
# existing user would have it. The app must start from these settings.
OLD = SUPPORT / "ClipSort"
(OLD / "thumbs").mkdir(parents=True)
(OLD / "proxies").mkdir()
(OLD / "scene_model").mkdir()
(OLD / "settings.json").write_text(json.dumps({"client": "Old settings came across", "theme": "light"}))
(OLD / "presets.json").write_text(json.dumps({"version": 1, "presets": []}))
(OLD / "analysis_cache.json").write_text("{}")
(OLD / "thumbs" / "abc.jpg").write_bytes(b"thumb")
(OLD / "proxies" / "abc.mp4").write_bytes(b"x" * 1000)
(OLD / "scene_model" / "model.onnx").write_bytes(b"model")

from clipsort import organiser, paths, presets  # noqa: E402
from clipsort.offload import history as offload_history  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return ok


def tree(folder: Path) -> dict:
    """Every file under folder with a hash of its contents and its modified time."""
    return {str(p.relative_to(folder)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(folder.rglob("*")) if p.is_file()}


def make_clip(path: Path, i: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration=2,hue=h={i * 40}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", f"creation_time=2026-03-14T10:{10 + i:02d}:00Z",
                    str(path)], check=True)


def organise(api: Api, scope=None) -> dict:
    r = api.organise({}, scope)
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


def media(dest: Path) -> list[str]:
    return sorted(str(p.relative_to(dest)) for p in dest.rglob("*.mov"))


def test_app_starts_from_old_settings():
    print("App Support: first launch after the rename")
    before = tree(OLD)
    api = Api()
    new = SUPPORT / "clipdump"
    check("the app's folder is now Application Support/clipdump", paths.app_support_dir() == new, paths.app_support_dir())
    check("settings came across from the old folder", api.settings.get("client") == "Old settings came across", api.settings.get("client"))
    check("presets, cache, thumbnails and the scene model were copied",
          all((new / f).is_file() for f in ("presets.json", "analysis_cache.json", "thumbs/abc.jpg", "scene_model/model.onnx")))
    check("preview copies were not copied (they're remade when needed)", not (new / "proxies" / "abc.mp4").exists())
    check("the old ClipSort folder is exactly as it was", tree(OLD) == before)
    check("no temporary copy left behind", not any(p.name.startswith(".clipdump-copying") for p in SUPPORT.iterdir()))
    return api


def test_migration_cases():
    print("App Support: every starting point")
    base = TMP / "cases"

    def fresh(name, old=True, new=False):
        b = base / name
        if old:
            (b / "ClipSort" / "thumbs").mkdir(parents=True)
            (b / "ClipSort" / "settings.json").write_text('{"from": "old"}')
            (b / "ClipSort" / "thumbs" / "t.jpg").write_bytes(b"t")
        if new:
            (b / "clipdump").mkdir(parents=True)
            (b / "clipdump" / "settings.json").write_text('{"from": "new"}')
        b.mkdir(parents=True, exist_ok=True)
        return b

    b = fresh("old-only")
    old_before = tree(b / "ClipSort")
    check("old folder only: copied", paths.migrate_app_support(b) is None
          and json.loads((b / "clipdump" / "settings.json").read_text())["from"] == "old")
    (b / "clipdump" / "settings.json").write_text('{"from": "changed in clipdump"}')
    paths.migrate_app_support(b)
    check("running it again changes nothing (clipdump's own changes are kept)",
          json.loads((b / "clipdump" / "settings.json").read_text())["from"] == "changed in clipdump")
    check("old folder only: the old folder is untouched", tree(b / "ClipSort") == old_before)

    b = fresh("new-only", old=False, new=True)
    new_before = tree(b / "clipdump")
    check("new folder only: nothing happens", paths.migrate_app_support(b) is None and tree(b / "clipdump") == new_before
          and not (b / "ClipSort").exists())

    b = fresh("both", new=True)
    old_before, new_before = tree(b / "ClipSort"), tree(b / "clipdump")
    check("both folders: neither is touched", paths.migrate_app_support(b) is None
          and tree(b / "ClipSort") == old_before and tree(b / "clipdump") == new_before)

    b = fresh("interim")  # spelt "Clipdump" for one day (19 Nov 2026), before the name went lowercase
    (b / "Clipdump").mkdir()
    (b / "Clipdump" / "settings.json").write_text('{"from": "interim"}')
    old_before = tree(b / "ClipSort")
    case_insensitive = (b / "CLIPDUMP").exists()
    paths.migrate_app_support(b)
    if case_insensitive:  # a Mac's usual disk: one folder, so it's renamed to the new spelling in place
        check("the interim \"Clipdump\" folder is renamed to \"clipdump\" in place, contents kept",
              sorted(p.name for p in b.iterdir()) == ["ClipSort", "clipdump"]
              and json.loads((b / "clipdump" / "settings.json").read_text())["from"] == "interim", sorted(p.name for p in b.iterdir()))
    else:  # case-sensitive disk: two different folders; the old ClipSort folder is copied as usual
        check("case-sensitive disk: clipdump is copied from ClipSort, the interim folder is left alone",
              json.loads((b / "clipdump" / "settings.json").read_text())["from"] == "old" and (b / "Clipdump").is_dir())
    check("the interim case leaves the old ClipSort folder untouched", tree(b / "ClipSort") == old_before)

    b = fresh("neither", old=False)
    check("neither (a fresh install): nothing is made here", paths.migrate_app_support(b) is None and not (b / "clipdump").exists())

    b = fresh("fails")
    locked = b / "ClipSort" / "thumbs" / "locked.jpg"
    locked.write_bytes(b"x")
    locked.chmod(0)  # can't be read, so the copy fails part-way
    used = paths.migrate_app_support(b)
    check("a copy that fails: the old folder is used for now", used == b / "ClipSort", used)
    check("a copy that fails: no half-made clipdump folder and no temporary copy left",
          not (b / "clipdump").exists() and [p.name for p in b.iterdir()] == ["ClipSort"], [p.name for p in b.iterdir()])
    locked.chmod(0o644)
    check("next launch: the copy is tried again and works", paths.migrate_app_support(b) is None
          and (b / "clipdump" / "thumbs" / "locked.jpg").is_file())


def test_undo_logs(api: Api):
    print("Undo logs: old .clipsort/ and new .clipdump/")
    src, dest = TMP / "card", TMP / "library"
    for i in range(3):
        make_clip(src / f"C{i:03d}.mov", i)
    api.scanner.reset_progress()
    api.scanner.scan(str(src), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress
    api.settings.update({"destination": str(dest), "action": "copy", "client": "", "levels": ["shoot"]})
    first_two = [c["id"] for c in api.scanner.clips if c["name"] in ("C000.mov", "C001.mov")]

    # A run made before the rename: same format, kept in .clipsort/ (which is all the old version did differently)
    old_run = organise(api, first_two)
    new_folder_run = Path(old_run["manifest"])
    check("a new run writes its undo log to .clipdump/", new_folder_run.parent == dest / ".clipdump", new_folder_run)
    (dest / ".clipsort").mkdir()
    old_manifest = dest / ".clipsort" / new_folder_run.name
    shutil.move(new_folder_run, old_manifest)
    api._listing = None
    copied_first = media(dest)

    time.sleep(1.1)  # run ids are made from the time to the second
    new_run = organise(api)
    new_manifest = Path(new_run["manifest"])
    check("the next run writes to .clipdump/ too", new_manifest.parent == dest / ".clipdump", new_manifest)
    check("clips copied by the old run count as already there (no -1 duplicates, one new clip)",
          len(media(dest)) == 3 and not any(Path(m).stem.endswith("-1") for m in media(dest)), media(dest))

    runs = api.history(str(dest))
    check("History lists runs from both folders, newest first",
          [Path(r["manifest"]).parent.name for r in runs] == [".clipdump", ".clipsort"], [r["manifest"] for r in runs])

    res = api.undo(str(new_manifest))
    check("the new run can be undone from .clipdump/", res.get("ok") and media(dest) == copied_first, (res, media(dest)))
    res = api.undo(str(old_manifest))
    check("the old run can still be undone from .clipsort/", res.get("ok") and media(dest) == [], (res, media(dest)))
    check("the old run's log was updated where it is, not moved",
          old_manifest.is_file() and json.loads(old_manifest.read_text())["undone"] is True
          and sorted(p.name for p in (dest / ".clipsort").iterdir()) == [old_manifest.name])
    check("the source clips are untouched", len(list(src.glob("*.mov"))) == 3)


def test_offload_records():
    print("Card offload records")
    root = TMP / "drive"
    for folder, rid in ((".clipsort", "20261101-100000"), (".clipdump", "20261120-100000")):
        (root / folder).mkdir(parents=True)
        (root / folder / f"offload-{rid}.json").write_text("{}")
    found = [f.parent.name for f in organiser.run_files(root, "offload-*.json")]
    check("records in both folders are found, oldest first", found == [".clipsort", ".clipdump"], found)
    offload_history([str(root)])  # unreadable records are skipped quietly, not a crash
    check("offload History reads both folders without crashing", True)


def test_presets():
    print("Preset files")
    data = presets.export_data({"name": "Reels", "config": {"levels": ["shoot"]}})
    check("exports say clipdump_preset", "clipdump_preset" in data and "clipsort_preset" not in data, list(data))
    old = json.dumps({"clipsort_preset": 1, "name": "From ClipSort", "config": {"levels": ["shoot"]}})
    preset, notes = presets.parse_import(old, [])
    check("a file exported before the rename still imports", preset is not None and preset["name"] == "From ClipSort", notes)


try:
    api = test_app_starts_from_old_settings()
    test_migration_cases()
    test_undo_logs(api)
    test_offload_records()
    test_presets()
finally:
    for p in TMP.rglob("*"):
        try:
            p.chmod(0o755 if p.is_dir() else 0o644)
        except OSError:
            pass
    shutil.rmtree(TMP, ignore_errors=True)

print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
