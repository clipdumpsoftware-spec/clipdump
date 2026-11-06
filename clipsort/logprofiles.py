"""Working out a clip's colour profile (log curve / HDR / standard).

Cameras record this in very different places, so ClipSort checks, in order:

1. Metadata text: ExifTool maker notes plus MediaInfo fields, searched for any known log name.
2. Sidecar files: Sony's C0001M01.XML (CaptureGammaEquation), Canon XF .XML,
   DJI drone .SRT (color_md), and so on.
3. Standard colour tags: HLG / PQ transfer characteristics, BT.709.
4. A guess: footage that is 10-bit but carries no colour tag is usually log, so the
   camera brand's own log curve is assumed. These clips are marked "guessed" so you can
   check them.
"""

from __future__ import annotations

import re
from pathlib import Path

# Display name -> regex (case-insensitive). Order matters: specific before general.
_L = r"(?<![a-z0-9])"  # must not be glued to a preceding word (so "analog" != "n-log")
PATTERNS: list[tuple[str, str]] = [
    ("S-Log3", _L + r"s[-_ ]?log ?3"),
    ("S-Log2", _L + r"s[-_ ]?log ?2"),
    ("V-Log L", _L + r"v[-_ ]log[-_ ]?l(?![a-z])"),
    ("V-Log", _L + r"v[-_ ]log"),
    ("C-Log3", _L + r"c(?:anon)?[-_ ]?log ?3"),
    ("C-Log2", _L + r"c(?:anon)?[-_ ]?log ?2"),
    ("C-Log", _L + r"(?:canon[-_ ]?log|c-log)(?![0-9])"),
    ("F-Log2 C", _L + r"f[-_ ]?log ?2[-_ ]?c(?![a-z])"),
    ("F-Log2", _L + r"f[-_ ]?log ?2"),
    ("F-Log", _L + r"f[-_ ]?log"),
    ("N-Log", _L + r"n[-_ ]?log"),
    ("D-Log M", _L + r"d[-_ ]?log[-_ ]?m(?![a-z])"),
    ("D-Log", _L + r"d[-_ ]?log"),
    ("Apple Log", _L + r"apple[-_ ]?log"),
    ("I-Log", _L + r"i[-_ ]?log(?![a-z])"),
    ("L-Log", _L + r"l[-_ ]?log(?![a-z])"),
    ("LogC4", _L + r"log[-_ ]?c ?4"),
    ("LogC3", _L + r"log[-_ ]?c(?: ?3)?(?![a-z0-9])"),
    ("Log3G10", r"log3g10"),
    ("ZLog2", _L + r"z[-_ ]?log ?2?"),
    ("BMD Film", r"blackmagic design film|bmd[-_ ]?film|film gen ?5"),
    ("Samsung Log", r"samsung[-_ ]?log"),
    ("HLG", _L + r"(?:hlg|hybrid[-_ ]log|arib[-_ ]std[-_ ]b67)"),
    ("HDR (PQ)", r"st ?2084|smpte ?2084|(?<![a-z])pq(?![a-z])|hdr10|perceptual quanti"),
]
_COMPILED = [(name, re.compile(rx, re.I)) for name, rx in PATTERNS]

# Every profile ClipSort knows, grouped for the UI pickers.
GROUPS = {
    "Log": ["V-Log", "V-Log L", "S-Log3", "S-Log2", "C-Log3", "C-Log2", "C-Log", "F-Log2", "F-Log2 C", "F-Log",
            "N-Log", "D-Log M", "D-Log", "Apple Log", "GP-Log", "I-Log", "L-Log", "LogC4", "LogC3", "Log3G10",
            "ZLog2", "BMD Film", "Samsung Log", "Log (other)"],
    "HDR": ["HLG", "HDR (PQ)"],
    "Standard": ["Rec.709"],
}

# The log curve each brand records by default, used only when a 10-bit clip is untagged.
BRAND_LOG = [
    (("panasonic", "lumix"), "V-Log"),
    (("sony",), "S-Log3"),
    (("canon",), "C-Log3"),
    (("fujifilm", "fuji"), "F-Log2"),
    (("nikon",), "N-Log"),
    (("dji",), "D-Log M"),
    (("apple", "iphone"), "Apple Log"),
    (("gopro",), "GP-Log"),
    (("insta360", "arashi"), "I-Log"),
    (("leica",), "L-Log"),
    (("blackmagic",), "BMD Film"),
    (("samsung", "galaxy"), "Samsung Log"),
    (("z cam", "zcam"), "ZLog2"),
    (("arri",), "LogC4"),
    (("red digital", "red "), "Log3G10"),
]

_IGNORE_KEYS = {"SourceFile", "FileName", "Directory", "FilePath", "FileAccessDate", "FileModifyDate",
                "FileInodeChangeDate", "FilePermissions", "FileType", "MIMEType", "ExifToolVersion"}

_SIDECAR_SUFFIXES = ("M01.XML", "M01.xml", ".XML", ".xml", ".SRT", ".srt")


def sidecar_files(path: Path) -> list[Path]:
    seen, out = set(), []
    for suf in _SIDECAR_SUFFIXES:
        p = path.with_name(path.stem + suf)
        if p.is_file() and p.name.lower() not in seen:
            seen.add(p.name.lower())
            out.append(p)
    return out


def sidecar_text(path: Path, limit: int = 256 * 1024) -> str:
    """Text of any sidecar file the camera wrote next to the clip."""
    out = []
    for suf in _SIDECAR_SUFFIXES:
        p = path.with_name(path.stem + suf)
        if p.is_file():
            try:
                with open(p, "rb") as f:
                    out.append(f.read(limit).decode("utf-8", "ignore"))
            except OSError:
                pass
    return "\n".join(out)


def metadata_text(exif_full: dict | None, extra: list[str]) -> str:
    parts = list(extra)
    for k, v in (exif_full or {}).items():
        if k in _IGNORE_KEYS or k.endswith("Date"):
            continue
        if isinstance(v, str) and len(v) < 400:
            parts.append(v)  # values only, so tag *names* can't trigger a match
    return "\n".join(parts)


def find_named(text: str, brand: str = "") -> str | None:
    if not text:
        return None
    for name, rx in _COMPILED:
        if rx.search(text):
            return name
    b = brand.lower()
    if ("panasonic" in b or "lumix" in b) and re.search(r"(?<![a-z])vlog", text, re.I):
        return "V-Log"
    # Brands that just call it "Log"
    if "gopro" in b and re.search(r"(?<![a-z])(log|flat)(?![a-z])", text, re.I):
        return "GP-Log"
    if ("samsung" in b or "galaxy" in b) and re.search(r"(?<![a-z])log(?![a-z])", text, re.I):
        return "Samsung Log"
    return None


# LUMIX "Photo Style" names (as ExifTool prints them) that are *not* log curves.
LUMIX_STANDARD_STYLES = {"auto", "standard", "standard or custom", "vivid", "natural", "monochrome", "scenery",
                         "portrait", "cinelike d", "cinelike d2", "cinelike v", "cinelike v2", "like709",
                         "l. monochrome", "l. monochrome d", "l. classic neo", "flat", "leica monochrome"}


def lumix_tagged(tags: dict | None) -> str | None:
    """Read the colour profile from the two places LUMIX cameras record it in a .MOV.

    Checked on real S1IIE footage (Nov 2026):
      - Panasonic clip XML:  <CaptureGamma>V-Log</CaptureGamma>   (most direct)
      - Maker note:          PhotoStyle = V-Log, HybridLogGamma = Off
    The QuickTime colour tags on the same clips say BT.709 even in V-Log, so those can't be trusted.
    Returns None when neither field is present, so the other checks can carry on.
    """
    if not tags:
        return None

    # 1. The clip XML. ExifTool stores it under a name like "PanasonicSemi-ProMetadataXml".
    for key, value in tags.items():
        if "MetadataXml" in key and isinstance(value, str):
            m = re.search(r"<CaptureGamma>\s*([^<]+?)\s*</CaptureGamma>", value)
            if m:
                gamma = m.group(1)
                named = find_named(gamma, "panasonic")
                if named:
                    return named
                if gamma.lower() in LUMIX_STANDARD_STYLES or "709" in gamma:
                    return "Rec.709"

    # 2. The maker note.
    if str(tags.get("HybridLogGamma", "")).lower() == "on":
        return "HLG"
    style = str(tags.get("PhotoStyle", "")).strip()
    if style:
        named = find_named(style, "panasonic")
        if named:
            return named
        if style.lower() in LUMIX_STANDARD_STYLES:
            return "Rec.709"
    return None  # e.g. "Unknown (19)" from a newer camera: don't pretend we know


def is_panasonic(brand: str) -> bool:
    b = brand.lower()
    return "panasonic" in b or "lumix" in b


def brand_log(brand: str) -> str:
    b = brand.lower()
    for keys, name in BRAND_LOG:
        if any(k in b for k in keys):
            return name
    return "Log (other)"


def detect(*, brand: str, bit_depth: int | None, transfer: str, primaries: str, text: str,
           sidecar: str = "", tags: dict | None = None) -> tuple[str, str]:
    """Return (profile, source) where source is 'metadata' | 'sidecar' | 'colour tags' | 'guess'.

    `tags` is the full ExifTool tag dict, used to read camera-specific fields directly.
    """
    if is_panasonic(brand):
        named = lumix_tagged(tags)
        if named:
            return named, "metadata"

    named = find_named(text, brand)
    if named:
        return named, "metadata"
    named = find_named(sidecar, brand)
    if named:
        return named, "sidecar"

    t = (transfer or "").lower()
    if "hlg" in t or "b67" in t:
        return "HLG", "colour tags"
    if "2084" in t or t.strip() == "pq":
        return "HDR (PQ)", "colour tags"
    tagged_sdr = any(x in t for x in ("709", "601", "srgb", "bt.1886", "2020-10", "2020-12"))
    if tagged_sdr and is_panasonic(brand) and (bit_depth or 8) >= 10:
        # LUMIX writes "BT.709" into V-Log clips too, so for 10-bit LUMIX footage
        # with no maker note the tag tells us nothing. Guess, and say so.
        tagged_sdr = False
    if (bit_depth or 8) >= 10 and not tagged_sdr:
        return brand_log(brand), "guess"
    return "Rec.709", "colour tags" if tagged_sdr else "guess"
