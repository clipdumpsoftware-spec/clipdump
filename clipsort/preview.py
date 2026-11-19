"""What the built-in video previewer needs from the engine.

- Filmstrips: 20 small frames side by side in one JPEG, used for hover-skimming on the cards.
- Proxies: a 720p H.264 8-bit copy of clips the Mac's player can't decode (LUMIX 4:2:2 10-bit, for one).
- A guess at whether the player can decode a clip, so we can go straight to a proxy
  instead of making the user wait for an error.
- A plain-English reason when a clip can't be read at all (moved, drive unplugged, no permission).

Everything here only *reads* the original footage. Filmstrips live next to the thumbnails and
proxies in their own folder (Application Support/clipdump/proxies), never next to the footage.
The proxies folder is kept under PROXY_CACHE_LIMIT: the copies used longest ago go first.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from . import APP_NAME
from .paths import proxies_dir, thumbs_dir
from .tools import ffmpeg_exe, run

STRIP_FRAMES = 20
STRIP_FRAME_W = 256  # pixels per frame; a card is at most ~320 px wide

PROXY_SHORT_SIDE = 720
PROXY_CACHE_LIMIT = 5 * 1000**3  # 5 GB of preview copies at most (a 720p minute is about 45 MB)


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

    Re-checked with synthetic 720p clips in WKWebView (macOS 26, Nov 2026): H.264, HEVC 4:2:2
    10-bit and ProRes 422 HQ play and seek; MPEG-2 in .MXF fails to load at all (so the list above
    is right). Chromium (browser mode only) can't play ProRes; the player's error check covers it.
    """
    if clip.get("media_type") != "video":
        return False
    if (clip.get("ext") or "").lower() not in NATIVE_CONTAINERS:
        return True  # .MTS, .MXF, .AVI, .MKV …: WebKit can't open the file at all
    codec = (clip.get("codec") or "").lower()
    return codec not in ("avc", "h.264", "h264", "hevc", "h.265", "h265", "prores")


# ----------------------------------------------------------------------------- can it be read?

def file_problem(path: str) -> dict | None:
    """None if the original file can be read. Otherwise {"reason", "message"} in plain English:
      - "offline":    it's on a drive that isn't plugged in (e.g. /Volumes/T7)
      - "missing":    the drive is there, but the file isn't (moved, renamed or deleted)
      - "unreadable": the file is there, but macOS won't let us read it (damaged, or no permission)
    """
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            fh.read(1)
        return None
    except FileNotFoundError:
        pass
    except OSError:
        return {"reason": "unreadable",
                "message": "Couldn't read this file. It may be damaged, or macOS may need you to "
                           f"allow {APP_NAME} to read this drive (System Settings › Privacy & Security › Files and Folders)."}
    parts = p.parts
    if len(parts) > 2 and parts[1] == "Volumes" and not Path("/Volumes", parts[2]).is_dir():
        return {"reason": "offline",
                "message": f"The drive “{parts[2]}” isn't connected. Plug it in to preview this clip."}
    return {"reason": "missing",
            "message": "This file isn't where it was when you scanned. It may have been moved, renamed or deleted. "
                       "Scan the folder again to find it."}


# ----------------------------------------------------------------------------- proxies

_jobs: dict[str, dict] = {}  # clip id -> {"state": "making"|"error", "progress": 0-1, "message": str}
_procs: dict[str, subprocess.Popen] = {}  # clip id -> the ffmpeg making its proxy (so Cancel can stop it)
_cancelled: set[str] = set()
_lock = threading.Lock()


def proxy_file(key: str) -> Path:
    return proxies_dir() / f"{key}.mp4"


def touch_proxy(key: str) -> None:
    """Mark a proxy as just used, so the cache limit removes the ones used longest ago first."""
    try:
        os.utime(proxy_file(key))
    except OSError:
        pass


def proxy_status(key: str) -> dict:
    if proxy_file(key).exists():
        return {"state": "ready", "progress": 1.0}
    with _lock:
        job = _jobs.get(key)
        return dict(job) if job else {"state": "none", "progress": 0.0}


def start_proxy(key: str, path: str, duration: float | None) -> dict:
    """Start making a proxy in the background (does nothing if one exists or is on its way)."""
    with _lock:
        _cancelled.discard(key)  # asked for again before a cancelled one had stopped: let it carry on
        if not proxy_file(key).exists() and _jobs.get(key, {}).get("state") != "making":
            _jobs[key] = {"state": "making", "progress": 0.0, "message": ""}
            threading.Thread(target=_make_proxy, args=(key, path, duration), daemon=True).start()
    return proxy_status(key)


def cancel_proxy(key: str) -> dict:
    """Stop making a proxy. The half-made file is deleted; nothing else is touched."""
    with _lock:
        if _jobs.get(key, {}).get("state") == "making":
            _cancelled.add(key)
            proc = _procs.get(key)
            if proc and proc.poll() is None:
                proc.terminate()
        else:
            _jobs.pop(key, None)  # forget an old error, so the next try starts fresh
    return {"state": "none", "progress": 0.0}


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
        with _lock:
            _procs[key] = p
            if key in _cancelled:  # Cancel came in while ffmpeg was starting
                p.terminate()
        for line in p.stdout:  # ffmpeg prints "out_time_us=1234567" lines as it goes
            name, equals, value = line.strip().partition("=")
            if name == "out_time_us" and duration and value.isdigit():
                with _lock:
                    _jobs[key]["progress"] = min(0.99, int(value) / 1e6 / duration)
            elif not equals and line.strip():
                last_error = line.strip()  # a line without "=" is an error message
        ok = p.wait() == 0
        with _lock:
            _procs.pop(key, None)
            cancelled = key in _cancelled
        if cancelled:  # the user pressed Cancel (or chose another clip): tidy up and stop
            partial.unlink(missing_ok=True)
            with _lock:
                _cancelled.discard(key)
                _jobs.pop(key, None)
            return
        if ok and partial.exists() and partial.stat().st_size > 0:
            os.replace(partial, out)
            with _lock:
                _jobs.pop(key, None)
            trim_cache(keep=key)
            return
        partial.unlink(missing_ok=True)
        if file_problem(path):  # the drive went away mid-way: trying the other encoder won't help
            last_error = file_problem(path)["message"]
            break
    with _lock:
        _jobs[key] = {"state": "error", "progress": 0.0,
                      "message": "Couldn't read this file to make a preview. It may be damaged, "
                                 "or in a format that isn't supported yet.",
                      "detail": last_error}  # ffmpeg's own words, shown on hover for troubleshooting


# ----------------------------------------------------------------------------- cache size

def _finished_proxies() -> list[Path]:
    return [f for f in proxies_dir().glob("*.mp4") if not f.name.endswith(".partial.mp4")]


def cache_usage() -> dict:
    """How much disk the preview copies use (Settings › Previews)."""
    files = _finished_proxies()
    total = 0
    for f in files:
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return {"bytes": total, "count": len(files), "limit": PROXY_CACHE_LIMIT, "folder": str(proxies_dir())}


def trim_cache(keep: str | None = None) -> None:
    """Delete the preview copies used longest ago until the folder is under PROXY_CACHE_LIMIT.
    Only ever deletes .mp4 files inside the proxies folder, never the one just made."""
    files = []
    for f in _finished_proxies():
        try:
            st = f.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, f))
    total = sum(size for _, size, _ in files)
    for _, size, f in sorted(files):  # oldest first
        if total <= PROXY_CACHE_LIMIT:
            break
        if f.stem == keep:
            continue
        f.unlink(missing_ok=True)
        total -= size


def clear_cache() -> dict:
    """Settings › Clear previews: stop any proxy being made and delete every preview copy.
    Only the proxies folder is touched; the original footage never is."""
    with _lock:
        making = [k for k, j in _jobs.items() if j.get("state") == "making"]
    for key in making:
        cancel_proxy(key)
    for f in proxies_dir().glob("*.mp4"):  # finished copies and half-made ones
        f.unlink(missing_ok=True)
    with _lock:
        _jobs.clear()
    return cache_usage()
