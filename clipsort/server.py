"""A tiny local web server that connects the HTML interface to the Python engine.

The window (pywebview) simply loads http://127.0.0.1:<port>/ . Every button in the UI calls
POST /api/<method>, which runs the matching method on `Api` below. It only listens on
127.0.0.1 and requires a random per-launch token, so nothing else can talk to it.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import APP_NAME, __version__, offload, organiser, presets, preview
from .errors import missing_drive, plain_error
from .paths import app_support_dir, resource_path, thumbs_dir
from .scanner import Scanner
from .logprofiles import GROUPS as PROFILE_GROUPS, KNOWN as PROFILE_KNOWN, clean_profile_name
from .tools import exiftool_info
from . import autotag, scenes

SETTINGS_FILE = app_support_dir() / "settings.json"
DEFAULT_SETTINGS = {
    # A fresh install starts on the "General shoot" preset (presets.DEFAULT_ID), so these levels
    # match it. Pick the "Client project" preset to put Client › Project folders on top.
    "levels": ["shoot", "roll", "orientation"],
    "action": "copy",
    "verify": False,
    "skip_duplicates": True,
    "separate_misfires": True,
    "tag_filenames": False,
    "export_csv": True,
    "gap_hours": 2.0,
    "geocode": True,
    "recent_sources": [],
    "destination": "",
    "theme": "system",
    "autotag": False,  # Settings › Auto-tagging (off by default)
    # Job fields and file naming on the Organise screen
    "client": "",
    "project": "",
    "job_ref": "",
    "root_folder": "",               # e.g. "{client} - {project}": one folder at the top ("" = none)
    "rename_files": False,           # off: keep the camera's file names, as before
    "name_template": organiser.DEFAULT_TEMPLATE,
    "seq_scope": "folder",           # {seq} restarts in each folder, or "job" for one run of numbers
    "recent_clients": [],
    "recent_projects": [],
    "custom_profiles": [],           # colour profile names typed with "Other…" (newest first)
    # Organise presets (presets.py). The presets themselves live in presets.json.
    "job_fields": [],                # which job fields the Organise screen shows (none, like the General shoot preset)
    "remember_destination": False,   # on: saving a preset also saves the destination
    # The built-in player (Review inspector and the larger preview)
    "player_volume": 1.0,            # 0-1. Sound is on by default: hearing a clip is how you tell A-Roll from B-Roll
    "player_muted": False,
    "preview_hint_seen": False,      # the one-time "Hover to scrub · Space to play" tip has been shown
    "inspector_width": None,         # Review inspector width in px after you drag its edge; None = the standard size
    "inspector_collapsed": False,    # Review inspector folded down to a slim strip, for more room for the clips
    # Organise: which settings sections you left open (None = never visited, so Shoots and Folder structure open)
    "organise_open": None,
    # Card offload: the drives last used, and every primary folder used (for Settings › History)
    "offload_primary": "",
    "offload_backup": "",
    "offload_roots": [],
}
INSPECTOR_WIDTH_RANGE = (280, 560)  # the same limits as INS_MIN / INS_MAX in app.js
ORGANISE_SECTIONS = ("shoots", "folders", "job", "names", "destination", "action")  # data-sec in index.html, in screen order
RECENT_LIMIT = 8  # how many recent Clients and Projects to offer

CLIP_FIELDS = (
    "id", "name", "path", "folder", "ext", "size", "media_type", "duration", "width", "height", "fps",
    "fps_label", "codec", "bit_depth", "chroma", "camera", "orientation", "resolution", "profile", "profile_source",
    "profile_override", "roll_auto", "roll_confidence", "roll_needs_check", "roll_note", "roll_override", "created", "gps", "thumb",
    "session_id", "misfire", "duplicate_of", "excluded", "has_audio", "error", "strip",
    "autotag", "tag_override",
)


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try:
        saved = json.loads(SETTINGS_FILE.read_text())
    except Exception:
        saved = {}
    s.update(saved)
    # Once only: settings saved before the Client and Project levels existed get them added at the
    # top. They're empty until you type a Client or Project, so nothing changes until then, and if
    # you remove them from the folder order they stay removed.
    if saved and not saved.get("job_levels_added"):
        s["levels"] = [lv for lv in ("client", "project") if lv not in s.get("levels", [])] + list(s.get("levels") or [])
    s["job_levels_added"] = True
    return s


def save_settings(s: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=1))
    except OSError:
        pass


class Api:
    def __init__(self):
        self.scanner = Scanner()
        self.organiser = organiser.Organiser()
        self.offloader = offload.Offloader()
        self.settings = load_settings()
        # Move is a choice you make for each run, never something clipdump starts up in
        self.settings["action"] = "copy"
        self.presets, self._preset_notes = presets.load_store()

    # ---------------------------------------------------------------- general
    def state(self):
        return {
            "version": __version__,
            "settings": self.settings,
            "levels": organiser.LEVELS,
            "exiftool": exiftool_info(),
            "profiles": self.profile_groups(),
            "has_results": bool(self.scanner.clips),
            "source": self.scanner.source,
            "platform": sys.platform,
            "autotag_available": autotag.available(),
            "content_tags": autotag.CONTENT_TAGS,
            "people_tags": autotag.PEOPLE_TAGS,
            "scene_model": scenes.status(),
            "name_tokens": organiser.NAME_TOKENS,
            "default_template": organiser.DEFAULT_TEMPLATE,
            "presets": self.list_presets(),
        }

    def save_settings(self, settings: dict):
        for k, v in (settings or {}).items():
            if k == "inspector_width" and v is not None:
                # A number in range, or the standard size if it isn't a sensible number
                try:
                    v = max(INSPECTOR_WIDTH_RANGE[0], min(INSPECTOR_WIDTH_RANGE[1], int(v)))
                except (TypeError, ValueError):
                    v = None
            if k == "inspector_collapsed":
                v = bool(v)
            if k == "organise_open":
                # Only the six section names, each once; anything else from the page is ignored
                v = [s for s in ORGANISE_SECTIONS if isinstance(v, list) and s in v]
            if k in DEFAULT_SETTINGS or k == "job_levels_added":
                self.settings[k] = v
        save_settings(self.settings)
        return self.settings

    def path_info(self, path: str):
        p = Path(path).expanduser()
        return {"exists": p.is_dir(), "path": str(p)}

    # ---------------------------------------------------------------- presets
    # Saved folder and naming setups for the Organise screen (see presets.py). Built-in presets
    # can be applied and duplicated; your own can also be updated, renamed and deleted. None of
    # this touches footage: a preset only changes settings, and applying one never starts a run.
    def _all_presets(self) -> list[dict]:
        return presets.builtin_presets() + self.presets["presets"]

    def _find_preset(self, id: str) -> dict | None:
        return next((p for p in self._all_presets() if p["id"] == id), None)

    def _preset_names(self, leave_out: str | None = None) -> list[str]:
        return [p["name"] for p in self._all_presets() if p["id"] != leave_out]

    def _current_preset(self) -> dict:
        """The preset last applied or saved. The first time (or if it was deleted), the first
        preset that matches the current settings exactly, else General shoot."""
        found = self._find_preset(self.presets.get("last_used") or "")
        if found:
            return found
        for p in self._all_presets():
            if not presets.differences(p["config"], self.settings):
                return p
        return self._find_preset(presets.DEFAULT_ID)

    def _save_presets(self, last_used: str | None = None):
        if last_used:
            self.presets["last_used"] = last_used
        presets.save_store(self.presets)

    def _preset_record(self) -> dict:
        """What the undo log and run history say about the preset: its name, and whether the
        settings had been changed from it. Display only: undo never reads it."""
        p = self._current_preset()
        return {"id": p["id"], "name": p["name"], "modified": bool(presets.differences(p["config"], self.settings))}

    def _apply_import_default(self) -> dict | None:
        """At the start of a new scan, switch to the preset marked "default for new imports".
        Unsaved changes on the Organise screen are never thrown away for it."""
        default = self._find_preset(self.presets.get("default_id") or "")
        if not default:
            return None
        current = self._current_preset()
        if current["id"] == default["id"] and not presets.differences(default["config"], self.settings):
            return None
        if presets.differences(current["config"], self.settings):
            return {"applied": False, "name": default["name"], "current": current["name"]}
        self.apply_preset(default["id"])
        return {"applied": True, "name": default["name"]}

    def list_presets(self):
        """Everything the preset picker needs: built-ins first, then yours, which one is in use,
        which is the default for new imports, and any problems found reading presets.json (once)."""
        notes, self._preset_notes = self._preset_notes, []
        current = self._current_preset()
        return {"presets": self._all_presets(), "current": current["id"],
                "modified": presets.differences(current["config"], self.settings),
                "default_id": self.presets.get("default_id"), "keys": list(presets.PRESET_KEYS),
                "max_name": presets.MAX_NAME, "notes": notes}

    def apply_preset(self, id: str):
        """Switch to a preset: change the Organise settings to match it. Always Copy, never Move,
        and the job field values (Client, Project, reference) stay as they are."""
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        self.settings.update(presets.settings_patch(p["config"]))
        save_settings(self.settings)
        self._save_presets(last_used=p["id"])
        return {"ok": True, "settings": self.settings, "presets": self.list_presets()}

    def save_preset_as_new(self, name: str):
        """Save the current Organise settings as a new preset of your own, and switch to it."""
        if len(self.presets["presets"]) >= presets.MAX_PRESETS:
            return {"ok": False, "message": f"You can keep up to {presets.MAX_PRESETS} presets. Delete one you don't use first."}
        name, problem = presets.check_name(name, self._preset_names())
        if problem:
            return {"ok": False, "message": problem}
        p = {"id": presets.new_id(), "name": name, "builtin": False,
             "config": presets.config_from_settings(self.settings), "created": presets.now(), "updated": presets.now()}
        self.presets["presets"].append(p)
        self._save_presets(last_used=p["id"])
        return {"ok": True, "id": p["id"], "presets": self.list_presets()}

    def update_preset(self, id: str):
        """Overwrite one of your presets with the current settings. Returns the old version, so the
        app can offer Undo (restore_preset)."""
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        if p["builtin"]:
            return {"ok": False, "message": f"“{p['name']}” is built in, so it can't be changed. Use Save as new instead."}
        before = json.loads(json.dumps(p))
        p["config"], p["updated"] = presets.config_from_settings(self.settings), presets.now()
        self._save_presets(last_used=p["id"])
        return {"ok": True, "previous": before, "presets": self.list_presets()}

    def rename_preset(self, id: str, name: str):
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        if p["builtin"]:
            return {"ok": False, "message": f"“{p['name']}” is built in, so it can't be renamed. Duplicate it to make your own."}
        name, problem = presets.check_name(name, self._preset_names(leave_out=id))
        if problem:
            return {"ok": False, "message": problem}
        p["name"], p["updated"] = name, presets.now()
        self._save_presets()
        return {"ok": True, "presets": self.list_presets()}

    def duplicate_preset(self, id: str, name: str | None = None):
        """Copy a preset (built in or yours) under a new name and make the copy the one in use.
        The settings on screen don't change, so unsaved changes aren't lost: they then show as
        changes to the copy."""
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        if len(self.presets["presets"]) >= presets.MAX_PRESETS:
            return {"ok": False, "message": f"You can keep up to {presets.MAX_PRESETS} presets. Delete one you don't use first."}
        taken = self._preset_names()
        if name is None:
            name = presets.unique_name(p["name"], taken)
        name, problem = presets.check_name(name, taken)
        if problem:
            return {"ok": False, "message": problem}
        copy = {"id": presets.new_id(), "name": name, "builtin": False, "config": json.loads(json.dumps(p["config"])),
                "created": presets.now(), "updated": presets.now()}
        self.presets["presets"].append(copy)
        self._save_presets(last_used=copy["id"])
        return {"ok": True, "id": copy["id"], "presets": self.list_presets()}

    def delete_preset(self, id: str):
        """Delete one of your presets. Only the preset goes: settings and footage aren't touched.
        Returns what was deleted (and where it was), so the app can offer Undo."""
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        if p["builtin"]:
            return {"ok": False, "message": f"“{p['name']}” is built in, so it can't be deleted."}
        index = self.presets["presets"].index(p)
        was = {"preset": p, "index": index, "last_used": self.presets.get("last_used"), "default_id": self.presets.get("default_id")}
        self.presets["presets"].remove(p)
        for key in ("last_used", "default_id"):
            if self.presets.get(key) == id:
                self.presets[key] = None
        self._save_presets()
        return {"ok": True, "deleted": was, "presets": self.list_presets()}

    def restore_preset(self, deleted: dict):
        """Undo for Delete and Update: put a preset back as it was. It comes from the app, so it's
        checked like any other preset data."""
        item = (deleted or {}).get("preset") or {}
        pid = item.get("id")
        if not isinstance(pid, str) or pid in presets.BUILTIN_IDS:
            return {"ok": False, "message": "There's nothing to undo."}
        existing = next((p for p in self.presets["presets"] if p["id"] == pid), None)
        name, problem = presets.check_name(item.get("name"), self._preset_names(leave_out=pid))
        if problem:
            return {"ok": False, "message": problem}
        cfg, _notes = presets.clean_config(item.get("config"))
        if existing:  # undoing an Update: the old settings come back
            existing.update(name=name, config=cfg, updated=presets.now())
        else:         # undoing a Delete: back in the same place in the list
            if len(self.presets["presets"]) >= presets.MAX_PRESETS:
                return {"ok": False, "message": f"You can keep up to {presets.MAX_PRESETS} presets."}
            restored = {"id": pid, "name": name, "builtin": False, "config": cfg,
                        "created": str(item.get("created") or presets.now())[:32], "updated": presets.now()}
            index = deleted.get("index") if isinstance(deleted.get("index"), int) else len(self.presets["presets"])
            self.presets["presets"].insert(max(0, min(index, len(self.presets["presets"]))), restored)
            for key in ("last_used", "default_id"):
                if deleted.get(key) == pid:
                    self.presets[key] = pid
        self._save_presets()
        return {"ok": True, "presets": self.list_presets()}

    def set_default_preset(self, id: str | None = None):
        """Mark a preset as the one to switch to when you import new footage (None = no default)."""
        if id is not None and not self._find_preset(id):
            return {"ok": False, "message": "That preset no longer exists."}
        self.presets["default_id"] = id
        self._save_presets()
        return {"ok": True, "presets": self.list_presets()}

    def export_preset(self, id: str, path: str | None = None):
        """Save a preset as a small .json file, to back it up or use it on another Mac. With no
        path (browser mode), the file's text is returned for the page to download instead."""
        p = self._find_preset(id)
        if not p:
            return {"ok": False, "message": "That preset no longer exists."}
        text = json.dumps(presets.export_data(p), indent=1, ensure_ascii=False)
        filename = organiser.safe_name(p["name"], 60) + f".{APP_NAME}-preset.json"
        if not path:
            return {"ok": True, "text": text, "filename": filename}
        target = Path(path).expanduser()
        if target.suffix.lower() != ".json":
            target = target.with_name(target.name + ".json")
        tmp = target.with_name("." + target.name + ".partial")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "message": f"Couldn't save the preset there: {e.strerror or e}."}
        return {"ok": True, "path": str(target)}

    def import_preset(self, text: str | None = None, path: str | None = None):
        """Add a preset from an exported file. The file is treated as untrusted (see
        presets.parse_import). It's added to your presets but not switched to."""
        if len(self.presets["presets"]) >= presets.MAX_PRESETS:
            return {"ok": False, "message": f"You can keep up to {presets.MAX_PRESETS} presets. Delete one you don't use first."}
        if path:
            f = Path(path).expanduser()
            try:
                if f.stat().st_size > presets.MAX_IMPORT_BYTES:
                    return {"ok": False, "message": f"That file is too big to be a {APP_NAME} preset."}
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return {"ok": False, "message": f"That file couldn't be opened as a {APP_NAME} preset."}
        if not isinstance(text, str):
            return {"ok": False, "message": "Choose a preset file to import."}
        found, notes = presets.parse_import(text, self._preset_names())
        if not found:
            return {"ok": False, "message": notes[0] if notes else f"That file isn't a {APP_NAME} preset."}
        cfg = found["config"]
        if cfg["remember_destination"] and cfg["destination"] and not Path(cfg["destination"]).expanduser().is_dir():
            notes.append(f"Its destination ({cfg['destination']}) isn't on this Mac. Choose one after you apply it.")
        p = {"id": presets.new_id(), "name": found["name"], "builtin": False, "config": cfg,
             "created": presets.now(), "updated": presets.now()}
        self.presets["presets"].append(p)
        self._save_presets()
        return {"ok": True, "id": p["id"], "name": p["name"], "notes": notes, "presets": self.list_presets()}

    # ---------------------------------------------------------------- scanning
    def scan(self, source: str):
        p = Path(source).expanduser()
        if not p.is_dir():
            return {"ok": False, "message": self._folder_problem(source, "scan")}
        if self.scanner.progress.get("state") == "scanning":
            return {"ok": False, "message": "A scan is already running."}
        if self.offloader.busy():
            return {"ok": False, "message": "Wait for the card offload to finish, then scan the copy."}
        recents = [r for r in self.settings.get("recent_sources", []) if r != str(p)]
        self.settings["recent_sources"] = [str(p)] + recents[:5]
        save_settings(self.settings)
        preset_note = self._apply_import_default()
        # The Organise destination is normally skipped, so an organised library sitting inside the
        # source isn't scanned twice. But if the source is *inside* the destination, skipping it
        # would hide every file, so scan it and tell the user why that's unusual.
        dest = self.settings.get("destination") or ""
        exclude, warning = [], None
        if dest:
            d = Path(dest).expanduser().resolve()
            src = p.resolve()
            if src == d or d in src.parents:
                warning = (f"This folder is inside your Organise destination ({dest}), so organised copies "
                           "would be written there too. You can change the destination in Organise.")
            else:
                exclude = [dest]
        self.scanner.reset_progress()  # fresh progress and time estimate for this scan
        threading.Thread(target=self.scanner.scan, args=(str(p), self.settings, exclude), daemon=True).start()
        # Auto-tagging is on but the scene model isn't downloaded: people tags still work, scene tags
        # are skipped. Say so once, rather than failing.
        scene_hint = bool(self.settings.get("autotag")) and not scenes.is_ready()
        return {"ok": True, "warning": warning, "scene_hint": scene_hint, "preset": preset_note}

    @staticmethod
    def _folder_problem(path: str, use: str) -> str:
        """Why a folder can't be used, in plain English. use: "scan" or "destination"."""
        drive = missing_drive(path)
        if drive:
            return f"The drive “{drive}” isn't connected. Plug it in, then try again."
        p = Path(path).expanduser()
        if p.exists():
            return "That's a file, not a folder. Choose the folder it's in instead."
        if use == "scan":
            return "That folder doesn't exist. It may have been moved or renamed. Check the path, or choose the folder again."
        return "That folder doesn't exist."

    def _destination_problem(self, destination: str) -> str | None:
        """None if files can be organised into this destination. A missing folder on a connected
        drive is fine: it's created when the run starts."""
        if missing_drive(destination):
            return self._folder_problem(destination, "destination")
        d = Path(destination).expanduser()
        if d.exists() and not d.is_dir():
            return "The destination is a file, not a folder. Choose a folder."
        if not d.is_absolute():
            return "Choose a destination folder, or type its full path (starting with /)."
        return None

    def scan_progress(self):
        return self.scanner.snapshot()

    def cancel_scan(self):
        self.scanner.cancel()
        return True

    def results(self):
        clips = [{k: c.get(k) for k in CLIP_FIELDS} | {"speech_ratio": (c.get("speech") or {}).get("speech_ratio", 0)}
                 for c in self.scanner.clips]
        return {"clips": clips, "sessions": self.scanner.sessions, "source": self.scanner.source}

    def profile_groups(self) -> dict:
        """The profile pickers' lists: clipdump's own, plus any names you've typed yourself."""
        groups = dict(PROFILE_GROUPS)
        if self.settings.get("custom_profiles"):
            groups["Yours"] = list(self.settings["custom_profiles"])
        return groups

    def update_clips(self, ids: list, changes: dict):
        """Apply edits from Review. A colour profile that isn't one of clipdump's own (typed with
        "Other…") is tidied with clean_profile_name() and remembered for the pickers. Returns the
        profile lists so the page can refresh them."""
        changes = dict(changes)
        name = changes.get("profile_override")
        if name and name not in PROFILE_KNOWN:
            name = clean_profile_name(name)
            if not name:
                changes.pop("profile_override")
            else:
                changes["profile_override"] = name
                if name not in PROFILE_KNOWN:
                    mine = [n for n in self.settings.get("custom_profiles", []) if n.lower() != name.lower()]
                    self.settings["custom_profiles"] = ([name] + mine)[:12]
                    save_settings(self.settings)
        self.scanner.update_clips(ids, changes)
        return {"profiles": self.profile_groups(), "profile_override": changes.get("profile_override")}

    def update_session(self, id: str, title: str | None = None, location: str | None = None):
        """A shoot's title or location, from Review or Organise. Returns every shoot, because a
        change to one name can add or remove another's " 2", plus a note when the title had to
        be changed to work as a folder name. None if the shoot isn't in the current scan."""
        if not self.scanner.session(id):
            return None
        note = ""
        if title is not None:
            title, note = organiser.clean_title(title)
        self.scanner.update_session(id, title, location)
        return {"session": self.scanner.session(id), "sessions": self.scanner.sessions, "note": note}

    def set_all_titles(self, title: str):
        """Organise › Shoots › "Use this title for all shoots"."""
        title, note = organiser.clean_title(title)
        for s in self.scanner.sessions:
            self.scanner.update_session(s["id"], title, None)
        return {"sessions": self.scanner.sessions, "note": note}

    def regroup(self, gap_hours: float):
        self.settings["gap_hours"] = float(gap_hours)
        save_settings(self.settings)
        self.scanner.regroup(float(gap_hours), self.settings.get("geocode", True))
        # Titles that no longer match a shoot (its first clip is now in another one), so the page can say so
        return self.results() | {"dropped_titles": self.scanner.dropped_titles}

    # ---------------------------------------------------------------- organising
    def _config(self, config: dict, fresh: bool = False) -> dict:
        cfg = dict(self.settings)
        cfg.update({k: v for k, v in (config or {}).items() if k in DEFAULT_SETTINGS})
        # A job field the preset hides isn't used, even if it still has a value from an earlier job
        # (the value is kept in settings, so showing the field again brings it back).
        shown = cfg.get("job_fields")
        if isinstance(shown, list):
            for field in presets.JOB_FIELDS:
                if field not in shown:
                    cfg[field] = ""
        if cfg.get("destination") and cfg.get("rename_files"):
            # build_plan() never reads the disk itself, so tell it what's already in the destination:
            # names and sequence numbers there must not be reused.
            files, previous = self._destination_listing(cfg["destination"], fresh)
            cfg["existing_files"], cfg["previous"] = files, previous
        return cfg

    def _destination_listing(self, destination: str, fresh: bool = False):
        """Every file already in the destination (relative paths), plus what earlier runs copied there
        and is still in place ({original path: organised path}). Kept for 20 s, because the preview
        asks again on every key press and a big library takes a moment to list."""
        dest = Path(destination).expanduser()
        cached = getattr(self, "_listing", None)
        if not fresh and cached and cached[0] == str(dest) and time.time() - cached[1] < 20:
            return cached[2], cached[3]
        files: list[str] = []
        previous: dict[str, str] = {}
        if dest.is_dir():
            for folder, dirs, names in os.walk(dest):
                dirs[:] = [d for d in dirs if d not in organiser.RUNS_DIRS]
                rel = Path(folder).relative_to(dest)
                files += [str(rel / n) for n in names if not n.startswith(".") and not n.endswith(".partial")]
                if len(files) > 200_000:  # a whole drive was chosen: stop listing, collisions are still caught when copying
                    break
            for run in organiser.run_files(dest, "run-*.json"):
                try:
                    data = json.loads(run.read_text())
                except Exception:
                    continue
                if data.get("undone") or data.get("action") != "copy":
                    continue
                for e in data.get("entries", []):
                    if not e.get("sidecar") and Path(e["dst"]).exists():
                        previous[e["src"]] = e["dst"]
        self._listing = (str(dest), time.time(), files, previous)
        return files, previous

    def _remember_recent(self, cfg: dict):
        """Keep the last few Clients and Projects to pick from (most recent first)."""
        for field, key in (("client", "recent_clients"), ("project", "recent_projects")):
            value = str(cfg.get(field) or "").strip()
            if value:
                rest = [r for r in self.settings.get(key, []) if r.casefold() != value.casefold()]
                self.settings[key] = [value] + rest[: RECENT_LIMIT - 1]

    @staticmethod
    def _scope(scope) -> set[str] | None:
        """The clips ticked in Review, as a set of ids, or None to organise every included clip.
        It's only ever read: it never changes a clip's excluded flag or anything on disk."""
        if not isinstance(scope, list) or not scope:
            return None
        return {str(i) for i in scope}

    def preview(self, config: dict, scope: list | None = None):
        cfg = self._config(config)
        if not cfg.get("destination"):
            return {"ok": False, "message": "Choose a destination folder."}
        problem = self._destination_problem(cfg["destination"])
        if problem:
            return {"ok": False, "message": problem}
        plan = organiser.build_plan(self.scanner.clips, self.scanner.sessions, cfg, self._scope(scope))
        examples = plan["items"][:400]
        return {"ok": True, "tree": plan["tree"], "count": len(plan["items"]), "skipped": plan["skipped"],
                "scope": plan["scope"], "shoots": len({i["shoot"] for i in plan["items"]}),
                "total_bytes": plan["total_bytes"], "destination": plan["destination"],
                "examples": [{"name": Path(i["dst"]).name, "rel": i["rel"], "id": i["id"],
                              "original": i["original_name"]} for i in examples]}

    def organise(self, config: dict, scope: list | None = None):
        lists = ("recent_sources", "recent_clients", "recent_projects")  # kept up to date in self.settings
        self.save_settings({k: v for k, v in (config or {}).items() if k in DEFAULT_SETTINGS and k not in lists})
        cfg = self._config(config, fresh=True)
        self._remember_recent(cfg)
        save_settings(self.settings)
        # Which preset this run used, for the run history and the undo log (display only)
        cfg["preset"] = self._preset_record()
        if not cfg.get("destination"):
            return {"ok": False, "message": "Choose a destination folder."}
        if self.organiser.progress.get("state") == "running":
            return {"ok": False, "message": "Already organising."}
        problem = self._destination_problem(cfg["destination"])
        if problem:
            return {"ok": False, "message": problem}
        plan = organiser.build_plan(self.scanner.clips, self.scanner.sessions, cfg, self._scope(scope))
        if not plan["items"]:
            which = "selected clip" if plan["scope"] else "clip"
            return {"ok": False, "message": f"Nothing to organise — every {which} is excluded or a duplicate."}
        # The footage's own drive was unplugged since the scan: every file would fail, so say so now
        drives = {Path(i["src"]).parts[:3] for i in plan["items"]}  # ("/", "Volumes", "T7") for clips on the T7
        unplugged = sorted(filter(None, (missing_drive(Path(*d, "x")) for d in drives)))
        if unplugged:
            return {"ok": False, "message": f"The drive “{unplugged[0]}” with your footage isn't connected. Plug it in, then try again."}
        self.organiser.progress.update(state="running", done=0, total=len(plan["items"]), result=None)
        threading.Thread(
            target=self.organiser.run, args=(plan, cfg, self.scanner.clips, self.scanner.sessions), daemon=True
        ).start()
        return {"ok": True}

    def organise_progress(self):
        p = self.organiser.snapshot()  # the progress plus eta and elapsed, like the scan and card offload
        res = p.get("result")
        if p.get("state") in ("done", "error"):
            self._listing = None  # the destination has changed: list it again for the next preview
        # After a move, point the in-memory clips at their new homes so the app stays in sync.
        if p.get("state") == "done" and res and res["action"] == "move" and res["run_id"] != getattr(self, "_synced_run", None):
            self._synced_run = res["run_id"]
            self._remap_paths(res["manifest"], forward=True)
        return p

    def cancel_organise(self):
        self.organiser.cancel()
        return True

    def _remap_paths(self, manifest: str, forward: bool):
        try:
            data = json.loads(Path(manifest).read_text())
        except Exception:
            return
        if data.get("action") != "move":
            return
        mapping = {(e["src"] if forward else e["dst"]): (e["dst"] if forward else e["src"]) for e in data["entries"]}
        for c in self.scanner.clips:
            new = mapping.get(c["path"])
            if new:
                # A renaming move changes the clip's name, so remember the camera's original name
                # for {original} and the CSVs. Undo puts the original back, so it's dropped again.
                if forward and Path(new).name != c["name"]:
                    c.setdefault("original_name", c["name"])
                c["path"], c["folder"], c["name"] = new, str(Path(new).parent), Path(new).name
                if not forward and c.get("original_name") == c["name"]:
                    c.pop("original_name", None)

    def undo(self, manifest: str):
        res = self.organiser.undo(manifest)
        self._listing = None
        if res.get("ok"):
            self._remap_paths(manifest, forward=False)
        return res

    def history(self, destination: str | None = None):
        dest = Path(destination or self.settings.get("destination") or "").expanduser()
        out = []
        if dest.is_dir():
            for f in list(reversed(organiser.run_files(dest, "run-*.json")))[:20]:
                try:
                    d = json.loads(f.read_text())
                    preset = d.get("preset") if isinstance(d.get("preset"), dict) else {}
                    out.append({"manifest": str(f), "created": d["created"], "action": d["action"],
                                "count": sum(1 for e in d["entries"] if not e.get("sidecar")), "undone": d.get("undone", False),
                                "preset": str(preset.get("name") or "")[:80], "preset_modified": bool(preset.get("modified")),
                                "scope": d.get("scope") if isinstance(d.get("scope"), dict) else None,
                                "shoots": [str(x)[:120] for x in d.get("shoots", []) if isinstance(x, str)][:200]})
                except Exception:
                    continue
        return out

    # ---------------------------------------------------------------- card offload
    # Copy a card to a primary (and optional backup) drive and verify every copy, before scanning.
    # The work is all in offload.py; these just pass the calls through.
    def offload_preflight(self, source: str, primary: str, backup: str | None = None, name: str | None = None,
                          backup_later: bool = False):
        return self.offloader.preflight(source, primary, backup, name, backup_later)

    def start_offload(self, source: str, primary: str, backup: str | None = None, name: str | None = None,
                      backup_later: bool = False):
        if self.scanner.progress.get("state") == "scanning" or self.organiser.progress.get("state") == "running":
            return {"ok": False, "message": "Wait for the scan or organise to finish before offloading a card."}
        started = self.offloader.start(source, primary, backup, name, backup_later)
        if started.get("ok"):  # remember the drives for next time, and where to look for History
            roots = [r for r in self.settings.get("offload_roots", []) if r != primary]
            self.save_settings({"offload_primary": primary, "offload_backup": backup or "",
                                "offload_roots": [primary] + roots[:9]})
        return started

    def list_cards(self):
        return offload.list_cards()

    def offload_history(self):
        return offload.history(self.settings.get("offload_roots", []))

    def offload_progress(self):
        return self.offloader.snapshot()

    def cancel_offload(self):
        self.offloader.cancel()
        return True

    def resume_offload(self, manifest: str, backup_later: bool = False):
        return self.offloader.resume(manifest, backup_later)

    def sync_backup(self, manifest: str, backup: str | None = None):
        return self.offloader.sync_backup(manifest, backup)

    def undo_offload(self, manifest: str, confirm: bool = False):
        return self.offloader.undo(manifest, confirm)

    def eject_card(self, manifest: str):
        return self.offloader.eject(manifest)

    # ---------------------------------------------------------------- previewer
    # The player in the Review inspector and the larger preview. Clips are always asked for by their
    # id from the current scan, never by a path, so the page can't make the server read any other file.
    def preview_info(self, id: str):
        """What the player should do with a clip: play the original, use a proxy (ready or to be
        made), or explain why it can't (the drive is unplugged, the file moved, ...)."""
        c = self.scanner.clip(id)
        if not c:
            return {"ok": False, "reason": "unknown", "message": "That clip isn't in the current scan. Scan the folder again."}
        proxy = preview.proxy_status(id)
        # A proxy made earlier still plays when the original's drive is unplugged
        problem = None if proxy["state"] == "ready" else preview.file_problem(c["path"])
        return {"ok": True, "needs_proxy": preview.needs_proxy(c), "proxy": proxy, "problem": problem}

    def make_proxy(self, id: str):
        c = self.scanner.clip(id)
        if not c:
            return {"state": "error", "progress": 0, "message": "That clip isn't in the current scan."}
        problem = preview.file_problem(c["path"])
        if problem:
            return {"state": "error", "progress": 0, "message": problem["message"], "reason": problem["reason"]}
        return preview.start_proxy(id, c["path"], c.get("duration"))

    def proxy_status(self, id: str):
        return preview.proxy_status(id)

    def cancel_proxy(self, id: str):
        return preview.cancel_proxy(id)

    def preview_cache(self):
        return preview.cache_usage()

    def clear_previews(self):
        return preview.clear_cache()

    def _media_file(self, clip_id: str, proxy: bool) -> Path | None:
        """The file behind GET /media/<clip_id>. Only clips from the current scan can be served."""
        c = self.scanner.clip(clip_id)
        if not c:
            return None
        if proxy:
            preview.touch_proxy(clip_id)  # just used: the cache limit keeps it longest
            return preview.proxy_file(clip_id)
        return Path(c["path"])

    # ---------------------------------------------------------------- OS helpers
    def reveal(self, path: str):
        p = Path(path)
        if not p.exists():
            return False
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)] if p.is_file() else ["open", str(p)])
        elif os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(p)] if p.is_file() else ["explorer", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p if p.is_dir() else p.parent)])
        return True

    # ---------------------------------------------------------------- scene tagging model
    # The only network use in clipdump besides the opt-in place names, and only when you press
    # Download in Settings.
    def scene_model_status(self):
        return scenes.status()

    def download_scene_model(self):
        return scenes.start_download()

    def pause_scene_model_download(self):
        return scenes.cancel_download()

    def remove_scene_model(self):
        return scenes.remove()

    # ---------------------------------------------------------------- licences
    def licences(self):
        """The open-source parts bundled inside clipdump, with their licence text (Settings › Licences)."""
        return json.loads(resource_path("licences", "licences.json").read_text())

    def licence_text(self, file: str):
        """One licence's full text, loaded when you open it (some are hundreds of KB)."""
        names = {item["file"] for item in self.licences()}
        if file not in names:  # only files listed in licences.json can be read
            return ""
        return resource_path("licences", file).read_text(errors="replace")

    def reveal_licences(self):
        return self.reveal(str(resource_path("licences")))

    def open_link(self, url: str):
        """Open a project's website in the user's browser. Only links from licences.json are allowed,
        so a page can't use this to open anything else."""
        allowed = set()
        for item in json.loads(resource_path("licences", "licences.json").read_text()):
            allowed.update(u for u in (item.get("url"), item.get("source")) if u)
        if url not in allowed or sys.platform != "darwin":
            return False
        subprocess.Popen(["open", url])
        return True

    def open_file(self, path: str):
        p = Path(path)
        if not p.exists():
            return False
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        elif os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True


def make_server(api: Api, port: int = 0):
    token = secrets.token_urlsafe(18)
    ui_dir = resource_path("ui")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep the console quiet
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, code: int, body: bytes, ctype: str = "application/json", cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _send_media(self, f: Path):
            """Stream a video file, honouring HTTP Range requests.

            Players never download a whole clip: they ask for byte ranges ("bytes=1000-1999")
            to read the header, then seek around. We answer with 206 Partial Content and send
            the file in 1 MB chunks, so a 1 GB clip never sits in memory.
            """
            try:
                size = f.stat().st_size
            except OSError:  # gone, or its drive was just unplugged: the page asks preview_info why
                return self._send(404, b'{"error":"file not available"}')
            start, end, status = 0, size - 1, 200
            m = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):  # "bytes=500-" or "bytes=500-999"
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                else:  # "bytes=-500" means the last 500 bytes
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            ctype = {".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4", ".heic": "image/heic",
                     ".m4a": "audio/mp4", ".wav": "audio/wav"}.get(
                f.suffix.lower()) or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
            try:
                fh = open(f, "rb")
            except OSError:  # no permission, or the drive went away between stat() and open()
                return self._send(404, b'{"error":"file not readable"}')
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            remaining = end - start + 1 if self.command != "HEAD" else 0
            try:
                with fh:
                    fh.seek(start)
                    while remaining > 0:
                        chunk = fh.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the player cancelled this request to seek elsewhere: completely normal
            except OSError:
                # The drive was unplugged mid-read (EIO / ENXIO). Drop the connection; the player
                # notices it has stalled and asks preview_info for a plain-English reason.
                self.close_connection = True

        def _media_request(self, u):
            """GET /media/<clip id>?t=<token>[&proxy=1]. The <video> element can't send the token
            header, so it comes in the query, like thumbnails. Only a clip id from the current scan
            is accepted: the file path is looked up here, never taken from the request."""
            if parse_qs(u.query).get("t", [""])[0] != token:
                return self._send(403, b'{"error":"forbidden"}')
            clip_id = u.path[len("/media/"):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", clip_id):
                return self._send(404, b'{"error":"unknown clip"}')
            want_proxy = parse_qs(u.query).get("proxy", [""])[0] == "1"
            f = api._media_file(clip_id, want_proxy)
            if not f:
                return self._send(404, b'{"error":"unknown clip"}')
            return self._send_media(f)

        def do_HEAD(self):
            u = urlparse(self.path)
            if not self._host_ok():
                return self._send(403, b"{}")
            if u.path.startswith("/media/"):
                return self._media_request(u)
            self.send_response(405)
            self.end_headers()

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"{}")
            u = urlparse(self.path)
            if u.path.startswith("/media/"):
                return self._media_request(u)
            if u.path.startswith("/thumb/"):
                if parse_qs(u.query).get("t", [""])[0] != token:
                    return self._send(403, b"{}")
                name = os.path.basename(u.path)
                f = thumbs_dir() / name
                if f.is_file():
                    return self._send(200, f.read_bytes(), "image/jpeg", cache="max-age=3600")
                return self._send(404, b"{}")
            rel = u.path.lstrip("/") or "index.html"
            f = (ui_dir / rel).resolve()
            if ui_dir.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
            # "no-cache": always check, so an updated app never runs yesterday's interface
            return self._send(200, f.read_bytes(), ctype, cache="no-cache")

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-ClipSort-Token") != token:
                return self._send(403, b'{"error":"forbidden"}')
            name = urlparse(self.path).path.rsplit("/", 1)[-1]
            fn = getattr(api, name, None)
            if name.startswith("_") or not callable(fn):
                return self._send(404, b'{"error":"unknown method"}')
            length = int(self.headers.get("Content-Length") or 0)
            try:
                args = json.loads(self.rfile.read(length) or b"{}") if length else {}
                result = fn(**args) if isinstance(args, dict) else fn(*args)
                return self._send(200, json.dumps({"ok": True, "data": result}, default=str).encode())
            except Exception as e:
                print(f"[{APP_NAME}] {name} failed: {type(e).__name__}: {e}", file=sys.stderr)  # the details, for debugging
                return self._send(200, json.dumps({"ok": False, "error": plain_error(e)}).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{httpd.server_address[1]}/index.html?t={token}"
    return httpd, url
