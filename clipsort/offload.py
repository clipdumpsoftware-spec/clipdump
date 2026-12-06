"""Card offload: copy everything from a memory card (or any folder) to a primary drive and an
optional backup drive, and check every copy, before anything is scanned or organised.

How it works, in plain English:
1. Preflight: is the card readable, are the drives connected, writable, big enough, and not the
   card itself? Nothing is written until every check passes.
2. Copy: each file on the card is read ONCE, in 8 MB pieces. Each piece goes to every drive at
   the same time (one writer thread per drive, each with a small queue, so memory stays small and
   the slowest drive sets the pace). The SHA-256 checksum of what was read is worked out on the way.
   Each copy is written to "<name>.partial", flushed all the way to the drive (F_FULLFSYNC: a plain
   fsync can leave the data in an external drive's own cache on macOS), size-checked, given the
   card file's modified time (clipdump reads capture times from it), and only then renamed.
3. Verify: every copy is read back from the drive with macOS's file cache turned off (F_NOCACHE)
   and its checksum compared with the card's. A file is "verified" on a drive only if they match.
4. Record: a manifest (JSON) in <primary>/.clipsort/offload-<id>.json, updated as the run goes, so
   a crash or an unplugged drive leaves a usable record. It's what Resume, Sync backup, Undo and
   Eject work from.

The card is only ever read: nothing on it is changed, renamed or deleted.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import plistlib
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from . import APP_NAME
from .errors import missing_drive, plain_error
from .organiser import RUNS_DIR, name_key, run_files, safe_name
from .scanner import TimeLeft

MANIFEST_VERSION = 1
CHECKSUM = "sha256"                 # built into Python; 3.2 GB/s on an M4, far faster than any card
CHUNK = 8 * 1024 * 1024             # read and write in 8 MB pieces
QUEUE_CHUNKS = 4                    # at most 4 pieces (32 MB) waiting for each drive
SPACE_MARGIN_RATIO = 0.02           # each drive needs the card's size plus 2% …
SPACE_MARGIN_MIN = 1_000_000_000    # … or plus 1 GB, whichever is more
MTIME_SLACK_NS = 2_000_000_000      # FAT cards keep times to 2 s, HFS+ drives to 1 s
SAVE_EVERY = 2.0                    # seconds between manifest saves while running
MIB = 1024 * 1024

# macOS's own housekeeping files: never copied
JUNK_FOLDERS = {".Spotlight-V100", ".fseventsd", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100"}
JUNK_FILES = {".DS_Store"}          # plus every "._name" file (Finder's extra data on non-Mac drives)

ROLES = ("primary", "backup")
# A file's status on one drive (manifest "files" → "drives"):
#   pending   not copied yet          copied    copied and size-checked, not verified yet
#   verified  checksum matches        failed    copying or verifying failed (see "errors")
#   changed   was verified, but no longer matches; left alone
#   removed   removed by Undo

PERMISSION_HELP = (f"macOS didn't let {APP_NAME} read the card. Open System Settings › Privacy & Security › "
                   f"Files and Folders, turn on Removable Volumes for {APP_NAME}, then try again.")


class Stopped(Exception):
    """The run can't go on: the card was removed, a drive is full or unplugged, or a file couldn't
    be read. The message is already in plain English."""

    def __init__(self, message: str, role: str | None = None):
        super().__init__(message)
        self.role = role


class Cancelled(Exception):
    """Cancel was pressed."""


# ---------------------------------------------------------------------- small helpers

def is_junk(name: str, folder: bool = False) -> bool:
    if folder:
        return name in JUNK_FOLDERS
    return name in JUNK_FILES or name.startswith("._")


def list_source(source: Path) -> tuple[list[dict], list[str]]:
    """Every file to copy under source, as {path (relative, with /), size, mtime_ns}, in a stable
    order, plus the relative paths of things that were skipped (shortcuts and special files).
    Raises OSError if a folder can't be read."""
    files, skipped = [], []

    def fail(e: OSError):
        raise e

    for folder, dirs, names in os.walk(source, onerror=fail):
        for d in [d for d in dirs if os.path.islink(Path(folder, d))]:  # shortcuts to folders aren't followed
            skipped.append(Path(folder, d).relative_to(source).as_posix())
            dirs.remove(d)
        dirs[:] = sorted(d for d in dirs if not is_junk(d, folder=True))
        for name in sorted(names):
            if is_junk(name):
                continue
            p = Path(folder, name)
            rel = p.relative_to(source).as_posix()
            st = os.lstat(p)
            if not os.path.isfile(p) or os.path.islink(p):
                skipped.append(rel)
                continue
            files.append({"path": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns})
    return files, skipped


def volume_info(path: Path) -> dict:
    """The drive a path is on: its mount point (/Volumes/LUMIX), name and UUID (None if unknown)."""
    mount = Path(path).expanduser().resolve()
    while not os.path.ismount(mount) and mount != mount.parent:
        mount = mount.parent
    name = mount.name if str(mount).startswith("/Volumes/") else "this Mac"
    uuid = None
    try:
        out = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                             capture_output=True, timeout=15).stdout
        info = plistlib.loads(out)
        uuid = info.get("VolumeUUID") or info.get("DiskUUID")
        name = info.get("VolumeName") or name
    except Exception:
        pass
    return {"mount": str(mount), "name": name, "uuid": uuid}


def drive_label(path) -> str:
    """What to call a destination in messages: the drive's name ("T7"), or the folder's."""
    parts = Path(path).expanduser().parts
    if len(parts) > 2 and parts[1] == "Volumes":
        return parts[2]
    return Path(path).name or "this Mac"


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


def _free_space(path) -> int:
    return shutil.disk_usage(path).free


def space_needed(nbytes: int) -> int:
    """The card's size plus a safety margin."""
    return nbytes + max(SPACE_MARGIN_MIN, int(nbytes * SPACE_MARGIN_RATIO))


def _full_sync(fd: int) -> None:
    """Push a file all the way onto the drive. On macOS a plain fsync only reaches the drive's
    own cache; F_FULLFSYNC asks the drive to write it for real. Some drives (and network shares)
    don't support it, so fall back to fsync."""
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except OSError:
        os.fsync(fd)


def _no_cache(fd: int) -> None:
    """Turn macOS's file cache off for this open file, so a read-back really comes from the drive
    (and the copy doesn't push other apps' data out of memory)."""
    try:
        fcntl.fcntl(fd, fcntl.F_NOCACHE, 1)
    except OSError:
        pass


def hash_file(path: Path, on_bytes=None, checkpoint=None) -> str:
    """SHA-256 of a file, read with the cache off. on_bytes(n) is called after each piece;
    checkpoint() is called before each piece (it raises Cancelled when Cancel is pressed)."""
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY)
    try:
        _no_cache(fd)
        while True:
            if checkpoint:
                checkpoint()
            chunk = os.read(fd, CHUNK)
            if not chunk:
                break
            h.update(chunk)
            if on_bytes:
                on_bytes(len(chunk))
    finally:
        os.close(fd)
    return h.hexdigest()


def write_json(path: Path, data: dict) -> None:
    """Write JSON so a crash leaves either the old file or the new one, never half of one."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_manifest(path) -> dict:
    data = json.loads(Path(path).read_text())
    if data.get("kind") != "offload" or not isinstance(data.get("files"), list):
        raise ValueError(f"That isn't a {APP_NAME} offload record.")
    if data.get("version", 0) > MANIFEST_VERSION:
        raise ValueError(f"That offload record was made by a newer version of {APP_NAME}. Update {APP_NAME} to use it.")
    return data


def default_name(source: Path) -> str:
    """"2026-11-16 LUMIX": today's date and the card's (or folder's) name. A name that already
    starts with a date ("2026-11-30 Vienna Light Show") is used as it is, not given a second one."""
    vol = volume_info(source)
    label = safe_name(vol["name"] if Path(vol["mount"]) == source.resolve() else source.name)
    if re.match(r"\d{4}-\d{2}-\d{2}\b", label):
        return label
    return f"{datetime.now():%Y-%m-%d} {label}"


def clean_name(name: str | None, source: Path) -> str:
    typed = " ".join(str(name or "").split())
    return safe_name(typed) if typed else default_name(source)


def free_folder_name(root: Path, name: str) -> str:
    """name, or "name 2", "name 3"… if something with that name is already in root."""
    taken = {name_key(n) for n in os.listdir(root)}
    candidate, n = name, 2
    while name_key(candidate) in taken:
        candidate, n = f"{name} {n}", n + 1
    return candidate


def claim_folder(root: Path, name: str) -> Path:
    """Make a new, empty folder for this offload. Never reuses or merges into an existing one."""
    while True:
        folder = root / free_folder_name(root, name)
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue  # something appeared with that name in the meantime: try the next number


def same_mtime(a_ns: int, b_ns: int) -> bool:
    return abs(a_ns - b_ns) <= MTIME_SLACK_NS


# ---------------------------------------------------------------------- cards and history

CARD_FOLDERS = ("DCIM", "PRIVATE")  # what cameras put at the top of a card (LUMIX, Sony, DJI…)
_card_cache: dict = {}  # mount -> (volume UUID, details), so a card is only counted once


def list_cards() -> list[dict]:
    """Memory cards plugged in now: removable or external drives with a DCIM or PRIVATE folder
    at the top. Each is {path, name, files, bytes, clips}. Only reads the cards."""
    cards = []
    try:
        mounts = sorted(Path("/Volumes").iterdir())
    except OSError:
        return []
    for mount in mounts:
        if not os.path.ismount(mount) or not any((mount / f).is_dir() for f in CARD_FOLDERS):
            continue
        try:
            info = plistlib.loads(subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                                                 capture_output=True, timeout=10).stdout)
        except Exception:
            continue
        if info.get("Internal") and not (info.get("Ejectable") or info.get("Removable") or info.get("RemovableMedia")):
            continue  # this Mac's own disk
        uuid = info.get("VolumeUUID")
        cached = _card_cache.get(str(mount))
        if not cached or cached[0] != uuid:
            try:
                files = list_source(mount)[0]
            except OSError:
                files = None  # not readable (e.g. the Removable Volumes permission): still show the card
            clips = sum(Path(f["path"]).suffix.lower() in (".mov", ".mp4", ".mts", ".mxf", ".avi", ".insv")
                        for f in files or [])
            details = {"path": str(mount), "name": info.get("VolumeName") or mount.name,
                       "files": len(files) if files is not None else None,
                       "bytes": sum(f["size"] for f in files or []), "clips": clips}
            _card_cache[str(mount)] = cached = (uuid, details)
        cards.append(cached[1])
    for gone in set(_card_cache) - {c["path"] for c in cards}:
        _card_cache.pop(gone, None)
    return cards


def history(roots: list[str]) -> list[dict]:
    """Offloads recorded under each primary folder in roots, newest first, with the actions that
    make sense for each one now."""
    out = []
    for root in dict.fromkeys(roots):
        for f in run_files(Path(root).expanduser(), "offload-*.json"):  # new and pre-rename records
            try:
                m = load_manifest(f)
            except Exception:
                continue
            if Path(m["destinations"].get("primary", {}).get("root") or "") != Path(root).expanduser():
                continue  # the copy of a record kept on a backup drive
            out.append(summary(m, f))
    out.sort(key=lambda r: r["created"], reverse=True)
    return out[:20]


def summary(m: dict, path) -> dict:
    """One offload, as the History list and the result screen show it."""
    drives = {}
    for role, d in m["destinations"].items():
        here = bool(d.get("root")) and not missing_drive(d["root"]) and Path(d["root"]).is_dir()
        # found: is the offload's folder still on the drive? None = can't tell (drive unplugged).
        # Only the folder is looked for, not the files in it (that would mean re-reading them).
        found = Path(d["folder"]).is_dir() if here and d.get("folder") else None
        drives[role] = {"label": d.get("label") or "", "status": d["status"], "folder": d.get("folder"),
                        "connected": here, "found": found, "message": d.get("message", ""),
                        "verified": sum(f["drives"].get(role) == "verified" for f in m["files"])}
    primary_done = all(f["drives"].get("primary") == "verified" for f in m["files"])
    undone = any(m.get("undone", {}).values()) or m.get("state") == "undone"
    backup = m["destinations"].get("backup")
    return {
        "manifest": str(path), "id": m["id"], "name": m["name"], "created": m["created"], "state": m["state"],
        "source": m["source"]["name"], "files": len(m["files"]), "bytes": m["source"]["bytes"], "drives": drives,
        "undone": undone,
        # a whole card (not a folder), and whether it's still in the reader: for the Eject button
        "card": m["source"]["path"] == m["source"]["mount"] and m["source"]["mount"].startswith("/Volumes/"),
        "card_connected": Path(m["source"]["mount"]).is_dir(),
        # stopped, cancelled, or a run that never finished (clipdump quit or crashed): Resume carries on
        "can_resume": not undone and m["state"] in ("stopped", "cancelled", "copying", "verifying"),
        "can_sync": not undone and primary_done and drives.get("primary", {}).get("found") is not False and bool(backup) and backup["status"] in ("pending", "stopped", "cancelled"),
        "can_scan": not undone and drives.get("primary", {}).get("connected", False) and drives["primary"]["found"] is not False and bool(m["destinations"]["primary"].get("folder")),
        "can_undo": not undone,
    }


# ---------------------------------------------------------------------- one drive's writer

class _Writer(threading.Thread):
    """Writes one file's pieces to one drive, taking them from a small queue, so every drive
    writes at the same time. Any error is kept in .error for the reader to see."""

    def __init__(self, role: str, partial: Path, stop: threading.Event, on_bytes):
        super().__init__(daemon=True)
        self.role, self.partial, self.stop, self.on_bytes = role, partial, stop, on_bytes
        self.chunks: queue.Queue = queue.Queue(maxsize=QUEUE_CHUNKS)
        self.error: OSError | None = None
        self.written = 0

    def run(self):
        fd = None
        try:
            # O_EXCL: never write into a file that's already there
            fd = os.open(self.partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            _no_cache(fd)
            while not self.stop.is_set():
                try:
                    chunk = self.chunks.get(timeout=0.2)
                except queue.Empty:
                    continue
                if chunk is None:  # the end of the file
                    _full_sync(fd)
                    return
                view = memoryview(chunk)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
                self.written += len(chunk)
                self.on_bytes(self.role, len(chunk))
        except OSError as e:
            self.error = e
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError as e:
                    self.error = self.error or e


# ---------------------------------------------------------------------- the offloader

class Offloader:
    def __init__(self):
        self.lock = threading.Lock()
        self.save_lock = threading.Lock()
        self.undo_lock = threading.Lock()  # one Undo at a time, so two can't race over the same files
        self.progress = self._fresh_progress("idle")
        self.time_left = TimeLeft()
        self.awake: subprocess.Popen | None = None  # the caffeinate process of the current/last run
        self._thread: threading.Thread | None = None
        self._cancel = False
        self._started = 0.0
        self._last_save = 0.0
        self._work_done = 0.0
        self._mib_reported = 0
        self._speed = []  # (time, bytes) samples for the throughput

    # ------------------------------------------------------------------ progress
    @staticmethod
    def _fresh_progress(state: str) -> dict:
        return {"state": state, "phase": "", "files_total": 0, "files_done": 0, "bytes_total": 0, "verify_total": 0,
                "bytes_done": 0, "current": "", "speed": 0, "message": "", "drives": {}, "result": None}

    def _set(self, **kw):
        with self.lock:
            self.progress.update(kw)

    def snapshot(self) -> dict:
        """What the offload screen shows: progress plus time left and elapsed (seconds), like the scan."""
        with self.lock:
            p = json.loads(json.dumps(self.progress))
            running = p["state"] == "running"
            p["eta"] = self.time_left.seconds_left() if running else None
        p["elapsed"] = time.monotonic() - self._started if running and self._started else None
        return p

    def busy(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def wait(self, timeout: float | None = None) -> dict:
        """Wait for the current run to finish (used by the tests). Returns the final progress."""
        if self._thread:
            self._thread.join(timeout)
        return self.snapshot()

    def cancel(self):
        self._cancel = True

    def _checkpoint(self, phase: str) -> None:
        """Called before every piece of work. Stops the run when Cancel was pressed. (The tests
        replace it to slow a run down or to pull a drive at a chosen moment.)"""
        if self._cancel:
            raise Cancelled()

    def _drive_progress(self, role: str, **add):
        with self.lock:
            d = self.progress["drives"].setdefault(role, {})
            for k, v in add.items():
                d[k] = d.get(k, 0) + v

    def _work(self, nbytes: float, speed_bytes: int = 0) -> None:
        """Count work done for the time-left estimate and the throughput."""
        with self.lock:
            self._work_done += nbytes
            whole = int(self._work_done // MIB)
            if whole > self._mib_reported:
                self.time_left.advance(whole - self._mib_reported, (whole - self._mib_reported) * MIB)
                self._mib_reported = whole
            if speed_bytes:
                now = time.monotonic()
                total = (self._speed[-1][1] if self._speed else 0) + speed_bytes
                self._speed.append((now, total))
                while len(self._speed) > 2 and now - self._speed[0][0] > 5:
                    self._speed.pop(0)
                t0, b0 = self._speed[0]
                if now - t0 > 0.5:
                    self.progress["speed"] = int((total - b0) / (now - t0))

    # ------------------------------------------------------------------ keep the Mac awake
    def _keep_awake(self) -> None:
        """Stop the Mac sleeping while the offload runs. caffeinate -w ends by itself if clipdump
        quits or crashes, so the Mac is never kept awake for nothing."""
        try:
            self.awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-m", "-w", str(os.getpid())],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.awake = None  # not fatal: the copy still works, the Mac just might sleep

    def _let_sleep(self) -> None:
        if self.awake and self.awake.poll() is None:
            self.awake.terminate()
            try:
                self.awake.wait(5)
            except subprocess.TimeoutExpired:
                self.awake.kill()

    # ------------------------------------------------------------------ preflight
    def _source_problem(self, src: Path) -> str | None:
        drive = missing_drive(src)
        if drive:
            return f"The card “{drive}” isn't connected. Put it in, then try again."
        if not src.exists():
            return "That folder doesn't exist. Check the path, or choose the card again."
        if not src.is_dir():
            return "That's a file, not a folder. Choose the card or folder it's in."
        try:
            os.listdir(src)
        except PermissionError:
            return PERMISSION_HELP
        except OSError as e:
            return plain_error(e)
        return None

    def _destination_problem(self, role: str, root, src: Path, needed: int) -> str | None:
        what = "primary drive" if role == "primary" else "backup drive"
        drive = missing_drive(root)
        if drive:
            return f"The {what} “{drive}” isn't connected. Plug it in, then try again."
        d = Path(root).expanduser()
        if not d.is_absolute():
            return f"Choose a folder for the {what}, or type its full path (starting with /)."
        if d.exists() and not d.is_dir():
            return f"The {what} is a file, not a folder. Choose a folder."
        if not d.is_dir():
            return f"The {what} folder doesn't exist. Choose another folder."
        rd, rs = d.resolve(), src.resolve()
        if rd == rs or rs in rd.parents:
            return f"The {what} is the card itself, or a folder on it. Choose a folder on another drive."
        try:  # can clipdump write here? A tiny test file, removed straight away
            fd, probe = tempfile.mkstemp(prefix=f".{APP_NAME}-write-check-", dir=d)
            os.close(fd)
            os.unlink(probe)
        except OSError as e:
            return f"Can't write to the {what}. " + plain_error(e)
        free, need = _free_space(d), space_needed(needed)
        if free < need:
            return (f"“{drive_label(d)}” needs {_gb(need)} free (the card plus a safety margin) "
                    f"but has {_gb(free)}. Free up some space, or choose a bigger drive.")
        return None

    def _same_drive_problem(self, primary, backup) -> str | None:
        try:
            if os.stat(primary).st_dev == os.stat(backup).st_dev:
                return ("The backup folder is on the same drive as the primary, so it wouldn't protect "
                        "you if that drive failed. Choose a folder on another drive.")
        except OSError:
            pass
        return None

    def _check(self, source, primary, backup=None, name=None):
        """The preflight report and the list of files to copy."""
        src = Path(source).expanduser()
        # fields: which box each problem belongs to (source / primary / backup), for the setup screen
        report = {"ok": False, "problems": [], "fields": {}, "files": 0, "bytes": 0, "skipped": [], "name": "", "folders": {}}

        def problem_for(field: str, text: str):
            report["problems"].append(text)
            report["fields"].setdefault(field, text)

        problem = self._source_problem(src)
        if problem:
            problem_for("source", problem)
            return report, []
        try:
            files, skipped = list_source(src)
        except PermissionError:
            problem_for("source", PERMISSION_HELP)
            return report, []
        except OSError as e:
            problem_for("source", "Couldn't read everything on the card. " + plain_error(e))
            return report, []
        total = sum(f["size"] for f in files)
        report.update(files=len(files), bytes=total, skipped=skipped, name=clean_name(name, src))
        if not files:
            problem_for("source", "There's nothing on the card to copy.")
        if not primary:
            problem_for("primary", "Choose a primary drive to copy the card to.")
        for role, root in (("primary", primary), ("backup", backup)):
            if not root:
                continue
            problem = self._destination_problem(role, root, src, total)
            if problem:
                problem_for(role, problem)
            else:
                report["folders"][role] = str(Path(root).expanduser() / free_folder_name(Path(root).expanduser(), report["name"]))
        if primary and backup and not report["problems"]:
            problem = self._same_drive_problem(Path(primary).expanduser(), Path(backup).expanduser())
            if problem:
                problem_for("backup", problem)
        report["ok"] = not report["problems"]
        return report, files

    def preflight(self, source, primary, backup=None, name=None, backup_later=False) -> dict:
        """Can this offload start? {ok, problems: [plain English], fields: {source/primary/backup:
        its problem}, files, bytes, skipped, name, folders: {role: the folder that would be made},
        backup_missing}. backup_later: the backup isn't checked now (it's copied later). Writes
        nothing (except a tiny test file that's removed straight away)."""
        report = self._check(source, primary, None if backup_later else backup, name)[0]
        report["backup_missing"] = bool(backup and missing_drive(backup))  # its drive isn't plugged in
        return report

    # ------------------------------------------------------------------ starting
    def start(self, source, primary, backup=None, name=None, backup_later=False) -> dict:
        """Check everything, make the folders and the record, then copy in the background.
        backup_later: no backup drive now; it's recorded as pending, for sync_backup() later."""
        if self.busy():
            return {"ok": False, "message": "An offload is already running."}
        report, files = self._check(source, primary, None if backup_later else backup, name)
        if not report["ok"]:
            return {"ok": False, "message": report["problems"][0], "problems": report["problems"]}
        src = Path(source).expanduser()
        vol = volume_info(src)
        primary_root = Path(primary).expanduser()
        runs = primary_root / RUNS_DIR
        runs.mkdir(exist_ok=True)
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = runs / f"offload-{run_id}.json"
        n = 2
        while path.exists():  # two offloads in the same second must not share a record
            path = runs / f"offload-{run_id}-{n}.json"
            n += 1
        now = datetime.now().isoformat(timespec="seconds")
        roles = ["primary"] + (["backup"] if backup and not backup_later else [])
        dests = {}
        for role, root in (("primary", primary_root), ("backup", Path(backup).expanduser() if backup else None)):
            if role in roles:
                dests[role] = {"root": str(root), "folder": str(claim_folder(root, report["name"])),
                               "label": drive_label(root), "status": "copying", "message": ""}
        if backup_later:  # the backup drive (if one was chosen) is remembered for sync_backup()
            later = Path(backup).expanduser() if backup else None
            dests["backup"] = {"root": str(later) if later else None, "folder": None,
                               "label": drive_label(later) if later else "", "status": "pending",
                               "message": "To be copied later from the primary drive."}
        m = {
            "version": MANIFEST_VERSION, "kind": "offload", "id": path.stem[len("offload-"):],
            "name": report["name"], "state": "copying", "created": now, "updated": now, "finished": None,
            "checksum": CHECKSUM,
            "source": {"path": str(src), "name": vol["name"] if Path(vol["mount"]) == src.resolve() else src.name,
                       "mount": vol["mount"], "volume_uuid": vol["uuid"], "files": len(files), "bytes": report["bytes"]},
            "destinations": dests,
            "skipped": report["skipped"],
            "files": [f | {"sha256": None, "drives": {r: "pending" for r in dests}, "errors": {}} for f in files],
            "undone": {},
        }
        self._save(m, path)
        self._launch(m, path, src, roles, from_card=True, recheck=False)
        return {"ok": True, "manifest": str(path), "folders": {r: d["folder"] for r, d in dests.items() if d["folder"]}}

    def resume(self, manifest_path, backup_later=False) -> dict:
        """Carry on with an offload that stopped. Files already verified on a drive are checked
        against their recorded checksum and skipped; the rest are copied again from the card.
        backup_later: carry on without the backup drive, which is then left for sync_backup()."""
        if self.busy():
            return {"ok": False, "message": "An offload is already running."}
        path = Path(manifest_path)
        try:
            m = load_manifest(path)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't read that offload record. {plain_error(e)}"}
        if m.get("state") == "undone" or any(m["undone"].values()):
            return {"ok": False, "message": "That offload was undone. Start a new offload instead."}
        src = Path(m["source"]["path"])
        problem = self._source_problem(src)
        if problem:
            return {"ok": False, "message": problem}
        uuid = m["source"].get("volume_uuid")
        if uuid and volume_info(src)["uuid"] not in (None, uuid):
            return {"ok": False, "message": f"This isn't the same card as before (“{m['source']['name']}”). "
                                            "Put the original card in, or start a new offload."}
        try:
            now_files = {f["path"]: f for f in list_source(src)[0]}
        except OSError as e:
            return {"ok": False, "message": PERMISSION_HELP if isinstance(e, PermissionError) else plain_error(e)}
        changed = [f for f in m["files"] if f["path"] not in now_files
                   or now_files[f["path"]]["size"] != f["size"]
                   or not same_mtime(now_files[f["path"]]["mtime_ns"], f["mtime_ns"])]
        if changed:
            return {"ok": False, "message": f"The card has changed since this offload started ({len(changed)} "
                                            f"files are different or gone), so {APP_NAME} won't mix the two. "
                                            "Start a new offload instead."}
        backup = m["destinations"].get("backup")
        if backup_later and backup and backup["status"] != "pending":
            backup.update(status="pending", message="To be copied later from the primary drive.")
        roles = [r for r, d in m["destinations"].items() if d["status"] not in ("pending", "undone")]
        problem = self._prepare_roles(m, roles, src)
        if problem:
            return {"ok": False, "message": problem}
        if len(roles) == 2:
            problem = self._same_drive_problem(m["destinations"]["primary"]["root"], m["destinations"]["backup"]["root"])
            if problem:
                return {"ok": False, "message": problem}
        m["state"] = "copying"
        self._save(m, path)
        self._launch(m, path, src, roles, from_card=True, recheck=True)
        return {"ok": True, "manifest": str(path)}

    def sync_backup(self, manifest_path, backup_root=None) -> dict:
        """Copy a finished offload from the primary drive to the backup drive, without the card,
        checking every file against the checksum recorded when it came off the card."""
        if self.busy():
            return {"ok": False, "message": "An offload is already running."}
        path = Path(manifest_path)
        try:
            m = load_manifest(path)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't read that offload record. {plain_error(e)}"}
        if any(m["undone"].values()):
            return {"ok": False, "message": "That offload was undone, so there's nothing to back up."}
        primary = m["destinations"]["primary"]
        if any(f["drives"].get("primary") != "verified" for f in m["files"]):
            return {"ok": False, "message": "Not every file is verified on the primary drive yet. Resume the offload first."}
        pfolder = Path(primary["folder"])
        if missing_drive(pfolder) or not pfolder.is_dir():
            return {"ok": False, "message": f"The primary drive “{primary['label']}” isn't connected. Plug it in, then try again."}
        b = m["destinations"].get("backup") or {"root": None, "folder": None, "label": "", "status": "pending", "message": ""}
        root = Path(backup_root).expanduser() if backup_root else (Path(b["root"]) if b.get("root") else None)
        if not root:
            return {"ok": False, "message": "Choose a backup drive."}
        if b.get("root") and Path(b["root"]) != root:
            b["folder"] = None  # a different backup drive from last time: start a fresh folder there
        b.update(root=str(root), label=drive_label(root))
        m["destinations"]["backup"] = b
        for f in m["files"]:
            f["drives"].setdefault("backup", "pending")
        problem = self._prepare_roles(m, ["backup"], pfolder) or self._same_drive_problem(primary["root"], root)
        if problem:
            return {"ok": False, "message": problem}
        m["state"] = "copying"
        self._save(m, path)
        self._launch(m, path, pfolder, ["backup"], from_card=False, recheck=True)
        return {"ok": True, "manifest": str(path), "folder": b["folder"]}

    def _prepare_roles(self, m: dict, roles: list[str], src: Path) -> str | None:
        """Before a resume or sync: check each drive, make its folder if needed, and clear out
        anything half-done from last time (only files this offload recorded, in its own folder)."""
        for role in roles:
            d = m["destinations"][role]
            remaining = sum(f["size"] for f in m["files"] if f["drives"].get(role) not in ("verified", "copied"))
            problem = self._destination_problem(role, d["root"], src, remaining)
            if problem:
                return problem
            if not d.get("folder"):
                d["folder"] = str(claim_folder(Path(d["root"]), m["name"]))
            Path(d["folder"]).mkdir(parents=True, exist_ok=True)
            d.update(status="copying", message="")
            folder = Path(d["folder"])
            for f in m["files"]:
                if f["drives"].get(role) in ("pending", "failed"):
                    dst = folder / f["path"]
                    try:
                        dst.with_name(dst.name + ".partial").unlink(missing_ok=True)
                        # Not verified, in this offload's own folder, and the card (or primary copy)
                        # is here to copy it again from: a leftover from a crash, safe to replace.
                        if dst.is_file() and not dst.is_symlink():
                            dst.unlink()
                    except OSError as e:
                        return self._drive_stop(e, role, m).args[0]
                    f["drives"][role] = "pending"
                    f["errors"].pop(role, None)
        return None

    def _launch(self, m, path, src, roles, from_card, recheck):
        self._cancel = False
        with self.lock:
            self.progress = self._fresh_progress("running")
            self.progress["phase"] = "Starting"
            self.progress["drives"] = {r: {"label": m["destinations"][r]["label"], "copied_bytes": 0, "copied_files": 0,
                                           "verified_bytes": 0, "verified_files": 0, "status": "copying"} for r in roles}
            self.time_left = TimeLeft()
            self._work_done, self._mib_reported, self._speed = 0.0, 0, []
        self._started = time.monotonic()
        self._thread = threading.Thread(target=self._run, args=(m, path, src, roles, from_card, recheck), daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ the run
    def _save(self, m: dict, path: Path, force: bool = True) -> None:
        if not force and time.monotonic() - self._last_save < SAVE_EVERY:
            return
        with self.save_lock:
            m["updated"] = datetime.now().isoformat(timespec="seconds")
            try:
                write_json(path, m)
            except OSError:
                pass  # the primary drive went away; the final message already says so
            self._last_save = time.monotonic()

    def _run(self, m: dict, path: Path, src: Path, roles: list[str], from_card: bool, recheck: bool) -> None:
        self._keep_awake()
        self._ctx = {"from_card": from_card, "src": src, "m": m,
                     "source_label": m["source"]["name"] if from_card else m["destinations"]["primary"]["label"],
                     "source_mount": m["source"]["mount"] if from_card else m["destinations"]["primary"]["root"]}
        problems: list[dict] = []
        state, message = "done", ""
        try:
            todo = [f for f in m["files"] if any(f["drives"].get(r) in ("pending", "failed") for r in roles)]
            check = {r: [f for f in m["files"] if f["drives"].get(r) == "verified"] for r in roles} if recheck else {}
            copy_bytes = sum(f["size"] for f in todo)
            verify_bytes = max([sum(f["size"] for f in m["files"] if f["drives"].get(r) in ("pending", "failed", "copied"))
                                for r in roles] or [0])
            check_bytes = max([sum(f["size"] for f in fs) for fs in check.values()] or [0])
            total_work = copy_bytes + verify_bytes + check_bytes
            # what this run has to do (less than the whole card when resuming)
            self._set(files_total=len(todo), bytes_total=copy_bytes, verify_total=verify_bytes)
            with self.lock:
                self.time_left.start("Copying", max(1, total_work // MIB), [], total_work)

            if check_bytes:
                self._set(phase="Checking earlier copies")
                self._parallel(m, path, {r: fs for r, fs in check.items() if fs}, self._recheck_drive)
                # a copy that went missing since last time is back to "pending": copy it again
                todo = [f for f in m["files"] if any(f["drives"].get(r) in ("pending", "failed") for r in roles)]
                self._set(files_total=len(todo), bytes_total=sum(f["size"] for f in todo),
                          verify_total=max(sum(f["size"] for f in m["files"] if f["drives"].get(r) in ("pending", "failed", "copied"))
                                           for r in roles))

            self._set(phase="Copying")
            self._copy_all(m, path, src, roles, todo, from_card, problems)

            self._checkpoint("before verify")
            self._set(phase="Verifying", current="")
            m["state"] = "verifying"
            self._save(m, path)
            to_verify = {r: [f for f in m["files"] if f["drives"].get(r) == "copied"] for r in roles}
            self._parallel(m, path, {r: fs for r, fs in to_verify.items() if fs}, self._verify_drive)
        except Cancelled:
            state, message = "cancelled", "Offload cancelled. Nothing half-copied was kept. Resume carries on from here."
        except Stopped as e:
            state, message = "stopped", str(e)
            if e.role:
                m["destinations"][e.role].update(status="stopped", message=str(e))
        except Exception as e:  # a bug: still stop cleanly and say what happened
            state, message = "stopped", plain_error(e)
        finally:
            self._let_sleep()
            self._finish(m, path, roles, state, message, problems)

    def _parallel(self, m, path, work: dict, fn) -> None:
        """Run fn(m, path, role, files) for each drive at the same time, then raise the first
        problem any of them had (Cancel first, so a cancel is reported as a cancel)."""
        errors = {}

        def one(role, files):
            try:
                fn(m, path, role, files)
            except (Cancelled, Stopped) as e:
                errors[role] = e
            except OSError as e:
                errors[role] = self._drive_stop(e, role, m)

        threads = [threading.Thread(target=one, args=(r, fs), daemon=True) for r, fs in work.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for e in errors.values():
            if isinstance(e, Cancelled):
                raise e
        for e in errors.values():
            raise e

    def _copy_all(self, m, path, src, roles, todo, from_card, problems) -> None:
        for f in todo:
            targets = {}
            for r in roles:
                if f["drives"].get(r) in ("pending", "failed"):
                    dst = Path(m["destinations"][r]["folder"]) / f["path"]
                    try:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                    except OSError as e:
                        raise self._drive_stop(e, r, m)
                    targets[r] = dst
            self._set(current=f["path"])
            try:
                digest = self._copy_file(f, src / f["path"], targets)
            except Stopped as e:
                f["errors"][e.role or ("card" if from_card else "primary")] = str(e)
                if e.role:
                    f["drives"][e.role] = "failed"
                self._save(m, path)
                raise
            if f["sha256"] and digest != f["sha256"]:
                # The file read differently from last time: don't trust either copy
                text = ("The card gave different data for this file than when it was first copied. "
                        "The card may be failing.") if from_card else \
                       ("The copy on the primary drive no longer matches what came off the card, "
                        "so it wasn't copied to the backup.")
                for r, dst in targets.items():
                    dst.unlink(missing_ok=True)
                    f["drives"][r] = "failed"
                    f["errors"][r] = text
                problems.append({"path": f["path"], "error": text})
            else:
                f["sha256"] = digest
                for r in targets:
                    f["drives"][r] = "copied"
                    f["errors"].pop(r, None)
                    self._drive_progress(r, copied_files=1)
            self._set(files_done=self.progress["files_done"] + 1)
            self._save(m, path, force=False)

    def _copy_file(self, f: dict, src: Path, targets: dict) -> str:
        """Read src once and write it to every target at the same time. Returns the SHA-256 of
        what was read. Nothing is left under a final name unless it was written in full,
        flushed and size-checked."""
        stop = threading.Event()
        writers = {r: _Writer(r, dst.with_name(dst.name + ".partial"), stop,
                              lambda role, n: self._drive_progress(role, copied_bytes=n)) for r, dst in targets.items()}
        for w in writers.values():
            w.start()
        h = hashlib.sha256()
        read = 0
        try:
            try:
                fd = os.open(src, os.O_RDONLY)
            except OSError as e:
                raise self._source_stop(e, src)
            try:
                _no_cache(fd)
                while True:
                    self._checkpoint("copy")
                    try:
                        chunk = os.read(fd, CHUNK)
                    except OSError as e:
                        raise self._source_stop(e, src)
                    if not chunk:
                        break
                    read += len(chunk)
                    h.update(chunk)
                    for w in writers.values():
                        self._hand_over(w, chunk)
                    self._set(bytes_done=self.progress["bytes_done"] + len(chunk))
                    self._work(len(chunk), len(chunk))
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if read != f["size"]:
                if missing_drive(src) or not Path(self._ctx["source_mount"]).is_dir():  # the card went mid-read
                    raise self._source_stop(OSError(errno.EIO, "the drive went away", str(src)), src)
                raise Stopped(f"“{src.name}” changed size while it was being copied, so it wasn't kept. "
                              "Make sure nothing else is using the card, then resume.")
            for w in writers.values():
                self._hand_over(w, None)
            for w in writers.values():
                w.join()
            for w in writers.values():
                if w.error:
                    raise self._drive_stop(w.error, w.role)
            for r, dst in targets.items():
                partial = writers[r].partial
                try:
                    if partial.stat().st_size != f["size"]:
                        raise Stopped(f"The copy of “{src.name}” on “{self._ctx['m']['destinations'][r]['label']}” "
                                      "came out a different size from the original, so it was removed.", r)
                    os.utime(partial, ns=(f["mtime_ns"], f["mtime_ns"]))  # the card's modified time
                    if os.path.lexists(dst):  # never overwrite
                        raise FileExistsError(errno.EEXIST, "already exists", str(dst))
                    os.rename(partial, dst)
                except OSError as e:
                    raise self._drive_stop(e, r)
            return h.hexdigest()
        finally:
            stop.set()
            for w in writers.values():
                w.join(timeout=10)
                try:
                    w.partial.unlink(missing_ok=True)  # already renamed if it worked
                except OSError:
                    pass  # the drive is gone; Resume clears it up

    def _hand_over(self, w: _Writer, chunk) -> None:
        """Give a piece to one drive's writer, waiting while its queue is full (the slowest drive
        sets the pace). Stops if that drive has failed or Cancel was pressed."""
        while True:
            if w.error:
                raise self._drive_stop(w.error, w.role)
            if self._cancel:
                raise Cancelled()
            try:
                w.chunks.put(chunk, timeout=0.2)
                return
            except queue.Full:
                pass

    def _verify_drive(self, m, path, role, files) -> None:
        """Read every new copy on one drive back from the drive and compare checksums."""
        folder = Path(m["destinations"][role]["folder"])
        share = 1 / max(1, len([r for r in m["destinations"] if self.progress["drives"].get(r)]))
        for f in files:
            self._set(current=f["path"])
            dst = folder / f["path"]
            try:
                digest = hash_file(dst, lambda n: (self._drive_progress(role, verified_bytes=n), self._work(n * share, n)),
                                   lambda: self._checkpoint("verify"))
            except FileNotFoundError:
                if missing_drive(folder) or not folder.is_dir():
                    raise  # the whole drive went: stop (see _parallel)
                digest = None  # just this copy vanished: copy it again on resume
            if digest == f["sha256"]:
                f["drives"][role] = "verified"
                f["errors"].pop(role, None)
                self._drive_progress(role, verified_files=1)
            else:
                # A copy we just made is wrong: remove it, so nothing bad sits under the real name
                f["drives"][role] = "failed"
                f["errors"][role] = "This copy didn't match the card when it was checked, so it was removed. Resume to copy it again."
                try:
                    dst.unlink()
                except OSError:
                    pass
            self._save(m, path, force=False)

    def _recheck_drive(self, m, path, role, files) -> None:
        """On resume: is each copy verified last time still there and still the same?"""
        folder = Path(m["destinations"][role]["folder"])
        share = 1 / max(1, len(self.progress["drives"]))
        for f in files:
            self._set(current=f["path"])
            dst = folder / f["path"]
            if not dst.is_file():
                f["drives"][role] = "pending"  # gone: copy it again
                continue
            digest = hash_file(dst, lambda n: self._work(n * share, n), lambda: self._checkpoint("recheck"))
            if digest != f["sha256"]:
                f["drives"][role] = "changed"
                f["errors"][role] = ("This copy has changed since it was verified, so it was left alone: move or "
                                     "rename it, then resume to copy it again.")
            else:
                self._drive_progress(role, verified_files=1, verified_bytes=f["size"])
            self._save(m, path, force=False)

    def _source_stop(self, e: OSError, src: Path) -> Stopped:
        ctx = self._ctx
        gone = missing_drive(src) or not Path(ctx["source_mount"]).is_dir()
        if ctx["from_card"]:
            if gone:
                return Stopped(f"The card “{ctx['source_label']}” was removed before the copy finished. "
                               "Nothing half-copied was kept. Put the card back in, then choose Resume.")
            if e.errno in (errno.EACCES, errno.EPERM):
                return Stopped(PERMISSION_HELP)
            return Stopped(f"Couldn't read “{src.name}” from the card. {plain_error(e, name_file=False)} "
                           "The card may be damaged. Nothing half-copied was kept.")
        if gone:
            return Stopped(f"The primary drive “{ctx['source_label']}” was disconnected before the backup finished. "
                           "Plug it back in, then sync the backup again.")
        return Stopped(f"Couldn't read “{src.name}” from the primary drive. {plain_error(e, name_file=False)}")

    def _drive_stop(self, e: OSError, role: str, m: dict | None = None) -> Stopped:
        d = (m or self._ctx["m"])["destinations"][role]
        label = d["label"]
        if missing_drive(d["root"]) or not Path(d["root"]).exists():
            text = (f"“{label}” was disconnected before the copy finished. Nothing half-copied was kept. "
                    "Plug it back in, then choose Resume.")
        elif e.errno == errno.ENOSPC:
            text = f"“{label}” is full. Nothing half-copied was kept. Free up some space, then choose Resume."
        else:
            text = f"Copying to “{label}” stopped. {plain_error(e)}"
        return Stopped(text, role)

    def _finish(self, m, path, roles, state, message, problems) -> None:
        for r in roles:
            d = m["destinations"][r]
            statuses = [f["drives"].get(r) for f in m["files"]]
            if all(s == "verified" for s in statuses):
                d.update(status="verified", message="")
            elif d["status"] != "stopped":
                d.update(status="stopped" if state != "cancelled" else "cancelled",
                         message=d.get("message") or message)
        failed = [{"path": f["path"], "drive": r, "error": f["errors"].get(r, "")}
                  for f in m["files"] for r in roles if f["drives"].get(r) in ("failed", "changed")]
        if state == "done" and failed:
            state = "stopped"
            message = (f"{len(failed)} {'copy' if len(failed) == 1 else 'copies'} didn't pass the check. "
                       "Choose Resume to copy them again.")
        m["state"] = state
        m["finished"] = datetime.now().isoformat(timespec="seconds")
        self._save(m, path)
        self._mirror(m, path)
        with self.lock:
            for r in roles:
                self.progress["drives"][r]["status"] = m["destinations"][r]["status"]
        drives = {}
        for r, d in m["destinations"].items():
            drives[r] = {"label": d["label"], "folder": d["folder"], "status": d["status"], "message": d["message"],
                         "verified": sum(f["drives"].get(r) == "verified" for f in m["files"])}
        result = {"state": state, "message": message, "manifest": str(path), "id": m["id"], "name": m["name"],
                  "files": len(m["files"]), "bytes": m["source"]["bytes"], "drives": drives,
                  "problems": failed + [p for p in problems if p not in failed],
                  "backup_pending": m["destinations"].get("backup", {}).get("status") == "pending",
                  "summary": summary(m, path)}
        self._set(state=state, phase={"done": "Done", "cancelled": "Cancelled"}.get(state, "Stopped"),
                  current="", message=message, result=result)

    def _mirror(self, m: dict, path: Path) -> None:
        """Keep a copy of the record on the backup drive too, so it makes sense on its own."""
        b = m["destinations"].get("backup")
        if not b or not b.get("root") or missing_drive(b["root"]) or not Path(b["root"]).is_dir():
            return
        try:
            runs = Path(b["root"]) / RUNS_DIR
            runs.mkdir(exist_ok=True)
            write_json(runs / path.name, m)
        except OSError:
            pass

    # ------------------------------------------------------------------ undo
    def undo_warning(self, m: dict) -> str:
        """What the confirmation must say before an offload is undone."""
        text = ("Undo removes the files this offload copied, but only copies that still match what was "
                "copied. Anything you've changed or added is left alone.")
        verified_on = [r for r, d in m["destinations"].items()
                       if d.get("folder") and not m["undone"].get(r) and any(f["drives"].get(r) == "verified" for f in m["files"])]
        connected = [r for r in verified_on if not missing_drive(m["destinations"][r]["folder"])
                     and Path(m["destinations"][r]["folder"]).is_dir()]
        card_here = Path(m["source"]["path"]).is_dir() and (
            not m["source"].get("volume_uuid") or volume_info(Path(m["source"]["path"]))["uuid"] in (None, m["source"]["volume_uuid"]))
        if len(verified_on) < 2 or len(connected) < len(verified_on):
            text += (" Undoing may remove the only verified copy of this footage: "
                     + ("the other drive isn't connected or has no verified copy." if len(verified_on) >= 1 else
                        "no other drive has a verified copy."))
        else:
            text += " Undoing may remove the only verified copy of this footage if the other drive goes missing."
        text += (" The card is connected, so its originals are still there." if card_here else
                 " The card isn't connected: make sure its footage is still on it, or somewhere else, before you undo.")
        return text

    def undo(self, manifest_path, confirm: bool = False) -> dict:
        """Remove what this offload copied. Needs confirm=True; without it, returns the warning to
        show. Only files this offload created are removed, and only those whose size, modified time
        and checksum still match the record. The card is never touched."""
        if self.busy():
            return {"ok": False, "message": "Wait for the offload to finish (or cancel it) first."}
        path = Path(manifest_path)
        try:
            m = load_manifest(path)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't read that offload record. {plain_error(e)}"}
        warning = self.undo_warning(m)
        if not confirm:
            return {"ok": False, "needs_confirmation": True, "message": warning}
        if not self.undo_lock.acquire(blocking=False):
            return {"ok": False, "message": "Undo is already running. Wait for it to finish."}
        try:
            return self._undo(load_manifest(path), path)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't read that offload record. {plain_error(e)}"}
        finally:
            self.undo_lock.release()

    def _undo(self, m: dict, path: Path) -> dict:
        """The removal itself (undo() holds undo_lock while this runs). The record is read again
        inside the lock, so it includes anything an earlier Undo already removed."""
        removed, kept, problems = 0, [], []
        for role, d in m["destinations"].items():
            if not d.get("folder") or m["undone"].get(role):
                continue
            folder = Path(d["folder"])
            if missing_drive(folder) or not Path(d["root"]).is_dir():
                problems.append(f"“{d['label']}” isn't connected, so its copy was left alone. Undo again when it's plugged in.")
                continue
            left = 0  # the drive is there; if the folder itself has gone, every file counts as already gone
            for f in m["files"]:
                dst = folder / f["path"]
                try:
                    dst.with_name(dst.name + ".partial").unlink(missing_ok=True)  # half-copied leftovers
                except OSError:
                    pass
                if f["drives"].get(role) not in ("copied", "verified"):
                    continue
                reason = self._undo_check(dst, f)
                if reason == "already gone":  # nothing left to remove (deleted in Finder, say)
                    f["drives"][role] = "removed"
                    continue
                if reason:
                    kept.append(f"{f['path']} on “{d['label']}”: {reason}")
                    left += 1
                    continue
                try:
                    dst.unlink()
                    f["drives"][role] = "removed"
                    removed += 1
                except FileNotFoundError:  # went while we were checking it: gone either way
                    f["drives"][role] = "removed"
                except OSError as e:
                    kept.append(f"{f['path']} on “{d['label']}”: {plain_error(e, name_file=False)}")
                    left += 1
            self._remove_empty_folders(folder)
            if left == 0:
                m["undone"][role] = True
                d.update(status="undone", message="")
        if m["undone"] and all(m["undone"].get(r) for r, d in m["destinations"].items() if d.get("folder")):
            m["state"] = "undone"
        self._save(m, path)
        self._mirror(m, path)
        return {"ok": True, "removed": removed, "kept": kept, "problems": problems,
                "message": f"Removed {removed} {'file' if removed == 1 else 'files'}." +
                           (f" {len(kept)} left alone." if kept else "")}

    @staticmethod
    def _undo_check(dst: Path, f: dict) -> str:
        """"" if this copy is exactly what the offload made, else why it's being kept."""
        try:
            st = os.lstat(dst)
        except FileNotFoundError:
            return "already gone"
        if not os.path.isfile(dst) or os.path.islink(dst):
            return f"not the file {APP_NAME} copied"
        if st.st_size != f["size"]:
            return "changed size since it was copied"
        if not same_mtime(st.st_mtime_ns, f["mtime_ns"]):
            return "modified since it was copied"
        if not f.get("sha256") or hash_file(dst) != f["sha256"]:
            return "contents changed since it was copied"
        return ""

    @staticmethod
    def _remove_empty_folders(folder: Path) -> None:
        """Remove folders left empty, deepest first, and the offload's own folder if it's empty."""
        for d, _subdirs, _names in sorted(os.walk(folder), key=lambda t: len(Path(t[0]).parts), reverse=True):
            try:
                junk = Path(d, ".DS_Store")  # Finder's own file only; anything else keeps the folder
                if junk.exists() and len(os.listdir(d)) == 1:
                    junk.unlink()
                os.rmdir(d)
            except OSError:
                pass

    # ------------------------------------------------------------------ eject
    def eject(self, manifest_path) -> dict:
        """Eject the card, but only when every file on it is verified on at least one drive.
        The card itself is never changed. Returns a warning when only one drive has a copy."""
        if self.busy():
            return {"ok": False, "message": "Wait for the offload to finish before ejecting the card."}
        try:
            m = load_manifest(manifest_path)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't read that offload record. {plain_error(e)}"}
        unverified = [f for f in m["files"] if "verified" not in f["drives"].values()]
        if unverified:
            n = len(unverified)
            return {"ok": False, "message": f"{n} {'file isn' if n == 1 else 'files aren'}'t verified on any drive yet, "
                                            "so the card stays in. Resume the offload first."}
        src = m["source"]
        if src["path"] != src["mount"] or not src["mount"].startswith("/Volumes/"):
            return {"ok": False, "message": "This offload came from a folder, not a card, so there's nothing to eject."}
        if not Path(src["mount"]).is_dir():
            return {"ok": True, "message": "The card is already out.", "warning": ""}
        if src.get("volume_uuid") and volume_info(Path(src["mount"]))["uuid"] not in (None, src["volume_uuid"]):
            return {"ok": False, "message": f"The card in the reader now isn't the one this offload copied. Eject it in Finder."}
        both = [r for r, d in m["destinations"].items() if d.get("folder")
                and all(f["drives"].get(r) == "verified" for f in m["files"])]
        warning = ""
        if len(both) < 2:
            warning = ("Only one drive has a verified copy. Keep the card safe, and don't format it, "
                       "until the backup has been synced.")
        done = subprocess.run(["/usr/sbin/diskutil", "eject", src["mount"]], capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            return {"ok": False, "message": "macOS couldn't eject the card. Close anything that's using it "
                                            "(Finder windows, other apps), then try again."}
        return {"ok": True, "message": f"“{src['name']}” was ejected. You can take it out.", "warning": warning}
