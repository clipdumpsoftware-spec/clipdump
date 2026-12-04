"""Plans and executes the folder structure, with an undo log and editor-friendly exports."""

from __future__ import annotations

import csv
import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import APP_NAME
from .errors import plain_error
from .logprofiles import sidecar_files

# Camera proxy files: small low-resolution copies some cameras record next to each clip, for quick
# editing on a phone (DJI .LRF, GoPro and Insta360 .LRV). They aren't clips themselves, so they're
# never listed in Review; with "Bring camera proxy files along" (keep_proxies) they follow their clip.
PROXY_SUFFIXES = (".LRF", ".lrf", ".LRV", ".lrv")
_GOPRO_CLIP = re.compile(r"G[XH](\d{6})", re.I)  # GoPro: GX010123.MP4 has its proxy in GL010123.LRV


def proxy_files(path: Path) -> list[Path]:
    """The camera's proxy files for one clip: the same name with .LRF / .LRV (DJI, Insta360), or
    GoPro's GL… name for a GX… / GH… clip. Only files that are really there."""
    path = Path(path)
    names = [path.stem + suf for suf in PROXY_SUFFIXES]
    gopro = _GOPRO_CLIP.fullmatch(path.stem)
    if gopro:
        names += [f"GL{gopro.group(1)}.LRV", f"GL{gopro.group(1)}.lrv"]
    seen, out = set(), []
    for name in names:
        p = path.with_name(name)
        if name.lower() not in seen and p.is_file():
            seen.add(name.lower())
            out.append(p)
    return out


def companion_name(companion: Path, src: Path, dst: Path) -> str:
    """What a file travelling with a clip is called at the destination. While the clip keeps the
    camera's name, so does the companion; when the clip gets a new name, the companion takes that
    name with its own ending (P1000101M01.XML -> new name + M01.XML, DJI_0072_D.LRF -> new name + .LRF)."""
    if dst.name == src.name:
        return companion.name
    if companion.name.lower().startswith(src.stem.lower()):
        return dst.stem + companion.name[len(src.stem):]
    return dst.stem + companion.suffix  # a GoPro GL….LRV has its own stem: keep only its ending


# macOS marks a file "dataless" when iCloud has moved its contents off this Mac (Desktop & Documents
# with Optimise Mac Storage): only a placeholder is left, and reading it has to download it first.
SF_DATALESS = 0x40000000


def is_in_icloud_only(path: Path) -> bool:
    try:
        return bool(getattr(Path(path).stat(), "st_flags", 0) & SF_DATALESS)
    except OSError:
        return False


def keep_times(src: Path, dst: Path) -> None:
    """Give a copy the original's dates and permissions. Not shutil.copystat: that also copies
    macOS file flags, and the flag iCloud and Finder put on Desktop files is refused by exFAT
    drives such as a T7 or a card ("Invalid argument", 3 Dec 2026), which failed every copy."""
    st = Path(src).stat()
    os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    try:
        os.chmod(dst, st.st_mode & 0o7777)
    except OSError:
        pass  # exFAT has no permissions to set; the dates are what matter


from .scanner import TimeLeft, effective

# Each destination keeps its undo logs in a hidden folder. New runs write to RUNS_DIR. Runs made
# before the rename to clipdump (Nov 2026) are in ".clipsort": still found, read and undone, but
# never written to, renamed or moved. Anything that looks for runs must go through run_files().
RUNS_DIR = ".clipdump"
OLD_RUNS_DIRS = (".clipsort",)
RUNS_DIRS = (RUNS_DIR, *OLD_RUNS_DIRS)


def is_run_record(path, prefix: str) -> bool:
    """Is this path an undo log (prefix "run-") or card offload record ("offload-") where clipdump
    keeps them: a .json file of that name, directly inside a .clipdump or .clipsort folder? Undo and
    the offload actions only accept these, so no other file can be used to move or remove things."""
    p = Path(str(path))
    return (p.suffix == ".json" and p.name.startswith(prefix) and p.parent.name in RUNS_DIRS
            and p.is_file())


def run_files(root, pattern: str) -> list[Path]:
    """Every undo log or offload record matching pattern (e.g. "run-*.json") in root's run
    folders, new and old, sorted by file name (which starts with the date and time)."""
    found = []
    for name in RUNS_DIRS:
        folder = Path(root) / name
        if folder.is_dir():
            found += folder.glob(pattern)
    return sorted(found, key=lambda f: f.name)

# Every category a folder level can be built from.
LEVELS = {
    "client": "Client",    # typed in on the Organise screen; skipped when left empty
    "project": "Project",  # typed in on the Organise screen; skipped when left empty
    "shoot": "Shoot",
    "date": "Date",
    "month": "Month",
    "roll": "A/B Roll",
    "orientation": "Orientation",
    "camera": "Camera",
    "resolution": "Resolution",
    "fps": "Frame rate",
    "profile": "Colour profile",
    "location": "Location",
    "type": "Media type",
    "content": "Content",  # auto-tagging only (Interview, Talking head, …)
}
JOB_LEVELS = ("client", "project")  # levels that come from the job fields, not from the clip

UNTAGGED = "Untagged"  # folder for clips with no content tag, when "Content" is a folder level

# ---------------------------------------------------------------------- file-name templates
# Tokens the user can click into the file-name template, in the order the chips are shown.
NAME_TOKENS = {
    "client": "Client",
    "project": "Project",
    "job": "Job ref",
    "date": "Date",
    "shoot": "Shoot",
    "roll": "A/B roll",
    "camera": "Camera",
    "resolution": "Resolution",
    "fps": "Frame rate",
    "profile": "Profile",
    "original": "Original name",
    "seq": "Number",
}
JOB_TOKENS = ("client", "project", "job")  # the same for every clip in a run
DEFAULT_TEMPLATE = "{client}_{project}_{date}_{original}"
SEQ_DIGITS = 4            # {seq} is zero-padded: 0001, 0002 …
MAX_NAME_BYTES = 180      # a file name, extension included. macOS allows 255; this leaves room for "-12" and ".partial"
MAX_PATH_BYTES = 1000     # macOS stops opening paths at 1024 bytes
TOKEN_LIMITS = (60, 40, 24, 12)  # if a name is too long, each token is cut to these lengths in turn

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_EDGES = re.compile(r"^[\s.]+|[\s.]+$")    # dots and spaces at either end (a leading dot hides a file)
_TOKEN = re.compile(r"\{(\w+)\}")
_EMPTY = "\x00"                           # stands in for a token that has no value


def _trim_bytes(s: str, limit: int) -> str:
    """Cut a string to at most `limit` bytes of UTF-8 without splitting a character."""
    return s.encode("utf-8")[:limit].decode("utf-8", "ignore")


def safe_name(s: str, limit: int = 80) -> str:
    """Turn any text into something safe to use as one folder or file name.

    Slashes, colons and other characters macOS (or other systems) won't accept become "-",
    dots and spaces are removed from both ends, and the result is kept short.
    """
    s = _UNSAFE.sub("-", str(s))
    s = _EDGES.sub("", s)
    s = _trim_bytes(s[:limit], 240)  # 240 bytes: emoji and accents take several bytes each
    s = _EDGES.sub("", s)            # cutting it short can leave a space or dot at the end
    return s or "Untitled"


TITLE_MAX = 60          # characters in a shoot title: "2026-11-07 " + 60 + " 2" stays under safe_name()'s 80
TITLE_MAX_BYTES = 160   # …and under its 240 bytes, however many emoji or accents it has


def clean_title(text) -> tuple[str, str]:
    """A shoot title typed on Review or Organise, made safe to be part of a folder name, plus a
    plain-English note when anything had to change ("" when nothing did). An empty or unusable
    title gives "", which means the shoot keeps its automatic name ("2026-11-07 Shoot").
    The & and emoji are fine; slashes, colons and the like become "-" (the same rule as safe_name())."""
    typed = " ".join(str(text or "").split())  # trim, and no runs of spaces
    if not typed:
        return "", ""
    title = _UNSAFE.sub("-", typed)
    title = _EDGES.sub("", title)
    title = _trim_bytes(title[:TITLE_MAX], TITLE_MAX_BYTES)
    title = _EDGES.sub("", title)
    notes = []
    if _UNSAFE.search(typed):
        bad = sorted({ch for ch in "".join(_UNSAFE.findall(typed)) if ch.isprintable()})
        quoted = [f"“{ch}”" for ch in bad]
        shown = (", ".join(quoted[:-1]) + " and " + quoted[-1]) if len(quoted) > 1 else (quoted[0] if quoted else "Some characters")
        notes.append(f"{shown} can't be in a folder name on a Mac, so {'it' if len(bad) == 1 else 'they'} became “-”.")
    if _EDGES.sub("", _UNSAFE.sub("-", typed)) != _UNSAFE.sub("-", typed).strip():
        notes.append("Dots at the start or end were removed (a dot at the start hides a folder).")
    if len(_EDGES.sub("", _UNSAFE.sub("-", typed))) > len(title) and title:
        notes.append(f"Shortened to {TITLE_MAX} characters, to keep folder paths a safe length.")
    if not title.strip("- "):  # nothing left but dashes, e.g. "///"
        return "", "That title has nothing a folder name can use, so the shoot keeps its automatic name."
    return title, " ".join(notes)


def name_key(path) -> str:
    """How macOS compares names: "Clip.MOV" and "clip.mov" are the same file, and so are the two
    ways of writing an accented letter. Used to spot collisions before they happen."""
    return unicodedata.normalize("NFC", str(path)).casefold()


def job_values(config: dict) -> dict:
    """The Client, Project and Job reference typed on the Organise screen, made safe for names.
    An empty field gives "" so its folder level or token is simply left out."""
    raw = {"client": config.get("client"), "project": config.get("project"), "job": config.get("job_ref")}
    return {k: (safe_name(v) if str(v or "").strip() else "") for k, v in raw.items()}


def original_name(clip: dict) -> str:
    """The camera's own file name. After a renaming move the clip's current name is the new one,
    so the original is kept separately."""
    return clip.get("original_name") or clip["name"]


def level_value(level: str, clip: dict, session: dict | None, job: dict | None = None) -> str | None:
    if level in JOB_LEVELS:
        return (job or {}).get(level) or None  # empty field: no folder at this level
    eff = effective(clip)
    mt = clip.get("media_type")
    if level == "shoot":
        return session["name"] if session else clip["created"][:10]
    if level == "date":
        return clip["created"][:10]
    if level == "month":
        return clip["created"][:7]
    if level == "roll":
        return eff["roll"]
    if level == "orientation":
        return clip.get("orientation") if mt != "audio" else None
    if level == "camera":
        return clip.get("camera") or "Unknown camera"
    if level == "resolution":
        return clip.get("resolution") if mt == "video" else None
    if level == "fps":
        return clip.get("fps_label") if mt == "video" else None
    if level == "profile":
        return eff["profile"] if mt == "video" else None
    if level == "location":
        return (session or {}).get("location") or "Unknown location"
    if level == "type":
        return {"video": "Video", "photo": "Photos", "audio": "Audio"}.get(mt, "Other")
    if level == "content":
        return eff["content"] or UNTAGGED
    return None



def tagged_filename(clip: dict) -> str:
    """The "Add specs to filenames" switch: P1000101.MOV becomes P1000101_4K_24p_VLog.MOV.
    Only used while "Rename files" is off; with it on, the template decides the name."""
    stem, ext = os.path.splitext(clip["name"])
    eff = effective(clip)
    if clip.get("media_type") != "video":
        return clip["name"]
    tags = [clip.get("resolution"), clip.get("fps_label"), eff["profile"]]
    tags = [re.sub(r"[^A-Za-z0-9]+", "", t) for t in tags if t and t != "Unknown"]
    return f"{stem}_{'_'.join(tags)}{ext}" if tags else clip["name"]


def fill_template(template: str, values: dict) -> str:
    """Swap each {token} for its value.

    A token with no value (say {client} when Client is empty) is dropped together with the
    separator in front of it, so "{client}_{original}" gives "P1000101", not "_P1000101".
    Tokens not in `values` are left exactly as typed.
    """
    def swap(m):
        name = m.group(1)
        if name not in values:
            return m.group(0)
        return values[name] or _EMPTY

    out = _TOKEN.sub(swap, template)
    out = re.sub(r"^(?:\x00[ _.\-]*)+", "", out)  # empty tokens at the very start
    out = re.sub(r"[ _.\-]*\x00", "", out)        # empty tokens elsewhere, with the separator before them
    return out


def clip_tokens(clip: dict, session: dict | None, job: dict, seq: int | None) -> dict:
    """Every template token's raw value for one clip (made safe later, in render_name)."""
    eff = effective(clip)
    video = clip.get("media_type") == "video"
    created = clip.get("created") or ""
    return {
        "client": job.get("client", ""),
        "project": job.get("project", ""),
        "job": job.get("job", ""),
        "date": created[:10],
        "shoot": session["name"] if session else created[:10],
        "roll": eff["roll"],
        "camera": clip.get("camera") or "",
        "resolution": clip.get("resolution") if video else "",
        "fps": clip.get("fps_label") if video else "",
        "profile": eff["profile"] if video else "",
        "original": os.path.splitext(original_name(clip))[0],
        "seq": f"{seq:0{SEQ_DIGITS}d}" if seq is not None else "",
    }


def render_name(template: str, tokens: dict, ext: str, folder: Path) -> str | None:
    """The new file name for one clip, from the template. None if it can't fit within macOS's
    path limit even when shortened (the clip is then skipped and the preview says why).

    Each token goes through safe_name(), so a "/" typed into Client can't create a folder.
    If the name is too long, the tokens are shortened step by step; the original name and the
    sequence number are never cut, so files stay identifiable and numbers stay unique.
    """
    room = min(MAX_NAME_BYTES, MAX_PATH_BYTES - len(str(folder).encode("utf-8")) - 1) - len(ext.encode("utf-8"))
    if room < 24:
        return None
    stem = ""
    for limit in TOKEN_LIMITS:
        values = {}
        for k, v in tokens.items():
            v = "" if v in (None, "Unknown") else str(v)
            keep_whole = k in ("original", "seq")
            values[k] = safe_name(v, limit=200 if keep_whole else limit) if v.strip() else ""
        stem = safe_name(fill_template(template, values), limit=1000) if template.strip() else ""
        if stem == "Untitled" or not stem:
            stem = values.get("original") or "Untitled"  # nothing left of the template: keep the camera's name
        if len(stem.encode("utf-8")) <= room:
            break
    stem = _EDGES.sub("", _trim_bytes(stem, room)) or "Untitled"
    return stem + ext


def seq_pattern(template: str, job: dict) -> re.Pattern | None:
    """A pattern that recognises file names this template made before, and captures their number.

    Used to find numbers already in the destination so a new run never reuses one. Client,
    Project and Job ref are the same for every clip in a run, so they're matched exactly
    (another project's files don't count). Every other token matches any text, and, just like
    fill_template(), it may be missing together with the separator in front of it.
    """
    if "{seq}" not in template:
        return None
    shape = fill_template(template, {k: job.get(k, "") for k in JOB_TOKENS})
    pieces = [p for p in re.split(r"(\{\w+\})", shape) if p]
    is_sep = lambda p: re.fullmatch(r"[ _.\-]+", p) is not None
    out: list[str] = []
    i, seen_seq = 0, False
    while i < len(pieces):
        piece = pieces[i]
        name = piece[1:-1] if _TOKEN.fullmatch(piece) and piece[1:-1] in NAME_TOKENS else None
        if name == "seq" and not seen_seq:
            out.append(r"(\d+)")
            seen_seq = True
        elif name:
            if out and i > 0 and is_sep(pieces[i - 1]):
                out[-1] = "(?:" + out[-1] + ".+?)?"       # "_{camera}" may be missing entirely
            elif not out and i + 1 < len(pieces) and is_sep(pieces[i + 1]):
                out.append("(?:.+?" + re.escape(pieces[i + 1]) + ")?")  # "{camera}_" at the start
                i += 1
            else:
                out.append(".*?")
        else:
            out.append(re.escape(_UNSAFE.sub("-", piece)))
        i += 1
    return re.compile("^" + "".join(out) + r"(?:-\d+)?$", re.IGNORECASE)


def used_numbers(pattern: re.Pattern | None, names) -> int:
    """The highest sequence number found among existing file names (0 if none)."""
    best = 0
    if pattern is None:
        return best
    for n in names:
        m = pattern.match(os.path.splitext(n)[0])
        if m:
            best = max(best, int(m.group(1)))
    return best


def build_plan(clips: list[dict], sessions: list[dict], config: dict, only_ids=None) -> dict:
    """Work out where every clip will go. Pure function: writes nothing to disk.

    only_ids: the clips ticked in Review (a "scope"), or None for every clip. Clips outside the
      scope aren't considered at all: they aren't planned and aren't listed as skipped. Ticked
      clips that are excluded or duplicates are still skipped as usual. The clips themselves
      are never changed, so a scope can't touch anyone's excluded flag.

    Inputs from `config` (all optional apart from destination):
      levels, autotag, skip_duplicates, separate_misfires, tag_filenames: as before
      client, project, job_ref:  the job fields on the Organise screen ("" = not used)
      root_folder:     a pattern such as "{client} - {project}" for one folder at the top
      rename_files:    True to name files from name_template instead of keeping the camera's name
      name_template:   e.g. "{client}_{project}_{date}_{seq}"
      seq_scope:       "folder" (numbers restart in each folder) or "job" (one run of numbers)
      existing_files:  paths already in the destination, relative to it (the server lists them),
                       so numbers and names already there are never reused
      previous:        {original path: organised path} from earlier runs that are still in place,
                       so re-running the same job doesn't copy a clip a second time
    """
    dest = Path(config["destination"]).expanduser()
    levels = [lv for lv in config.get("levels", ["shoot", "roll", "orientation"]) if lv in LEVELS]
    if not config.get("autotag"):  # the Content level only exists while auto-tagging is on
        levels = [lv for lv in levels if lv != "content"]
    skip_dupes = config.get("skip_duplicates", True)
    review_misfires = config.get("separate_misfires", True)
    keep_proxies = bool(config.get("keep_proxies", False))
    tag_names = config.get("tag_filenames", False)
    job = job_values(config)
    template = str(config.get("name_template") or "").strip()
    rename = bool(config.get("rename_files")) and bool(template)
    per_folder = config.get("seq_scope", "folder") != "job"
    smap = {s["id"]: s for s in sessions}

    root = ""
    if str(config.get("root_folder") or "").strip():
        filled = fill_template(str(config["root_folder"]), job)
        root = safe_name(filled) if filled.strip(" _.-") else ""
    base = dest / root if root else dest

    # 1. Which clips go, and into which folder
    scope_info = None
    if only_ids is not None:
        wanted = set(only_ids)
        clips_total = len(clips)
        clips = [c for c in clips if c["id"] in wanted]
        scope_info = {"ticked": len(clips), "of": clips_total}  # ticked clips found in this scan
    planned, skipped = [], []
    for c in clips:
        if c.get("excluded"):
            skipped.append({"id": c["id"], "name": c["name"], "reason": "Excluded"})
            continue
        if skip_dupes and c.get("duplicate_of"):
            skipped.append({"id": c["id"], "name": c["name"], "reason": "Duplicate"})
            continue
        session = smap.get(c.get("session_id"))
        parts = []
        if review_misfires and c.get("misfire"):
            parts = ["_Review", "Misfires (under 2s)"]
        else:
            for lv in levels:
                v = level_value(lv, c, session, job)
                if v:
                    parts.append(safe_name(v))
        planned.append((c, session, parts))

    # 2. Sequence numbers (only when renaming with {seq}): ordered by capture time, then the
    #    original name, and continuing after the highest number already in the destination.
    existing = [Path(p) for p in config.get("existing_files") or []] if rename else []
    previous = {k: Path(v) for k, v in (config.get("previous") or {}).items()} if rename else {}
    seq_for: dict[str, int] = {}
    kept: dict[str, Path] = {}  # clips already organised to this same folder by an earlier run
    if rename:
        for c, _s, parts in planned:
            old = previous.get(c["path"])
            if old and name_key(old.parent) == name_key(base.joinpath(*parts)):
                kept[c["id"]] = old
    if rename and "{seq}" in template:
        pattern = seq_pattern(template, job)
        root_parts = [root] if root else []
        names_by_folder: dict[str, list[str]] = {}
        for p in existing:
            names_by_folder.setdefault(name_key("/".join(p.parts[:-1])), []).append(p.name)
        counters: dict[str, int] = {}
        order = sorted((x for x in planned if x[0]["id"] not in kept),
                       key=lambda x: (x[0].get("created") or "", original_name(x[0]).casefold()))
        for c, _s, parts in order:
            scope = name_key("/".join(root_parts + parts)) if per_folder else "job"
            if scope not in counters:
                names = names_by_folder.get(scope, []) if per_folder else [p.name for p in existing]
                counters[scope] = used_numbers(pattern, names)
            counters[scope] += 1
            seq_for[c["id"]] = counters[scope]

    # 3. File names, keeping every name unique (macOS ignores upper/lower case)
    items = []
    used: set[str] = {name_key(dest / p) for p in existing}
    for c, session, parts in planned:
        folder = base.joinpath(*parts)
        already = c["id"] in kept
        if already:
            fname = kept[c["id"]].name
        elif rename:
            tokens = clip_tokens(c, session, job, seq_for.get(c["id"]))
            ext = os.path.splitext(original_name(c))[1]  # keep the camera's extension, e.g. .MOV
            fname = render_name(template, tokens, ext, folder)
            if fname is None:
                skipped.append({"id": c["id"], "name": c["name"], "reason": "Path too long"})
                continue
        else:
            fname = tagged_filename(c) if tag_names else c["name"]
        target = folder / fname
        # Avoid name collisions within this plan (e.g. two cards both with P1000001.MOV)
        stem, ext = os.path.splitext(fname)
        n = 1
        while not already and name_key(target) in used:
            target = folder / f"{stem}-{n}{ext}"
            n += 1
        used.add(name_key(target))
        if len(str(target).encode("utf-8")) > MAX_PATH_BYTES:
            skipped.append({"id": c["id"], "name": c["name"], "reason": "Path too long"})
            continue
        sidecars = [str(p) for p in sidecar_files(Path(c["path"]))] if c.get("media_type") == "video" else []
        proxies = [p for p in proxy_files(Path(c["path"]))] if keep_proxies and c.get("media_type") == "video" else []
        proxy_bytes = sum(p.stat().st_size for p in proxies)
        rel_parts = ([root] if root else []) + parts
        items.append({"id": c["id"], "src": c["path"], "dst": str(target), "size": c.get("size", 0),
                      "shoot": session["name"] if session else "",
                      "rel": "/".join(rel_parts), "sidecars": sidecars,
                      "proxies": [str(p) for p in proxies], "proxy_bytes": proxy_bytes,
                      "original_name": original_name(c), "renamed": rename, "already": already})

    if scope_info is not None:  # how many of the ticked clips this plan organises ("68 selected clips")
        scope_info["organised"] = len(items)

    # Folder tree summary for the preview
    tree: dict = {}
    for it in items:
        node = tree
        for part in [p for p in it["rel"].split("/") if p]:
            node = node.setdefault(part, {})
        node.setdefault("__files__", 0)
        node["__files__"] += 1
    return {
        "destination": str(dest),
        "items": items,
        "skipped": skipped,
        "tree": tree,
        "total_bytes": sum(i["size"] + i.get("proxy_bytes", 0) for i in items),
        "levels": levels,
        "job": job,
        "renamed": rename,
        "scope": scope_info,
        "naming": {"template": template, "seq_scope": "folder" if per_folder else "job", "root_folder": root} if rename or root else None,
    }


COPY_CHUNK = 8 * 1024 * 1024   # files are copied (and checked) in 8 MB pieces, so progress moves within a big clip
MIB = 1024 * 1024              # the time-left estimate counts work in MiB, like card offload


def _file_hash(path: str, on_bytes=None) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(COPY_CHUNK), b""):
            h.update(block)
            if on_bytes:
                on_bytes(len(block))
    return h.hexdigest()


class Organiser:
    def __init__(self):
        self.lock = threading.Lock()
        self.progress = {"state": "idle", "done": 0, "total": 0, "bytes_done": 0, "bytes_total": 0,
                         "current": "", "message": "", "result": None}
        self._cancel = False
        # Time left: the same calm estimate as the scan and card offload (scanner.TimeLeft), fed with
        # the MiB actually copied (and checked, when verify is on), so it's based on this drive's real speed.
        self.time_left = TimeLeft()
        self._work_done = 0.0     # bytes of work done this run
        self._mib_reported = 0    # ...of which this many whole MiB have been passed to time_left
        self._started = 0.0

    def snapshot(self) -> dict:
        """What the progress screen shows: the progress plus time left and elapsed, in seconds."""
        with self.lock:
            p = dict(self.progress)
            running = p["state"] == "running"
            p["eta"] = self.time_left.seconds_left() if running else None
        p["elapsed"] = time.monotonic() - self._started if running and self._started else None
        return p

    def _count_work(self, nbytes: int) -> None:
        """Count some bytes of copying or checking towards the time-left estimate."""
        self._work_done += nbytes
        whole = int(self._work_done // MIB)
        if whole > self._mib_reported:
            with self.lock:
                self.time_left.advance(whole - self._mib_reported, (whole - self._mib_reported) * MIB)
            self._mib_reported = whole

    def _set(self, **kw):
        with self.lock:
            self.progress.update(kw)

    def cancel(self):
        self._cancel = True

    # ------------------------------------------------------------------ run
    def run(self, plan: dict, config: dict, clips: list[dict], sessions: list[dict]) -> None:
        try:
            self._run(plan, config, clips, sessions)
        except Exception as e:
            self._set(state="error", message=plain_error(e))
            raise

    def _run(self, plan: dict, config: dict, clips: list[dict], sessions: list[dict]) -> None:
        self._cancel = False
        action = config.get("action", "copy")
        verify = config.get("verify", False)
        dest = Path(plan["destination"])
        items = plan["items"]
        self._set(state="running", done=0, total=len(items), bytes_done=0,
                  bytes_total=plan["total_bytes"], message="", result=None)
        # Each byte is written once, and read twice more when verify is on (the original and the copy).
        work_per_byte = 3 if verify else 1
        total_work = plan["total_bytes"] * work_per_byte
        with self.lock:
            self.time_left = TimeLeft()
            self.time_left.start("Organising", max(1, total_work // MIB), [], total_work)
        self._work_done, self._mib_reported, self._started = 0.0, 0, time.monotonic()

        dest.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest).free
        if action == "copy" and plan["total_bytes"] > free:
            gb = lambda b: f"{b / 1e9:.1f} GB"
            self._set(state="error", message=f"Not enough space: need {gb(plan['total_bytes'])}, only {gb(free)} free.")
            return

        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        runs = dest / RUNS_DIR
        runs.mkdir(exist_ok=True)
        manifest_path = runs / f"run-{run_id}.json"
        n = 2
        while manifest_path.exists():  # two runs in the same second must not share (and wipe) an undo log
            manifest_path = runs / f"run-{run_id}-{n}.json"
            n += 1
        run_id = manifest_path.stem[4:]
        manifest = {"run_id": run_id, "action": action, "created": datetime.now().isoformat(timespec="seconds"),
                    "destination": str(dest), "entries": [], "undone": False}
        if config.get("preset"):  # which preset was used, for Settings › History. Undo never reads it.
            manifest["preset"] = config["preset"]
        # The final shoot names in this run, in date order, so Settings › History can show them
        manifest["shoots"] = list(dict.fromkeys(it["shoot"] for it in items if it.get("shoot")))
        if plan.get("scope"):  # only the clips ticked in Review were organised ("68 selected clips")
            manifest["scope"] = plan["scope"]
        if plan.get("naming"):  # how files were named, so the run can be understood later
            manifest["naming"] = plan["naming"] | {"job": plan.get("job")}

        def save_manifest():
            tmp = manifest_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(manifest, indent=1))
            os.replace(tmp, manifest_path)

        bytes_done = 0
        errors, already = [], 0
        last_save = time.time()
        for i, it in enumerate(items, 1):
            if self._cancel:
                break
            src, dst = Path(it["src"]), Path(it["dst"])
            self._set(current=src.name)
            item_bytes = it["size"] + it.get("proxy_bytes", 0)   # the clip and its camera proxies
            item_work = item_bytes * work_per_byte
            counted = {"work": 0, "copied": 0}

            def on_bytes(n, base=bytes_done, counted=counted):
                """Called for every 8 MB piece: moves the bar and the time left within a big clip."""
                counted["work"] += n
                self._count_work(n)
                if counted["copied"] < item_bytes:  # the copying part, not the checking reads
                    counted["copied"] = min(item_bytes, counted["copied"] + n)
                    self._set(bytes_done=base + counted["copied"])
            try:
                if not src.exists():
                    raise FileNotFoundError(errno.ENOENT, "source file is missing", str(src))
                if dst.exists():
                    # Same name and size: this clip was already copied here, so re-running the same
                    # sort is harmless. A renamed file only counts if the plan found it in an earlier
                    # run's undo log; otherwise a different clip could share the name, so it gets "-1".
                    same_clip = it.get("already") or not it.get("renamed")
                    if same_clip and dst.stat().st_size == src.stat().st_size and action == "copy":
                        already += 1
                        bytes_done += item_bytes
                        self._count_work(item_work)
                        self._set(done=i, bytes_done=bytes_done)
                        continue
                    stem, ext = dst.stem, dst.suffix
                    n = 1
                    while dst.exists():
                        dst = dst.with_name(f"{stem}-{n}{ext}")
                        n += 1
                dst.parent.mkdir(parents=True, exist_ok=True)
                if action == "move":
                    self._move(src, dst, verify, on_bytes)
                else:
                    self._copy(src, dst, verify, on_bytes)
                # The undo log keeps the full original path, so undo restores both the folder and the
                # name; original_name is there too so a renamed file can be traced by eye.
                manifest["entries"].append({"src": str(src), "dst": str(dst), "action": action, "size": it["size"],
                                            "original_name": src.name})
                # Camera sidecars (Sony XML, DJI SRT…) travel with their clip, renamed to match. So do
                # its camera proxies (DJI .LRF, GoPro .LRV) when "Bring camera proxy files along" is on.
                # Both are logged as companions ("sidecar": True), so Undo handles them and they
                # aren't counted as clips.
                for kind, files in (("sidecar", it.get("sidecars", [])), ("proxy", it.get("proxies", []))):
                    for sc in files:
                        scp = Path(sc)
                        sdst = dst.with_name(companion_name(scp, src, dst))
                        if sdst.exists() or not scp.exists():
                            continue
                        try:
                            report = on_bytes if kind == "proxy" else None
                            (self._move if action == "move" else self._copy)(scp, sdst, verify, report)
                            entry = {"src": str(scp), "dst": str(sdst), "action": action, "size": 0,
                                     "sidecar": True, "original_name": scp.name}
                            if kind == "proxy":
                                entry["proxy"] = True
                            manifest["entries"].append(entry)
                        except OSError:
                            pass
            except Exception as e:
                errors.append({"name": src.name, "error": plain_error(e, name_file=False)})
            bytes_done += item_bytes
            # Whatever this clip didn't report (an instant same-drive move, a failure) still counts as done
            self._count_work(max(0, item_work - counted["work"]))
            self._set(done=i, bytes_done=bytes_done)
            if time.time() - last_save > 2:
                save_manifest()
                last_save = time.time()
        save_manifest()

        # Exports
        exports = {}
        moved = {e["src"]: e["dst"] for e in manifest["entries"]}
        if config.get("export_csv", True):
            exports = write_exports(dest, clips, sessions, moved, plan, bool(config.get("autotag")))
            manifest["exports"] = list(exports.values())
            save_manifest()

        result = {
            "run_id": run_id,
            "action": action,
            "processed": sum(1 for e in manifest["entries"] if not e.get("sidecar")),
            "already_there": already,
            "skipped": plan["skipped"],
            "errors": errors,
            "destination": str(dest),
            "manifest": str(manifest_path),
            "exports": exports,
            "cancelled": self._cancel,
            "preset": config.get("preset"),
            "scope": plan.get("scope"),
        }
        self._set(state="done", current="", result=result)

    def _copy(self, src: Path, dst: Path, verify: bool, on_bytes=None) -> None:
        """Copy to "<name>.partial" in 8 MB pieces (on_bytes is told after each one), keep the original's
        timestamps, check the size (and the checksum when verify is on), and only then give it its name."""
        partial = dst.with_name(dst.name + ".partial")
        try:
            with open(src, "rb") as fin, open(partial, "wb") as fout:
                for block in iter(lambda: fin.read(COPY_CHUNK), b""):
                    fout.write(block)
                    if on_bytes:
                        on_bytes(len(block))
            keep_times(src, partial)  # the original's dates, as shutil.copy2 kept them
        except BaseException as e:
            partial.unlink(missing_ok=True)  # never leave half a copy behind
            if isinstance(e, OSError) and is_in_icloud_only(src):
                raise IOError(f"“{src.name}” is stored in iCloud and couldn't be downloaded to this Mac. "
                              "In the Finder, Control-click it and choose Download Now, then try again.") from e
            raise
        if partial.stat().st_size != src.stat().st_size:
            partial.unlink(missing_ok=True)
            raise IOError("The copy came out a different size from the original, so it was removed.")
        if verify and _file_hash(str(src), on_bytes) != _file_hash(str(partial), on_bytes):
            partial.unlink(missing_ok=True)
            raise IOError("The copy didn't match the original when checked, so it was removed.")
        os.replace(partial, dst)

    def _move(self, src: Path, dst: Path, verify: bool, on_bytes=None) -> None:
        try:
            os.rename(src, dst)  # instant when on the same drive
        except OSError:
            self._copy(src, dst, verify, on_bytes)  # different drive: copy, check, then remove original
            src.unlink()

    # ------------------------------------------------------------------ undo
    def undo(self, manifest_path: str) -> dict:
        mp = Path(manifest_path)
        data = json.loads(mp.read_text())
        if data.get("undone"):
            return {"ok": False, "message": "That run was already undone."}
        restored, removed, problems = 0, 0, []
        dirs = set()
        for e in reversed(data["entries"]):
            src, dst = Path(e["src"]), Path(e["dst"])
            dirs.add(dst.parent)
            try:
                if e["action"] == "move":
                    if dst.exists() and not src.exists():
                        src.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            os.rename(dst, src)
                        except OSError:
                            shutil.copyfile(dst, src)
                            keep_times(dst, src)  # not copy2: see keep_times()
                            dst.unlink()
                        restored += 0 if e.get("sidecar") else 1
                    else:
                        problems.append(f"{dst.name}: could not restore (file changed or original exists)")
                else:
                    # Only delete a copy if the original is still safely in place.
                    if dst.exists() and src.exists() and dst.stat().st_size == src.stat().st_size:
                        dst.unlink()
                        removed += 0 if e.get("sidecar") else 1
                    elif dst.exists():
                        problems.append(f"{dst.name}: kept (original no longer found)")
            except OSError as ex:
                problems.append(f"{dst.name}: {ex}")
        for f in data.get("exports", []):  # the CSVs describe files that are no longer there
            try:
                Path(f).unlink(missing_ok=True)
            except OSError:
                pass
        # Tidy up folders that are now empty
        dest_root = Path(data["destination"])
        for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
            cur = d
            while cur != dest_root and dest_root in cur.parents:
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent
        data["undone"] = True
        mp.write_text(json.dumps(data, indent=1))
        return {"ok": True, "restored": restored, "removed": removed, "problems": problems}


# ---------------------------------------------------------------------- exports

def write_exports(dest: Path, clips: list[dict], sessions: list[dict], moved: dict, plan: dict,
                  autotag_on: bool = False) -> dict:
    smap = {s["id"]: s for s in sessions}
    planned = {i["src"]: i["dst"] for i in plan["items"]}
    job = plan.get("job") or {}
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    cat_path = dest / f"{APP_NAME}-catalogue-{stamp}.csv"
    resolve_path = dest / f"{APP_NAME}-resolve-metadata-{stamp}.csv"

    rows, rrows = [], []
    for c in clips:
        if c["path"] not in planned:
            continue
        final = moved.get(c["path"]) or planned[c["path"]]
        if not Path(final).exists():
            continue
        s = smap.get(c.get("session_id"), {})
        eff = effective(c)
        job_cols = job_columns(c, plan)
        rows.append({
            "File": Path(final).name, "Folder": str(Path(final).parent), "Original path": c["path"],
            "Shoot": s.get("name", ""), "Location": s.get("location") or "", "Captured": c["created"].replace("T", " "),
            "Type": c.get("media_type"), "Roll": eff["roll"], "Orientation": c.get("orientation") or "",
            "Camera": c.get("camera") or "", "Resolution": c.get("resolution") or "",
            "Width": c.get("width") or "", "Height": c.get("height") or "",
            "Frame rate": c.get("fps_label") or "", "Colour profile": eff["profile"] or "",
            "Codec": c.get("codec") or "", "Bit depth": c.get("bit_depth") or "", "Chroma": c.get("chroma") or "",
            "Duration (s)": c.get("duration") or "", "Speech %": round((c.get("speech") or {}).get("speech_ratio", 0) * 100),
            "GPS": f"{c['gps'][0]}, {c['gps'][1]}" if c.get("gps") else "", "Size (MB)": round(c.get("size", 0) / 1e6, 1),
        })
        rows[-1].update(job_cols)  # Client / Project / Original filename, only when used
        if autotag_on:  # extra columns only when auto-tagging is switched on
            rows[-1].update(content_columns(c))
        if c.get("media_type") == "video":
            keywords = [eff["roll"], c.get("orientation"), c.get("camera"), c.get("resolution"), c.get("fps_label"), eff["profile"]]
            if (c.get("fps") or 0) >= 48:
                keywords.append("Slow-mo")
            if s.get("location") and not re.match(r"^-?\d+(\.\d+)?,", s["location"]):
                keywords.append(s["location"].split(",")[0])
            # Client and Project help find a job's clips in a shared Resolve library
            keywords += [(job.get(k) or "").replace(",", " ") for k in ("client", "project")]  # a comma would split it in two
            if autotag_on and eff["content"]:
                # A suggestion is labelled as one, so it never looks certain inside Resolve.
                keywords.append(eff["content"] if c.get("tag_override") else f"Suggested: {eff['content']}")
            rrows.append({
                "File Name": Path(final).name,
                "Clip Directory": str(Path(final).parent),
                "Keywords": ", ".join(k for k in keywords if k and k != "Unknown"),
                "Scene": s.get("name", ""),
                "Shot": eff["roll"],
                "Description": f"{c.get('orientation') or ''} {c.get('resolution') or ''} {c.get('fps_label') or ''} {eff['profile'] or ''}".strip(),
                "Comments": s.get("location") or "",
            } | job_cols)

    out = {}
    if rows:
        with open(cat_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        out["catalogue"] = str(cat_path)
    if rrows:
        with open(resolve_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rrows[0].keys()))
            w.writeheader()
            w.writerows(rrows)
        out["resolve"] = str(resolve_path)
    return out


def job_columns(clip: dict, plan: dict) -> dict:
    """Client, Project and Job reference columns when any of them was filled in, and the camera's
    original file name whenever files were renamed (it's no longer in the name itself).
    With the fields empty and renaming off, the CSVs are exactly as they were before."""
    job = plan.get("job") or {}
    cols = {}
    if any(job.values()):
        cols.update({"Client": job.get("client", ""), "Project": job.get("project", ""),
                     "Job reference": job.get("job", "")})
    if plan.get("renamed"):
        cols["Original filename"] = original_name(clip)
    return cols


def content_columns(clip: dict) -> dict:
    """Catalogue columns for the content tag, saying whether it's a suggestion or your choice."""
    tag = effective(clip)["content"]
    auto = clip.get("autotag") or {}
    if clip.get("tag_override") is not None:
        source = "Set by you"
    elif tag:
        source = "Suggested"
    else:
        source = ""
    confidence = auto.get("confidence") if source == "Suggested" else None
    return {"Content tag": tag or "", "Content tag source": source,
            "Tag confidence %": round(confidence * 100) if confidence is not None else ""}
