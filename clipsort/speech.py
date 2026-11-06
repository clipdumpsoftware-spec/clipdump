"""Offline speech detection used to tell A-Roll (talking) from B-Roll (cutaways).

How it works:
1. ffmpeg decodes up to ~60s of the clip's audio to 16 kHz mono PCM (long clips are sampled
   at the start, middle and end).
2. Google's WebRTC voice-activity detector (`webrtcvad`) labels each 30 ms frame speech / not.
3. Short blips (wind, clicks, traffic) are removed by only counting speech that lasts at
   least ~0.45 s after bridging tiny gaps.
4. The share of the clip that is sustained speech is the "speech ratio".
"""

from __future__ import annotations

import array
import math

from .tools import ffmpeg_exe, run

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_BYTES = int(SAMPLE_RATE * FRAME_MS / 1000) * 2  # 16-bit mono

A_ROLL_RATIO = 0.30       # >= 30% sustained speech ...
A_ROLL_MIN_SECONDS = 2.5  # ... and at least 2.5 s of it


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


def _sustained(flags: list[bool], bridge: int = 6, min_run: int = 15) -> int:
    """Count frames that sit inside a speech run of >= min_run frames (gaps <= bridge merged)."""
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


def analyse(path: str, duration: float | None, has_audio: bool) -> dict:
    """Return {'speech_ratio', 'speech_seconds', 'loudness'}."""
    if not has_audio:
        return {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}
    frames = 0
    speech = 0
    peak = 0
    for start, length in _segments(duration):
        pcm = _decode(path, start, length)
        if not pcm:
            continue
        flags = _vad_flags(pcm)
        frames += len(flags)
        speech += _sustained(flags)
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if samples:
            peak = max(peak, max(abs(min(samples)), abs(max(samples))))
    if frames == 0:
        return {"speech_ratio": 0.0, "speech_seconds": 0.0, "silent": True}
    silent = peak < 200  # essentially no recorded sound
    ratio = 0.0 if silent else speech / frames
    return {
        "speech_ratio": round(ratio, 3),
        "speech_seconds": round(0.0 if silent else speech * FRAME_MS / 1000, 1),
        "silent": silent,
    }


def classify_roll(media_type: str, speech: dict) -> tuple[str, float]:
    """Return (roll, confidence 0-1)."""
    if media_type == "photo":
        return "Stills", 1.0
    if media_type == "audio":
        return "Audio", 1.0
    r = speech.get("speech_ratio", 0.0)
    secs = speech.get("speech_seconds", 0.0)
    if r >= A_ROLL_RATIO and secs >= A_ROLL_MIN_SECONDS:
        conf = min(1.0, 0.6 + (r - A_ROLL_RATIO))
        return "A-Roll", round(conf, 2)
    conf = min(1.0, 0.6 + (A_ROLL_RATIO - r))
    return "B-Roll", round(conf, 2)
