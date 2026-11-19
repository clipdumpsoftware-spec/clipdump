"""Working out a clip's colour profile (log curve / HDR / standard).

Cameras record this in very different places, so Clipdump checks, in order:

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

# ---------------------------------------------------------------------- the profile list
# Every profile Clipdump knows, in ONE list. To add a new one, add a line here (and, if the
# camera's brand should guess it for untagged clips, a line in BRAND_LOG below). Nothing else.
#
#   (name shown in the app, group in the pickers, regex that finds it in metadata text or None)
#
# The regexes are case-insensitive and tried top to bottom, so a SPECIFIC name must come before
# the GENERAL one it starts with ("D-Log 2" before "D-Log", "Apple Log 2" before "Apple Log").
# _L   = must not be glued to a word before it (so "analog" isn't "N-Log").
# _END = must not run on into a letter or digit ("D-Logger"), and must not be followed by a
#        version number we don't know ("D-Log 20", "Apple Log 3"): those fall through to
#        "Log (other)" rather than being filed under the wrong curve. A number that's part of
#        a word, like "2160p" or "24fps", isn't a version, so "D-Log 2160p" is still D-Log.
_L = r"(?<![a-z0-9])"
_END = r"(?![a-z0-9])(?![-_ ]\d+(?![a-z0-9]))"
_V2 = r"[-_ ]?2(?![a-z0-9])"   # "2", " 2", "-2" or "_2" as a version number, but not "20" or "2160p"

PROFILES: list[tuple[str, str, str | None]] = [
    ("V-Log", "Log", _L + r"v[-_ ]log" + _END),
    ("V-Log L", "Log", _L + r"v[-_ ]log[-_ ]?l(?![a-z])"),
    ("S-Log3", "Log", _L + r"s[-_ ]?log ?3"),
    ("S-Log2", "Log", _L + r"s[-_ ]?log ?2"),
    ("C-Log3", "Log", _L + r"c(?:anon)?[-_ ]?log ?3"),
    ("C-Log2", "Log", _L + r"c(?:anon)?[-_ ]?log ?2"),
    ("C-Log", "Log", _L + r"(?:canon[-_ ]?log|c-log)" + _END),
    ("F-Log2", "Log", _L + r"f[-_ ]?log ?2(?![-_ ]?c(?![a-z]))"),
    ("F-Log2 C", "Log", _L + r"f[-_ ]?log ?2[-_ ]?c(?![a-z])"),
    ("F-Log", "Log", _L + r"f[-_ ]?log" + _END),
    ("N-Log", "Log", _L + r"n[-_ ]?log" + _END),
    # DJI. "D-Log 2" (with D-Gamut 2) is new on the Osmo Pocket 4P.
    ("D-Log 2", "Log", _L + r"d[-_ ]?log" + _V2),
    ("D-Log M", "Log", _L + r"d[-_ ]?log[-_ ]?m(?![a-z])"),
    ("D-Log", "Log", _L + r"d[-_ ]?log" + _END),
    # Apple. Besides the names, Apple's own identifiers (from the macOS 26 SDK, CoreVideo's
    # kCVImageBufferLogTransferFunction_AppleLog / _AppleLog2) are matched:
    #   Apple Log   = "com.apple.rec2020.apple-log"
    #   Apple Log 2 = "com.apple.apple-wide-gamut.apple-log"   (note: no "2" in it)
    ("Apple Log 2", "Log", _L + r"(?:apple[-_ ]?log" + _V2 + r"|apple-wide-gamut\.apple-log)"),
    ("Apple Log", "Log", _L + r"(?:rec2020\.)?apple[-_ ]?log" + _END),
    ("GP-Log", "Log", None),           # GoPro just says "Log": see find_named()
    ("I-Log", "Log", _L + r"i[-_ ]?log" + _END),
    ("L-Log", "Log", _L + r"l[-_ ]?log" + _END),
    ("LogC4", "Log", _L + r"log[-_ ]?c ?4"),
    ("LogC3", "Log", _L + r"log[-_ ]?c(?: ?3)?(?![a-z0-9])"),
    ("Log3G10", "Log", r"log3g10"),
    ("ZLog2", "Log", _L + r"z[-_ ]?log ?2?"),
    ("BMD Film", "Log", r"blackmagic design film|bmd[-_ ]?film|film gen ?5"),
    ("Samsung Log", "Log", r"samsung[-_ ]?log"),
    ("Log (other)", "Log", None),      # a log curve Clipdump doesn't know by name
    ("HLG", "HDR", _L + r"(?:hlg|hybrid[-_ ]log|arib[-_ ]std[-_ ]b67)"),
    ("HDR (PQ)", "HDR", r"st ?2084|smpte ?2084|(?<![a-z])pq(?![a-z])|hdr10|perceptual quanti"),
    ("Rec.709", "Standard", None),
]

# The order the regexes are tried in. The UI order above keeps families together; for matching,
# the patterns that end in a letter or number ("V-Log L", "F-Log2 C") must be tried before the
# shorter names they start with, so those two are moved up front.
_MATCH_FIRST = ("V-Log L", "F-Log2 C")
PATTERNS: list[tuple[str, str]] = (
    [(n, rx) for n, _g, rx in PROFILES if rx and n in _MATCH_FIRST]
    + [(n, rx) for n, _g, rx in PROFILES if rx and n not in _MATCH_FIRST]
)
_COMPILED = [(name, re.compile(rx, re.I)) for name, rx in PATTERNS]

# The same profiles grouped for the UI pickers (inspector, the selection bar's menu, the filter).
GROUPS: dict[str, list[str]] = {}
for _name, _group, _rx in PROFILES:
    GROUPS.setdefault(_group, []).append(_name)
KNOWN = {name for name, _g, _rx in PROFILES}

# Something that is clearly a log curve but not one we know by name, e.g. "Something-Log 3",
# "X-Log", "Apple Log 3", "D-Log 20". Only used for 10-bit clips (8-bit clips aren't log).
_UNKNOWN_LOG = re.compile(_L + r"[a-z]{1,12}(?:-log(?![a-z])|[-_ ]log[-_ ]?\d+(?![a-z0-9]))", re.I)


def clean_profile_name(name: str) -> str | None:
    """Tidy a profile name someone typed (for "Other…" in the profile pickers). Returns None if
    nothing usable is left.

    The name ends up in folder names (which go through organiser.safe_name() as well), in the
    CSVs and in Resolve keywords, so: no control characters, none of / \\ : * ? " < > | , ;
    (a comma would split a Resolve keyword in two), no leading = + - @ (a spreadsheet would treat
    the cell as a formula), single spaces, and at most 40 characters.
    """
    if not isinstance(name, str):
        return None
    name = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|,;]", " ", name)
    name = re.sub(r"\s+", " ", name).strip().lstrip("=+-@ \t").strip()
    name = name[:40].strip()
    return name or None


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


def apple_log2_by_tags(brand: str, transfer: str, primaries: str, matrix: str) -> bool:
    """Apple Log 2 by its colour tags alone.

    Apple's CoreVideo header (macOS 26 SDK, kCVImageBufferLogTransferFunction_AppleLog2) says
    Apple Log 2 is written with the colour primaries and transfer function "undefined or absent"
    and the matrix set to BT.2020, because Apple Wide Gamut has no standard code. A normal iPhone
    video always tags its primaries and transfer, so on an Apple clip that exact combination
    points to Apple Log 2.
    Not yet checked against a real iPhone 17 Pro clip: see CLAUDE.md, open items.
    """
    b = brand.lower()
    if not ("apple" in b or "iphone" in b):
        return False
    unset = ("", "unspecified", "undefined", "unknown", "2")
    return (transfer or "").strip().lower() in unset and (primaries or "").strip().lower() in unset \
        and "2020" in (matrix or "")


def detect(*, brand: str, bit_depth: int | None, transfer: str, primaries: str, text: str,
           sidecar: str = "", tags: dict | None = None, matrix: str = "") -> tuple[str, str]:
    """Return (profile, source) where source is 'metadata' | 'sidecar' | 'colour tags' | 'guess'.

    `tags` is the full ExifTool tag dict, used to read camera-specific fields directly.
    `matrix` is MediaInfo's matrix coefficients (e.g. "BT.2020 non-constant").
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

    ten_bit = (bit_depth or 8) >= 10
    if ten_bit and apple_log2_by_tags(brand, transfer, primaries, matrix):
        return "Apple Log 2", "colour tags"

    t = (transfer or "").lower()
    if "hlg" in t or "b67" in t:
        return "HLG", "colour tags"
    if "2084" in t or t.strip() == "pq":
        return "HDR (PQ)", "colour tags"

    # A log curve we don't know by name ("Something-Log 3"): say so rather than pick a family.
    if ten_bit:
        if _UNKNOWN_LOG.search(text or ""):
            return "Log (other)", "metadata"
        if _UNKNOWN_LOG.search(sidecar or ""):
            return "Log (other)", "sidecar"

    tagged_sdr = any(x in t for x in ("709", "601", "srgb", "bt.1886", "2020-10", "2020-12"))
    if tagged_sdr and is_panasonic(brand) and ten_bit:
        # LUMIX writes "BT.709" into V-Log clips too, so for 10-bit LUMIX footage
        # with no maker note the tag tells us nothing. Guess, and say so.
        tagged_sdr = False
    if ten_bit and not tagged_sdr:
        return brand_log(brand), "guess"
    return "Rec.709", "colour tags" if tagged_sdr else "guess"


# ---------------------------------------------------------------------- re-checking cached clips
# Bump this whenever the rules above change (new patterns, new tag rules, new brand guesses).
# On the next scan, cached clips whose "profile_rules" differ are re-checked from their saved
# "profile_evidence" in a few milliseconds, without touching the file. Clips scanned before the
# evidence was saved (rules version 1) have their metadata re-read once instead (ExifTool and
# MediaInfo only: speech, thumbnails and content tags are kept).
#   1 = before D-Log 2 / Apple Log 2 (Nov 2026)
#   2 = D-Log 2, Apple Log 2, Apple's log identifiers, unknown logs as "Log (other)"
RULES_VERSION = 2

# Lines worth keeping as evidence: anything that might name a curve, gamut, style or HDR format.
_EVIDENCE_LINE = re.compile(r"log|gamma|gamut|colou?r|hdr|profile|style|709|2020|2084|hlg|b67|pq|film|flat", re.I)
_EVIDENCE_TAGS = ("PhotoStyle", "HybridLogGamma")  # LUMIX maker-note fields lumix_tagged() reads


def _keep_lines(text: str, limit: int = 4000) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if _EVIDENCE_LINE.search(ln)]
    return "\n".join(dict.fromkeys(ln for ln in lines if ln))[:limit]  # no repeats, at most 4 KB


def make_evidence(*, brand: str, bit_depth: int | None, transfer: str, primaries: str, matrix: str,
                  text: str, sidecar: str, tags: dict | None) -> dict:
    """The facts detect() needs, trimmed to the parts that can matter (a few hundred bytes)."""
    small_tags = {k: tags[k] for k in _EVIDENCE_TAGS if tags and k in tags}
    for key, value in (tags or {}).items():  # LUMIX clip XML: keep only its CaptureGamma line
        if "MetadataXml" in key and isinstance(value, str):
            m = re.search(r"<CaptureGamma>[^<]*</CaptureGamma>", value)
            if m:
                small_tags["MetadataXml"] = m.group(0)
    return {"brand": brand, "bit_depth": bit_depth, "transfer": transfer or "", "primaries": primaries or "",
            "matrix": matrix or "", "text": _keep_lines(text), "sidecar": _keep_lines(sidecar), "tags": small_tags}


def detect_from_evidence(ev: dict) -> tuple[str, str]:
    return detect(brand=ev.get("brand", ""), bit_depth=ev.get("bit_depth"), transfer=ev.get("transfer", ""),
                  primaries=ev.get("primaries", ""), matrix=ev.get("matrix", ""), text=ev.get("text", ""),
                  sidecar=ev.get("sidecar", ""), tags=ev.get("tags") or None)
