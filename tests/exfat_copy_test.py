"""Checks Organise can copy and move clips onto an exFAT drive (like a Samsung T7 or a card) when the
clips carry macOS file flags, using synthetic clips.

Run it with:   .venv/bin/python tests/exfat_copy_test.py

Why: on 3 Dec 2026 every copy from a Desktop folder to the T7 failed with "Invalid argument".
Files on an iCloud-synced Desktop carry a "tracked" flag, the copy step passed it on with
shutil.copystat, and exFAT refuses it. A clip whose contents iCloud had moved off the Mac timed out.

It never touches your real footage, drives or settings: a throwaway home folder, small clips made
with the bundled ffmpeg, and a 64 MB exFAT disk image, all deleted at the end.

What it checks:
  - the old way (shutil.copystat) really fails on exFAT with a flagged file, so this test can catch it
  - Copy onto exFAT works with flagged clips, keeps each clip's modified date, and Undo removes them
  - Move onto exFAT works with flagged clips, and Undo puts them back
  - a copy that fails on a clip stored only in iCloud says so in plain English
"""

import errno
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-exfat-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import organiser  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

UF_TRACKED = 0x40  # the flag macOS puts on files in an iCloud-synced Desktop or Documents folder
VOLNAME = "CDEXFATTEST"  # exFAT names are short
RESULTS: list[bool] = []


def check(label: str, ok, detail="") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not ok else ""))
    RESULTS.append(bool(ok))
    return bool(ok)


def make_exfat() -> Path:
    image = TMP / f"{VOLNAME}.dmg"
    subprocess.run(["hdiutil", "create", "-quiet", "-size", "64m", "-fs", "ExFAT", "-volname", VOLNAME,
                    "-o", str(image)], check=True)
    out = subprocess.run(["hdiutil", "attach", "-nobrowse", "-plist", str(image)], check=True, capture_output=True).stdout
    mounts = [e["mount-point"] for e in plistlib.loads(out)["system-entities"] if "mount-point" in e]
    assert mounts == [f"/Volumes/{VOLNAME}"], mounts
    return Path(mounts[0])


def make_clips(folder: Path) -> list[Path]:
    folder.mkdir(parents=True)
    clips = []
    for i in range(3):
        path = folder / f"DJI_2026113010{i}000_000{i}_D.MP4"
        tmp = folder / f"tmp{i}.mp4"
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", f"creation_time=2026-11-30T10:{i:02d}:00Z",
                        str(tmp)], check=True)
        tmp.rename(path)
        os.utime(path, (1764496800 + i, 1764496800 + i))  # a known modified date
        os.chflags(path, UF_TRACKED)
        clips.append(path)
    return clips


def organise(api: Api, **cfg) -> dict:
    api.settings.update(cfg)
    r = api.organise({})
    assert r["ok"], r
    while api.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    return api.organise_progress()["result"]


def clips_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.MP4") if not p.name.startswith("._"))


def main():
    drive = make_exfat()
    source = TMP / "Desktop" / "Vienna"
    clips = make_clips(source)
    check("the synthetic clips carry the tracked flag", all(c.stat().st_flags & UF_TRACKED for c in clips))

    print("The old way")
    probe = drive / "probe.MP4"
    shutil.copyfile(clips[0], probe)
    try:
        shutil.copystat(clips[0], probe)
        failed = None
    except OSError as e:
        failed = e.errno
    check("shutil.copystat onto exFAT fails with Invalid argument (the bug this test guards)",
          failed == errno.EINVAL, failed)
    probe.unlink()

    api = Api()
    api.settings.update({"levels": ["shoot"], "export_csv": False, "geocode": False, "verify": True})
    api.scanner.reset_progress()
    api.scanner.scan(str(source), {"geocode": False, "gap_hours": 2.0}, [])

    print("Copy onto exFAT")
    dest = drive / "Library"
    res = organise(api, destination=str(dest), action="copy")
    copied = clips_in(dest)
    check("every clip is copied, with no errors", res["processed"] == 3 and not res.get("errors") and len(copied) == 3,
          (res["processed"], res.get("errors")))
    by_name = {c.name: c for c in clips}
    check("each copy keeps its original's modified date",
          all(int(c.stat().st_mtime) == int(by_name[c.name].stat().st_mtime) for c in copied))
    check("no .partial left behind", not list(dest.rglob("*.partial")))
    u = api.undo(res["manifest"])
    check("Undo removes the copies", u.get("ok") and clips_in(dest) == [], clips_in(dest))

    print("Move onto exFAT")
    res = organise(api, destination=str(dest), action="move")
    check("every clip is moved, with no errors", res["processed"] == 3 and not res.get("errors") and len(clips_in(dest)) == 3
          and not any(c.exists() for c in clips), res.get("errors"))
    u = api.undo(res["manifest"])
    check("Undo puts them back", u.get("ok") and all(c.is_file() for c in clips) and clips_in(dest) == [], u)
    api.settings["action"] = "copy"

    print("A clip stored only in iCloud")
    real = organiser.is_in_icloud_only
    organiser.is_in_icloud_only = lambda p: True  # can't make a real dataless file in a test
    os.chmod(clips[0], 0)                          # so reading it fails, as a timed-out download does
    try:
        organiser.Organiser()._copy(clips[0], drive / "x.MP4", verify=False)
        message = ""
    except OSError as e:
        message = organiser.plain_error(e)
    finally:
        os.chmod(clips[0], 0o644)
        organiser.is_in_icloud_only = real
    check("the error says it's in iCloud and how to download it", "iCloud" in message and "Download Now" in message, message)
    check("and leaves nothing on the drive", not (drive / "x.MP4").exists() and not (drive / "x.MP4.partial").exists())


try:
    main()
finally:
    subprocess.run(["hdiutil", "detach", "-force", "-quiet", f"/Volumes/{VOLNAME}"], check=False)
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
