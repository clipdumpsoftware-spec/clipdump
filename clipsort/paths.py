"""Where ClipSort keeps its own files (settings, caches, thumbnails)."""

import os
import sys
from pathlib import Path

from . import APP_NAME


def app_support_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def thumbs_dir() -> Path:
    d = app_support_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def proxies_dir() -> Path:
    """Small 720p H.264 copies of clips the player can't decode (e.g. LUMIX 4:2:2 10-bit)."""
    d = app_support_dir() / "proxies"
    d.mkdir(parents=True, exist_ok=True)
    return d


def resource_path(*parts: str) -> Path:
    """Path to bundled resources (works both from source and inside a PyInstaller .app)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)
