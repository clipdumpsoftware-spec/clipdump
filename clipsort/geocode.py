"""Turn GPS coordinates into a place name.

Two sources:
- Offline (always available): ExifTool's built-in database of cities and towns with
  2,000+ people. Nothing leaves your Mac. Gives names like "Camden Town" or "London".
- Online (optional, Settings): OpenStreetMap's Nominatim, which can name the neighbourhood
  (e.g. "South Bank, London"). At most one request per shoot, cached on disk.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request

from . import APP_NAME, __version__
from .paths import app_support_dir, resource_path
from .tools import exiftool_cmd, run

_lock = threading.Lock()
_last_call = 0.0
_CACHE_FILE = app_support_dir() / "geocode_cache.json"


def _load_cache() -> dict:
    try:
        return json.loads(_CACHE_FILE.read_text())
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        _CACHE_FILE.write_text(json.dumps(cache))
    except OSError:
        pass


def offline_place(lat: float, lon: float) -> str | None:
    cmd = exiftool_cmd()
    if not cmd:
        return None
    # ExifTool needs *a* file argument; its own README is a harmless one.
    dummy = resource_path("vendor", "exiftool", "README-ExifTool.txt")
    if not dummy.is_file():
        dummy = resource_path("README.md")
    code, out = run(cmd + ["-j", "-q", "-q", "-api", f"geolocation={lat},{lon}",
                           "-GeolocationCity", "-GeolocationSubregion", "-GeolocationCountry", str(dummy)], timeout=30)
    try:
        d = json.loads(out)[0]
    except Exception:
        return None
    city = d.get("GeolocationCity")
    sub = d.get("GeolocationSubregion") or ""
    if city and sub.startswith("Greater ") and sub[8:] != city:  # "Camden Town, London"
        return f"{city}, {sub[8:]}"
    return city or d.get("GeolocationCountry")


def online_place(lat: float, lon: float, timeout: float = 6.0) -> str | None:
    global _last_call
    # Nominatim policy: max 1 request/second, identify the app
    wait = 1.1 - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()
    q = urllib.parse.urlencode({"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 16, "addressdetails": 1})
    req = urllib.request.Request(
        f"https://nominatim.openstreetmap.org/reverse?{q}",
        headers={"User-Agent": f"{APP_NAME}/{__version__} (footage organiser desktop app)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except Exception:
        return None
    addr = data.get("address", {}) if isinstance(data, dict) else {}
    local = next(
        (addr[k] for k in ("neighbourhood", "suburb", "quarter", "village", "town", "city_district") if addr.get(k)),
        None,
    )
    city = addr.get("city") or addr.get("town") or addr.get("county")
    if local and city and local != city:
        return f"{local}, {city}"
    return local or city or addr.get("country")


def place_name(lat: float, lon: float, online: bool = True) -> str | None:
    key = f"{lat:.3f},{lon:.3f}|{'on' if online else 'off'}"
    with _lock:
        cache = _load_cache()
        if key in cache:
            return cache[key]
        name = online_place(lat, lon) if online else None
        name = name or offline_place(lat, lon)
        if name:
            cache[key] = name
            _save_cache(cache)
        return name
