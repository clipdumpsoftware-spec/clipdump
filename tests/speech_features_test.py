"""Checks the crowd-vs-talker measurements in speech.py, using hand-made lists and synthetic clips.

Run it with:   .venv/bin/python tests/speech_features_test.py

Part 1 (no files): speech._features() with hand-made flag and loudness lists.
  - a steady, gap-free crowd-like list: no pauses, no gap (None), tiny loudness spread
  - a talker-like list: pauses, a big speech-vs-pause gap, wide loudness swings
  - an all-silent list, a very short list and an empty list
  - runs are never joined across segment boundaries
  - _sustained() still counts exactly what the old code counted (old code kept here as a reference)
Part 2 (no files): frame loudness in dBFS, with and without numpy.
Part 3 (synthetic clips made with ffmpeg in a temporary folder, deleted at the end):
  - speech_ratio, speech_seconds and silent are IDENTICAL to what the code gave before the
    measurements were added (values recorded from commit 58eb84b)
  - the roll each clip gets now (the foreground-speech check; see tests/roll_check_test.py)
  - every new measurement is present
  - how long analyse() takes on a 5-minute clip, and how much of that the new measurements cost

These synthetic clips only test the arithmetic. Whether real crowds and real talkers separate can
only be learned from real footage: see tools/roll_report.py.
"""

import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-speech-test-"))
# A throwaway home folder before anything from the app is imported, so the app's own folder
# (Application Support/clipdump) is made in here, never in your real one.
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import speech  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402
RESULTS: list[bool] = []


def check(label: str, ok: bool, detail=None) -> None:
    RESULTS.append(bool(ok))
    print(("  ok   " if ok else "  FAIL ") + label + ("" if ok or detail is None else f"   -> {detail}"))


def close(a, b, tol=0.051) -> bool:
    return a is not None and abs(a - b) <= tol


# ----------------------------------------------------------------------------- part 1
def old_sustained(flags, bridge=6, min_run=15):
    """speech._sustained exactly as it was before this change, kept as a reference."""
    f = flags[:]
    i = 0
    while i < len(f):
        if not f[i]:
            j = i
            while j < len(f) and not f[j]:
                j += 1
            if 0 < i and j < len(f) and (j - i) <= bridge:
                for k in range(i, j):
                    f[k] = True
            i = j
        else:
            i += 1
    total = 0
    run_len = 0
    for v in f + [False]:
        if v:
            run_len += 1
        else:
            if run_len >= min_run:
                total += run_len
            run_len = 0
    return total


def part1():
    print("Part 1: _features() with hand-made lists")

    # Crowd-like: 200 frames (6 s), every one "speech", loudness steady around -30 dBFS.
    crowd = speech._features([True] * 200, [-30.0, -30.4] * 100)
    check("crowd: no pauses", crowd["pause_share"] == 0.0, crowd)
    check("crowd: no real gaps, so speech_gap_db is None", crowd["speech_gap_db"] is None, crowd)
    check("crowd: speech level is the median, -30.2", close(crowd["speech_level_db"], -30.2), crowd)
    check("crowd: loudness barely varies (0.2 dB)", close(crowd["speech_level_variation_db"], 0.2), crowd)
    check("crowd: noise floor -30.4", close(crowd["noise_floor_db"], -30.4), crowd)
    check("crowd: one 6 s run", close(crowd["longest_run_s"], 6.0, 0.001), crowd)

    # Talker-like: 4 x (40 speech frames swinging -14..-26 dBFS, then 15 pause frames at -55).
    phrase = [-20.0, -14.0, -26.0, -18.0] * 10
    flags, db = [], []
    for _ in range(4):
        flags += [True] * 40 + [False] * 15
        db += phrase + [-55.0] * 15
    talk = speech._features(flags, db)
    check("talker: pause share 60/220 = 0.273", close(talk["pause_share"], 0.273, 0.001), talk)
    check("talker: speech level -19 (median of the phrase)", close(talk["speech_level_db"], -19.0), talk)
    check("talker: gap = -19 - (-55) = 36 dB", close(talk["speech_gap_db"], 36.0), talk)
    check("talker: loudness spread 4.3 dB (sqrt 18.75), well above the crowd's",
          close(talk["speech_level_variation_db"], 4.3) and talk["speech_level_variation_db"] > crowd["speech_level_variation_db"], talk)
    check("talker: noise floor is the pauses, -55", close(talk["noise_floor_db"], -55.0), talk)
    check("talker: longest run 40 frames = 1.2 s (pauses of 15 frames aren't bridged)", close(talk["longest_run_s"], 1.2, 0.001), talk)

    # Short pauses (<= 6 frames) are bridged for runs, but those frames are not "speech" for loudness.
    bridged = speech._features([True] * 20 + [False] * 5 + [True] * 20, [-20.0] * 20 + [-60.0] * 5 + [-20.0] * 20)
    check("bridged pause: one 45-frame run (1.35 s)", close(bridged["longest_run_s"], 1.35, 0.001), bridged)
    check("bridged pause: pause frames left out of the speech level spread (0 dB)",
          close(bridged["speech_level_variation_db"], 0.0), bridged)
    check("bridged pause: only 5 non-speech frames, so no gap", bridged["speech_gap_db"] is None, bridged)

    silent = speech._features([False] * 100, [speech.SILENCE_DB] * 100)
    check("all silent: pause share 1", silent["pause_share"] == 1.0, silent)
    check("all silent: no speech level, spread or gap",
          silent["speech_level_db"] is None and silent["speech_level_variation_db"] is None and silent["speech_gap_db"] is None, silent)
    check("all silent: noise floor -100, longest run 0", silent["noise_floor_db"] == -100.0 and silent["longest_run_s"] == 0.0, silent)

    short = speech._features([True] * 5, [-25.0] * 5)
    check("very short (5 frames): too short to be sustained speech",
          short["speech_level_db"] is None and short["longest_run_s"] == 0.0 and short["pause_share"] == 0.0, short)
    empty = speech._features([], [])
    check("empty: every measure None except longest run 0",
          empty["longest_run_s"] == 0.0 and all(empty[k] is None for k in speech.FEATURE_KEYS if k != "longest_run_s"), empty)
    check("every result has exactly the FEATURE_KEYS", all(set(r) == set(speech.FEATURE_KEYS) for r in (crowd, talk, silent, short, empty)))

    joined = speech._features([True] * 40, [-20.0] * 40)
    split = speech._features([True] * 40, [-20.0] * 40, boundaries=(20,))
    check("40 frames in one segment: a 1.2 s run", close(joined["longest_run_s"], 1.2, 0.001), joined)
    check("the same frames as two segments: runs not joined (0.6 s)", close(split["longest_run_s"], 0.6, 0.001), split)
    tiny = speech._features([True] * 20, [-20.0] * 20, boundaries=(10,))
    check("two 10-frame segments: neither is sustained", tiny["longest_run_s"] == 0.0 and tiny["speech_level_db"] is None, tiny)

    rng = random.Random(1)
    same = True
    for _ in range(500):
        p = rng.random()
        flags = [rng.random() < p for _ in range(rng.randint(0, 300))]
        if speech._sustained(flags) != old_sustained(flags):
            same = False
            break
    check("_sustained() counts exactly what the old code did (500 random lists)", same)


# ----------------------------------------------------------------------------- part 2
def part2():
    print("Part 2: frame loudness")
    per = speech.FRAME_BYTES // 2
    import array

    def pcm(values):
        return array.array("h", values).tobytes()

    frames = pcm([32767, -32767] * (per // 2) + [0] * per + [3277] * per)
    db = speech._frame_db(frames, 3)
    check("full-scale frame is about 0 dBFS", close(db[0], 0.0, 0.01), db)
    check("digital silence is floored at -100", db[1] == -100.0, db)
    check("a tenth of full scale is -20 dBFS", close(db[2], -20.0, 0.01), db)

    rng = random.Random(2)
    noise = pcm([rng.randint(-4000, 4000) for _ in range(per * 50)])
    with_np = speech._frame_db(noise, 50)
    saved = sys.modules.get("numpy")
    sys.modules["numpy"] = None  # makes "import numpy" fail, so the plain-Python path runs
    try:
        without = speech._frame_db(noise, 50)
    finally:
        if saved is not None:
            sys.modules["numpy"] = saved
        else:
            del sys.modules["numpy"]
    check("numpy and plain-Python loudness agree", all(abs(a - b) < 1e-6 for a, b in zip(with_np, without)) and len(without) == 50)


# ----------------------------------------------------------------------------- part 3
GATE = "volume='if(lt(mod(t,1),0.6),1,0)':eval=frame"
CLIPS = {  # name: (ffmpeg input args, duration, (speech keys before the measurements, roll now))
    "silence.wav": (["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "10"], 10,
                    ({"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}, ("B-Roll", 0.9, False))),
    "noise.wav": (["-f", "lavfi", "-i", "anoisesrc=d=20:c=white:a=0.3:seed=42"], 20,
                  ({"speech_ratio": 1.0, "speech_seconds": 20.0, "silent": False}, ("B-Roll", 0.8, False))),  # was A-Roll 1.0, then B-Roll + check; now clearly ambient (flat level under 4 dB)
    "quiet_noise.wav": (["-f", "lavfi", "-i", "anoisesrc=d=20:c=pink:a=0.02:seed=7"], 20,
                        ({"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": False}, ("B-Roll", 0.9, False))),
    "tone_bursts.wav": (["-f", "lavfi", "-i", "sine=f=220:d=20", "-af", GATE], 20,
                        ({"speech_ratio": 0.727, "speech_seconds": 14.5, "silent": False}, ("A-Roll", 0.9, False))),  # was 1.0: capped
    "long_mixed.mp4": (["-f", "lavfi", "-i", "testsrc=s=160x90:r=10:d=300",
                        "-f", "lavfi", "-i", "sine=f=180:d=300",
                        "-f", "lavfi", "-i", "anoisesrc=d=300:c=pink:a=0.05:seed=3",
                        "-filter_complex", f"[1]{GATE}[s];[s][2]amix=inputs=2[a]", "-map", "0:v", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest"], 300,
                       ({"speech_ratio": 0.721, "speech_seconds": 43.2, "silent": False}, ("A-Roll", 0.5, True))),  # was 1.0: borderline
}


def part3():
    print("Part 3: synthetic clips")
    ff = ffmpeg_exe()
    for name, (args, dur, (old, old_roll)) in CLIPS.items():
        path = TMP / name
        subprocess.run([ff, "-v", "error", "-y", *args, str(path)], check=True)
        got = speech.analyse(str(path), dur, True)
        roll = speech.classify_roll("video", got)
        check(f"{name}: speech_ratio / speech_seconds / silent unchanged", {k: got[k] for k in old} == old, got)
        check(f"{name}: roll, confidence and check are {old_roll}", roll == old_roll, roll)
        check(f"{name}: all new measurements present", all(k in got for k in speech.FEATURE_KEYS), got)
    no_audio = speech.analyse(str(TMP / "silence.wav"), 10, False)
    check("no audio track: old keys unchanged, new ones None",
          {k: no_audio[k] for k in ("speech_ratio", "speech_seconds", "silent")} == {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}
          and all(no_audio[k] is None for k in speech.FEATURE_KEYS), no_audio)

    # Timing: the whole analyse() on the 5-minute clip (3 x 20 s segments), and the part that's new.
    long = str(TMP / "long_mixed.mp4")
    runs = []
    for _ in range(5):
        t = time.perf_counter()
        speech.analyse(long, 300, True)
        runs.append(time.perf_counter() - t)
    pcms = [speech._decode(long, s, n) for s, n in speech._segments(300)]
    flags = [speech._vad_flags(p) for p in pcms]
    t = time.perf_counter()
    for _ in range(5):
        all_f, all_db, b = [], [], []
        for p, f in zip(pcms, flags):
            b.append(len(all_f))
            all_f += f
            all_db += speech._frame_db(p, len(f))
        speech._features(all_f, all_db, tuple(b))
    extra = (time.perf_counter() - t) / 5
    total = sorted(runs)[2]
    print(f"     analyse() on a 5-minute clip: {total * 1000:.0f} ms (median of 5); new measurements: {extra * 1000:.1f} ms")
    check("the new measurements cost under a quarter of analyse()'s time", extra < total / 4, (extra, total))


def main() -> int:
    try:
        part1()
        part2()
        part3()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
