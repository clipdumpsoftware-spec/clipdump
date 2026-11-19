"""Reading technical metadata from video, photo and audio files.

Primary source is MediaInfo (via `pymediainfo`, which bundles the library on macOS/Windows).
If exiftool is installed we merge in its make/model/GPS/orientation, which is more complete
for some cameras (e.g. Panasonic maker notes, photo EXIF).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import logprofiles
from .tools import exiftool_cmd, run

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mts", ".m2ts", ".mxf", ".avi", ".mkv", ".insv", ".lrf", ".braw", ".r3d"}
PHOTO_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".dng", ".rw2", ".arw", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".tif", ".tiff"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".aif", ".aiff", ".flac"}
IGNORED_EXT = {".lrv", ".thm", ".xml", ".xmp", ".aae", ".ds_store", ".bin", ".dat", ".db", ".ini", ".txt"}


def media_type_for(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT and ext != ".lrf":
        return "video"
    if ext in PHOTO_EXT:
        return "photo"
    if ext in AUDIO_EXT:
        return "audio"
    return None


# ----------------------------------------------------------------------------- helpers

def _f(v, default=None):
    try:
        if v is None or v == "":
            return default
        return float(str(v).split()[0])
    except (TypeError, ValueError):
        return default


_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def parse_iso6709(s: str | None):
    if not s:
        return None
    m = _ISO6709.search(str(s))
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return round(lat, 6), round(lon, 6)


def _parse_date(s: str | None):
    """Return (datetime, is_utc_labelled). Handles MediaInfo + Apple + EXIF formats."""
    if not s:
        return None, False
    s = str(s).strip()
    utc_label = "UTC" in s
    s2 = s.replace("UTC", "").strip()
    fmts = (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S%z",
        "%Y:%m:%d %H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
    )
    for fmt in fmts:
        try:
            dt = datetime.strptime(s2[:25], fmt)
            if dt.year < 2000:  # cameras with unset clocks
                return None, False
            return dt, utc_label or dt.tzinfo is not None
        except ValueError:
            continue
    # Strip sub-seconds / odd tz suffixes and retry once
    m = re.match(r"(\d{4})[-:](\d{2})[-:](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s2)
    if m:
        try:
            dt = datetime(*map(int, m.groups()))
        except ValueError:  # e.g. "0000:00:00 00:00:00" from cameras with no clock set
            return None, False
        if dt.year >= 2000:
            return dt, utc_label
    return None, False


def resolve_capture_time(embedded: str | None, mtime: float, apple_date: str | None = None) -> datetime:
    """Best guess of the local wall-clock time a clip was recorded.

    Cameras disagree about whether the embedded date is UTC or local, so we compare it
    with the file's modification time (which cameras write in local time) and pick
    whichever interpretation agrees.
    """
    local_tz = datetime.now().astimezone().tzinfo
    mt = datetime.fromtimestamp(mtime)

    if apple_date:  # iPhone: has an explicit offset, always right
        dt, _ = _parse_date(apple_date)
        if dt is not None:
            if dt.tzinfo is not None:
                return dt.astimezone(local_tz).replace(tzinfo=None)
            return dt

    dt, utc = _parse_date(embedded)
    if dt is None:
        return mt
    if dt.tzinfo is not None:
        as_utc_local = dt.astimezone(local_tz).replace(tzinfo=None)
        naive = dt.replace(tzinfo=None)
    else:
        as_utc_local = dt.replace(tzinfo=timezone.utc).astimezone(local_tz).replace(tzinfo=None)
        naive = dt
    window = timedelta(hours=3)
    if abs(as_utc_local - mt) <= window:
        return as_utc_local
    if abs(naive - mt) <= window:
        return naive
    return as_utc_local if utc else naive


def resolution_label(w: int | None, h: int | None) -> str:
    if not w or not h:
        return "Unknown"
    long_side, short_side = max(w, h), min(w, h)
    if long_side >= 7600:
        return "8K"
    if long_side >= 5700:
        return "6K"
    if long_side >= 4900:
        return "5K"
    if long_side >= 3800:
        return "4K"
    if long_side >= 2600:
        return "2.7K"
    if short_side >= 1400:
        return "1440p"
    if long_side >= 1900:
        return "1080p"
    if long_side >= 1260:
        return "720p"
    return "SD"


def photo_resolution_label(w: int | None, h: int | None) -> str:
    if not w or not h:
        return "Unknown"
    mp = (w * h) / 1_000_000
    return f"{round(mp)}MP"


def fps_label(fps: float | None) -> str:
    if not fps:
        return "Unknown"
    for target, label in (
        (23.976, "24p"), (24, "24p"), (25, "25p"), (29.97, "30p"), (30, "30p"),
        (48, "48p"), (50, "50p"), (59.94, "60p"), (60, "60p"), (100, "100p"),
        (119.88, "120p"), (120, "120p"), (180, "180p"), (200, "200p"), (240, "240p"),
    ):
        if abs(fps - target) < 0.6:
            return label
    return f"{round(fps)}p"


def orientation_for(w: int | None, h: int | None, rotation: float | None) -> str | None:
    if not w or not h:
        return None
    rot = int(round(rotation or 0)) % 180
    if rot == 90:
        w, h = h, w
    if abs(w - h) / max(w, h) < 0.05:
        return "Square"
    return "Vertical" if h > w else "Horizontal"


# Panasonic's internal model codes -> the name printed on the camera.
# "M2" means "Mark II". DC-S1M2ES is what an S1IIE writes into its files.
LUMIX_MODEL_NAMES = {
    "S1M2ES": "S1IIE",
    "S1M2": "S1II",
    "S5M2X": "S5IIX",
    "S5M2": "S5II",
    "GH5M2": "GH5II",
}


def friendly_camera(make: str | None, model: str | None, filename: str, folder: str) -> str:
    make = (make or "").strip()
    model = (model or "").strip()
    mk = make.lower()
    if model:
        if "panasonic" in mk or model.upper().startswith("DC-"):
            code = re.sub(r"^DC-", "", model, flags=re.I)
            return "LUMIX " + LUMIX_MODEL_NAMES.get(code.upper(), code)
        if mk.startswith("apple") or model.lower().startswith("iphone"):
            return model if model.lower().startswith("iphone") else f"Apple {model}"
        if mk and not model.lower().startswith(mk.split()[0].lower()):
            brand = make.split()[0].title() if make.isupper() else make.split()[0]
            return f"{brand} {model}"
        return model
    # Fall back to file-naming conventions of common cameras
    name, fold = filename.upper(), folder.upper()
    if re.match(r"^P\d{7}\.", name) or "_PANA" in fold:
        return "LUMIX"
    if re.match(r"^IMG_\d{4}", name) and (name.endswith(".MOV") or name.endswith(".HEIC")):
        return "iPhone"
    if name.startswith("DSCF"):
        return "Fujifilm"
    if name.startswith("MVI_"):
        return "Canon"
    if name.startswith("DJI_"):
        return "DJI"
    if re.match(r"^(GX|GH|GOPR|GP)\d+", name):
        return "GoPro"
    if re.match(r"^C\d{4}\.MP4", name):
        return "Sony"
    if name.startswith(("VID_", "LRV_")) and "INSV" not in name:
        return "Insta360" if "insta" in fold.lower() else "Phone"
    if name.endswith(".INSV"):
        return "Insta360"
    return make or "Unknown camera"


# ----------------------------------------------------------------------------- exiftool

def exiftool_batch(paths: list[Path], progress=None) -> dict[str, dict]:
    """Run ExifTool over many files at once (one Perl start-up per 40 files).

    progress (optional): a function called after each group of 40 as progress(done, total),
    where total counts both passes (every file once, then every video again). If it returns
    False, ExifTool stops early and what's been read so far is returned (used for Cancel).
    Without it, this behaves exactly as before.
    """
    cmd = exiftool_cmd()
    if not cmd or not paths:
        return {}
    tags = [
        "-Make", "-Model", "-GPSLatitude", "-GPSLongitude", "-GPSCoordinates",
        "-Orientation", "-ImageWidth", "-ImageHeight", "-DateTimeOriginal", "-CreateDate",
        "-CreationDate", "-OffsetTimeOriginal", "-Rotation",
    ]
    videos = [p for p in paths if media_type_for(p) == "video"]
    total = len(paths) + len(videos)
    done = 0

    def report(n: int) -> bool:
        nonlocal done
        done += n
        return progress is None or progress(done, total) is not False

    out: dict[str, dict] = {}
    for i in range(0, len(paths), 40):
        chunk = [str(p) for p in paths[i : i + 40]]
        code, text = run(cmd + ["-j", "-n", "-q", "-q", *tags, *chunk], timeout=300)
        try:
            for item in json.loads(text or "[]"):
                out[os.path.normpath(item.get("SourceFile", ""))] = item
        except json.JSONDecodeError:
            pass
        if not report(len(chunk)):
            return out

    # Second pass, videos only: every readable tag in human-readable form. Maker notes are
    # where cameras hide things like "Gamma: S-Log3" or "Color Mode: D-Log M". "-u" adds tags
    # ExifTool has no name for: that's where an iPhone's Apple Log identifier shows up
    # ("Unknown_logs = com.apple.rec2020.apple-log", seen on real iPhone 16 Pro Max clips).
    for i in range(0, len(videos), 40):
        chunk = [str(p) for p in videos[i : i + 40]]
        code, text = run(cmd + ["-j", "-a", "-u", "-q", "-q", "-api", "LargeFileSupport=1", *chunk], timeout=600)
        try:
            for item in json.loads(text or "[]"):
                key = os.path.normpath(item.get("SourceFile", ""))
                out.setdefault(key, {})["_full"] = item
        except json.JSONDecodeError:
            pass
        if not report(len(chunk)):
            return out
    return out


# ----------------------------------------------------------------------------- main probe

_SKIP_MEDIAINFO_KEYS = ("name", "path", "folder", "file", "title", "album", "track_name")


def log_like_values(track: dict) -> list[str]:
    """MediaInfo values that might name a log curve or gamut, wherever MediaInfo puts them
    (Apple, for example, may write "com.apple.apple-wide-gamut.apple-log" for Apple Log 2).
    File names and paths are skipped, so a folder called "Vlogs" can't trigger a match."""
    out = []
    for key, value in track.items():
        if any(s in key for s in _SKIP_MEDIAINFO_KEYS) or not isinstance(value, str) or len(value) > 400:
            continue
        low = value.lower()
        if "log" in low or "gamut" in low:
            out.append(value)
    return out


def probe(path: Path, exif: dict | None = None) -> dict:
    """Return a flat dict of the technical facts clipdump needs about one file."""
    from pymediainfo import MediaInfo

    exif = exif or {}
    st = path.stat()
    info = {
        "name": path.name,
        "path": str(path),
        "folder": str(path.parent),
        "ext": path.suffix.lower().lstrip("."),
        "size": st.st_size,
        "mtime": st.st_mtime,
        "media_type": media_type_for(path),
        "duration": None, "width": None, "height": None, "rotation": 0,
        "fps": None, "codec": None, "bit_depth": None, "chroma": None,
        "transfer": "", "primaries": "", "matrix": "", "has_audio": False, "audio_channels": 0,
        "make": "", "model": "", "gps": None, "embedded_date": None, "apple_date": None,
    }
    try:
        mi = MediaInfo.parse(str(path))
    except Exception:
        mi = None

    extra_strings = []
    if mi:
        for t in mi.tracks:
            d = t.to_data()
            tt = t.track_type
            if tt in ("General", "Video"):
                extra_strings += log_like_values(d)
            if tt == "General":
                info["duration"] = _f(d.get("duration"))
                info["make"] = d.get("comapplequicktimemake") or d.get("make") or ""
                info["model"] = d.get("comapplequicktimemodel") or d.get("model") or ""
                info["gps"] = parse_iso6709(
                    d.get("comapplequicktimelocationiso6709") or d.get("xyz") or d.get("recorded_location")
                )
                info["apple_date"] = d.get("comapplequicktimecreationdate")
                info["embedded_date"] = (
                    d.get("recorded_date") or d.get("encoded_date") or d.get("tagged_date")
                )
                if not info["make"]:
                    for key in ("encoded_application", "writing_application", "encoded_library_name", "comment"):
                        v = str(d.get(key) or "")
                        if "panasonic" in v.lower():
                            info["make"] = "Panasonic"
                for key in ("comment", "description", "encoded_application", "writing_application"):
                    if d.get(key):
                        extra_strings.append(str(d[key]))
            elif tt == "Video" and info["width"] is None:
                info["width"] = int(_f(d.get("width"), 0)) or None
                info["height"] = int(_f(d.get("height"), 0)) or None
                info["rotation"] = _f(d.get("rotation"), 0)
                info["fps"] = _f(d.get("frame_rate")) or _f(d.get("original_frame_rate"))
                info["codec"] = d.get("format") or d.get("commercial_name")
                info["codec_profile"] = d.get("format_profile") or ""
                info["bit_depth"] = int(_f(d.get("bit_depth"), 0)) or None
                info["chroma"] = d.get("chroma_subsampling")
                info["transfer"] = d.get("transfer_characteristics") or ""
                info["primaries"] = d.get("color_primaries") or ""
                info["matrix"] = d.get("matrix_coefficients") or ""
                if info["duration"] is None:
                    info["duration"] = _f(d.get("duration"))
                for key in ("hdr_format", "hdr_format_compatibility", "transfer_characteristics_original",
                            "format_settings", "colour_description_present"):
                    if d.get(key):
                        extra_strings.append(str(d[key]))
            elif tt == "Image" and info["width"] is None:
                info["width"] = int(_f(d.get("width"), 0)) or None
                info["height"] = int(_f(d.get("height"), 0)) or None
                info["codec"] = d.get("format")
            elif tt == "Audio":
                info["has_audio"] = True
                info["audio_channels"] = max(info["audio_channels"], int(_f(d.get("channel_s"), 0) or 0))
                if info["duration"] is None:
                    info["duration"] = _f(d.get("duration"))

    # Merge exiftool facts when available
    if exif:
        info["make"] = info["make"] or str(exif.get("Make") or "")
        info["model"] = info["model"] or str(exif.get("Model") or "")
        if not info["gps"]:
            lat, lon = exif.get("GPSLatitude"), exif.get("GPSLongitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon):
                info["gps"] = (round(lat, 6), round(lon, 6))
            elif exif.get("GPSCoordinates"):
                parts = str(exif["GPSCoordinates"]).replace(",", " ").split()
                if len(parts) >= 2:
                    try:
                        info["gps"] = (round(float(parts[0]), 6), round(float(parts[1]), 6))
                    except ValueError:
                        pass
        if info["media_type"] == "photo":
            info["width"] = info["width"] or exif.get("ImageWidth")
            info["height"] = info["height"] or exif.get("ImageHeight")
            # EXIF orientation 5-8 means the image is displayed rotated 90 degrees
            if exif.get("Orientation") in (5, 6, 7, 8):
                info["rotation"] = 90
        elif exif.get("Rotation") is not None and not info["rotation"]:
            info["rotation"] = _f(exif.get("Rotation"), 0)
        info["embedded_date"] = (
            exif.get("DateTimeOriginal") or exif.get("CreateDate") or info["embedded_date"]
        )
        info["apple_date"] = info["apple_date"] or exif.get("CreationDate")

    # MediaInfo leaves out the bit depth for ProRes (seen on iPhone Apple Log clips). The format
    # fixes it: ProRes 4444 and 4444 XQ are 12-bit, every other ProRes flavour is 10-bit.
    if info["bit_depth"] is None and "prores" in str(info["codec"] or "").lower():
        info["bit_depth"] = 12 if "4444" in str(info.get("codec_profile") or "") else 10

    # Duration from MediaInfo is in ms
    if info["duration"] is not None:
        info["duration"] = round(info["duration"] / 1000.0, 2)

    sidecar = logprofiles.sidecar_text(path) if info["media_type"] == "video" else ""
    if sidecar and not info["model"]:
        m = re.search(r'<Device[^>]*manufacturer="([^"]+)"[^>]*modelName="([^"]+)"', sidecar)
        if m:
            info["make"], info["model"] = m.group(1), m.group(2)

    created = resolve_capture_time(info["embedded_date"], st.st_mtime, info["apple_date"])
    info["created"] = created.strftime("%Y-%m-%dT%H:%M:%S")

    info["camera"] = friendly_camera(info["make"], info["model"], path.name, str(path.parent))
    mt = info["media_type"]
    if mt == "video":
        info["orientation"] = orientation_for(info["width"], info["height"], info["rotation"])
        info["resolution"] = resolution_label(info["width"], info["height"])
        info["fps_label"] = fps_label(info["fps"])
        # Everything the profile check looks at, kept (trimmed) in the analysis cache, so a
        # future change to the rules in logprofiles.py can re-check clips without re-reading them.
        evidence = logprofiles.make_evidence(
            brand=f"{info['make']} {info['model']} {info['camera']}",
            bit_depth=info["bit_depth"],
            transfer=info["transfer"],
            primaries=info["primaries"],
            matrix=info["matrix"],
            text=logprofiles.metadata_text(exif.get("_full"), extra_strings),
            sidecar=sidecar,
            tags=exif.get("_full"),
        )
        info["profile"], info["profile_source"] = logprofiles.detect_from_evidence(evidence)
        info["profile_evidence"] = evidence
        info["profile_rules"] = logprofiles.RULES_VERSION
    elif mt == "photo":
        info["orientation"] = orientation_for(info["width"], info["height"], info["rotation"])
        info["resolution"] = photo_resolution_label(info["width"], info["height"])
        info["fps_label"] = None
        info["profile_source"] = None
        info["profile"] = "RAW" if info["ext"] in ("dng", "rw2", "arw", "cr2", "cr3", "nef", "raf", "orf") else info["ext"].upper()
    else:
        info["orientation"] = None
        info["resolution"] = None
        info["fps_label"] = None
        info["profile"] = None
        info["profile_source"] = None
    return info
