#!/bin/bash
# Builds a standalone ClipSort.app (and a .dmg) for Apple silicon Macs running macOS 12 or later.
# To sell it, run sign_and_notarise.sh afterwards so Gatekeeper lets buyers open it.
# Run on your Mac:   bash build_mac.sh
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || bash Setup.command
PY=.venv/bin/python

if command -v uv >/dev/null 2>&1; then uv pip install --python $PY pyinstaller; else $PY -m pip install pyinstaller; fi

# 1. App icon (.icns).
#    First redraw assets/icon.png (and the sidebar logo + favicon) from the master, assets/logo.svg,
#    so the app can never ship an icon that's out of date. Then shrink it to every size macOS
#    asks for (16, 32, 128, 256 and 512, each also at @2x) with macOS's built-in sips + iconutil.
$PY scripts/make_icons.py
[ -f assets/icon.png ] || { echo "ERROR: assets/icon.png is missing (scripts/make_icons.py should have made it)"; exit 1; }
ICONSET=build/ClipSort.iconset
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
iconutil -c icns "$ICONSET" -o build/ClipSort.icns
[ -s build/ClipSort.icns ] || { echo "ERROR: build/ClipSort.icns wasn't made"; exit 1; }

# 2. Bundle Python + libraries + ffmpeg + MediaInfo + ExifTool + the UI into one .app.
#    The recipe (files to include, Info.plist, minimum macOS) is in ClipSort.spec.
$PY -m PyInstaller --noconfirm --clean ClipSort.spec

# 3. A .dmg for sharing: the app plus a shortcut to Applications, so people can drag it across.
#    (This one is unsigned. sign_and_notarise.sh makes the signed .dmg you sell.)
rm -rf build/dmg dist/ClipSort.dmg
mkdir -p build/dmg
cp -R dist/ClipSort.app build/dmg/
ln -s /Applications build/dmg/Applications
hdiutil create -volname ClipSort -srcfolder build/dmg -ov -format UDZO dist/ClipSort.dmg >/dev/null

echo ""
echo "Built: dist/ClipSort.app  (drag it into /Applications)"
[ -f dist/ClipSort.dmg ] && echo "       dist/ClipSort.dmg  (for sharing)"
