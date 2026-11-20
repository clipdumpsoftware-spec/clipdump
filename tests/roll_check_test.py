"""Checks the foreground-speech check in speech.classify_roll(), using hand-made measurements.

Run it with:   .venv/bin/python tests/roll_check_test.py
     or with:  .venv/bin/python tests/roll_check_test.py ~/Desktop/roll_report.csv

Part 1 (no files): classify_roll() with hand-made measurement dicts.
  - foreground speech (pauses, a swinging level, speech above the pauses) -> A-Roll, confident
  - ambient speech (flat level: a crowd, wind, traffic)                  -> B-Roll, needs a check
  - borderline (neither)                                                  -> A-Roll, needs a check
  - confidence never reaches 1.0 from speech alone, and is capped for clips that need a check
  - photos, audio, silent clips and clips with little speech: exactly as before, never flagged
Part 2 (no files): the scanner re-decides cached clips from their saved measurements, and
  Organise's roll (scanner.effective) is still your override, else the automatic roll.
Part 3 (optional): the rules over a CSV made by tools/roll_report.py, as a right / wrong / check
  table per label. Labels starting "a-roll" should be A-Roll; "b-roll" should be B-Roll. The CSV
  lists real clip names, so it stays on your Mac and is never committed; this part is skipped
  when no CSV is given.
"""

import atexit
import csv
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

# A throwaway home folder before anything from the app is imported, so the app's own folder
# (Application Support/clipdump) is made in here, never in your real one. Removed at the end.
REAL_HOME = Path.home()  # for a "~/…" path to your roll_report.csv, which is read, never written
HOME = Path(tempfile.mkdtemp(prefix="clipsort-roll-check-test-"))
os.environ["HOME"] = str(HOME)
atexit.register(shutil.rmtree, HOME, ignore_errors=True)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import scanner, speech  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail=None) -> None:
    RESULTS.append(bool(ok))
    print(("  ok   " if ok else "  FAIL ") + label + ("" if ok or detail is None else f"   -> {detail}"))


def m(ratio, secs, pause, spread, gap, silent=False):
    return {"speech_ratio": ratio, "speech_seconds": secs, "silent": silent, "pause_share": pause,
            "speech_level_variation_db": spread, "speech_gap_db": gap, "speech_level_db": -27.0,
            "noise_floor_db": -50.0, "longest_run_s": 5.0}


def old_classify(media_type, s):
    """classify_roll() as it was before the foreground-speech check, kept as a reference."""
    if media_type == "photo":
        return "Stills", 1.0
    if media_type == "audio":
        return "Audio", 1.0
    r, secs = s.get("speech_ratio", 0.0), s.get("speech_seconds", 0.0)
    if r >= speech.A_ROLL_RATIO and secs >= speech.A_ROLL_MIN_SECONDS:
        return "A-Roll", round(min(1.0, 0.6 + (r - speech.A_ROLL_RATIO)), 2)
    return "B-Roll", round(min(1.0, 0.6 + (speech.A_ROLL_RATIO - r)), 2)


def part1():
    print("Part 1: classify_roll() outcomes")
    talker = speech.classify_roll("video", m(0.70, 17.6, 0.29, 11.2, 23.0))
    check("talker -> A-Roll, confident", talker[0] == "A-Roll" and not talker[2], talker)
    check("talker: confidence capped at 0.9 (was 1.0)", talker[1] == speech.FOREGROUND_MAX_CONFIDENCE, talker)
    modest = speech.classify_roll("video", m(0.50, 7.3, 0.48, 10.2, 22.2))
    check("talker at 50% speech keeps the old confidence (0.8)", modest == ("A-Roll", 0.8, False), modest)

    crowd = speech.classify_roll("video", m(1.0, 9.3, 0.0, 2.3, None))
    check("crowd (2.3 dB) -> clearly ambient: plain B-Roll, no check", crowd == ("B-Roll", speech.AMBIENT_CLEAR_CONFIDENCE, False), crowd)
    crowd_gap = speech.classify_roll("video", m(0.9, 9.0, 0.02, 3.0, 4.0))
    check("crowd with a few non-speech frames is still clearly ambient", crowd_gap == ("B-Roll", 0.8, False), crowd_gap)
    windy = speech.classify_roll("video", m(0.85, 6.0, 0.31, 1.3, 1.2))  # like the park clips: gusts make pauses
    check("flat level with pauses (wind, traffic) -> plain B-Roll, no check", windy == ("B-Roll", 0.8, False), windy)
    band = speech.classify_roll("video", m(1.0, 9.0, 0.0, 4.5, None))
    check("4.5 dB (between clearly ambient and 5 dB) -> B-Roll, still needs a check", band == ("B-Roll", 0.5, True), band)
    clear_edge = speech.classify_roll("video", m(1.0, 9.0, 0.0, speech.AMBIENT_CLEAR_MAX_VARIATION_DB, None))
    check("exactly on the clearly-ambient limit still needs a check", clear_edge == ("B-Roll", 0.5, True), clear_edge)
    check("is_clear_ambient: the crowd yes, a 1 s clip full of speech no (too little speech to matter)",
          speech.is_clear_ambient(m(1.0, 9.3, 0.0, 2.3, None)) and not speech.is_clear_ambient(m(1.0, 1.0, 0.0, 2.3, None)))

    # A person talking over a crowd: the crowd fills the pauses, but the voice makes the level swing.
    over_crowd = speech.classify_roll("video", m(1.0, 9.0, 0.01, 8.0, None))
    check("talker over a crowd -> stays A-Roll, needs a check", over_crowd[0] == "A-Roll" and over_crowd[2], over_crowd)
    check("  ...with confidence no more than 0.5", over_crowd[1] <= speech.CHECK_MAX_CONFIDENCE, over_crowd)
    flat_talk = speech.classify_roll("video", m(0.6, 10.0, 0.30, 6.0, 20.0))
    check("pauses but a flat level -> A-Roll, needs a check", flat_talk[0] == "A-Roll" and flat_talk[2], flat_talk)
    no_gap = speech.classify_roll("video", m(0.6, 10.0, 0.30, 11.0, None))
    check("pauses and swings but no measurable gap -> A-Roll, needs a check", no_gap[0] == "A-Roll" and no_gap[2], no_gap)
    # P1010002 (park, 2026-11-08): friends talking near the camera. Real measurements, labelled walk-and-talk.
    near_talk = speech.classify_roll("video", m(1.0, 6.0, 0.065, 6.6, 9.3))
    check("friends talking near the camera (park) -> stays A-Roll, needs a check", near_talk == ("A-Roll", 0.5, True), near_talk)
    pre = speech.classify_roll("video", {"speech_ratio": 0.8, "speech_seconds": 10.0, "silent": False})
    check("A-Roll by the old rule but no measurements -> A-Roll, needs a check", pre == ("A-Roll", 0.5, True), pre)

    on_edge = speech.classify_roll("video", m(0.6, 10.0, speech.FOREGROUND_MIN_PAUSE, speech.FOREGROUND_MIN_VARIATION_DB, speech.FOREGROUND_MIN_GAP_DB))
    check("exactly on every foreground threshold counts as foreground", on_edge[0] == "A-Roll" and not on_edge[2], on_edge)
    just_ambient = speech.classify_roll("video", m(0.6, 10.0, 0.0, speech.AMBIENT_MAX_VARIATION_DB, None))
    check("exactly on the ambient variation limit is not ambient", just_ambient[0] == "A-Roll" and just_ambient[2], just_ambient)

    short = speech.classify_roll("video", m(1.0, 1.0, 0.0, 4.3, None))
    check("a 1 s clip full of speech: B-Roll (too short), confidence 0 not -0.1", short == ("B-Roll", 0.0, False), short)
    for ratio in (0.0, 0.1, 0.29, 0.31, 0.5, 0.8, 1.0):
        conf = speech.classify_roll("video", m(ratio, 1.0, 0.0, 4.0, None))[1]
        if not 0.0 <= conf <= 1.0:
            check(f"confidence stays between 0 and 1 (speech {ratio})", False, conf)
    print("Part 1b: unchanged cases")
    cases = [("photo", {}), ("audio", m(1.0, 9.0, 0.0, 2.0, None)), ("video", {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}),
             ("video", m(0.0, 0.0, 1.0, None, None, silent=True)), ("video", m(0.158, 2.4, 0.83, 11.6, 9.3)),
             ("video", m(0.40, 2.0, 0.0, 2.0, None)), ("video", {})]
    for mt, s in cases:
        got = speech.classify_roll(mt, s)
        check(f"{mt} {s.get('speech_ratio', '-')}/{s.get('speech_seconds', '-')}: as before {old_classify(mt, s)}, no check",
              got[:2] == old_classify(mt, s) and got[2] is False, got)


def part2():
    print("Part 2: scanner")
    cached = {"media_type": "video", "speech": m(1.0, 9.3, 0.0, 2.3, None), "roll_auto": "A-Roll", "roll_confidence": 1.0}
    scanner._decide_roll(cached)
    check("a cached crowd clip (A-Roll 1.0 under the old rule) is re-decided without reading the file",
          (cached["roll_auto"], cached["roll_confidence"], cached["roll_needs_check"]) == ("B-Roll", 0.8, False), cached)
    check("...with the inspector's note: roll_note = ambient", cached.get("roll_note") == "ambient", cached.get("roll_note"))
    band = {"media_type": "video", "speech": m(1.0, 9.0, 0.0, 4.5, None)}
    scanner._decide_roll(band)
    check("a 4.5 dB clip: needs a check, no note", band["roll_needs_check"] and band["roll_note"] == "", band)
    photo = {"media_type": "photo"}
    scanner._decide_roll(photo)
    check("a photo with no speech saved: Stills, no check", (photo["roll_auto"], photo["roll_needs_check"]) == ("Stills", False), photo)
    cached["roll_override"] = "A-Roll"
    check("Organise uses your override when you've set one", scanner.effective(cached)["roll"] == "A-Roll")
    cached["roll_override"] = None
    check("...and the automatic roll when you haven't", scanner.effective(cached)["roll"] == "B-Roll")
    from clipsort import server
    check("the UI is sent roll_needs_check and roll_note", "roll_needs_check" in server.CLIP_FIELDS and "roll_note" in server.CLIP_FIELDS)


def num(v):
    return None if v in ("", None) else float(v)


def part3(path: Path):
    print(f"Part 3: the rules over {path.name}")
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    table: dict[str, Counter] = {}
    for r in rows:
        label = r["label"]
        want = "A-Roll" if label.lower().startswith("a-roll") else "B-Roll" if label.lower().startswith("b-roll") else None
        if want is None:
            continue
        s = {k: num(r.get(k)) for k in ("speech_ratio", "speech_seconds", *speech.FEATURE_KEYS)}
        roll, _conf, needs = speech.classify_roll("video", s)
        outcome = ("check, right roll" if roll == want else "check, wrong roll") if needs else ("right" if roll == want else "WRONG")
        table.setdefault(label, Counter())[outcome] += 1
        if want == "A-Roll" and roll == "B-Roll" and not needs:
            check(f"{r['file']}: a real A-Roll clip silently turned into B-Roll", False)
    cols = ["right", "check, right roll", "check, wrong roll", "WRONG"]
    print(f"     {'label':22}" + "".join(f"{c:>20}" for c in cols))
    for label, c in sorted(table.items()):
        print(f"     {label:22}" + "".join(f"{c.get(k, 0):>20}" for k in cols))
    check("no clip confidently wrong", all(c.get("WRONG", 0) == 0 for c in table.values()), table)


def main() -> int:
    part1()
    part2()
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        part3(REAL_HOME / arg[2:] if arg.startswith("~/") else Path(arg))
    else:
        print("Part 3: skipped (pass a roll_report.csv to run it)")
    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
