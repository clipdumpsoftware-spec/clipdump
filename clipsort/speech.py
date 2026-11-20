"""Offline speech detection used to tell A-Roll (talking) from B-Roll (cutaways).

How it works:
1. ffmpeg decodes up to ~60s of the clip's audio to 16 kHz mono PCM (long clips are sampled
   at the start, middle and end).
2. Google's WebRTC voice-activity detector (`webrtcvad`) labels each 30 ms frame speech / not.
3. Short blips (wind, clicks, traffic) are removed by only counting speech that lasts at
   least ~0.45 s after bridging tiny gaps.
4. The share of the clip that is sustained speech is the "speech ratio".

5. The same frames also get a loudness each (_features()). Talkers pause and their loudness
   swings; a crowd is a steady wall of sound. classify_roll() uses that to stop crowd chatter
   being called A-Roll, and flags clips it isn't sure about for a check.
"""

from __future__ import annotations

import array
import math
import statistics

from .tools import ffmpeg_exe, run

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_BYTES = int(SAMPLE_RATE * FRAME_MS / 1000) * 2  # 16-bit mono

A_ROLL_RATIO = 0.30       # >= 30% sustained speech ...
A_ROLL_MIN_SECONDS = 2.5  # ... and at least 2.5 s of it

# Foreground-speech check: only for clips the two rules above call A-Roll. Chosen from 27 real clips
# (10 interview, 10 crowd, 7 quiet B-roll) and checked on 17 park B-roll clips, whose wind and traffic
# make pauses, so a flat level alone marks background sound. See tools/roll_report.py to measure more.
AMBIENT_MAX_VARIATION_DB = 5.0       # loudness that stays within ~5 dB sounds like background -> B-Roll, needs a check
AMBIENT_CLEAR_MAX_VARIATION_DB = 4.0 # ...and within 4 dB it's clearly background (crowds, fireworks: 1.8-3.2 dB) -> plain B-Roll, no check
AMBIENT_CLEAR_CONFIDENCE = 0.8       # shown as fairly sure; the inspector says why (scanner sets roll_note)
FOREGROUND_MIN_PAUSE = 0.12          # someone talking: pauses in at least 12% of frames,
FOREGROUND_MIN_VARIATION_DB = 7.0    # loudness that swings by at least 7 dB,
FOREGROUND_MIN_GAP_DB = 10.0         # and speech at least 10 dB above the pauses -> A-Roll, confident
FOREGROUND_MAX_CONFIDENCE = 0.9      # speech alone never makes clipdump fully sure
CHECK_MAX_CONFIDENCE = 0.5           # a clip that needs a check is shown as a coin toss at best

SILENCE_DB = -100.0       # a frame of pure digital silence counts as -100 dBFS (log of 0 is undefined)
MIN_GAP_FRAMES = 10       # fewer non-speech frames than this (0.3 s) means "no real gaps": speech_gap_db is None
FEATURE_KEYS = ("pause_share", "speech_level_db", "speech_gap_db", "speech_level_variation_db",
                "noise_floor_db", "longest_run_s")


def _decode(path: str, start: float, length: float) -> bytes:
    exe = ffmpeg_exe()
    if not exe:
        return b""
    cmd = [exe, "-v", "quiet", "-nostdin", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", path,
           "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    code, out = run(cmd, timeout=120, binary=True)
    return out or b""


def _segments(duration: float | None):
    d = duration or 60
    if d <= 70:
        return [(0.0, d)]
    seg = 20.0
    return [(0.0, seg), (max(0.0, d / 2 - seg / 2), seg), (max(0.0, d - seg - 1), seg)]


def _vad_flags(pcm: bytes) -> list[bool]:
    try:
        import webrtcvad

        vad = webrtcvad.Vad(2)
        n = len(pcm) // FRAME_BYTES
        return [vad.is_speech(pcm[i * FRAME_BYTES:(i + 1) * FRAME_BYTES], SAMPLE_RATE) for i in range(n)]
    except ImportError:
        return _energy_flags(pcm)


def _energy_flags(pcm: bytes) -> list[bool]:
    """Fallback if webrtcvad is unavailable: loud-and-variable frames count as speech."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    per = FRAME_BYTES // 2
    rms = []
    for i in range(0, len(samples) - per, per):
        chunk = samples[i:i + per]
        rms.append(math.sqrt(sum(s * s for s in chunk) / per))
    if not rms:
        return []
    floor = sorted(rms)[len(rms) // 5] + 1
    return [r > floor * 3 and r > 300 for r in rms]


def _sustained_mask(flags: list[bool], bridge: int = 6, min_run: int = 15) -> list[bool]:
    """Mark the frames that sit inside a speech run of >= min_run frames (gaps <= bridge merged)."""
    f = flags[:]
    # bridge small gaps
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
    mask = [False] * len(f)
    start = 0
    for i, v in enumerate(f + [False]):
        if not v:
            if i - start >= min_run:
                for k in range(start, i):
                    mask[k] = True
            start = i + 1
    return mask


def _sustained(flags: list[bool], bridge: int = 6, min_run: int = 15) -> int:
    """Count frames that sit inside a speech run of >= min_run frames (gaps <= bridge merged)."""
    return sum(_sustained_mask(flags, bridge, min_run))


def _frame_db(pcm: bytes, n_frames: int) -> list[float]:
    """Loudness of each 30 ms frame in dBFS: 20*log10(rms/32768), pure silence floored at SILENCE_DB.

    Uses the same frame grid as the voice detector, so frame i here is frame i there."""
    per = FRAME_BYTES // 2
    try:
        import numpy as np

        x = np.frombuffer(pcm[: n_frames * FRAME_BYTES], dtype="<i2").astype(np.float64)
        rms = np.sqrt((x.reshape(-1, per) ** 2).mean(axis=1)) if n_frames else np.zeros(0)
        with np.errstate(divide="ignore"):
            db = 20 * np.log10(rms / 32768.0)
        return [max(SILENCE_DB, float(v)) for v in db]
    except ImportError:
        samples = array.array("h")
        samples.frombytes(pcm[: n_frames * FRAME_BYTES])
        out = []
        for i in range(n_frames):
            chunk = samples[i * per:(i + 1) * per]
            rms = math.sqrt(sum(v * v for v in chunk) / per)
            out.append(max(SILENCE_DB, 20 * math.log10(rms / 32768.0)) if rms > 0 else SILENCE_DB)
        return out


def _percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q from 0 to 1) of a non-empty list."""
    s = sorted(values)
    return s[round(q * (len(s) - 1))]


def _features(flags: list[bool], frame_db: list[float], boundaries: tuple[int, ...] = ()) -> dict:
    """The crowd-vs-talker measurements, from per-frame speech flags and per-frame loudness.

    flags[i] is the raw detector's verdict for frame i, frame_db[i] its loudness in dBFS.
    boundaries lists the frame indices where a new sampled segment starts (long clips are sampled
    in pieces); sustained runs are worked out per segment and never joined across a boundary.

      pause_share               share of frames the raw detector calls non-speech (before bridging)
      speech_level_db           median loudness of the sustained-speech frames
      speech_gap_db             median loudness of speech frames minus that of non-speech frames;
                                None when there are fewer than MIN_GAP_FRAMES non-speech frames
      speech_level_variation_db spread (standard deviation) of loudness across sustained-speech frames
      noise_floor_db            10th-percentile loudness across all frames
      longest_run_s             longest unbroken sustained-speech run, in seconds

    "Sustained-speech frames" for the two loudness numbers are frames the detector heard as speech
    AND that sit inside a sustained run; tiny gaps bridged over by _sustained_mask are left out,
    because the detector heard no speech in them. A value is None when there's nothing to measure.
    """
    n = min(len(flags), len(frame_db))
    flags, frame_db = list(flags[:n]), list(frame_db[:n])
    out = dict.fromkeys(FEATURE_KEYS)
    out["longest_run_s"] = 0.0
    if n == 0:
        return out
    cuts = sorted({b for b in boundaries if 0 < b < n})
    mask: list[bool] = []
    longest = 0
    for a, b in zip([0] + cuts, cuts + [n]):
        seg_mask = _sustained_mask(flags[a:b])
        mask += seg_mask
        run = 0
        for v in seg_mask:
            run = run + 1 if v else 0
            longest = max(longest, run)
    speech_db = [d for f, d in zip(flags, frame_db) if f]
    quiet_db = [d for f, d in zip(flags, frame_db) if not f]
    sustained_db = [d for f, m, d in zip(flags, mask, frame_db) if f and m]

    out["pause_share"] = round(len(quiet_db) / n, 3)
    out["noise_floor_db"] = round(_percentile(frame_db, 0.10), 1)
    out["longest_run_s"] = round(longest * FRAME_MS / 1000, 2)
    if sustained_db:
        out["speech_level_db"] = round(statistics.median(sustained_db), 1)
    if len(sustained_db) >= 2:
        out["speech_level_variation_db"] = round(statistics.pstdev(sustained_db), 1)
    if speech_db and len(quiet_db) >= MIN_GAP_FRAMES:
        out["speech_gap_db"] = round(statistics.median(speech_db) - statistics.median(quiet_db), 1)
    return out


def analyse(path: str, duration: float | None, has_audio: bool) -> dict:
    """Return {'speech_ratio', 'speech_seconds', 'silent'} plus the measurements in FEATURE_KEYS.

    classify_roll() uses speech_ratio, speech_seconds, pause_share, speech_level_variation_db and
    speech_gap_db; the other measurements are recorded for study."""
    if not has_audio:
        return {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True, **dict.fromkeys(FEATURE_KEYS)}
    frames = 0
    speech = 0
    peak = 0
    all_flags: list[bool] = []
    all_db: list[float] = []
    boundaries: list[int] = []
    for start, length in _segments(duration):
        pcm = _decode(path, start, length)
        if not pcm:
            continue
        flags = _vad_flags(pcm)
        frames += len(flags)
        speech += _sustained(flags)
        boundaries.append(len(all_flags))
        all_flags += flags
        all_db += _frame_db(pcm, len(flags))
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if samples:
            peak = max(peak, max(abs(min(samples)), abs(max(samples))))
    if frames == 0:
        return {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True, **dict.fromkeys(FEATURE_KEYS)}
    silent = peak < 200  # essentially no recorded sound
    ratio = 0.0 if silent else speech / frames
    return {
        "speech_ratio": round(ratio, 3),
        "speech_seconds": round(0.0 if silent else speech * FRAME_MS / 1000, 1),
        "silent": silent,
        **_features(all_flags, all_db, tuple(boundaries)),
    }


def enough_speech(speech: dict) -> bool:
    """The two old rules: enough of the clip is sustained speech, and there's enough of it."""
    return speech.get("speech_ratio", 0.0) >= A_ROLL_RATIO and speech.get("speech_seconds", 0.0) >= A_ROLL_MIN_SECONDS


def is_clear_ambient(speech: dict) -> bool:
    """Lots of "speech", but the loudness barely moves: the steady murmur of a crowd, not a person.
    classify_roll() makes these plain B-Roll, and the inspector explains why (scanner.roll_note)."""
    spread = speech.get("speech_level_variation_db")
    return enough_speech(speech) and spread is not None and spread < AMBIENT_CLEAR_MAX_VARIATION_DB


def classify_roll(media_type: str, speech: dict) -> tuple[str, float, bool]:
    """Return (roll, confidence 0-1, needs_check).

    Photos, audio and clips with little speech are decided exactly as before, and never need a
    check. A clip with enough speech to be A-Roll is then sorted three ways by the measurements:
      foreground speech (pauses, a swinging level, speech standing out)  -> A-Roll, confident
      clearly ambient (a very flat level: crowds, fireworks)             -> B-Roll, no check
      ambient speech (a flat level, like a crowd or wind)                 -> B-Roll, needs a check
      anything in between                                               -> A-Roll, needs a check
    """
    if media_type == "photo":
        return "Stills", 1.0, False
    if media_type == "audio":
        return "Audio", 1.0, False
    r = speech.get("speech_ratio", 0.0)
    if not enough_speech(speech):
        # How far below the speech threshold it is. A short clip can be full of speech and still be
        # B-Roll (under A_ROLL_MIN_SECONDS), which would push this below 0, so it stops at 0.
        conf = max(0.0, min(1.0, 0.6 + (A_ROLL_RATIO - r)))
        return "B-Roll", round(conf, 2), False
    conf = min(1.0, 0.6 + (r - A_ROLL_RATIO))
    pause = speech.get("pause_share")
    spread = speech.get("speech_level_variation_db")
    gap = speech.get("speech_gap_db")
    if is_clear_ambient(speech):
        return "B-Roll", AMBIENT_CLEAR_CONFIDENCE, False
    if spread is not None and spread < AMBIENT_MAX_VARIATION_DB:
        return "B-Roll", CHECK_MAX_CONFIDENCE, True
    if (pause is not None and spread is not None and gap is not None and pause >= FOREGROUND_MIN_PAUSE
            and spread >= FOREGROUND_MIN_VARIATION_DB and gap >= FOREGROUND_MIN_GAP_DB):
        return "A-Roll", round(min(conf, FOREGROUND_MAX_CONFIDENCE), 2), False
    return "A-Roll", round(min(conf, CHECK_MAX_CONFIDENCE), 2), True
