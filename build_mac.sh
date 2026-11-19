#!/bin/bash
# Builds a standalone Clipdump.app (and a .dmg) for Apple silicon Macs running macOS 12 or later.
# To sell it, run sign_and_notarise.sh afterwards so Gatekeeper lets buyers open it.
# Run on your Mac:   bash build_mac.sh
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || bash Setup.command
PY=.venv/bin/python

if command -v uv >/dev/null 2>&1; then uv pip install --python $PY pyinstaller; else $PY -m pip install pyinstaller; fi

# 1. App icon (.icns).
#    First copy the brand icon to assets/icon.png (and make the favicon and sidebar mark) from the files in assets/,
#    so the app can never ship an icon that's out of date. Then shrink it to every size macOS
#    asks for (16, 32, 128, 256 and 512, each also at @2x) with macOS's built-in sips + iconutil.
$PY scripts/make_icons.py
[ -f assets/icon.png ] || { echo "ERROR: assets/icon.png is missing (scripts/make_icons.py should have made it)"; exit 1; }
ICONSET=build/Clipdump.iconset
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
# Stop now if any size didn't come out, rather than building an app with a missing icon size.
for s in 16 32 128 256 512; do
  for f in "icon_${s}x${s}.png" "icon_${s}x${s}@2x.png"; do
    [ -s "$ICONSET/$f" ] || { echo "ERROR: icon size $f wasn't made"; exit 1; }
  done
done
iconutil -c icns "$ICONSET" -o build/Clipdump.icns
[ -s build/Clipdump.icns ] || { echo "ERROR: build/Clipdump.icns wasn't made"; exit 1; }

# 2. Bundle Python + libraries + ffmpeg + MediaInfo + ExifTool + the UI into one .app.
#    The recipe (files to include, Info.plist, minimum macOS) is in Clipdump.spec.
$PY -m PyInstaller --noconfirm --clean Clipdump.spec

# 3. A .dmg for sharing: the app plus a shortcut to Applications, so people can drag it across.
#    (This one is unsigned. sign_and_notarise.sh makes the signed .dmg you sell.)
rm -rf build/dmg dist/Clipdump.dmg
mkdir -p build/dmg
cp -R dist/Clipdump.app build/dmg/
ln -s /Applications build/dmg/Applications
hdiutil create -volname Clipdump -srcfolder build/dmg -ov -format UDZO dist/Clipdump.dmg >/dev/null

echo ""
echo "Built: dist/Clipdump.app  (drag it into /Applications)"
[ -f dist/Clipdump.dmg ] && echo "       dist/Clipdump.dmg  (for sharing)"
