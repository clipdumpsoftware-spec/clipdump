"""Make every ClipSort logo and icon from the one master drawing, assets/logo.svg.

    .venv/bin/python scripts/make_icons.py

It writes three things:
  1. assets/icon.png    1024x1024 macOS app icon (a dark rounded tile with the mark on it).
                        build_mac.sh turns this into the .icns, and app.py shows it in the Dock.
  2. ui/favicon.png     a small copy of the app icon for the browser tab (`app.py --browser`).
  3. ui/index.html      the sidebar logo: the same paths, pasted between the "logo:start" and
                        "logo:end" comments. Its colours come from CSS (theme tokens), so it
                        follows Daylight and Night.

Never edit those three by hand; edit assets/logo.svg and run this again.

The tile colours are read from the Night theme in ui/styles.css, so they can't drift from the app.
Drawing SVG uses macOS's own renderer (NSImage, through PyObjC, which pywebview already installs),
so there's nothing extra to install. macOS only.
"""

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import AppKit
import Foundation

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "logo.svg"
ICON = ROOT / "assets" / "icon.png"
FAVICON = ROOT / "ui" / "favicon.png"
INDEX = ROOT / "ui" / "index.html"
STYLES = ROOT / "ui" / "styles.css"

SVG_NS = "{http://www.w3.org/2000/svg}"

# Apple's app icon grid: on a 1024px canvas the tile is 824px square with 100px of empty
# space all round (macOS adds its own shadow in that space), and corners of about 185px.
CANVAS, TILE, RADIUS = 1024, 824, 185
MARK = 640  # the mark's 20-unit grid is drawn 640px wide, centred on the tile (32px per unit)


def read_master():
    """Pull the drawing out of logo.svg: the outline ("ink") and the blue part ("accent")."""
    root = ET.parse(LOGO).getroot()
    groups = {g.get("id"): g for g in root.iter(SVG_NS + "g")}
    for needed in ("ink", "accent"):
        if needed not in groups:
            sys.exit(f"logo.svg needs a <g id=\"{needed}\"> group")
    ink, accent = groups["ink"], groups["accent"]
    return {
        "ink_paths": [p.get("d") for p in ink.iter(SVG_NS + "path")],
        "stroke_width": ink.get("stroke-width"),
        "linecap": ink.get("stroke-linecap"),
        "linejoin": ink.get("stroke-linejoin"),
        "accent_paths": [p.get("d") for p in accent.iter(SVG_NS + "path")],
        "accent_transform": accent.get("transform", ""),
    }


def night_colour(name):
    """The value of a colour token (e.g. "--text") in the Night block at the top of styles.css."""
    css = STYLES.read_text()
    night = css.split(":root[data-theme=\"light\"]")[0]  # the Night block comes first
    found = re.search(rf"{name}:\s*(#[0-9a-fA-F]{{6}})", night)
    if not found:
        sys.exit(f"Couldn't find the colour {name} in styles.css")
    return found.group(1)


def mark_paths(m, ink, accent):
    """The mark's SVG shapes with real colours filled in (for the PNGs)."""
    lines = [f'<g fill="none" stroke="{ink}" stroke-width="{m["stroke_width"]}" '
             f'stroke-linecap="{m["linecap"]}" stroke-linejoin="{m["linejoin"]}">']
    lines += [f'<path d="{d}"/>' for d in m["ink_paths"]]
    lines += [f'</g><g fill="{accent}" transform="{m["accent_transform"]}">']
    lines += [f'<path d="{d}"/>' for d in m["accent_paths"]]
    lines += ["</g>"]
    return "".join(lines)


def tile_svg(m):
    """The full app icon: a flat dark tile, a hairline edge, and the mark in the middle."""
    tile_bg, edge = night_colour("--bg-2"), night_colour("--line-2")
    ink, accent = night_colour("--text"), night_colour("--accent-line")  # the brighter blue, as in the sidebar
    start = (CANVAS - TILE) / 2       # 100: where the tile begins
    offset = (CANVAS - MARK) / 2      # 192: where the mark's grid begins
    scale = MARK / 20                 # 32px per grid unit
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS}" height="{CANVAS}" viewBox="0 0 {CANVAS} {CANVAS}">'
        f'<rect x="{start}" y="{start}" width="{TILE}" height="{TILE}" rx="{RADIUS}" fill="{tile_bg}"/>'
        f'<rect x="{start + 2}" y="{start + 2}" width="{TILE - 4}" height="{TILE - 4}" rx="{RADIUS - 2}" '
        f'fill="none" stroke="{edge}" stroke-width="4"/>'
        f'<g transform="translate({offset} {offset}) scale({scale})">{mark_paths(m, ink, accent)}</g>'
        "</svg>"
    )


def sidebar_svg(m):
    """The sidebar copy: same shapes, but no colours. CSS colours it with theme tokens:
    .logo-ink uses the text colour (currentColor), .logo-accent uses var(--accent-line)."""
    ink = "".join(f'<path d="{d}"/>' for d in m["ink_paths"])
    accent = "".join(f'<path d="{d}"/>' for d in m["accent_paths"])
    return (
        '<svg class="logo-mark" viewBox="0 0 20 20">'
        f'<g class="logo-ink" stroke-width="{m["stroke_width"]}" stroke-linecap="{m["linecap"]}" '
        f'stroke-linejoin="{m["linejoin"]}">{ink}</g>'
        f'<g class="logo-accent" transform="{m["accent_transform"]}">{accent}</g>'
        "</svg>"
    )


def write_png(svg_text, size, out_path):
    """Draw SVG text into a size x size PNG with macOS's SVG renderer."""
    data = svg_text.encode()
    image = AppKit.NSImage.alloc().initWithData_(Foundation.NSData.dataWithBytes_length_(data, len(data)))
    if image is None:
        sys.exit("macOS couldn't read the SVG (NSImage needs macOS 10.15 or later)")
    bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
    bitmap.setSize_((size, size))  # 1 point = 1 pixel, so the PNG says 72 dpi
    AppKit.NSGraphicsContext.saveGraphicsState()
    context = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    AppKit.NSGraphicsContext.setCurrentContext_(context)
    context.setImageInterpolation_(AppKit.NSImageInterpolationHigh)
    image.drawInRect_(((0, 0), (size, size)))
    AppKit.NSGraphicsContext.restoreGraphicsState()
    png = bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None)
    if not png.writeToFile_atomically_(str(out_path), True):
        sys.exit(f"Couldn't write {out_path}")
    print(f"wrote {out_path.relative_to(ROOT)} ({size}x{size})")


def update_sidebar(m):
    """Swap the sidebar logo in index.html for a fresh copy of the master's paths."""
    html = INDEX.read_text()
    pattern = re.compile(r"(<!-- logo:start[^>]*-->\s*).*?(\s*<!-- logo:end -->)", re.S)
    if not pattern.search(html):
        sys.exit("index.html is missing the <!-- logo:start --> / <!-- logo:end --> markers")
    new_html = pattern.sub(lambda found: found.group(1) + sidebar_svg(m) + found.group(2), html, count=1)
    if new_html != html:
        INDEX.write_text(new_html)
        print("updated the sidebar logo in ui/index.html")
    else:
        print("sidebar logo in ui/index.html already up to date")


def main():
    master = read_master()
    tile = tile_svg(master)
    write_png(tile, 1024, ICON)
    write_png(tile, 64, FAVICON)
    update_sidebar(master)


if __name__ == "__main__":
    main()
