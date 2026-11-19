"""Where clipdump keeps its own files (settings, caches, thumbnails)."""

import os
import shutil
import sys
from pathlib import Path

from . import APP_NAME, OLD_APP_NAME

# Not copied from the old folder: the player's preview copies (up to 5 GB). They're remade the
# first time a clip that needs one is played, so copying them would only double the disk space.
NOT_MIGRATED = {"proxies"}


def _data_base() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home()))
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))


# How the app's own folder was spelt for one day (19 Nov 2026), before the name went lowercase.
INTERIM_NAMES = ("Clipdump",)


def fix_folder_spelling(base: Path) -> None:
    """Make the app's own folder's name exactly APP_NAME.

    A Mac's disk is normally case-insensitive: "Clipdump" and "clipdump" are the same folder, and
    only Finder still shows the capital. Renaming it to the exact spelling changes nothing inside
    it (no copy, nothing removed). Only ever done for INTERIM_NAMES, and only when both names
    really are the same folder; on a case-sensitive disk they're different folders, so this does
    nothing and migrate_app_support() copies from the old ClipSort folder as usual."""
    try:
        names = os.listdir(base)
    except OSError:
        return
    target = base / APP_NAME
    for name in names:
        if name in INTERIM_NAMES and name != APP_NAME and target.exists() and os.path.samefile(base / name, target):
            try:
                os.rename(base / name, target)
            except OSError as e:  # cosmetic: the folder still works under either spelling
                print(f"Couldn't rename {base / name} to {target} ({e}).")


def migrate_app_support(base: Path) -> Path | None:
    """Copy the old ClipSort folder to the new clipdump one, once. Safe to run any number of times.

    - The new folder exists already: nothing to do (it's only ever made complete, see below).
    - There's no old folder: nothing to do (a fresh install).
    - Otherwise: copy the old folder into a temporary folder next to it, then rename that to the
      new name in one step, so a half-finished copy can never look like a finished one.
    The old folder is only ever read: never changed, moved or deleted.

    Returns the folder to use for this session if the copy failed (the old one, so nothing is
    lost; the copy is tried again next launch), otherwise None."""
    fix_folder_spelling(base)
    new, old = base / APP_NAME, base / OLD_APP_NAME
    if new.exists() or not old.is_dir():
        return None
    temp = base / f".{APP_NAME}-copying-{os.getpid()}"
    try:
        shutil.rmtree(temp, ignore_errors=True)
        shutil.copytree(old, temp, symlinks=True, ignore=lambda folder, names:
                        [n for n in names if Path(folder) == old and n in NOT_MIGRATED])
        temp.rename(new)  # fails if the new folder appeared meanwhile; then the copy is just thrown away
        print(f"Copied your settings from {old} to {new}. The old folder was left as it was.")
        return None
    except OSError as e:
        shutil.rmtree(temp, ignore_errors=True)
        if new.is_dir():  # another copy of the app finished first: use that
            return None
        print(f"Couldn't copy {old} to {new} ({e}). Using the old folder for now; trying again next launch.")
        return old


_DIR: Path | None = None


def app_support_dir() -> Path:
    """The app's own folder, e.g. ~/Library/Application Support/clipdump. The first call copies
    the pre-rename ClipSort folder across if there is one (migrate_app_support)."""
    global _DIR
    if _DIR is None:
        base = _data_base()
        _DIR = migrate_app_support(base) or base / APP_NAME
    _DIR.mkdir(parents=True, exist_ok=True)
    return _DIR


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
