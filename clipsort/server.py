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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, organiser, preview
from .paths import app_support_dir, resource_path, thumbs_dir
from .scanner import Scanner
from .logprofiles import GROUPS as PROFILE_GROUPS
from .tools import exiftool_info
from . import autotag, scenes

SETTINGS_FILE = app_support_dir() / "settings.json"
DEFAULT_SETTINGS = {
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
}

CLIP_FIELDS = (
    "id", "name", "path", "folder", "ext", "size", "media_type", "duration", "width", "height", "fps",
    "fps_label", "codec", "bit_depth", "chroma", "camera", "orientation", "resolution", "profile", "profile_source",
    "profile_override", "roll_auto", "roll_confidence", "roll_override", "created", "gps", "thumb",
    "session_id", "misfire", "duplicate_of", "excluded", "has_audio", "error", "strip",
    "autotag", "tag_override",
)


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try:
        s.update(json.loads(SETTINGS_FILE.read_text()))
    except Exception:
        pass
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
        self.settings = load_settings()

    # ---------------------------------------------------------------- general
    def state(self):
        return {
            "version": __version__,
            "settings": self.settings,
            "levels": organiser.LEVELS,
            "exiftool": exiftool_info(),
            "profiles": PROFILE_GROUPS,
            "has_results": bool(self.scanner.clips),
            "source": self.scanner.source,
            "platform": sys.platform,
            "autotag_available": autotag.available(),
            "content_tags": autotag.CONTENT_TAGS,
            "people_tags": autotag.PEOPLE_TAGS,
            "scene_model": scenes.status(),
        }

    def save_settings(self, settings: dict):
        for k, v in (settings or {}).items():
            if k in DEFAULT_SETTINGS:
                self.settings[k] = v
        save_settings(self.settings)
        return self.settings

    def path_info(self, path: str):
        p = Path(path).expanduser()
        return {"exists": p.is_dir(), "path": str(p)}

    # ---------------------------------------------------------------- scanning
    def scan(self, source: str):
        p = Path(source).expanduser()
        if not p.is_dir():
            return {"ok": False, "message": "That folder doesn't exist."}
        if self.scanner.progress.get("state") == "scanning":
            return {"ok": False, "message": "A scan is already running."}
        recents = [r for r in self.settings.get("recent_sources", []) if r != str(p)]
        self.settings["recent_sources"] = [str(p)] + recents[:5]
        save_settings(self.settings)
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
        return {"ok": True, "warning": warning, "scene_hint": scene_hint}

    def scan_progress(self):
        return self.scanner.snapshot()

    def cancel_scan(self):
        self.scanner.cancel()
        return True

    def results(self):
        clips = [{k: c.get(k) for k in CLIP_FIELDS} | {"speech_ratio": (c.get("speech") or {}).get("speech_ratio", 0)}
                 for c in self.scanner.clips]
        return {"clips": clips, "sessions": self.scanner.sessions, "source": self.scanner.source}

    def update_clips(self, ids: list, changes: dict):
        self.scanner.update_clips(ids, changes)
        return True

    def update_session(self, id: str, name: str | None = None, location: str | None = None):
        self.scanner.update_session(id, name, location)
        return self.scanner.session(id)

    def regroup(self, gap_hours: float):
        self.settings["gap_hours"] = float(gap_hours)
        save_settings(self.settings)
        self.scanner.regroup(float(gap_hours), self.settings.get("geocode", True))
        return self.results()

    # ---------------------------------------------------------------- organising
    def _config(self, config: dict) -> dict:
        cfg = dict(self.settings)
        cfg.update(config or {})
        return cfg

    def preview(self, config: dict):
        cfg = self._config(config)
        if not cfg.get("destination"):
            return {"ok": False, "message": "Choose a destination folder."}
        plan = organiser.build_plan(self.scanner.clips, self.scanner.sessions, cfg)
        examples = plan["items"][:400]
        return {"ok": True, "tree": plan["tree"], "count": len(plan["items"]), "skipped": plan["skipped"],
                "total_bytes": plan["total_bytes"], "destination": plan["destination"],
                "examples": [{"name": Path(i["dst"]).name, "rel": i["rel"], "id": i["id"]} for i in examples]}

    def organise(self, config: dict):
        cfg = self._config(config)
        self.save_settings({k: cfg[k] for k in DEFAULT_SETTINGS if k in cfg and k != "recent_sources"})
        if not cfg.get("destination"):
            return {"ok": False, "message": "Choose a destination folder."}
        if self.organiser.progress.get("state") == "running":
            return {"ok": False, "message": "Already organising."}
        plan = organiser.build_plan(self.scanner.clips, self.scanner.sessions, cfg)
        if not plan["items"]:
            return {"ok": False, "message": "Nothing to organise — every clip is excluded or a duplicate."}
        self.organiser.progress.update(state="running", done=0, total=len(plan["items"]), result=None)
        threading.Thread(
            target=self.organiser.run, args=(plan, cfg, self.scanner.clips, self.scanner.sessions), daemon=True
        ).start()
        return {"ok": True}

    def organise_progress(self):
        p = dict(self.organiser.progress)
        res = p.get("result")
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
                c["path"], c["folder"], c["name"] = new, str(Path(new).parent), Path(new).name

    def undo(self, manifest: str):
        res = self.organiser.undo(manifest)
        if res.get("ok"):
            self._remap_paths(manifest, forward=False)
        return res

    def history(self, destination: str | None = None):
        dest = Path(destination or self.settings.get("destination") or "").expanduser()
        runs_dir = dest / organiser.RUNS_DIR
        out = []
        if runs_dir.is_dir():
            for f in sorted(runs_dir.glob("run-*.json"), reverse=True)[:20]:
                try:
                    d = json.loads(f.read_text())
                    out.append({"manifest": str(f), "created": d["created"], "action": d["action"],
                                "count": sum(1 for e in d["entries"] if not e.get("sidecar")), "undone": d.get("undone", False)})
                except Exception:
                    continue
        return out

    # ---------------------------------------------------------------- previewer
    def preview_info(self, id: str):
        """What the preview panel should play: the original, or a proxy (ready or to be made)."""
        c = self.scanner.clip(id)
        if not c:
            return {"ok": False, "message": "That clip isn't in the current scan."}
        return {"ok": True, "needs_proxy": preview.needs_proxy(c), "proxy": preview.proxy_status(id)}

    def make_proxy(self, id: str):
        c = self.scanner.clip(id)
        if not c:
            return {"state": "error", "progress": 0, "message": "That clip isn't in the current scan."}
        return preview.start_proxy(id, c["path"], c.get("duration"))

    def proxy_status(self, id: str):
        return preview.proxy_status(id)

    def _media_file(self, clip_id: str, proxy: bool) -> Path | None:
        """The file behind GET /media/<clip_id>. Only clips from the current scan can be served."""
        c = self.scanner.clip(clip_id)
        if not c:
            return None
        f = preview.proxy_file(clip_id) if proxy else Path(c["path"])
        return f if f.is_file() else None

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
    # The only network use in ClipSort besides the opt-in place names, and only when you press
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
        """The open-source parts bundled inside ClipSort, with their licence text (Settings › Licences)."""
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
            size = f.stat().st_size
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
            ctype = {".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4"}.get(
                f.suffix.lower()) or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if self.command == "HEAD":
                return
            remaining = end - start + 1
            try:
                with open(f, "rb") as fh:
                    fh.seek(start)
                    while remaining > 0:
                        chunk = fh.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the player cancelled this request to seek elsewhere: completely normal

        def _media_request(self, u):
            if parse_qs(u.query).get("t", [""])[0] != token:
                return self._send(403, b"{}")
            want_proxy = parse_qs(u.query).get("proxy", [""])[0] == "1"
            f = api._media_file(os.path.basename(u.path), want_proxy)
            if not f:
                return self._send(404, b"{}")
            return self._send_media(f)

        def do_HEAD(self):
            u = urlparse(self.path)
            if self._host_ok() and u.path.startswith("/media/"):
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
                return self._send(200, json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{httpd.server_address[1]}/index.html?t={token}"
    return httpd, url
