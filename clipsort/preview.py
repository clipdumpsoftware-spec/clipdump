"""What the built-in video previewer needs from the engine.

- Filmstrips: 20 small frames side by side in one JPEG, used for hover-skimming on the cards.
- Proxies: a 720p H.264 8-bit copy of clips the Mac's player can't decode (LUMIX 4:2:2 10-bit, for one).
- A guess at whether the player can decode a clip, so we can go straight to a proxy
  instead of making the user wait for an error.

Everything here only *reads* the original footage. Filmstrips live next to the thumbnails and
proxies in their own folder, both inside Application Support.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from .paths import proxies_dir, thumbs_dir
from .tools import ffmpeg_exe, run

STRIP_FRAMES = 20
STRIP_FRAME_W = 256  # pixels per frame; a card is at most ~320 px wide

PROXY_SHORT_SIDE = 720


# ----------------------------------------------------------------------------- filmstrips

def strip_name(key: str) -> str:
    return f"{key}_strip.jpg"


def make_filmstrip(path: str, key: str, duration: float | None) -> str | None:
    """Make (or reuse) a 20-frame filmstrip for a clip. Returns the file name, or None.

    One ffmpeg run opens the clip 20 times, each time jumping to the keyframe nearest one
    of 20 evenly spaced points, and lays the frames side by side. Decoding keyframes only
    keeps this to a few seconds even for 4K 10-bit LongGOP.
    """
    out = thumbs_dir() / strip_name(key)
    if out.exists() and out.stat().st_size > 0:
        return out.name
    exe = ffmpeg_exe()
    if not exe or not duration or duration < 0.5:
        return None

    inputs: list[str] = []
    chains: list[str] = []
    labels = ""
    for i in range(STRIP_FRAMES):
        t = duration * (i + 0.5) / STRIP_FRAMES
        inputs += ["-noaccurate_seek", "-skip_frame", "nokey", "-ss", f"{t:.3f}", "-i", path]
        chains.append(f"[{i}:v:0]trim=end_frame=1,scale={STRIP_FRAME_W}:-2,setpts=PTS-STARTPTS[f{i}]")
        labels += f"[f{i}]"
    graph = ";".join(chains) + f";{labels}hstack=inputs={STRIP_FRAMES}"

    partial = out.with_name(out.stem + ".partial.jpg")
    cmd = [exe, "-v", "quiet", "-nostdin", "-y", *inputs, "-filter_complex", graph,
           "-frames:v", "1", "-q:v", "5", str(partial)]
    run(cmd, timeout=180)
    if partial.exists() and partial.stat().st_size > 0:
        os.replace(partial, out)
        return out.name
    partial.unlink(missing_ok=True)
    return None


# ----------------------------------------------------------------------------- can it play?

# Containers WebKit (the app window) can open at all.
NATIVE_CONTAINERS = {"mov", "mp4", "m4v"}


def needs_proxy(clip: dict) -> bool:
    """Best guess: is it pointless even to try this clip in the Mac's built-in player?

    Tested in the app window (WKWebView) on macOS 26, Apple silicon, Nov 2026. Real decoded
    frames came back for all of these:
      - LUMIX S1IIE H.264 4:2:2 10-bit LongGOP .MOV (straight off the card)
      - H.264 8-bit 4:2:0, H.264 10-bit 4:2:0, HEVC 10-bit 4:2:0, HEVC 10-bit 4:2:2
      - ProRes 422 HQ (decodes, but slower than real time at 4K)
    But "decodes" isn't "plays smoothly": on an M4 the S1IIE originals ran at 0.3-0.9x real time
    (proxies: 0.95x). So for these codecs the preview panel tries the original, and switches to a
    proxy if no frame appears or playback falls behind real time. Everything else goes straight
    to a proxy.
    """
    if clip.get("media_type") != "video":
        return False
    if (clip.get("ext") or "").lower() not in NATIVE_CONTAINERS:
        return True  # .MTS, .MXF, .AVI, .MKV …: WebKit can't open the file at all
    codec = (clip.get("codec") or "").lower()
    return codec not in ("avc", "h.264", "h264", "hevc", "h.265", "h265", "prores")


# ----------------------------------------------------------------------------- proxies

_jobs: dict[str, dict] = {}  # clip id -> {"state": "making"|"error", "progress": 0-1, "message": str}
_lock = threading.Lock()


def proxy_file(key: str) -> Path:
    return proxies_dir() / f"{key}.mp4"


def proxy_status(key: str) -> dict:
    if proxy_file(key).exists():
        return {"state": "ready", "progress": 1.0}
    with _lock:
        job = _jobs.get(key)
        return dict(job) if job else {"state": "none", "progress": 0.0}


def start_proxy(key: str, path: str, duration: float | None) -> dict:
    """Start making a proxy in the background (does nothing if one exists or is on its way)."""
    with _lock:
        if not proxy_file(key).exists() and _jobs.get(key, {}).get("state") != "making":
            _jobs[key] = {"state": "making", "progress": 0.0, "message": ""}
            threading.Thread(target=_make_proxy, args=(key, path, duration), daemon=True).start()
    return proxy_status(key)


def _proxy_cmd(exe: str, src: str, dst: str, encoder: str) -> list[str]:
    # Short side becomes 720 px, so vertical clips stay vertical. TV range + 4:2:0 8-bit
    # is what every player expects.
    scale = (f"scale=w='if(gte(iw,ih),-2,{PROXY_SHORT_SIDE})':h='if(gte(iw,ih),{PROXY_SHORT_SIDE},-2)'"
             ":out_range=tv,format=yuv420p")
    if encoder == "h264_videotoolbox":  # the Mac's hardware encoder: fastest
        video = ["-c:v", "h264_videotoolbox", "-b:v", "6M"]
    else:
        video = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]
    return [exe, "-v", "error", "-nostdin", "-y", "-i", src,
            "-map", "0:v:0", "-map", "0:a:0?", "-dn", "-vf", scale, *video,
            "-g", "12",  # a keyframe every 12 frames keeps scrubbing and frame-stepping snappy
            "-color_range", "tv", "-c:a", "aac", "-b:a", "160k", "-ac", "2",
            "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", dst]


def _make_proxy(key: str, path: str, duration: float | None) -> None:
    exe = ffmpeg_exe()
    out = proxy_file(key)
    partial = out.with_name(out.stem + ".partial.mp4")
    last_error = "ffmpeg isn't available."
    for encoder in ("h264_videotoolbox", "libx264") if exe else ():
        try:
            p = subprocess.Popen(_proxy_cmd(exe, path, str(partial), encoder), stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
        except OSError as e:
            last_error = str(e)
            continue
        for line in p.stdout:  # ffmpeg prints "out_time_us=1234567" lines as it goes
            name, equals, value = line.strip().partition("=")
            if name == "out_time_us" and duration and value.isdigit():
                with _lock:
                    _jobs[key]["progress"] = min(0.99, int(value) / 1e6 / duration)
            elif not equals and line.strip():
                last_error = line.strip()  # a line without "=" is an error message
        if p.wait() == 0 and partial.exists() and partial.stat().st_size > 0:
            os.replace(partial, out)
            with _lock:
                _jobs.pop(key, None)
            return
        partial.unlink(missing_ok=True)
    with _lock:
        _jobs[key] = {"state": "error", "progress": 0.0,
                      "message": "ClipSort couldn't read this file to make a preview. It may be damaged, "
                                 "or in a format that isn't supported yet.",
                      "detail": last_error}  # ffmpeg's own words, shown on hover for troubleshooting
