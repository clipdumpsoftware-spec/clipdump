"""Organise presets: saved folder and naming setups you can switch between.

A preset is a named snapshot of the settings on the Organise screen that describe *how* to
organise: the folder levels, the file-naming choices, which job fields are shown, the toggles
and (only if you ask) the destination. It never stores:
  - Copy or Move: applying a preset always sets Copy, so Move stays a deliberate choice each run
  - the Client, Project and Job reference values, which change with every job
  - scan settings (shoot gap, place names)

Your own presets live in presets.json in the app-support folder, separate from settings.json.
Everything that reads that file (or a file you import) treats it as untrusted: unknown keys are
ignored, values of the wrong type fall back to the default, folder levels this version doesn't
know are dropped with a note, and sizes are capped. Nothing here touches footage.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from . import APP_NAME
from .organiser import DEFAULT_TEMPLATE, LEVELS

SCHEMA_VERSION = 1          # bump when the file's layout changes; older files must still load
FILE_NAME = "presets.json"
MAX_NAME = 60               # characters in a preset name
MAX_PRESETS = 100           # presets of your own
MAX_IMPORT_BYTES = 64_000   # a preset file is well under 2 KB; anything bigger isn't one
MAX_FILE_BYTES = 4_000_000  # presets.json itself (100 presets is about 100 KB)
MAX_TEXT = 200              # name template and top-folder pattern
MAX_PATH = 1024             # a remembered destination

JOB_FIELDS = ("client", "project", "job_ref")  # the three job fields on the Organise screen

# What a preset stores, with the value used when a key is missing or unusable.
BASE = {
    "levels": ["shoot", "roll", "orientation"],
    "job_fields": list(JOB_FIELDS),      # which job fields are shown
    "root_folder": "",
    "rename_files": False,
    "name_template": DEFAULT_TEMPLATE,
    "seq_scope": "folder",
    "tag_filenames": False,
    "skip_duplicates": True,
    "separate_misfires": True,
    "keep_proxies": False,               # bring camera proxy files (DJI .LRF, GoPro .LRV) along with their clips
    "verify": False,
    "export_csv": True,
    "remember_destination": False,       # off: the destination isn't part of the preset
    "destination": "",                   # only kept while remember_destination is on
}
PRESET_KEYS = tuple(BASE)

# The starter presets. Read-only: they can be applied and duplicated, never changed or deleted.
# "General shoot" keeps the id "builtin-default" so settings saved before it was renamed still
# point at it. Earlier versions also had "City / reels B-roll" and "Travel / holiday"; a saved
# last-used or default-for-new-imports id that no longer exists is dropped by load_store(), so
# clipdump quietly falls back to General shoot. Copies people made of them are their own presets
# (they store their own levels), so they keep working.
BUILTINS = [
    {"id": "builtin-default", "name": "General shoot",
     "about": f"Shoot › A/B Roll › Orientation. How {APP_NAME} has always organised.",
     # Personal footage: no project or client fields (Organise offers "+ Add project and client")
     "config": {"job_fields": []}},
    {"id": "builtin-client", "name": "Client project",
     "about": "Client › Project › Shoot › A/B Roll › Orientation. Client and Project are skipped while empty.",
     "config": {"levels": ["client", "project", "shoot", "roll", "orientation"], "job_fields": list(JOB_FIELDS)}},
]
DEFAULT_ID = "builtin-default"   # General shoot: used on a fresh install and whenever nothing else fits
BUILTIN_IDS = {b["id"] for b in BUILTINS}


def presets_file() -> Path:
    from .paths import app_support_dir  # here, so tests that change HOME get their own folder
    return app_support_dir() / FILE_NAME


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------- names
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


def tidy_name(name) -> str:
    """Trim a preset name: no control characters, single spaces, no spaces at either end."""
    name = _CONTROL.sub("", str(name or ""))
    return _SPACES.sub(" ", name).strip()


def name_key(name: str) -> str:
    """Names are compared like macOS compares file names: "Reels" and "reels" are the same."""
    return unicodedata.normalize("NFC", name).casefold()


def check_name(name, taken: list[str]) -> tuple[str, str | None]:
    """Returns (tidied name, problem). problem is None when the name can be used."""
    name = tidy_name(name)
    if not name:
        return name, "Give the preset a name."
    if len(name) > MAX_NAME:
        return name, f"Preset names can be up to {MAX_NAME} characters. This one has {len(name)}."
    if name_key(name) in {name_key(t) for t in taken}:
        return name, f"There's already a preset called “{name}”. Choose a different name."
    return name, None


def unique_name(name: str, taken: list[str], suffix: str = "copy") -> str:
    """"Reels" -> "Reels copy" -> "Reels copy 2" … until it's free (and within MAX_NAME)."""
    keys = {name_key(t) for t in taken}
    if name_key(name) not in keys:
        return name
    n = 1
    while True:
        tail = f" {suffix}" if n == 1 else f" {suffix} {n}"
        candidate = name[: MAX_NAME - len(tail)].rstrip() + tail
        if name_key(candidate) not in keys:
            return candidate
        n += 1


# ---------------------------------------------------------------------- config
def clean_config(raw, label: str = "This preset") -> tuple[dict, list[str]]:
    """Make a preset's settings safe to use, whatever file they came from.

    Returns (config, notes). Every key in BASE is present afterwards; anything else is ignored.
    A value of the wrong type is replaced by the default, and a note says so in plain English.
    """
    notes: list[str] = []
    raw = raw if isinstance(raw, dict) else {}
    cfg: dict = {}

    def use_default(key: str, why: str):
        cfg[key] = json.loads(json.dumps(BASE[key]))  # a fresh copy, so lists aren't shared
        notes.append(f"{label}: {why}, so the default was used.")

    # Folder levels: known names only, each once, in the saved order
    levels = raw.get("levels", BASE["levels"])
    if isinstance(levels, list):
        kept, dropped = [], []
        for lv in levels[:50]:
            if isinstance(lv, str) and lv in LEVELS and lv not in kept:
                kept.append(lv)
            elif isinstance(lv, str) and lv not in LEVELS:
                dropped.append(lv[:40])
        cfg["levels"] = kept
        if dropped:
            names = ", ".join(f"“{d}”" for d in dropped[:5]) + (" …" if len(dropped) > 5 else "")
            notes.append(f"{label}: left out the folder {'level' if len(dropped) == 1 else 'levels'} {names}, "
                         f"which this version of {APP_NAME} doesn't have.")
    else:
        use_default("levels", "the folder levels weren't a list")

    fields = raw.get("job_fields", BASE["job_fields"])
    if isinstance(fields, list):
        cfg["job_fields"] = [f for f in JOB_FIELDS if f in fields]  # always in screen order
    else:
        use_default("job_fields", "the job fields weren't a list")

    for key in ("root_folder", "name_template"):
        v = raw.get(key, BASE[key])
        if not isinstance(v, str):
            use_default(key, f"“{key}” wasn't text")
            continue
        v = _CONTROL.sub("", v)
        if len(v) > MAX_TEXT:
            notes.append(f"{label}: “{key}” was longer than {MAX_TEXT} characters, so it was shortened.")
            v = v[:MAX_TEXT]
        cfg[key] = v

    scope = raw.get("seq_scope", BASE["seq_scope"])
    if scope in ("folder", "job"):
        cfg["seq_scope"] = scope
    else:
        use_default("seq_scope", "the numbering choice wasn't “folder” or “job”")

    for key in ("rename_files", "tag_filenames", "skip_duplicates", "separate_misfires", "keep_proxies", "verify",
                "export_csv", "remember_destination"):
        v = raw.get(key, BASE[key])
        if isinstance(v, bool):
            cfg[key] = v
        else:
            use_default(key, f"“{key}” wasn't on or off")

    dest = raw.get("destination", "")
    if not cfg["remember_destination"]:
        cfg["destination"] = ""  # not part of this preset: never keep a path we weren't asked to
    elif isinstance(dest, str) and len(dest) <= MAX_PATH and not _CONTROL.search(dest):
        cfg["destination"] = dest.strip()
    else:
        cfg["destination"], cfg["remember_destination"] = "", False
        notes.append(f"{label}: the remembered destination wasn't a usable folder path, so it was left out.")
    return cfg, notes


def config_from_settings(settings: dict) -> dict:
    """Take a snapshot of the current Organise settings for a preset."""
    cfg, _notes = clean_config({k: settings.get(k, BASE[k]) for k in PRESET_KEYS})
    return cfg


def settings_patch(config: dict) -> dict:
    """The settings to change when a preset is applied. Always Copy, never Move. The destination
    only changes if the preset remembers one; the job field values are left alone."""
    patch = {k: json.loads(json.dumps(v)) for k, v in config.items() if k != "destination"}
    if config.get("remember_destination") and config.get("destination"):
        patch["destination"] = config["destination"]
    patch["action"] = "copy"
    return patch


def differences(config: dict, settings: dict) -> list[str]:
    """Which preset settings have been changed on screen since the preset was applied or saved.
    (ui/app.js has the same comparison in presetChanges(), so the "Modified" label updates as you type.)"""
    changed = []
    for key in PRESET_KEYS:
        if key == "destination" and not config.get("remember_destination"):
            continue
        if settings.get(key, BASE[key]) != config.get(key, BASE[key]):
            changed.append(key)
    return changed


def builtin_presets() -> list[dict]:
    out = []
    for b in BUILTINS:
        cfg, _notes = clean_config(BASE | b["config"])
        out.append({"id": b["id"], "name": b["name"], "about": b["about"], "builtin": True, "config": cfg})
    return out


# ---------------------------------------------------------------------- the presets file
def empty_store() -> dict:
    return {"version": SCHEMA_VERSION, "presets": [], "last_used": None, "default_id": None}


def _keep_copy(path: Path, why: str) -> Path | None:
    """Rename a file we can't use to presets.<why>-<time>.json instead of deleting it."""
    target = path.with_name(f"presets.{why}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    n = 2
    while target.exists():
        target = target.with_name(f"presets.{why}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{n}.json")
        n += 1
    try:
        os.replace(path, target)
        return target
    except OSError:
        return None


def load_store(path: Path | None = None) -> tuple[dict, list[str]]:
    """Read presets.json. Never fails: a missing, empty or broken file gives the built-ins only,
    and a broken file is kept as presets.unreadable-<time>.json (never deleted)."""
    path = path or presets_file()
    store, notes = empty_store(), []
    if not path.exists():
        return store, notes
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("too big")
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return store, notes  # an empty file: nothing to keep
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get("presets", []), list):
            raise ValueError("not a presets file")
    except (OSError, ValueError, UnicodeDecodeError):
        kept = _keep_copy(path, "unreadable")
        where = f" The old file was kept as {kept.name}." if kept else ""
        notes.append(f"Your saved presets couldn't be read, so {APP_NAME} is using the built-in presets for now." + where)
        return store, notes

    version = data.get("version")
    if isinstance(version, int) and version > SCHEMA_VERSION:
        # Written by a newer clipdump: use what we understand, but keep the original safe first
        kept = path.with_name(f"presets.v{version}-backup.json")
        if not kept.exists():
            try:
                kept.write_bytes(path.read_bytes())
            except OSError:
                pass
        notes.append(f"Your presets were saved by a newer version of {APP_NAME}. A copy was kept as {kept.name}.")

    taken = [b["name"] for b in BUILTINS]
    for i, item in enumerate(data.get("presets", [])[:MAX_PRESETS]):
        if not isinstance(item, dict):
            continue
        name, problem = check_name(item.get("name"), taken)
        if problem:
            if not name:
                notes.append(f"Left out saved preset {i + 1}: it had no name.")
                continue
            name = unique_name(name[:MAX_NAME], taken)
        cfg, cfg_notes = clean_config(item.get("config"), f"Preset “{name}”")
        notes += cfg_notes
        pid = item.get("id") if isinstance(item.get("id"), str) and re.fullmatch(r"u-[0-9a-f]{8,32}", item.get("id", "")) else new_id()
        if any(p["id"] == pid for p in store["presets"]):
            pid = new_id()
        store["presets"].append({"id": pid, "name": name, "builtin": False, "config": cfg,
                                 "created": str(item.get("created") or "")[:32], "updated": str(item.get("updated") or "")[:32]})
        taken.append(name)
    ids = BUILTIN_IDS | {p["id"] for p in store["presets"]}
    for key in ("last_used", "default_id"):
        store[key] = data.get(key) if data.get(key) in ids else None
    return store, notes


def save_store(store: dict, path: Path | None = None) -> None:
    """Write presets.json safely: to a temporary file first, then swap it in. If the Mac crashes
    half-way, the old file is still whole."""
    path = path or presets_file()
    data = {"version": SCHEMA_VERSION, "presets": [
        {k: p[k] for k in ("id", "name", "config", "created", "updated")} for p in store["presets"]],
        "last_used": store.get("last_used"), "default_id": store.get("default_id")}
    fd, tmp = tempfile.mkstemp(prefix=".presets-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def new_id() -> str:
    return "u-" + uuid.uuid4().hex[:16]


# ---------------------------------------------------------------------- export and import
def export_data(preset: dict) -> dict:
    """What goes in an exported .json file: the name and the settings, nothing else."""
    return {"clipdump_preset": SCHEMA_VERSION, "name": preset["name"], "exported": now(),
            "config": preset["config"]}


def parse_import(text: str, taken: list[str]) -> tuple[dict | None, list[str]]:
    """Read an exported preset file. Returns (preset, notes); preset is None if it can't be used,
    and the notes then say why. The name is made unique ("Reels imported") rather than refused."""
    if len(text.encode("utf-8", "ignore")) > MAX_IMPORT_BYTES:
        return None, [f"That file is too big to be a {APP_NAME} preset (presets are under {MAX_IMPORT_BYTES // 1000} KB)."]
    try:
        data = json.loads(text)
    except ValueError:
        return None, [f"That file isn't a {APP_NAME} preset: it couldn't be read as JSON."]
    if not isinstance(data, dict) or not isinstance(data.get("config"), dict):
        return None, [f"That file isn't a {APP_NAME} preset: it has no folder or naming settings in it."]
    version = data.get("clipdump_preset", data.get("clipsort_preset"))  # files exported before the rename say clipsort_preset
    notes = []
    if isinstance(version, int) and version > SCHEMA_VERSION:
        notes.append(f"This preset was made by a newer version of {APP_NAME}. Anything this version doesn't understand was left out.")
    name = tidy_name(data.get("name") if isinstance(data.get("name"), str) else "")
    if not name:
        name = "Imported preset"
        notes.append("The file had no preset name, so it's called “Imported preset”.")
    if len(name) > MAX_NAME:
        notes.append(f"The name was longer than {MAX_NAME} characters, so it was shortened.")
        name = name[:MAX_NAME].rstrip()
    final = unique_name(name, taken, "imported")
    if final != name:
        notes.append(f"You already have a preset called “{name}”, so this one is called “{final}”.")
    cfg, cfg_notes = clean_config(data["config"], "The imported preset")
    return {"name": final, "config": cfg}, notes + cfg_notes
