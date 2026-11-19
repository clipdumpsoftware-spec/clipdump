"""Clipdump launcher.

    python app.py            -> opens the native desktop window (pywebview)
    python app.py --browser  -> opens the same interface in your web browser (handy for development)
    python app.py --check    -> checks every bundled helper works, then quits (use it to test a built .app:
                                Clipdump.app/Contents/MacOS/Clipdump --check)
"""

import argparse
import subprocess
import sys
import threading
import webbrowser

from clipsort import APP_NAME
from clipsort.server import Api, make_server


def window_background(theme: str) -> str:
    """Match the native window to the theme so it doesn't flash while loading."""
    dark, light = "#1D1D1F", "#F5F5F7"  # --bg in the Night and Daylight blocks of ui/styles.css
    if theme == "dark":
        return dark
    if theme == "light":
        return light
    if sys.platform == "darwin":  # follow macOS appearance
        try:
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, timeout=3)
            return dark if "Dark" in out.stdout else light
        except Exception:
            return dark
    return dark


def running_from_source_on_mac() -> bool:
    """True for `python app.py` on a Mac. False inside the built Clipdump.app (its Info.plist and
    .icns already give it the right name and icon) and on other platforms."""
    return sys.platform == "darwin" and not getattr(sys, "frozen", False)


def set_mac_app_name():
    """Make the menu bar say "Clipdump" instead of "Python" when running from source.
    pywebview builds the app menu from the CFBundleName in this (in-memory) bundle info,
    so this must run before webview.start()."""
    if not running_from_source_on_mac():
        return
    try:
        from Foundation import NSBundle  # PyObjC: already installed with pywebview
        info = NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = APP_NAME
    except Exception as e:  # cosmetic only: never stop the app over it
        print(f"Couldn't set the app name: {e}")


def set_mac_dock_icon():
    """Show assets/icon.png in the Dock when running from source (otherwise it's Python's rocket).
    webview.start() runs this on a background thread once the app exists; AppKit must only be
    touched on the main thread, so callAfter hands the actual work over to it."""
    if not running_from_source_on_mac():
        return
    try:
        from pathlib import Path

        from AppKit import NSApplication, NSImage
        from PyObjCTools.AppHelper import callAfter

        icon_path = Path(__file__).resolve().parent / "assets" / "icon.png"
        if not icon_path.is_file():
            return

        def apply():
            try:
                image = NSImage.alloc().initWithContentsOfFile_(str(icon_path))
                if image is not None:
                    NSApplication.sharedApplication().setApplicationIconImage_(image)
            except Exception as e:
                print(f"Couldn't set the Dock icon: {e}")

        callAfter(apply)
    except Exception as e:  # cosmetic only: never stop the app over it
        print(f"Couldn't set the Dock icon: {e}")


class Bridge:
    """Functions the web page can call directly inside the native window (OS dialogs)."""

    def __init__(self):
        self.window = None

    def choose_folder(self, title: str = "Choose a folder"):
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if kind is None:
            kind = webview.FOLDER_DIALOG
        result = self.window.create_file_dialog(kind)
        if result:
            return result[0] if isinstance(result, (list, tuple)) else result
        return None

    def choose_save_file(self, filename: str = "preset.json"):
        """A Save dialog for exporting a preset. Returns the chosen path, or None."""
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or webview.SAVE_DIALOG
        result = self.window.create_file_dialog(kind, save_filename=filename, file_types=("Preset files (*.json)",))
        if result:
            return result[0] if isinstance(result, (list, tuple)) else result
        return None

    def choose_open_file(self):
        """An Open dialog for importing a preset (.json files only). Returns the path, or None."""
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        result = self.window.create_file_dialog(kind, allow_multiple=False, file_types=("Preset files (*.json)",))
        if result:
            return result[0] if isinstance(result, (list, tuple)) else result
        return None


def self_check() -> int:
    """Try each helper Clipdump depends on and print OK or FAILED for each. Returns 0 if all are OK."""
    import json

    from clipsort.paths import resource_path
    from clipsort.tools import exiftool_info, ffmpeg_exe, run

    def ffmpeg_ok():
        exe = ffmpeg_exe()
        return exe and run([exe, "-version"], timeout=20)[0] == 0, exe

    def mediainfo_ok():
        from pymediainfo import MediaInfo
        return MediaInfo.can_parse(), "libmediainfo"

    def exiftool_ok():
        info = exiftool_info()
        return info["available"] and info["bundled"], f"version {info['version']}, bundled={info['bundled']}"

    def vad_ok():
        import webrtcvad
        return webrtcvad.Vad(2).is_speech(b"\0" * 320, 16000) is False, f"webrtcvad {webrtcvad.__version__}"

    def autotag_ok():
        from clipsort import autotag
        if not autotag.available():
            return False, "onnxruntime, numpy or the face model is missing"
        import numpy as np
        faces = autotag.find_faces(np.zeros((360, 640, 3), np.uint8))  # a black frame: no faces
        return faces == [], "face detector loads and runs"

    def scenes_ok():
        import sentencepiece  # noqa: F401  (needed to read tag descriptions)
        from clipsort import scenes
        if not scenes.is_ready():
            return True, "sentencepiece present; model not downloaded (optional, Settings › Auto-tagging)"
        scenes.label_vectors()
        return True, "model downloaded and loads"

    def window_ok():
        import webview
        return bool(webview.create_window), "pywebview"

    def files_ok():
        licences = json.loads(resource_path("licences", "licences.json").read_text())
        missing = [x["file"] for x in licences if not resource_path("licences", x["file"]).is_file()]
        ui = resource_path("ui", "index.html").is_file()
        return ui and not missing, f"interface={ui}, {len(licences)} licences, missing={missing}"

    failures = 0
    for name, check in [("ffmpeg", ffmpeg_ok), ("MediaInfo", mediainfo_ok), ("ExifTool", exiftool_ok),
                        ("Speech detection", vad_ok), ("Auto-tagging", autotag_ok), ("Scene tagging", scenes_ok), ("Window", window_ok), ("Bundled files", files_ok)]:
        try:
            ok, detail = check()
        except Exception as e:  # report every problem, don't stop at the first
            ok, detail = False, repr(e)
        failures += not ok
        print(f"{'OK    ' if ok else 'FAILED'}  {name}: {detail}")
    return 1 if failures else 0


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--browser", action="store_true", help="open in a web browser instead of a native window")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--check", action="store_true", help="check the bundled helpers work, then quit")
    args = ap.parse_args()

    if args.check:
        sys.exit(self_check())

    api = Api()
    httpd, url = make_server(api, args.port)
    theme = api.settings.get("theme", "system")
    url += f"&theme={theme}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if args.browser:
        print(f"{APP_NAME} running at {url}\nPress Ctrl+C to quit.")
        webbrowser.open(url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        return

    try:
        import webview
    except ImportError:
        print("pywebview isn't installed - opening in your browser instead.")
        webbrowser.open(url)
        threading.Event().wait()
        return

    bridge = Bridge()
    window = webview.create_window(
        APP_NAME,
        url,
        js_api=bridge,
        width=1360,
        height=880,
        min_size=(1080, 700),
        background_color=window_background(theme),
        text_select=False,
    )
    bridge.window = window
    set_mac_app_name()
    webview.start(set_mac_dock_icon)  # runs set_mac_dock_icon once the native app exists
    httpd.shutdown()
    sys.exit(0)


if __name__ == "__main__":
    main()
