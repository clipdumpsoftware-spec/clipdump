"""Turn Python errors into plain English for the screen.

The engine catches errors so a scan or a run never leaves the window spinning, but the raw text
("PermissionError: [Errno 13] Permission denied: '/Volumes/T7'") means nothing to most people.
plain_error() says what happened and what to do about it. The technical text is kept at the end
in brackets only when there's no plainer way to say it.
"""

from __future__ import annotations

import errno
from pathlib import Path

from . import APP_NAME


def missing_drive(path: str | Path | None) -> str | None:
    """The name of the drive a path is on, if that drive isn't plugged in (e.g. "T7" for
    /Volumes/T7/Footage when the T7 is unplugged). None when the path isn't on an external
    drive, or the drive is there."""
    if not path:
        return None
    parts = Path(path).expanduser().parts
    if len(parts) > 2 and parts[1] == "Volumes" and not Path("/Volumes", parts[2]).is_dir():
        return parts[2]
    return None


def _drive_of(e: OSError) -> str | None:
    """The unplugged drive behind an error, from either of the paths it mentions."""
    return missing_drive(getattr(e, "filename", None)) or missing_drive(getattr(e, "filename2", None))


def plain_error(e: BaseException, name_file: bool = True) -> str:
    """One or two sentences for the screen, for any error the engine catches. name_file=False
    leaves the file's name out, for lists that already start with it ("P1000101.MOV: …")."""
    if isinstance(e, OSError):
        drive = _drive_of(e)
        if drive:
            return f"The drive “{drive}” isn't connected. Plug it back in and try again."
        name = Path(e.filename).name if name_file and getattr(e, "filename", None) else ""
        code = e.errno
        if code == errno.ENOSPC:
            return "The destination drive is full. Free up some space, or choose a bigger drive."
        if code in (errno.EACCES, errno.EPERM):
            return (f"macOS didn't let {APP_NAME} use " + (f"“{name}”" if name else "that folder") + ". "
                    "Check System Settings › Privacy & Security › Files and Folders, or choose another folder.")
        if code == errno.ENOENT:
            start = f"“{name}” isn't" if name else "It isn't" if not name_file else "A file isn't"
            return start + " there any more" + \
                ". It may have been moved, renamed or deleted, or its drive unplugged."
        if code == errno.EROFS:
            return "That drive is read-only, so nothing can be written to it. Choose another destination."
        if code in (errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE):
            return "The drive stopped responding. It may have been unplugged. Plug it back in and try again."
        if code == errno.ENAMETOOLONG:
            return "A file or folder name is too long for macOS. Shorten the destination or the file-name template."
        if code == errno.EEXIST:
            return (f"“{name}” already exists" if name else "Something with that name already exists") + "."
        if code == errno.ENOTDIR:
            return "Part of that path is a file, not a folder. Choose another folder."
        if code is None and str(e):  # raised by clipdump itself, already in plain English
            return str(e)
        detail = e.strerror or str(e)
        return f"Couldn't read or write a file ({detail})."
    text = str(e).strip()
    return f"Something went wrong inside {APP_NAME} ({type(e).__name__}{': ' + text if text else ''})."
