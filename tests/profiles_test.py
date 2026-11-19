"""Checks colour-profile detection, including DJI D-Log 2 and Apple Log 2, using synthetic data.

Run it with:   .venv/bin/python tests/profiles_test.py

Part 1 (no files): the name patterns in logprofiles.py.
  - every profile's usual spellings are found, and the specific name beats the general one
    ("D-Log 2" isn't read as "D-Log", "Apple Log 2" isn't read as "Apple Log")
  - things that must NOT match: "analog", "d-log" glued inside another word, "D-Log 20"
  - Apple's own identifiers (com.apple.rec2020.apple-log / com.apple.apple-wide-gamut.apple-log)
  - Apple Log 2 from its colour tags alone (no primaries, no transfer, BT.2020 matrix)
  - an unknown log ("Something-Log 3") becomes "Log (other)", never the wrong family
  - guesses stay guesses (10-bit untagged DJI = D-Log M, Apple = Apple Log, source "guess")
  - typed profile names are tidied for folder names and CSVs
Part 2 (synthetic clips, throwaway home folder): a real scan.
  - clips whose metadata names each profile, a DJI clip with an .SRT sidecar, and a clip tagged
    the way Apple says Apple Log 2 is tagged
  - a clip cached with old rules and no saved evidence is re-read (metadata only); one with saved
    evidence is re-checked without reading the file; speech results are kept either way
  - a typed profile ("Other…") reaches the folder names and the CSV, tidied

The DJI and Apple strings here are made up to match the documented names. They are NOT copies of
real camera files: see CLAUDE.md (open items) for what has been checked on real footage.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-profiles-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import logprofiles, scanner  # noqa: E402
from clipsort.organiser import safe_name  # noqa: E402
from clipsort.server import Api  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail="") -> bool:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"   ({detail})" if detail and not ok else ""))
    return ok


def named(text: str, brand: str = "") -> str | None:
    return logprofiles.find_named(text, brand)


def detect(**kw) -> tuple[str, str]:
    args = dict(brand="", bit_depth=10, transfer="", primaries="", text="", sidecar="", matrix="")
    args.update(kw)
    return logprofiles.detect(**args)


# ---------------------------------------------------------------------- part 1: patterns
def part1() -> None:
    print("\nName patterns")
    spellings = {
        "D-Log 2": ["D-Log 2", "D-Log2", "D Log 2", "D_Log_2", "DLog2", "dlog_2", "Color mode: D-LOG 2", "d-log-2"],
        "D-Log M": ["D-Log M", "D-LogM", "DLog M", "dlog_m", "color_md : dlog_m"],
        "D-Log": ["D-Log", "DLog", "D_Log", "Color Mode: D-Log", "D-Log 2160p", "D-Log 24fps", "D-Log, 4K"],
        "Apple Log 2": ["Apple Log 2", "AppleLog2", "Apple-Log 2", "apple_log_2", "com.apple.apple-wide-gamut.apple-log"],
        "Apple Log": ["Apple Log", "AppleLog", "Apple-Log", "com.apple.rec2020.apple-log", "Apple Log 2160p"],
        "V-Log": ["V-Log", "V_Log"], "V-Log L": ["V-Log L", "V-LogL"],
        "S-Log3": ["S-Log3", "SLog3"], "F-Log2": ["F-Log2"], "F-Log2 C": ["F-Log2 C"], "F-Log": ["F-Log"],
        "N-Log": ["N-Log"], "C-Log3": ["C-Log3", "Canon Log 3"], "HLG": ["HLG", "ARIB STD-B67"],
    }
    for want, texts in spellings.items():
        for text in texts:
            got = named(text)
            check(f"{text!r} is {want}", got == want, got)

    print("\nThings that must not match a known profile")
    for text in ["analog", "Analog video", "methodlog", "xd-log", "prod-logger", "catalog 2", "dialog"]:
        got = named(text)
        check(f"{text!r} matches nothing", got is None, got)
    for text in ["D-Log 20", "D-Log 3", "Apple Log 3", "Apple Log 20"]:
        got = named(text)
        check(f"{text!r} isn't filed under a known DJI/Apple profile", got is None, got)
        check(f"{text!r} on a 10-bit clip becomes Log (other)", detect(text=text) == ("Log (other)", "metadata"), detect(text=text))

    print("\nSpecific beats general, wherever they are in the text")
    check("D-Log then D-Log 2 in one text: D-Log 2", named("Gamma: D-Log\nColor mode: D-Log 2") == "D-Log 2")
    check("Apple Log then Apple Log 2 in one text: Apple Log 2", named("Apple Log\nApple Log 2") == "Apple Log 2")
    check("the pattern list has D-Log 2 before D-Log M and D-Log",
          [n for n, _ in logprofiles.PATTERNS].index("D-Log 2") < [n for n, _ in logprofiles.PATTERNS].index("D-Log M")
          < [n for n, _ in logprofiles.PATTERNS].index("D-Log"))
    check("the pattern list has Apple Log 2 before Apple Log",
          [n for n, _ in logprofiles.PATTERNS].index("Apple Log 2") < [n for n, _ in logprofiles.PATTERNS].index("Apple Log"))
    check("pickers list D-Log 2 and Apple Log 2 next to their siblings",
          logprofiles.GROUPS["Log"][logprofiles.GROUPS["Log"].index("D-Log 2"):][:3] == ["D-Log 2", "D-Log M", "D-Log"]
          and logprofiles.GROUPS["Log"][logprofiles.GROUPS["Log"].index("Apple Log 2"):][:2] == ["Apple Log 2", "Apple Log"])

    print("\nWhere it was found")
    check("text in metadata: source 'metadata'", detect(text="D-Log 2") == ("D-Log 2", "metadata"))
    check("text in a DJI .SRT sidecar: source 'sidecar'",
          detect(brand="DJI", sidecar="[iso : 100] [color_md : D-Log 2]") == ("D-Log 2", "sidecar"))
    check("D-Log M in a sidecar still works", detect(brand="DJI", sidecar="[color_md : dlog_m]") == ("D-Log M", "sidecar"))

    print("\nApple Log 2 by colour tags (Apple: primaries and transfer absent, matrix BT.2020)")
    apple = dict(brand="Apple iPhone 17 Pro", matrix="BT.2020 non-constant")
    check("Apple, 10-bit, no primaries/transfer, BT.2020 matrix: Apple Log 2 from colour tags",
          detect(**apple) == ("Apple Log 2", "colour tags"), detect(**apple))
    check("same but primaries BT.2020 tagged: not Apple Log 2", detect(**apple, primaries="BT.2020")[0] != "Apple Log 2")
    check("same but a non-Apple camera: not Apple Log 2", detect(brand="Sony", matrix="BT.2020 non-constant")[0] != "Apple Log 2")
    check("same but 8-bit: not Apple Log 2", detect(**apple | {"bit_depth": 8})[0] != "Apple Log 2")
    check("a named profile in the text still wins over tags", detect(**apple, text="Apple Log") == ("Apple Log", "metadata"))

    print("\nField values seen on real clips (the owner's T7, Nov 2026)")
    # DJI Osmo Pocket 4P: ExifTool "Keys:DjiCameraColorGammaSxS" (MediaInfo "comdjicameracolorgammasxs"),
    # while the standard colour tags say BT.709 for both curves.
    pocket = dict(brand="DJI DJI", primaries="BT.709", transfer="BT.709", matrix="BT.709")
    check("Pocket 4P 'D-Log2' with BT.709 tags: D-Log 2", detect(**pocket, text="D-Log2") == ("D-Log 2", "metadata"))
    check("Pocket 4P 'D-Log' with BT.709 tags: D-Log", detect(**pocket, text="D-Log") == ("D-Log", "metadata"))
    # iPhone 16 Pro Max Apple Log (ProRes 422 HQ): ExifTool -u "Track1:Unknown_logs"; MediaInfo says
    # primaries BT.2020, matrix BT.2020 non-constant, no transfer and no bit depth.
    iphone = dict(brand="Apple iPhone 16 Pro Max iPhone 16 Pro Max", primaries="BT.2020", transfer="", matrix="BT.2020 non-constant")
    check("iPhone 16 Pro Max identifier: Apple Log", detect(**iphone, text="com.apple.rec2020.apple-log") == ("Apple Log", "metadata"))
    check("iPhone 16 Pro Max tags alone (BT.2020 primaries): not taken for Apple Log 2",
          detect(**iphone) == ("Apple Log", "guess"), detect(**iphone))

    print("\nGuesses stay guesses")
    check("10-bit untagged DJI: D-Log M, guess", detect(brand="DJI Osmo Pocket 4") == ("D-Log M", "guess"))
    check("10-bit untagged iPhone (BT.709 matrix): Apple Log, guess",
          detect(brand="Apple iPhone 16 Pro Max", matrix="BT.709") == ("Apple Log", "guess"))
    check("8-bit untagged: Rec.709, guess", detect(bit_depth=8) == ("Rec.709", "guess"))

    print("\nTyped profile names")
    for raw, want in [("H-Log 2", "H-Log 2"), ("  my   log ", "my log"), ("=HYPERLINK(1)", "HYPERLINK(1)"),
                      ("@cmd", "cmd"), ("+X", "X"), ("a/b\\c:d", "a b c d"), ("Log, other; x", "Log other x"),
                      ("x" * 60, "x" * 40), ("\x00\x07", None), ("", None), ("   ", None), (None, None)]:
        got = logprofiles.clean_profile_name(raw)
        check(f"{raw!r} becomes {want!r}", got == want, got)
        if got:
            check(f"  and is already a safe folder name", safe_name(got) == got, safe_name(got))

    print("\nEvidence: re-checking without the file")
    ev = logprofiles.make_evidence(brand="DJI", bit_depth=10, transfer="", primaries="", matrix="",
                                   text="Make: DJI\nSerial: 123\nColor Mode: D-Log 2\n" + "noise\n" * 2000,
                                   sidecar="", tags={"PhotoStyle": "x", "Other": "y"})
    check("evidence keeps the line that names the profile", "D-Log 2" in ev["text"])
    check("evidence drops unrelated lines", "Serial" not in ev["text"] and "noise" not in ev["text"])
    check("evidence is small", len(json.dumps(ev)) < 1000, len(json.dumps(ev)))
    check("re-checking from evidence gives the same answer", logprofiles.detect_from_evidence(ev) == ("D-Log 2", "metadata"))


# ---------------------------------------------------------------------- part 2: a real scan
def make_clip(path: Path, *, ten_bit=False, apple_log2_tags=False, make="", model="", comment="") -> None:
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=3"]
    if ten_bit:
        cmd += ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", "-x265-params", "log-level=error"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if apple_log2_tags:
        cmd += ["-colorspace", "bt2020nc"]  # matrix only: primaries and transfer left out, as Apple describes
    meta = {"com.apple.quicktime.make": make, "com.apple.quicktime.model": model, "comment": comment}
    cmd += ["-movflags", "use_metadata_tags"]
    for k, v in meta.items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    subprocess.run(cmd + [str(path)], check=True)


def scan(api: Api, folder: Path) -> None:
    api.scanner.reset_progress()
    api.scanner.scan(str(folder), {"geocode": False, "gap_hours": 2.0}, [])
    assert api.scanner.progress["state"] == "done", api.scanner.progress


def by_name(api: Api) -> dict:
    return {c["name"]: c for c in api.scanner.clips}


def part2() -> None:
    print(f"\nA real scan of synthetic clips in {TMP}")
    src = TMP / "source"
    src.mkdir()
    named_clips = {"DLOG2.mov": "D-Log 2", "DLOGM.mov": "D-Log M", "DLOG.mov": "D-Log",
                   "AL2.mov": "Apple Log 2", "AL.mov": "Apple Log", "OTHER.mov": "Something-Log 3"}
    for name, text in named_clips.items():
        make_clip(src / name, comment=f"Colour profile: {text}", ten_bit=name == "OTHER.mov")
    make_clip(src / "DJI_0001.mov", ten_bit=True, make="DJI", model="Osmo Pocket 4")
    (src / "DJI_0001.SRT").write_text("1\n00:00:00,000 --> 00:00:00,033\n[iso : 100] [shutter : 1/50.0] [color_md : D-Log 2]\n")
    make_clip(src / "IMG_0001.mov", ten_bit=True, apple_log2_tags=True, make="Apple", model="iPhone 17 Pro")
    make_clip(src / "IMG_0002.mov", ten_bit=True, make="Apple", model="iPhone 16 Pro Max")
    # A ProRes clip: MediaInfo may leave out its bit depth, which clipdump fills in (10-bit).
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=3",
                    "-c:v", "prores_ks", "-profile:v", "3", "-movflags", "use_metadata_tags",
                    "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 16 Pro Max",
                    str(src / "IMG_0003.mov")], check=True)

    api = Api()
    scan(api, src)
    clips = by_name(api)
    want = {"DLOG2.mov": ("D-Log 2", "metadata"), "DLOGM.mov": ("D-Log M", "metadata"), "DLOG.mov": ("D-Log", "metadata"),
            "AL2.mov": ("Apple Log 2", "metadata"), "AL.mov": ("Apple Log", "metadata"),
            "OTHER.mov": ("Log (other)", "metadata"), "DJI_0001.mov": ("D-Log 2", "sidecar"),
            "IMG_0001.mov": ("Apple Log 2", "colour tags"), "IMG_0002.mov": ("Apple Log", "guess")}
    for name, (profile, source) in want.items():
        c = clips[name]
        check(f"{name}: {profile} ({source})", (c["profile"], c["profile_source"]) == (profile, source),
              (c["profile"], c["profile_source"], c.get("matrix")))
    check("a ProRes 422 HQ clip counts as 10-bit", clips["IMG_0003.mov"]["bit_depth"] == 10, clips["IMG_0003.mov"]["bit_depth"])
    check("  …so an untagged iPhone ProRes clip is guessed Apple Log, not Rec.709",
          (clips["IMG_0003.mov"]["profile"], clips["IMG_0003.mov"]["profile_source"]) == ("Apple Log", "guess"),
          (clips["IMG_0003.mov"]["profile"], clips["IMG_0003.mov"]["profile_source"]))
    check("every video clip has saved evidence and the current rules version",
          all(c.get("profile_evidence") and c.get("profile_rules") == logprofiles.RULES_VERSION for c in clips.values()))

    print("\nClips cached with older rules")
    cache_file = scanner._CACHE_FILE
    cache = json.loads(cache_file.read_text())
    key = {c["name"]: c["id"] for c in api.scanner.clips}
    old = cache[key["DLOG2.mov"]]          # scanned before evidence was saved: has to be re-read
    old.update(profile="D-Log", profile_source="metadata")
    old.pop("profile_evidence"); old.pop("profile_rules")
    old["speech"] = {"speech_ratio": 0.42, "speech_seconds": 1.0, "silent": False}  # a marker we can look for
    stale = cache[key["AL2.mov"]]          # has evidence, just older rules: re-checked in memory
    stale.update(profile="Apple Log", profile_rules=1)
    cache_file.write_text(json.dumps(cache))
    api2 = Api()
    scan(api2, src)
    clips = by_name(api2)
    work = api2.scanner._work
    check("old clip without evidence is corrected to D-Log 2", clips["DLOG2.mov"]["profile"] == "D-Log 2", clips["DLOG2.mov"]["profile"])
    check("  …and now has evidence saved", bool(clips["DLOG2.mov"].get("profile_evidence")))
    check("  …and its speech result was kept, not re-analysed", clips["DLOG2.mov"]["speech"]["speech_ratio"] == 0.42)
    check("old clip with evidence is corrected to Apple Log 2", clips["AL2.mov"]["profile"] == "Apple Log 2", clips["AL2.mov"]["profile"])
    check("only the one clip's metadata was re-read (2 ExifTool passes)", work["Reading metadata"] == 2, work)
    check("nothing was re-analysed (speech, thumbnails)", work["Analysing clips"] == 0, work)
    scan(api2, src)
    check("a third scan has nothing to do", api2.scanner._work["Reading metadata"] == 0, api2.scanner._work)

    print("\nA typed profile name, through to the folders and the CSV")
    cid = by_name(api2)["DJI_0001.mov"]["id"]
    r = api2.update_clips([cid], {"profile_override": " =Pocket/Log 2, test "})
    check("the name is tidied", r["profile_override"] == "Pocket Log 2 test", r)
    check("it's offered under 'Yours' from now on", r["profiles"].get("Yours") == ["Pocket Log 2 test"], r["profiles"].get("Yours"))
    check("the profile pickers' own list is unchanged", "Yours" not in logprofiles.GROUPS)
    r = api2.update_clips([cid], {"profile_override": "=\x00"})
    check("a name with nothing usable left is ignored", by_name(api2)["DJI_0001.mov"]["profile_override"] == "Pocket Log 2 test")
    dest = TMP / "dest"
    api2.settings.update(destination=str(dest), action="copy", levels=["profile"], export_csv=True)
    run = api2.organise({})
    assert run["ok"], run
    while api2.organiser.progress.get("state") == "running":
        time.sleep(0.1)
    check("the run finished", api2.organise_progress()["state"] == "done")
    check("there's a 'Pocket Log 2 test' folder with the clip in it", (dest / "Pocket Log 2 test" / "DJI_0001.mov").exists(),
          sorted(str(p.relative_to(dest)) for p in dest.rglob("*.mov")))
    check("there are D-Log 2 and Apple Log 2 folders", (dest / "D-Log 2").is_dir() and (dest / "Apple Log 2").is_dir())
    catalogue = next(dest.glob("clipdump-catalogue-*.csv"))
    rows = {row["File"]: row for row in csv.DictReader(catalogue.open(encoding="utf-8"))}
    check("the catalogue CSV has the typed name", rows["DJI_0001.mov"]["Colour profile"] == "Pocket Log 2 test", rows.get("DJI_0001.mov"))


def main() -> int:
    try:
        part1()
        part2()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
