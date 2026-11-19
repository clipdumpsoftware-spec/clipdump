"""Checks the built-in player's server side, using synthetic clips.

Run it with:   .venv/bin/python tests/player_test.py

It never touches your real footage or clipdump's real settings and caches: everything happens in
a temporary folder (clips, home folder, preview copies), which is deleted at the end.

What it checks:
  - GET /media/<clip id> streams with HTTP Range: whole file, partial, seeking, suffix, bad ranges
  - only clip ids from the current scan are served: bad token, unknown id, paths and ../ are refused
  - a clip that has moved, is unreadable, or sits on an unplugged drive gets a plain-English reason,
    and the server keeps working afterwards
  - which formats go straight to a preview copy (proxy), and that making one works and can be cancelled
  - preview copies only ever go in Application Support/clipdump/proxies, stay under the size limit,
    and Clear previews deletes them without touching the footage
  - the player's volume and mute are saved in settings
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# Give clipdump a temporary home BEFORE importing it, so its Application Support folder
# (settings, caches, thumbnails, preview copies) is a throwaway one.
TMP = Path(tempfile.mkdtemp(prefix="clipsort-player-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import preview  # noqa: E402
from clipsort.paths import app_support_dir, proxies_dir  # noqa: E402
from clipsort.server import Api, make_server  # noqa: E402
from clipsort.tools import ffmpeg_exe  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("  ok    " if ok else "  FAIL  ") + what)
    if not ok:
        FAILS.append(what)


def make_clips(folder: Path) -> None:
    """A playable H.264 clip, a long MXF that needs a preview copy, a WAV and a JPEG."""
    folder.mkdir(parents=True)
    ff = ffmpeg_exe()
    tone = lambda d: ["-f", "lavfi", "-i", f"sine=frequency=440:duration={d}:sample_rate=48000"]  # noqa: E731
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6", *tone(6),
                    "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(folder / "P1000001.MOV")], check=True)
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=6", *tone(6),
                    "-c:v", "mpeg2video", "-q:v", "4", "-pix_fmt", "yuv422p", "-c:a", "pcm_s16le", "-shortest",
                    str(folder / "C0001.MXF")], check=True)
    # Long enough that Cancel arrives while the proxy is still being made
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=25:duration=120", *tone(120),
                    "-c:v", "mpeg2video", "-q:v", "2", "-pix_fmt", "yuv422p", "-c:a", "pcm_s16le", "-shortest",
                    str(folder / "C0002.MXF")], check=True)
    subprocess.run([ff, "-v", "error", "-y", *tone(3), str(folder / "ZOOM0001.WAV")], check=True)
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=800x600:rate=1:duration=1",
                    "-frames:v", "1", str(folder / "IMG_0001.JPG")], check=True)


def footage_fingerprint(folder: Path) -> dict:
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(folder.iterdir()) if f.is_file()}


def get(url: str, headers: dict | None = None) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def wait_for_proxy(api: Api, cid: str, limit: float = 120) -> dict:
    end = time.time() + limit
    st = api.proxy_status(cid)
    while st["state"] == "making" and time.time() < end:
        time.sleep(0.3)
        st = api.proxy_status(cid)
    return st


def main() -> None:
    clips_dir = TMP / "footage"
    make_clips(clips_dir)
    before = footage_fingerprint(clips_dir)

    api = Api()
    api.scanner.scan(str(clips_dir), api.settings, [])
    by_name = {c["name"]: c for c in api.scanner.clips}
    h264, mxf, long_mxf = by_name["P1000001.MOV"], by_name["C0001.MXF"], by_name["C0002.MXF"]
    httpd, url = make_server(api, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = url.split("/index.html")[0]
    token = url.split("t=")[1]
    media = lambda cid, extra="": f"{base}/media/{cid}?t={token}{extra}"  # noqa: E731
    size = Path(h264["path"]).stat().st_size
    data = Path(h264["path"]).read_bytes()

    print("Streaming with HTTP Range")
    code, hdr, body = get(media(h264["id"]))
    check(code == 200 and len(body) == size and hdr.get("Accept-Ranges") == "bytes", "no Range: 200 with the whole file")
    check(hdr.get("Content-Type") == "video/quicktime", ".MOV is served as video/quicktime")
    code, hdr, body = get(media(h264["id"]), {"Range": "bytes=0-1"})
    check(code == 206 and body == data[:2] and hdr.get("Content-Range") == f"bytes 0-1/{size}", "bytes=0-1: 206, 2 bytes")
    code, hdr, body = get(media(h264["id"]), {"Range": "bytes=1000-1999"})
    check(code == 206 and body == data[1000:2000], "bytes=1000-1999: the exact slice")
    mid = size // 2
    code, hdr, body = get(media(h264["id"]), {"Range": f"bytes={mid}-"})
    check(code == 206 and body == data[mid:] and hdr.get("Content-Range") == f"bytes {mid}-{size - 1}/{size}", "seek: open-ended range from the middle")
    code, hdr, body = get(media(h264["id"]), {"Range": "bytes=-500"})
    check(code == 206 and body == data[-500:], "bytes=-500: the last 500 bytes")
    code, hdr, _ = get(media(h264["id"]), {"Range": f"bytes={size + 10}-"})
    check(code == 416 and hdr.get("Content-Range") == f"bytes */{size}", "range past the end: 416")
    code, _, _ = get(media(h264["id"]), {"Range": "bytes=500-100"})
    check(code == 416, "end before start: 416")
    code, _, body = get(media(h264["id"]), {"Range": "bytes=abc"})
    check(code == 200 and len(body) == size, "garbage Range header is ignored: 200 with the whole file")

    print("Only clips from the scan, only with the token")
    check(get(f"{base}/media/{h264['id']}?t=wrong")[0] == 403, "wrong token: 403")
    check(get(f"{base}/media/{h264['id']}")[0] == 403, "no token: 403")
    check(get(media("0" * 20))[0] == 404, "unknown id: 404")
    for bad in ("..%2F..%2Fetc%2Fpasswd", "%2Fetc%2Fpasswd", f"a/../{h264['id']}", f"{h264['id']}/x"):
        check(get(media(bad))[0] == 404, f"path instead of an id is refused: /media/{bad}")
    check(get(media(h264["id"]), {"Host": "evil.example"})[0] == 403, "wrong Host header: 403")
    check(get(media(h264["id"], "&proxy=1"))[0] == 404, "proxy=1 before a proxy exists: 404")

    print("Which clips need a preview copy")
    check(api.preview_info(h264["id"])["needs_proxy"] is False, "H.264 .MOV plays directly")
    check(api.preview_info(mxf["id"])["needs_proxy"] is True, ".MXF goes straight to a preview copy")
    check(api.preview_info("nope")["ok"] is False, "preview_info for an unknown id says so")

    print("Making, serving and cancelling preview copies")
    st = api.make_proxy(mxf["id"])
    check(st["state"] in ("making", "ready"), "make_proxy starts")
    st = wait_for_proxy(api, mxf["id"])
    proxy = preview.proxy_file(mxf["id"])
    check(st["state"] == "ready" and proxy.is_file(), "the preview copy is made")
    check(proxy.parent == app_support_dir() / "proxies" and str(proxy).startswith(str(TMP / "home")),
          "it's in Application Support/clipdump/proxies, not next to the footage")
    check(not list(clips_dir.glob("*.mp4")) and not list(clips_dir.glob("*.partial*")), "nothing new in the footage folder")
    code, hdr, body = get(media(mxf["id"], "&proxy=1"), {"Range": "bytes=0-1"})
    check(code == 206 and hdr.get("Content-Type") == "video/mp4", "the preview copy streams with Range")
    probe = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", str(proxy), "-f", "null", "-"], capture_output=True, text=True)
    out = subprocess.run([ffmpeg_exe(), "-i", str(proxy)], capture_output=True, text=True).stderr
    check(probe.returncode == 0 and "h264" in out and "aac" in out and "x720" in out, "it's 720p H.264 with AAC sound")

    api.make_proxy(long_mxf["id"])
    time.sleep(1.0)
    check(api.proxy_status(long_mxf["id"])["state"] == "making", "a long clip is still being made after 1 s")
    api.cancel_proxy(long_mxf["id"])
    end = time.time() + 10
    while time.time() < end and (list(proxies_dir().glob(f"{long_mxf['id']}*")) or preview._procs.get(long_mxf["id"])):
        time.sleep(0.2)
    check(api.proxy_status(long_mxf["id"])["state"] == "none", "Cancel: the state goes back to none")
    check(not list(proxies_dir().glob(f"{long_mxf['id']}*")), "Cancel: the half-made copy is deleted")

    print("Cache size limit and Clear previews")
    real_limit = preview.PROXY_CACHE_LIMIT
    first_size = proxy.stat().st_size
    os.utime(proxy, (time.time() - 3600, time.time() - 3600))  # used an hour ago
    fake_old = proxies_dir() / ("f" * 20 + ".mp4")
    fake_old.write_bytes(b"x" * 1000)
    os.utime(fake_old, (time.time() - 7200, time.time() - 7200))  # used two hours ago
    preview.PROXY_CACHE_LIMIT = first_size + 10  # room for one copy
    preview.trim_cache(keep=mxf["id"])
    check(proxy.exists() and not fake_old.exists(), "over the limit: the copy used longest ago goes, the one just made stays")
    preview.PROXY_CACHE_LIMIT = real_limit
    usage = api.preview_cache()
    check(usage["count"] == 1 and usage["bytes"] == first_size, "preview_cache reports what's there")
    get(media(mxf["id"], "&proxy=1"), {"Range": "bytes=0-1"})
    check(proxy.stat().st_mtime > time.time() - 60, "playing a copy marks it as recently used")
    after = api.clear_previews()
    check(after["count"] == 0 and not list(proxies_dir().iterdir()), "Clear previews empties the proxies folder")

    print("Moved, unreadable and unplugged files")
    moved = Path(h264["path"]).with_name("moved.mov")
    os.rename(h264["path"], moved)
    info = api.preview_info(h264["id"])
    check(info["problem"] and info["problem"]["reason"] == "missing", "moved file: reason 'missing'")
    check(get(media(h264["id"]))[0] == 404, "moved file: /media answers 404 (no crash)")
    os.rename(moved, h264["path"])
    os.chmod(h264["path"], 0)
    try:
        info = api.preview_info(h264["id"])
        if os.geteuid() != 0:
            check(info["problem"] and info["problem"]["reason"] == "unreadable", "no permission: reason 'unreadable'")
            check(get(media(h264["id"]))[0] == 404, "no permission: /media answers 404 (no crash)")
    finally:
        os.chmod(h264["path"], 0o644)
    p = preview.file_problem("/Volumes/clipdumpTestNoSuchDrive/DCIM/P1000001.MOV")
    check(p and p["reason"] == "offline" and "clipdumpTestNoSuchDrive" in p["message"], "file on an unplugged drive: reason 'offline', names the drive")
    real_path = h264["path"]
    h264["path"] = "/Volumes/clipdumpTestNoSuchDrive/DCIM/P1000001.MOV"
    check(api.make_proxy(h264["id"])["state"] == "error", "make_proxy on an unplugged drive: an error, not a crash")
    check(get(media(h264["id"]))[0] == 404, "/media for an unplugged drive: 404")
    h264["path"] = real_path
    check(get(media(h264["id"]), {"Range": "bytes=0-1"})[0] == 206, "the server still works afterwards")

    print("Volume is remembered")
    api.save_settings({"player_volume": 0.4, "player_muted": True})
    check(json.loads((app_support_dir() / "settings.json").read_text())["player_muted"] is True, "volume and mute are saved")
    check(Api().settings["player_volume"] == 0.4, "and loaded again next time")

    check(footage_fingerprint(clips_dir) == before, "the footage is byte-for-byte unchanged")
    httpd.shutdown()


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'All checks passed.' if not FAILS else f'{len(FAILS)} failed:'}")
    for f in FAILS:
        print("  -", f)
    sys.exit(1 if FAILS else 0)
