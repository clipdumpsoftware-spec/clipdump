"""Locating the external command-line helpers ClipSort uses.

- ffmpeg  : ships inside the `imageio-ffmpeg` pip package, so users don't install anything.
- exiftool: built in. ClipSort ships ExifTool (vendor/exiftool) and runs it with the Perl
            interpreter that comes with macOS. A Homebrew copy is used only as a fallback.
- sips    : built into macOS; used for HEIC/RAW photo thumbnails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache

from .paths import resource_path


@lru_cache(maxsize=None)
def ffmpeg_exe() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


@lru_cache(maxsize=None)
def exiftool_cmd() -> list[str] | None:
    """The command prefix for running ExifTool, preferring the copy bundled with ClipSort."""
    bundled = resource_path("vendor", "exiftool", "exiftool")
    perl = shutil.which("perl") or ("/usr/bin/perl" if os.path.exists("/usr/bin/perl") else None)
    if bundled.is_file() and perl:
        cmd = [perl, str(bundled)]
        if run(cmd + ["-ver"], timeout=20)[0] == 0:
            return cmd
    for candidate in ("exiftool", "/opt/homebrew/bin/exiftool", "/usr/local/bin/exiftool"):
        found = shutil.which(candidate)
        if found:
            return [found]
    return None


@lru_cache(maxsize=None)
def exiftool_info() -> dict:
    cmd = exiftool_cmd()
    if not cmd:
        return {"available": False, "version": None, "bundled": False}
    code, out = run(cmd + ["-ver"], timeout=20)
    return {"available": code == 0, "version": out.strip() or None, "bundled": len(cmd) == 2}


@lru_cache(maxsize=None)
def sips_exe() -> str | None:
    return shutil.which("sips")


def run(cmd: list[str], timeout: float = 120, binary: bool = False):
    """Run a command quietly and return (returncode, stdout)."""
    try:
        p = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
        out = p.stdout if binary else p.stdout.decode("utf-8", "replace")
        return p.returncode, out
    except (subprocess.TimeoutExpired, OSError):
        return 1, b"" if binary else ""
