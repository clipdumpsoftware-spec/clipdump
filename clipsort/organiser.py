"""Plans and executes the folder structure, with an undo log and editor-friendly exports."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from .logprofiles import sidecar_files
from .scanner import effective

RUNS_DIR = ".clipsort"

# Every category a folder level can be built from.
LEVELS = {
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

UNTAGGED = "Untagged"  # folder for clips with no content tag, when "Content" is a folder level

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(s: str) -> str:
    s = _UNSAFE.sub("-", str(s)).strip().strip(".")
    return s[:80] or "Untitled"


def level_value(level: str, clip: dict, session: dict | None) -> str | None:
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
    stem, ext = os.path.splitext(clip["name"])
    eff = effective(clip)
    if clip.get("media_type") != "video":
        return clip["name"]
    tags = [clip.get("resolution"), clip.get("fps_label"), eff["profile"]]
    tags = [re.sub(r"[^A-Za-z0-9]+", "", t) for t in tags if t and t != "Unknown"]
    return f"{stem}_{'_'.join(tags)}{ext}" if tags else clip["name"]


def build_plan(clips: list[dict], sessions: list[dict], config: dict) -> dict:
    """Work out where every clip will go. Pure function: touches nothing on disk."""
    dest = Path(config["destination"]).expanduser()
    levels = [lv for lv in config.get("levels", ["shoot", "roll", "orientation"]) if lv in LEVELS]
    if not config.get("autotag"):  # the Content level only exists while auto-tagging is on
        levels = [lv for lv in levels if lv != "content"]
    skip_dupes = config.get("skip_duplicates", True)
    review_misfires = config.get("separate_misfires", True)
    tag_names = config.get("tag_filenames", False)
    smap = {s["id"]: s for s in sessions}

    items, skipped = [], []
    used: set[str] = set()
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
                v = level_value(lv, c, session)
                if v:
                    parts.append(safe_name(v))
        fname = tagged_filename(c) if tag_names else c["name"]
        target = dest.joinpath(*parts, fname)
        # Avoid name collisions within this plan (e.g. two cards both with P1000001.MOV)
        stem, ext = os.path.splitext(fname)
        n = 1
        while str(target).lower() in used:
            target = dest.joinpath(*parts, f"{stem}-{n}{ext}")
            n += 1
        used.add(str(target).lower())
        sidecars = [str(p) for p in sidecar_files(Path(c["path"]))] if c.get("media_type") == "video" else []
        items.append({"id": c["id"], "src": c["path"], "dst": str(target), "size": c.get("size", 0),
                      "rel": "/".join(parts), "sidecars": sidecars})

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
        "total_bytes": sum(i["size"] for i in items),
        "levels": levels,
    }


def _file_hash(path: str) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Organiser:
    def __init__(self):
        self.lock = threading.Lock()
        self.progress = {"state": "idle", "done": 0, "total": 0, "bytes_done": 0, "bytes_total": 0,
                         "current": "", "message": "", "result": None}
        self._cancel = False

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
            self._set(state="error", message=f"{type(e).__name__}: {e}")
            raise

    def _run(self, plan: dict, config: dict, clips: list[dict], sessions: list[dict]) -> None:
        self._cancel = False
        action = config.get("action", "copy")
        verify = config.get("verify", False)
        dest = Path(plan["destination"])
        items = plan["items"]
        self._set(state="running", done=0, total=len(items), bytes_done=0,
                  bytes_total=plan["total_bytes"], message="", result=None)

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
        manifest = {"run_id": run_id, "action": action, "created": datetime.now().isoformat(timespec="seconds"),
                    "destination": str(dest), "entries": [], "undone": False}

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
            try:
                if not src.exists():
                    raise FileNotFoundError("source file is missing")
                if dst.exists():
                    if dst.stat().st_size == src.stat().st_size and action == "copy":
                        already += 1  # re-running the same sort is harmless
                        bytes_done += it["size"]
                        self._set(done=i, bytes_done=bytes_done)
                        continue
                    stem, ext = dst.stem, dst.suffix
                    n = 1
                    while dst.exists():
                        dst = dst.with_name(f"{stem}-{n}{ext}")
                        n += 1
                dst.parent.mkdir(parents=True, exist_ok=True)
                if action == "move":
                    self._move(src, dst, verify)
                else:
                    self._copy(src, dst, verify)
                manifest["entries"].append({"src": str(src), "dst": str(dst), "action": action, "size": it["size"]})
                # Camera sidecars (Sony XML, DJI SRT…) travel with their clip, renamed to match.
                for sc in it.get("sidecars", []):
                    scp = Path(sc)
                    sdst = dst.with_name(dst.stem + scp.name[len(src.stem):])
                    if sdst.exists() or not scp.exists():
                        continue
                    try:
                        (self._move if action == "move" else self._copy)(scp, sdst, verify)
                        manifest["entries"].append({"src": str(scp), "dst": str(sdst), "action": action,
                                                    "size": 0, "sidecar": True})
                    except OSError:
                        pass
            except Exception as e:
                errors.append({"name": src.name, "error": str(e)})
            bytes_done += it["size"]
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
        }
        self._set(state="done", current="", result=result)

    def _copy(self, src: Path, dst: Path, verify: bool) -> None:
        partial = dst.with_name(dst.name + ".partial")
        shutil.copy2(src, partial)  # copy2 keeps the original timestamps
        if partial.stat().st_size != src.stat().st_size:
            partial.unlink(missing_ok=True)
            raise IOError("size mismatch after copy")
        if verify and _file_hash(str(src)) != _file_hash(str(partial)):
            partial.unlink(missing_ok=True)
            raise IOError("checksum mismatch after copy")
        os.replace(partial, dst)

    def _move(self, src: Path, dst: Path, verify: bool) -> None:
        try:
            os.rename(src, dst)  # instant when on the same drive
        except OSError:
            self._copy(src, dst, verify)  # different drive: copy, check, then remove original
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
                            shutil.copy2(dst, src)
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
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    cat_path = dest / f"ClipSort Catalogue {stamp}.csv"
    resolve_path = dest / f"ClipSort Resolve Metadata {stamp}.csv"

    rows, rrows = [], []
    for c in clips:
        if c["path"] not in planned:
            continue
        final = moved.get(c["path"]) or planned[c["path"]]
        if not Path(final).exists():
            continue
        s = smap.get(c.get("session_id"), {})
        eff = effective(c)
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
        if autotag_on:  # extra columns only when auto-tagging is switched on
            rows[-1].update(content_columns(c))
        if c.get("media_type") == "video":
            keywords = [eff["roll"], c.get("orientation"), c.get("camera"), c.get("resolution"), c.get("fps_label"), eff["profile"]]
            if (c.get("fps") or 0) >= 48:
                keywords.append("Slow-mo")
            if s.get("location") and not re.match(r"^-?\d+(\.\d+)?,", s["location"]):
                keywords.append(s["location"].split(",")[0])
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
            })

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
