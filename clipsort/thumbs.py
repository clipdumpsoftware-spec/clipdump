"""Thumbnail generation (cached in Application Support)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .paths import thumbs_dir
from .tools import ffmpeg_exe, run, sips_exe

THUMB_W = 480


def thumb_key(path: str, size: int, mtime: float) -> str:
    return hashlib.sha1(f"{path}|{size}|{int(mtime)}".encode()).hexdigest()[:20]


def make_thumb(path: str, key: str, media_type: str, duration: float | None) -> str | None:
    out = thumbs_dir() / f"{key}.jpg"
    if out.exists() and out.stat().st_size > 0:
        return out.name
    if media_type == "audio":
        return None

    if media_type == "photo":
        sips = sips_exe()
        if sips:  # macOS: handles HEIC and most RAW formats natively
            code, _ = run([sips, "-s", "format", "jpeg", "-Z", str(THUMB_W), path, "--out", str(out)], timeout=60)
            if code == 0 and out.exists():
                return out.name

    exe = ffmpeg_exe()
    if not exe:
        return None
    seek = 0.0
    if media_type == "video" and duration:
        seek = min(1.5, duration / 3)
    cmd = [exe, "-v", "quiet", "-nostdin", "-y"]
    if seek:
        cmd += ["-ss", f"{seek:.2f}"]
    cmd += ["-i", path, "-frames:v", "1", "-vf", f"scale='min({THUMB_W},iw)':-2", "-q:v", "5", str(out)]
    code, _ = run(cmd, timeout=60)
    if out.exists() and out.stat().st_size > 0:
        return out.name
    return None
