"""Checks Organise presets (clipsort/presets.py and the preset methods on Api), using synthetic clips.

Run it with:   .venv/bin/python tests/presets_test.py

It covers:
  - every built-in preset gives the expected folder tree, and applying one never starts a run
  - applying any preset leaves the action on Copy, even if Move was chosen (or a file says "move")
  - save as new, update, rename, duplicate and delete (with Undo), and name conflicts
  - the "Modified" indicator, and that a built-in preset can never be overwritten
  - a restart: the last-used preset comes back, and Clipdump starts in Copy
  - a corrupted or empty presets.json: built-ins only, the broken file is kept, nothing crashes
  - importing files with unknown folder levels, oversized values, HTML in the name, extra keys
  - presets that remember the destination and presets that don't
  - hidden job fields aren't used in names or folders
  - the default preset for new imports, and that unsaved changes are never thrown away for it
  - a run records the preset in the undo log and history, and undo still works

It never touches your real footage or Clipdump's real settings: everything happens in a temporary
folder, which is deleted at the end.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-presets-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import organiser, presets  # noqa: E402
from clipsort import server  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return ok


def make_clip(path: Path, i: int, when: str, size: str = "320x180") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=2.5,hue=h={i * 23}",
                    "-f", "lavfi", "-i", f"sine=frequency={220 + i * 30}:duration=2.5",
                    "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    "-metadata", f"creation_time={when}", str(path)], check=True)


def make_source(folder: Path) -> None:
    """Two shoots: three clips in March (one of them vertical) and two in April."""
    make_clip(folder / "M1.mov", 0, "2026-03-14T10:10:00Z")
    make_clip(folder / "M2.mov", 1, "2026-03-14T10:20:00Z")
    make_clip(folder / "M3.mov", 2, "2026-03-14T10:30:00Z", size="180x320")
    make_clip(folder / "A1.mov", 3, "2026-04-02T16:00:00Z")
    make_clip(folder / "A2.mov", 4, "2026-04-02T16:10:00Z")


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def paths(tree: dict, prefix=()) -> list[tuple]:
    """Every folder path in a preview tree, e.g. ("2026-03", "Unknown location", "Vertical")."""
    out = []
    for k, v in tree.items():
        if k == "__files__":
            continue
        out.append(prefix + (k,))
        out += paths(v, prefix + (k,))
    return out


def leaves(tree: dict) -> list[tuple]:
    every = paths(tree)
    return sorted(p for p in every if not any(q[:len(p)] == p and len(q) > len(p) for q in every))


def preview(api: Api, dest: Path, **extra) -> dict:
    p = api.preview({"destination": str(dest), **extra})
    assert p["ok"], p
    return p


def by_name(api: Api, name: str) -> dict:
    return next(p for p in api.list_presets()["presets"] if p["name"] == name)


def run(api: Api, dest: Path) -> dict:
    api.settings["destination"] = str(dest)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


def main() -> int:
    print(f"Making synthetic clips in {TMP} …")
    src = TMP / "source"
    make_source(src)
    dest = TMP / "dest"
    dest.mkdir()
    store_file = presets.presets_file()

    api = Api()
    scan(api, src)
    shoots = sorted(s["name"] for s in api.scanner.sessions)
    check("the synthetic set has 5 clips in 2 shoots", len(api.scanner.clips) == 5 and len(shoots) == 2,
          (len(api.scanner.clips), shoots))

    print("\nFirst start")
    st = api.list_presets()
    check("two built-in presets, none of your own",
          [p["name"] for p in st["presets"]] == ["General shoot", "Client project"])
    check("a fresh install starts on General shoot", st["current"] == "builtin-default")
    check("no presets.json until something is saved", not store_file.exists())
    check("the current settings match a built-in, so nothing shows as modified", st["modified"] == [], st["modified"])

    print("\nBuilt-in presets give the expected folders (and never start a run)")
    # What each built-in should give, worked out from the clips themselves (a synthetic tone can
    # read as speech, so a clip may be A-Roll), with Client and Project empty.
    shoot_of = {s["id"]: s["name"] for s in api.scanner.sessions}
    rows = [{"shoot": shoot_of[c["session_id"]], "roll": c.get("roll_override") or c.get("roll_auto") or "B-Roll",
             "orientation": c["orientation"], "month": c["created"][:7], "date": c["created"][:10],
             "location": "Unknown location"} for c in api.scanner.clips]
    tree_of = lambda levels: {tuple(r[lv] for lv in levels) for r in rows}
    check("the clips include a vertical one and two months", {r["orientation"] for r in rows} == {"Horizontal", "Vertical"}
          and {r["month"] for r in rows} == {"2026-03", "2026-04"})
    expected = {
        "builtin-default": tree_of(["shoot", "roll", "orientation"]),
        "builtin-client": tree_of(["shoot", "roll", "orientation"]),   # Client and Project skipped while empty
    }
    for builtin in presets.builtin_presets():
        api.settings["action"] = "move"  # Move chosen before switching: the preset must put Copy back
        api.apply_preset(builtin["id"])
        got = set(leaves(preview(api, dest)["tree"]))
        levels = " › ".join(organiser.LEVELS[lv] for lv in builtin["config"]["levels"])
        check(f"{builtin['name']}: {levels}", got == expected[builtin["id"]], sorted(got))
        check(f"{builtin['name']}: the action is back on Copy", api.settings["action"] == "copy")
        check(f"{builtin['name']}: not modified, and nothing was copied",
              api.list_presets()["modified"] == [] and not any(dest.rglob("*.mov")))

    print("\nClient project with the job fields filled in")
    api.apply_preset("builtin-client")
    api.save_settings({"client": "Acme", "project": "Launch"})
    got = leaves(preview(api, dest)["tree"])
    check("Client › Project › Shoot › A/B Roll › Orientation",
          all(p[:2] == ("Acme", "Launch") and len(p) == 5 for p in got), got)
    check("the job field values don't count as a change to the preset", api.list_presets()["modified"] == [])
    api.apply_preset("builtin-default")
    api.save_settings({"levels": ["client", "shoot"], "job_fields": []})  # job fields hidden
    got = leaves(preview(api, dest)["tree"])
    check("hiding the job fields means no Acme folder", all("Acme" not in p for p in got), got)
    check("…but the typed Client is kept for later", api.settings["client"] == "Acme")
    api.save_settings({"rename_files": True, "name_template": "{client}_{original}"})
    names = {e["name"] for e in preview(api, dest)["examples"]}
    check("a hidden Client isn't used in file names either", all(not n.startswith("Acme") for n in names), names)
    api.apply_preset("builtin-client")
    check("applying a preset doesn't clear the job field values", api.settings["client"] == "Acme")

    print("\nThe Modified indicator")
    api.apply_preset("builtin-default")
    check("just applied: not modified", api.list_presets()["modified"] == [])
    api.save_settings({"levels": ["camera", "roll"], "verify": True})
    check("changed levels and a toggle: modified", api.list_presets()["modified"] == ["levels", "verify"],
          api.list_presets()["modified"])
    r = api.update_preset("builtin-default")
    check("a built-in preset can't be overwritten", not r["ok"] and "built in" in r["message"], r)
    api.save_settings({"action": "move", "client": "Other", "gap_hours": 5.0})
    check("Copy/Move, job values and scan settings never count as changes", api.list_presets()["modified"] == ["levels", "verify"])
    api.save_settings({"action": "copy", "gap_hours": 2.0})

    print("\nSave as new, and name rules")
    r = api.save_preset_as_new("  Camera   sort  ")
    check("saved, with the name trimmed", r["ok"] and by_name(api, "Camera sort")["config"]["levels"] == ["camera", "roll"], r)
    st = api.list_presets()
    check("the new preset is the one in use, and not modified", st["current"] == r["id"] and st["modified"] == [])
    saved = json.loads(store_file.read_text())
    check("presets.json has a schema version and the preset", saved["version"] == presets.SCHEMA_VERSION
          and saved["presets"][0]["name"] == "Camera sort" and saved["last_used"] == r["id"])
    check("the preset doesn't store Copy/Move or job values",
          not {"action", "client", "project", "job_ref", "gap_hours", "geocode"} & set(saved["presets"][0]["config"]))
    check("no temporary files left behind", [f.name for f in store_file.parent.glob(".presets-*")] == [])
    for bad, why in (("camera SORT", "already"), ("general SHOOT", "already"), ("   ", "name"), ("x" * 61, "60")):
        r = api.save_preset_as_new(bad)
        check(f"refused {bad[:20]!r}: {r.get('message')}", not r["ok"] and why in r["message"], r)

    print("\nUpdate (and its Undo)")
    cam = by_name(api, "Camera sort")
    api.save_settings({"levels": ["camera", "fps"]})
    check("modified after changing levels", api.list_presets()["modified"] == ["levels"])
    r = api.update_preset(cam["id"])
    check("updated", r["ok"] and by_name(api, "Camera sort")["config"]["levels"] == ["camera", "fps"])
    check("not modified any more", api.list_presets()["modified"] == [])
    u = api.restore_preset({"preset": r["previous"]})
    check("Undo puts the old levels back", u["ok"] and by_name(api, "Camera sort")["config"]["levels"] == ["camera", "roll"])

    print("\nRename")
    r = api.rename_preset(cam["id"], "General SHOOT")
    check("can't take a built-in name (any case)", not r["ok"] and "already" in r["message"], r)
    r = api.rename_preset(cam["id"], "Cameras")
    check("renamed", r["ok"] and by_name(api, "Cameras")["id"] == cam["id"])
    r = api.rename_preset("builtin-client", "Mine")
    check("built-in presets can't be renamed", not r["ok"])

    print("\nDuplicate")
    api.apply_preset("builtin-client")
    api.save_settings({"verify": True})  # an unsaved change, to check it survives
    r = api.duplicate_preset("builtin-client")
    dup = by_name(api, "Client project copy")
    check("a built-in can be duplicated: “Client project copy”", r["ok"] and dup["id"] == r["id"])
    check("the copy is in use, the screen didn't change, and the unsaved change shows on the copy",
          api.list_presets()["current"] == dup["id"] and api.settings["verify"] is True
          and api.list_presets()["modified"] == ["verify"])
    r = api.duplicate_preset("builtin-client")
    check("a second copy gets “copy 2”", r["ok"] and by_name(api, "Client project copy 2"))
    r = api.duplicate_preset("builtin-client", "Cameras")
    check("a duplicate can't take a used name", not r["ok"] and "already" in r["message"])

    print("\nDelete (and its Undo)")
    before = [p["name"] for p in api.list_presets()["presets"]]
    api.apply_preset(dup["id"])
    api.set_default_preset(dup["id"])
    r = api.delete_preset(dup["id"])
    check("deleted", r["ok"] and "Client project copy" not in [p["name"] for p in api.list_presets()["presets"]])
    check("it was in use and the import default: both cleared",
          api.presets["last_used"] is None and api.presets["default_id"] is None)
    check("source footage untouched", len(list(src.glob("*.mov"))) == 5)
    u = api.restore_preset(r["deleted"])
    check("Undo brings it back in the same place, still in use and still the default",
          u["ok"] and [p["name"] for p in api.list_presets()["presets"]] == before
          and api.presets["last_used"] == dup["id"] and api.presets["default_id"] == dup["id"])
    check("built-in presets can't be deleted", not api.delete_preset("builtin-default")["ok"])
    api.set_default_preset(None)

    print("\nRemembering the destination")
    dest_a, dest_b = TMP / "drive-a", TMP / "drive-b"
    dest_a.mkdir(); dest_b.mkdir()
    api.apply_preset("builtin-default")
    api.save_settings({"destination": str(dest_a), "remember_destination": True})
    holiday = api.save_preset_as_new("Holiday drive")["id"]
    check("saved with its destination", by_name(api, "Holiday drive")["config"]["destination"] == str(dest_a))
    api.apply_preset("builtin-default")
    api.save_settings({"remember_destination": False})
    plain = api.save_preset_as_new("No destination")["id"]
    check("a preset that doesn't remember one stores no path", by_name(api, "No destination")["config"]["destination"] == "")
    api.save_settings({"destination": str(dest_b)})
    check("changing the destination doesn't modify a preset that doesn't remember it", api.list_presets()["modified"] == [])
    api.apply_preset(holiday)
    check("applying the holiday preset sets its destination", api.settings["destination"] == str(dest_a))
    api.save_settings({"destination": str(dest_b)})
    check("…and changing it then shows as modified", api.list_presets()["modified"] == ["destination"])
    api.apply_preset(plain)
    check("applying a preset without one leaves the destination alone", api.settings["destination"] == str(dest_b))

    print("\nRestart")
    api.apply_preset(holiday)
    api.save_settings({"action": "move"})
    current = api.list_presets()["current"]
    api2 = Api()
    check("the last-used preset is selected again", api2.list_presets()["current"] == current == holiday)
    check("its settings are still there", api2.settings["levels"] == ["shoot", "roll", "orientation"]
          and api2.settings["destination"] == str(dest_a))
    check("Clipdump starts in Copy even though Move was chosen last time", api2.settings["action"] == "copy")
    check("your presets are all there", [p["name"] for p in api2.list_presets()["presets"]]
          == [p["name"] for p in api.list_presets()["presets"]])

    print("\nExport and import")
    out = TMP / "exported" / "holiday"
    out.parent.mkdir()
    r = api.export_preset(holiday, str(out))
    exported = Path(r["path"])
    check("exported to a .json file", r["ok"] and exported.name == "holiday.json" and exported.is_file(), r)
    data = json.loads(exported.read_text())
    check("the file holds the name and settings only",
          set(data) == {"clipdump_preset", "name", "exported", "config"} and "action" not in data["config"])
    r = api.import_preset(path=str(exported))
    check("importing it again gives “Holiday drive imported”", r["ok"] and r["name"] == "Holiday drive imported", r)
    check("importing doesn't switch to it", api.list_presets()["current"] == holiday)
    r = api.export_preset(holiday)
    check("browser mode gets the file's text back", r["ok"] and json.loads(r["text"])["name"] == "Holiday drive")

    print("\nImporting untrusted files")
    nasty = {
        "clipsort_preset": 1,
        "name": "<img src=x onerror=alert(1)> " + "Z" * 300,
        "config": {
            "levels": ["month", "drone_shots", "location", "location", 42, "orientation"],
            "name_template": "{original}" * 2000,
            "verify": "yes please",
            "seq_scope": "forever",
            "job_fields": ["client", "password"],
            "action": "move",          # not a preset key: must be ignored
            "client": "Evil Corp",     # job values are never part of a preset
            "remember_destination": True, "destination": "/Volumes/Nowhere/Library",
            "__proto__": {"x": 1},
        },
        "extra": "ignored",
    }
    r = api.import_preset(text=json.dumps(nasty))
    imp = next(p for p in api.list_presets()["presets"] if p["id"] == r.get("id"))
    check("imported, with notes in plain English", r["ok"] and len(r["notes"]) >= 5, r.get("notes"))
    check("unknown and repeated folder levels dropped", imp["config"]["levels"] == ["month", "location", "orientation"], imp["config"]["levels"])
    check("…and the note names the unknown level", any("drone_shots" in n for n in r["notes"]), r["notes"])
    check(f"name cut to {presets.MAX_NAME} characters, kept as plain text",
          len(imp["name"]) <= presets.MAX_NAME and imp["name"].startswith("<img src=x"), imp["name"])
    check("template cut to 200 characters", len(imp["config"]["name_template"]) == presets.MAX_TEXT)
    check("bad values fall back to defaults", imp["config"]["verify"] is False and imp["config"]["seq_scope"] == "folder")
    check("unknown job field ignored", imp["config"]["job_fields"] == ["client"])
    check("unknown keys ignored", not {"action", "client", "__proto__"} & set(imp["config"]))
    check("a destination that isn't on this Mac is mentioned", any("isn't on this Mac" in n for n in r["notes"]))
    api.save_settings({"client": "Acme"})
    api.apply_preset(imp["id"])
    check("applying it: still Copy, and the Client is still ours", api.settings["action"] == "copy" and api.settings["client"] == "Acme")
    for text, why in (("not json at all", "JSON"), ("[1, 2, 3]", "isn't a Clipdump preset"),
                      ('{"name": "x"}', "no folder"), ('{"config": {}, "name": "' + "a" * 70000 + '"}', "too big")):
        r = api.import_preset(text=text)
        check(f"refused: {r.get('message')}", not r["ok"] and why in r["message"], r)
    big = TMP / "big.json"
    big.write_text(" " * 70_000)
    check("an oversized file on disk is refused without reading it", not api.import_preset(path=str(big))["ok"])
    r = api.import_preset(text=json.dumps({"config": {"levels": ["date"]}}))
    check("a file with no name becomes “Imported preset”", r["ok"] and r["name"] == "Imported preset")

    print("\nCorrupted presets.json")
    good = store_file.read_text()
    store_file.write_text('{"version": 1, "presets": [ {"name": "half writ')
    api3 = Api()
    st = api3.list_presets()
    kept = sorted(store_file.parent.glob("presets.unreadable-*.json"))
    check("Clipdump starts with the built-in presets", [p["name"] for p in st["presets"]] == ["General shoot", "Client project"])
    check("the broken file was kept, not deleted", len(kept) == 1 and "half writ" in kept[0].read_text())
    check("a plain-English note explains what happened", st["notes"] and "couldn't be read" in st["notes"][0], st["notes"])
    check("the note is only shown once", api3.list_presets()["notes"] == [])
    check("saving works again afterwards", api3.save_preset_as_new("Fresh start")["ok"])
    store_file.write_text("")
    st = Api().list_presets()
    check("an empty file: built-ins only, no fuss", len(st["presets"]) == 2 and st["notes"] == [])
    old = json.loads(good)
    old["presets"][0]["config"]["levels"] = ["shoot", "weather", "roll"]  # a level a future version removed
    old["presets"].append({"name": 12})
    store_file.write_text(json.dumps(old))
    api4 = Api()
    st = api4.list_presets()
    check("an old preset with a removed level still loads, without it",
          st["presets"][2]["config"]["levels"] == ["shoot", "roll"], st["presets"][2]["config"]["levels"])
    check("…with a note", any("weather" in n for n in st["notes"]), st["notes"])

    print("\nUpgrading from a version with four built-in presets")
    # Earlier versions also had "City / reels B-roll" (builtin-reels) and "Travel / holiday"
    # (builtin-travel). Here the last-used and import-default presets were those, and there's a
    # copy someone made of Travel / holiday.
    keep = store_file.read_text()
    store_file.write_text(json.dumps({"version": presets.SCHEMA_VERSION, "last_used": "builtin-reels",
        "default_id": "builtin-travel", "presets": [{"id": "u-0123456789abcdef", "name": "Travel / holiday copy",
        "config": {"levels": ["location", "date", "roll"], "job_fields": []}}]}))
    up = Api()
    st = up.list_presets()
    check("a removed last-used preset falls back to General shoot", st["current"] == "builtin-default", st["current"])
    check("a removed import default is quietly cleared", st["default_id"] is None)
    check("…with no error or note", st["notes"] == [], st["notes"])
    copy = by_name(up, "Travel / holiday copy")
    check("a copy of a removed built-in keeps its own folders",
          copy and copy["config"]["levels"] == ["location", "date", "roll"] and copy["config"]["job_fields"] == [])
    up.apply_preset(copy["id"])
    check("…and still works", up.settings["levels"] == ["location", "date", "roll"] and up.list_presets()["modified"] == [])
    old_export = {"clipsort_preset": 1, "name": "City / reels B-roll",
                  "config": {"levels": ["month", "location", "orientation"], "job_fields": []}}
    r = up.import_preset(text=json.dumps(old_export))
    imp = by_name(up, "City / reels B-roll")
    check("an exported old built-in imports as your own preset, name kept",
          r["ok"] and imp and not imp["builtin"] and imp["config"]["levels"] == ["month", "location", "orientation"], r)
    store_file.write_text(keep)

    print("\nDefault preset for new imports")
    api4.apply_preset("builtin-default")
    api4.set_default_preset("builtin-client")
    r = api4.scan(str(src))
    while api4.scanner.progress.get("state") == "scanning":
        time.sleep(0.1)
    check("a new scan switches to it", r["preset"] == {"applied": True, "name": "Client project"}
          and api4.list_presets()["current"] == "builtin-client", r)
    api4.apply_preset("builtin-default")
    api4.save_settings({"levels": ["camera"]})
    r = api4.scan(str(src))
    while api4.scanner.progress.get("state") == "scanning":
        time.sleep(0.1)
    check("unsaved changes are kept instead", r["preset"]["applied"] is False
          and api4.settings["levels"] == ["camera"], r)

    print("\nA run records its preset; undo is unchanged")
    api5 = Api()
    scan(api5, src)
    api5.apply_preset("builtin-client")
    run_dest = TMP / "run-dest"
    res = run(api5, run_dest)
    manifest = json.loads(Path(res["manifest"]).read_text())
    check("5 clips copied", res["processed"] == 5, res)
    check("the undo log records the preset", manifest.get("preset", {}).get("name") == "Client project"
          and manifest["preset"]["modified"] is False, manifest.get("preset"))
    check("the result says so too", res["preset"]["name"] == "Client project")
    hist = api5.history(str(run_dest))
    check("Settings › History shows it", hist and hist[0]["preset"] == "Client project", hist)
    api5.save_settings({"verify": True})
    res2 = run(api5, TMP / "run-dest-2")
    check("a modified preset is recorded as modified",
          json.loads(Path(res2["manifest"]).read_text())["preset"] == {"id": "builtin-client", "name": "Client project", "modified": True})
    u = api5.undo(res["manifest"])
    check("undo removes the copies exactly as before", u["ok"] and u["removed"] == 5 and not any(run_dest.rglob("*.mov")), u)
    check("the originals are untouched", len(list(src.glob("*.mov"))) == 5)

    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
