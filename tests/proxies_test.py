"""Checks "Bring camera proxy files along" (keep_proxies), using synthetic clips.

Run it with:   .venv/bin/python tests/proxies_test.py

It never touches your real footage or settings: a throwaway home folder and small clips made with
the bundled ffmpeg, all in a temporary folder deleted at the end.

What it checks:
  - .LRF / .LRV files are never listed as clips in Review
  - off (the default): proxies stay where they are and the plan is exactly as before
  - on, Copy: each proxy lands next to its clip (DJI same name .LRF, GoPro GL….LRV), the source is
    untouched, a clip without a proxy is unaffected, they count towards the bytes and the space check,
    they're logged as companions (not counted as clips), and Undo removes them
  - on, with renaming: the proxy takes the clip's new name with its own ending
  - on, Move: the proxy moves too, and Undo puts both back
  - presets remember the switch, and changing it reads as a change from the preset
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-proxies-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import organiser, presets  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return bool(ok)


def make_clip(path: Path, i: int, seconds: float = 2.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"tmp{i}.mp4")
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", f"creation_time=2026-11-13T21:{10 + i:02d}:00Z",
                    str(tmp)], check=True)
    tmp.rename(path)


def make_card(folder: Path) -> dict:
    """A DJI clip with its .LRF, a GoPro clip with its GL….LRV, and a DJI clip without a proxy."""
    names = {"dji": "DJI_20261113211700_0072_D.MP4", "gopro": "GX010123.MP4", "plain": "DJI_20261113212000_0073_D.MP4"}
    make_clip(folder / names["dji"], 0)
    make_clip(folder / names["gopro"], 1)
    make_clip(folder / names["plain"], 2)
    make_clip(folder / "DJI_20261113211700_0072_D.LRF", 3, 1.0)   # DJI: the same name, .LRF
    make_clip(folder / "GL010123.LRV", 4, 1.0)                    # GoPro: GL instead of GX, .LRV
    return names


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def organise(api: Api, **cfg) -> dict:
    api.settings.update(cfg)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    p = api.organise_progress()
    assert p["state"] == "done", p
    return p["result"]


def files(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*")
                  if p.is_file() and organiser.RUNS_DIR not in p.parts and not p.name.startswith(("clipdump-", ".")))


def main():
    card = TMP / "card"
    names = make_card(card)
    api = Api()
    api.settings.update({"levels": ["shoot"], "export_csv": False, "geocode": False})
    scan(api, card)

    print("Scanning")
    listed = sorted(c["name"] for c in api.scanner.clips)
    check("proxy files are never listed as clips", listed == sorted(names.values()), listed)

    print("Off (the default)")
    check("keep_proxies is off for a fresh install", api.settings.get("keep_proxies") is False)
    from clipsort.server import DEFAULT_SETTINGS
    check("online neighbourhood names are off for a fresh install", DEFAULT_SETTINGS["geocode"] is False)
    dest = TMP / "lib-off"
    plan = api.preview({"destination": str(dest)})
    res = organise(api, destination=str(dest))
    on_disk = files(dest)
    check("only the three clips are copied, no proxies", len(on_disk) == 3 and not any(n.endswith((".LRF", ".LRV")) for n in on_disk), on_disk)
    check("the preview's total is the clips alone", plan["total_bytes"] == sum(c["size"] for c in api.scanner.clips), plan["total_bytes"])

    print("On, Copy")
    dest = TMP / "lib-on"
    api.settings["keep_proxies"] = True
    plan = api.preview({"destination": str(dest)})
    lrf_size = (card / "DJI_20261113211700_0072_D.LRF").stat().st_size + (card / "GL010123.LRV").stat().st_size
    check("the preview's total includes the proxies (so the space check does too)",
          plan["total_bytes"] == sum(c["size"] for c in api.scanner.clips) + lrf_size, (plan["total_bytes"], lrf_size))
    res = organise(api, destination=str(dest))
    on_disk = files(dest)
    shoot = Path(on_disk[0]).parent
    expect = sorted(str(shoot / n) for n in [*names.values(), "DJI_20261113211700_0072_D.LRF", "GL010123.LRV"])
    check("each proxy lands next to its clip, with its own name", on_disk == expect, on_disk)
    check("the proxies' sources are still on the card", (card / "DJI_20261113211700_0072_D.LRF").is_file() and (card / "GL010123.LRV").is_file())
    check("the copied proxy is identical", (dest / shoot / "GL010123.LRV").read_bytes() == (card / "GL010123.LRV").read_bytes())
    check("the run counts 3 clips, not the proxies", res["processed"] == 3, res["processed"])
    p = api.organiser.snapshot()
    check("the progress reached every byte, proxies included", p["bytes_done"] == p["bytes_total"] == plan["total_bytes"], (p["bytes_done"], p["bytes_total"]))
    manifest = json.loads(Path(res["manifest"]).read_text())
    proxies = [e for e in manifest["entries"] if e.get("proxy")]
    check("the undo log lists both proxies as companions", len(proxies) == 2 and all(e.get("sidecar") for e in proxies), proxies)
    check("History counts 3 clips", api.history(str(dest))[0]["count"] == 3)
    u = api.undo(res["manifest"])
    check("Undo removes the clips and the proxies", u.get("ok") and files(dest) == [], files(dest))

    print("On, with renaming")
    dest = TMP / "lib-renamed"
    res = organise(api, destination=str(dest), rename_files=True, name_template="{date}_{seq}")
    on_disk = files(dest)
    clips = [n for n in on_disk if n.endswith(".MP4")]
    lrf = [n for n in on_disk if n.endswith((".LRF", ".LRV"))]
    stems = {Path(n).stem for n in clips}
    check("each proxy takes its clip's new name, keeping its own ending",
          len(lrf) == 2 and all(Path(n).stem in stems for n in lrf) and {Path(n).suffix for n in lrf} == {".LRF", ".LRV"}, on_disk)
    api.undo(res["manifest"])
    api.settings["rename_files"] = False

    print("On, Move")
    moved_card = TMP / "card2"
    shutil.copytree(card, moved_card)
    scan(api, moved_card)
    dest = TMP / "lib-move"
    res = organise(api, destination=str(dest), action="move")
    check("the proxy moves with its clip", not (moved_card / "DJI_20261113211700_0072_D.LRF").exists()
          and any(n.endswith("DJI_20261113211700_0072_D.LRF") for n in files(dest)), files(dest))
    u = api.undo(res["manifest"])
    check("Undo puts the clip and its proxy back", u.get("ok") and (moved_card / "DJI_20261113211700_0072_D.LRF").is_file()
          and (moved_card / names["dji"]).is_file() and files(dest) == [], files(dest))
    api.settings["action"] = "copy"

    print("Presets")
    check("built-in presets have it off", all(p["config"].get("keep_proxies") is False for p in presets.builtin_presets()))
    cfg, _ = presets.clean_config({"levels": ["shoot"], "keep_proxies": True})
    check("a preset can remember it on", cfg["keep_proxies"] is True)
    cfg, notes = presets.clean_config({"levels": ["shoot"], "keep_proxies": "yes"})
    check("a value that isn't on/off falls back to off, with a note", cfg["keep_proxies"] is False and notes, notes)
    check("changing it reads as a change from the preset",
          "keep_proxies" in presets.differences(presets.BASE, dict(presets.BASE, keep_proxies=True)))


try:
    main()
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
