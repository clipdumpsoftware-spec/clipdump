"""Put the clipdump brand files where the app and the build expect them.

    .venv/bin/python scripts/make_icons.py

The brand artwork lives in assets/ and is never redrawn here:
  assets/clipdump-icon-1024.png   the app icon (1024x1024, transparent corners)
  assets/clipdump-mark.svg        the one-colour mark (four stacked clips)

From them this script writes three things:
  1. assets/icon.png    an exact copy of clipdump-icon-1024.png. build_mac.sh turns it into the
                        .icns, and app.py shows it in the Dock when running from source.
  2. ui/favicon.png     a 64px copy of the icon for the browser tab (`app.py --browser`).
  3. ui/index.html      the sidebar mark: the mark's shapes pasted between the "logo:start" and
                        "logo:end" comments, with its colours removed so CSS colours it with
                        theme tokens (see .logo in ui/styles.css).

Never edit those three by hand; replace the brand files and run this again. build_mac.sh runs it
before every build, so the app can't ship an out-of-date icon. macOS only (it uses sips).
"""

import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRAND_ICON = ROOT / "assets" / "clipdump-icon-1024.png"
BRAND_MARK = ROOT / "assets" / "clipdump-mark.svg"
ICON = ROOT / "assets" / "icon.png"
FAVICON = ROOT / "ui" / "favicon.png"
INDEX = ROOT / "ui" / "index.html"

SVG_NS = "{http://www.w3.org/2000/svg}"
SHAPES = ("rect", "path", "circle", "ellipse", "polygon")
KEEP = ("x", "y", "width", "height", "rx", "ry", "d", "cx", "cy", "r", "points", "transform")


def copy_icon():
    """assets/icon.png = the brand icon, byte for byte."""
    if ICON.exists() and ICON.read_bytes() == BRAND_ICON.read_bytes():
        print("assets/icon.png already matches the brand icon")
        return
    shutil.copyfile(BRAND_ICON, ICON)
    print("copied the brand icon to assets/icon.png")


def make_favicon():
    """A 64px copy for the browser tab, shrunk with macOS's built-in sips."""
    subprocess.run(["sips", "-z", "64", "64", str(BRAND_ICON), "--out", str(FAVICON)],
                   check=True, stdout=subprocess.DEVNULL)
    print("wrote ui/favicon.png (64x64)")


def sidebar_svg():
    """The mark's shapes with no colours of their own (CSS fills them) and nothing else:
    no metadata, no width or height, so it scales to the box it sits in."""
    root = ET.parse(BRAND_MARK).getroot()
    view_box = root.get("viewBox")
    if not view_box:
        sys.exit("clipdump-mark.svg needs a viewBox")
    shapes = []
    for el in root.iter():
        tag = el.tag.replace(SVG_NS, "")
        if tag not in SHAPES:
            continue
        attrs = "".join(f' {k}="{el.get(k)}"' for k in KEEP if el.get(k) is not None)
        shapes.append(f"<{tag}{attrs}/>")
    if not shapes:
        sys.exit("clipdump-mark.svg has no shapes in it")
    return f'<svg class="logo-mark" viewBox="{view_box}">{"".join(shapes)}</svg>'


def update_sidebar():
    """Swap the sidebar mark in index.html for a fresh copy of the brand mark's shapes."""
    html = INDEX.read_text()
    pattern = re.compile(r"(<!-- logo:start)[^>]*(-->\s*).*?(\s*<!-- logo:end -->)", re.S)
    if not pattern.search(html):
        sys.exit("index.html is missing the <!-- logo:start --> / <!-- logo:end --> markers")
    note = " (made by scripts/make_icons.py from assets/clipdump-mark.svg; don't edit by hand) "
    new_html = pattern.sub(lambda f: f.group(1) + note + f.group(2) + sidebar_svg() + f.group(3), html, count=1)
    if new_html != html:
        INDEX.write_text(new_html)
        print("updated the sidebar mark in ui/index.html")
    else:
        print("sidebar mark in ui/index.html already up to date")


def main():
    for f in (BRAND_ICON, BRAND_MARK):
        if not f.is_file():
            sys.exit(f"Missing brand file: {f.relative_to(ROOT)}")
    copy_icon()
    make_favicon()
    update_sidebar()


if __name__ == "__main__":
    main()
