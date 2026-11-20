"""Checks Client / Project folders and file-name templates, using synthetic clips.

Run it with:   .venv/bin/python tests/naming_test.py

Like scan_eta_test.py, it never touches your real footage or clipdump's real settings: it makes
small test clips with the bundled ffmpeg inside a temporary folder (deleted at the end) and gives
clipdump a throwaway home folder.

What it checks:
  - with renaming off and the fields empty, folders, file names and CSV columns are exactly what
    organiser.py produced before this feature (commit BASELINE)
  - empty fields are skipped (no "Unknown" folders) and the default template keeps camera names
  - normal names, names with slashes and odd characters, and very long names
  - sequence numbers: ordered by capture time then name, per folder or across the job, never
    reusing a number already in the destination, also across runs
  - a destination that already has files in it: nothing is overwritten
  - copy and move with renaming, and undo of each (location and name restored)
  - sidecars follow their clip's new name, and CSV file names match the files on disk
  - the last Client / Project / template are remembered, with a list of recent ones
"""

import csv
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-naming-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipsort import organiser  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

# The commit before Client/Project and file naming existed. "Renaming off" must match it exactly.
BASELINE = "83c6c1e"
RESULTS: list[bool] = []


def check(label: str, ok: bool, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return ok


def make_clip(path: Path, i: int, when: str) -> None:
    """A 2.5 s test clip with a tone; `when` becomes its capture time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration=2.5,hue=h={i * 23}",
                    "-f", "lavfi", "-i", f"sine=frequency={220 + i * 30}:duration=2.5",
                    "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    "-metadata", f"creation_time={when}", str(path)], check=True)


def make_source(folder: Path) -> None:
    """Two "cards". Card B was filmed first, and both cards have a T000.mov and a T001.mov, so
    capture order and name order disagree and names collide. T000 on card A has a sidecar."""
    for i in range(4):
        make_clip(folder / "CardA" / f"T{i:03d}.mov", i, f"2026-03-14T10:{10 + i:02d}:00Z")
    for i in range(2):
        make_clip(folder / "CardB" / f"T{i:03d}.mov", 10 + i, f"2026-03-14T09:{30 + i:02d}:00Z")
    (folder / "CardA" / "T000.XML").write_text("<sidecar/>")


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def organise(api: Api, **cfg) -> dict:
    api.settings.update(cfg)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser_progress_state() == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


Api.organiser_progress_state = lambda self: self.organiser.progress.get("state")


def media_on_disk(dest: Path) -> list[str]:
    """Every file under dest except clipdump's own (CSVs, undo logs), as relative paths."""
    out = []
    for p in sorted(dest.rglob("*")):
        if p.is_file() and organiser.RUNS_DIR not in p.parts and not p.name.startswith("clipdump-"):
            out.append(str(p.relative_to(dest)))
    return out


def read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def csv_matches_disk(res: dict) -> bool:
    for key in ("catalogue", "resolve"):
        rows = read_csv(res["exports"][key])
        name, folder = ("File", "Folder") if key == "catalogue" else ("File Name", "Clip Directory")
        if not rows or not all((Path(r[folder]) / r[name]).is_file() for r in rows):
            return False
    return True


def load_previous_organiser():
    """organiser.py from before this feature (BASELINE), to compare today's behaviour against."""
    old = TMP / "organiser_head.py"
    old.write_text(subprocess.run(["git", "-C", str(ROOT), "show", f"{BASELINE}:clipsort/organiser.py"],
                                  capture_output=True, text=True, check=True).stdout)
    spec = importlib.util.spec_from_file_location("clipsort.organiser_head", old)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fresh_api(src: Path) -> Api:
    api = Api()
    # A fresh install (General shoot) hides the project and client fields, and hidden fields count as
    # empty. These checks type a Client and Project, which on screen means the fields are shown
    # (the Client project preset, or "+ Add project and client"), so show them here too.
    api.save_settings({"job_fields": ["client", "project", "job_ref"]})
    scan(api, src)
    return api


def main() -> int:
    print(f"Making synthetic clips in {TMP} …")
    src = TMP / "src"
    make_source(src)
    api = fresh_api(src)
    clips, sessions = api.scanner.clips, api.scanner.sessions
    print(f"  {len(clips)} clips, {len(sessions)} shoot(s)")

    # ------------------------------------------------------------------ 1
    print("\n1. Renaming off, fields empty: identical to the previous version")
    old = load_previous_organiser()
    for tag in (False, True):
        new_cfg = {"destination": str(TMP / "d0"), "levels": api.settings["levels"], "tag_filenames": tag}
        old_cfg = {"destination": str(TMP / "d0"), "levels": ["shoot", "roll", "orientation"], "tag_filenames": tag}
        a = [(i["src"], i["dst"]) for i in organiser.build_plan(clips, sessions, new_cfg)["items"]]
        b = [(i["src"], i["dst"]) for i in old.build_plan(clips, sessions, old_cfg)["items"]]
        check(f"same folders and names as before (specs in names {'on' if tag else 'off'})", a == b, f"{a[:2]} vs {b[:2]}")
    check("a fresh install uses General shoot's folder order", api.settings["levels"] == ["shoot", "roll", "orientation"])
    res = organise(api, destination=str(TMP / "d0"), action="copy")
    plan = organiser.build_plan(clips, sessions, {"destination": str(TMP / "d0")})
    old_cols = list(old.write_exports(TMP / "d0", clips, sessions, {}, plan).items())
    check("CSV columns unchanged", all(
        read_csv(res["exports"][k])[0].keys() == read_csv(path)[0].keys() for k, path in old_cols))
    check("CSV file names match the disk", csv_matches_disk(res))

    # ------------------------------------------------------------------ 2
    print("\n2. Empty fields with renaming on: no Unknown folders, camera names kept")
    p = api.preview({"destination": str(TMP / "d_empty"), "rename_files": True,
                     "name_template": organiser.DEFAULT_TEMPLATE, "client": "", "project": ""})
    names = sorted(e["name"] for e in p["examples"])
    check("no Unknown or Untitled folder", not any("Unknown" in e["rel"] or "Untitled" in e["rel"] for e in p["examples"]))
    check("names fall back to the camera's names (date + original)",
          all(e["name"].endswith(e["original"]) or e["name"].split("_", 1)[1].startswith(Path(e["original"]).stem)
              for e in p["examples"]), names)

    # ------------------------------------------------------------------ 3
    print("\n3. Normal names, numbers per folder, copy run")
    d1 = TMP / "d1"
    tpl = "{client}_{project}_{date}_{seq}"
    res = organise(api, destination=str(d1), client="Acme Films", project="Spring Launch", job_ref="J-104",
                   rename_files=True, name_template=tpl, seq_scope="folder", levels=["client", "project", "shoot"])
    files = media_on_disk(d1)
    print("   ", "\n    ".join(files))
    movs = [f for f in files if f.endswith(".mov")]
    check("folders start Acme Films / Spring Launch", all(f.startswith("Acme Films/Spring Launch/") for f in files))
    check("six clips copied, every name from the template", res["processed"] == 6 and all(
        Path(f).name.startswith("Acme Films_Spring Launch_2026-03-14_") for f in movs))
    seqs = [Path(f).stem.rsplit("_", 1)[1] for f in movs]
    check("numbers are zero-padded and unique: 0001…0006", sorted(seqs) == [f"{n:04d}" for n in range(1, 7)], seqs)
    entries = json.loads(Path(res["manifest"]).read_text())["entries"]
    by_orig = {Path(e["src"]).relative_to(src).as_posix(): Path(e["dst"]).name for e in entries if not e.get("sidecar")}
    check("ordered by capture time: card B (filmed first) gets 0001 and 0002",
          by_orig["CardB/T000.mov"].endswith("_0001.mov") and by_orig["CardB/T001.mov"].endswith("_0002.mov")
          and by_orig["CardA/T000.mov"].endswith("_0003.mov"), by_orig)
    sidecar = [Path(e["dst"]).name for e in entries if e.get("sidecar")]
    check("sidecar follows its clip's new name",
          sidecar == [Path(by_orig["CardA/T000.mov"]).stem + ".XML"] and (Path(entries[0]["dst"]).parent / sidecar[0]).is_file(), sidecar)
    check("undo log records every original name and path",
          all(e.get("original_name") == Path(e["src"]).name for e in entries))
    check("CSV file names match the disk", csv_matches_disk(res))
    cat = read_csv(res["exports"]["catalogue"])
    check("catalogue has Client, Project, Job reference and Original filename",
          all(r["Client"] == "Acme Films" and r["Project"] == "Spring Launch" and r["Job reference"] == "J-104"
              and r["Original filename"] in ("T000.mov", "T001.mov", "T002.mov", "T003.mov") for r in cat))
    rcsv = read_csv(res["exports"]["resolve"])
    check("Resolve CSV has Client/Project columns and keywords",
          all(r["Client"] == "Acme Films" and "Acme Films" in r["Keywords"] and "Spring Launch" in r["Keywords"] for r in rcsv))
    check("last Client, Project and template remembered, with recents",
          api.settings["client"] == "Acme Films" and api.settings["name_template"] == tpl
          and api.settings["recent_clients"][0] == "Acme Films" and api.settings["recent_projects"][0] == "Spring Launch")
    saved = json.loads((TMP / "home/Library/Application Support/clipdump/settings.json").read_text())
    check("…and saved to settings.json", saved["client"] == "Acme Films" and saved["recent_projects"] == ["Spring Launch"])

    print("\n4. Running the same job again")
    res2 = organise(api)
    check("nothing copied twice (all already there)", res2["processed"] == 0 and res2["already_there"] == 6, res2)
    check("no new files on disk", media_on_disk(d1) == files)

    print("\n5. New clips added later: numbers carry on, never reused")
    make_clip(src / "CardC" / "T000.mov", 30, "2026-03-14T08:00:00Z")  # filmed earliest of all
    make_clip(src / "CardC" / "T009.mov", 31, "2026-03-14T11:00:00Z")
    scan(api, src)
    res3 = organise(api)
    movs = [f for f in media_on_disk(d1) if f.endswith(".mov")]
    seqs = sorted(Path(f).stem.rsplit("_", 1)[1] for f in movs)
    check("two new files numbered 0007 and 0008 (not 0001)", res3["processed"] == 2 and seqs == [f"{n:04d}" for n in range(1, 9)], seqs)
    check("the earlier files are untouched", all(f in media_on_disk(d1) for f in files))

    # ------------------------------------------------------------------ 6
    print("\n6. A destination that already has files: job-wide numbers, nothing overwritten")
    d2 = TMP / "d2"
    (d2 / "Old Stuff").mkdir(parents=True)
    (d2 / "Old Stuff" / "Acme Films_Spring Launch_0041.mov").write_text("someone else's file")
    (d2 / "Acme Films_Spring Launch_0042.mov").write_text("another")
    (d2 / "Acme Films_Other Project_0099.mov").write_text("different project: its numbers don't count")
    before = {p: p.read_text() for p in d2.rglob("*.mov")}
    res = organise(api, destination=str(d2), name_template="{client}_{project}_{seq}", seq_scope="job", levels=[])
    seqs = sorted(int(Path(f).stem.rsplit("_", 1)[1]) for f in media_on_disk(d2) if f.count("/") == 0 and "Spring" in f)
    check("new numbers start after the highest one already there (43…)", seqs[:2] == [42, 43] and seqs[-1] == 50, seqs)
    check("existing files untouched", all(p.read_text() == t for p, t in before.items()))
    check("CSV file names match the disk", csv_matches_disk(res))

    # ------------------------------------------------------------------ 7
    print("\n7. Slashes and odd characters typed into the fields")
    d3 = TMP / "d3"
    res = organise(api, destination=str(d3), client="AC/DC: Live*?", project=" ..hidden. ", job_ref="  ",
                   name_template="{client}/{project}_{original}", seq_scope="folder", levels=["client", "project"],
                   root_folder="{client} - {project} - {job}")
    files = media_on_disk(d3)
    print("   ", "\n    ".join(files[:3]))
    check("one top folder, then one per field (no extra folders from the slash)",
          all(f.count("/") == 3 for f in files) and all(f.startswith("AC-DC- Live- - hidden/AC-DC- Live-/hidden/") for f in files), files[:2])
    check("no name starts with a dot or ends with a space or dot",
          all(not part.startswith(".") and part == part.strip(" .") for f in files for part in Path(f).parts))
    check("template slash became '-' in the name", all(Path(f).name.startswith("AC-DC- Live--hidden_") for f in files if f.endswith(".mov")))
    check("CSV file names match the disk", csv_matches_disk(res))

    # ------------------------------------------------------------------ 8
    print("\n8. Very long names")
    d4 = TMP / ("deep" * 30) / ("folder" * 30)
    long_client = "Très Longue Société 🎬 " * 20
    res = organise(api, destination=str(d4), client=long_client, project="P" * 300, job_ref="",
                   name_template="{client}_{project}_{date}_{camera}_{original}_{seq}", root_folder="", levels=["client", "project"])
    files = [d4 / f for f in media_on_disk(d4)]
    check("every name fits macOS (≤ 255 bytes) and every path ≤ 1000 bytes",
          files and all(len(f.name.encode()) <= 255 and len(str(f).encode()) <= 1000 for f in files))
    check("original name and number survive the shortening",
          all(f.stem.rsplit("_", 2)[-2].startswith("T0") and f.stem[-4:].isdigit() for f in files if f.suffix == ".mov"),
          [f.name for f in files][:2])
    check("all clips copied", res["processed"] == len(api.scanner.clips) and not res["errors"], res["errors"])

    # ------------------------------------------------------------------ 9
    print("\n9. Names that only differ by upper/lower case")
    d5 = TMP / "d5"
    d5.mkdir()
    (d5 / "acme.mov").write_text("already here, lower case")
    res = organise(api, destination=str(d5), client="ACME", project="", name_template="{client}", levels=[])
    names = sorted(Path(f).name for f in media_on_disk(d5))
    check("no file overwritten; clashes get -1, -2 …", (d5 / "acme.mov").read_text() == "already here, lower case"
          and len({n.casefold() for n in names}) == len(names) == len(api.scanner.clips) + 1 + 1, names)  # + sidecar + old file
    check("CSV file names match the disk", csv_matches_disk(res))

    # ------------------------------------------------------------------ 10
    print("\n10. Undo a renamed copy run")
    u = api.undo(res["manifest"])
    check("copies removed, original files untouched", u["ok"] and u["removed"] == len(api.scanner.clips)
          and media_on_disk(d5) == ["acme.mov"] and len(list(src.rglob("*.mov"))) == len(api.scanner.clips), u)

    # ------------------------------------------------------------------ 11
    print("\n11. Move with renaming, then undo")
    msrc = TMP / "move_src"
    shutil.copytree(src, msrc)
    before = sorted(str(p.relative_to(msrc)) for p in msrc.rglob("*") if p.is_file())
    mapi = fresh_api(msrc)
    d6 = TMP / "d6"
    res = organise(mapi, destination=str(d6), action="move", client="Acme", project="Move Test",
                   name_template="{project}_{seq}", seq_scope="job", levels=["client"], root_folder="")
    moved = media_on_disk(d6)
    check("every clip moved and renamed", res["processed"] == len(mapi.scanner.clips) and not list(msrc.rglob("*.mov"))
          and all(Path(f).name.startswith("Move Test_") for f in moved), moved)
    check("sidecar moved with its clip's new name", sum(f.endswith(".XML") for f in moved) == 1
          and Path([f for f in moved if f.endswith(".XML")][0]).stem in {Path(f).stem for f in moved if f.endswith(".mov")})
    check("CSV file names match the disk", csv_matches_disk(res))
    check("app remembers the camera name after the move",
          all(c.get("original_name", "").startswith("T0") for c in mapi.scanner.clips))
    u = mapi.undo(res["manifest"])
    after = sorted(str(p.relative_to(msrc)) for p in msrc.rglob("*") if p.is_file())
    check("undo puts every file back under its original name and folder", u["ok"] and after == before, (before, after))
    check("destination left empty of media", media_on_disk(d6) == [])
    check("clips in the app point at their original names again",
          all("original_name" not in c and Path(c["path"]).exists() for c in mapi.scanner.clips))

    # ------------------------------------------------------------------ 12
    print("\n12. build_plan writes nothing to disk")
    d7 = TMP / "d7_never_created"
    organiser.build_plan(clips, sessions, {"destination": str(d7), "rename_files": True, "name_template": tpl,
                                           "client": "X", "root_folder": "{client}"})
    check("destination folder not created by planning", not d7.exists())

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
