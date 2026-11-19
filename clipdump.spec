# PyInstaller recipe for clipdump.app. build_mac.sh runs this; you don't need to run it by hand.
#
# A .spec file is plain Python. PyInstaller reads it to learn:
#   - which script starts the app (app.py)
#   - which extra files to pack in (the interface, ExifTool, the licence files)
#   - what to write into the app's Info.plist (name, version, minimum macOS)

import sys
from pathlib import Path

ROOT = Path(SPECPATH)  # the clipdump project folder (SPECPATH is set by PyInstaller)
sys.path.insert(0, str(ROOT))
from clipsort import APP_NAME, __version__  # noqa: E402

MIN_MACOS = "12.0"  # the bundled ffmpeg needs macOS 12 or later

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "ui"), "ui"),
        (str(ROOT / "vendor" / "exiftool"), "vendor/exiftool"),
        (str(ROOT / "licences"), "licences"),
        (str(ROOT / "models"), "models"),  # the YuNet face detector for auto-tagging (about 230 KB)
    ],
    # Our own hooks (in build_hooks/) fix how webrtcvad and ffmpeg are packed.
    # pymediainfo's dylib and pywebview are handled by the hooks that come with PyInstaller.
    hookspath=[str(ROOT / "build_hooks")],
    # onnxruntime is only imported inside functions (so clipdump still starts without it), which
    # PyInstaller can't see by itself; its own hook adds the onnxruntime libraries.
    hiddenimports=["webrtcvad", "_webrtcvad", "onnxruntime", "numpy", "sentencepiece"],
    # pywebview has back-ends for Windows, Linux and Android that a Mac app never uses.
    excludes=["tkinter", "webview.platforms.android", "webview.platforms.gtk",
              "webview.platforms.qt", "webview.platforms.winforms", "webview.platforms.edgechromium",
              "webview.platforms.mshtml", "webview.platforms.cef",
              # onnxruntime's model-building tools: not needed to *run* a model, and they'd drag
              # in protobuf, sympy and more.
              "onnxruntime.quantization", "onnxruntime.transformers", "onnxruntime.tools",
              "onnxruntime.datasets", "onnxruntime.backend",
              # sentencepiece's training helpers need protobuf; clipdump only reads text with it.
              "sentencepiece.sentencepiece_model_pb2", "sentencepiece.sentencepiece_pb2"],
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,
    target_arch="arm64",  # Apple silicon only; see CLAUDE.md for an Intel build later
    codesign_identity=None,  # signing is done afterwards by sign_and_notarise.sh
)

coll = COLLECT(exe, a.binaries, a.datas, name=APP_NAME)

app = BUNDLE(
    coll,
    name=f"{APP_NAME}.app",
    icon=str(ROOT / "build" / f"{APP_NAME}.icns"),
    bundle_identifier=f"com.{APP_NAME}.app",
    version=__version__,
    info_plist={
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": MIN_MACOS,
        "LSApplicationCategoryType": "public.app-category.video",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": APP_NAME,
        # Shown in the macOS prompts the first time clipdump reads a card, drive or network share.
        "NSRemovableVolumesUsageDescription": f"So {APP_NAME} can read and sort the clips on your cards and drives.",
        "NSNetworkVolumesUsageDescription": f"So {APP_NAME} can read and sort the clips on network drives.",
        "NSDesktopFolderUsageDescription": f"So {APP_NAME} can read and organise footage you keep on your Desktop.",
        "NSDocumentsFolderUsageDescription": f"So {APP_NAME} can read and organise footage you keep in Documents.",
        "NSDownloadsFolderUsageDescription": f"So {APP_NAME} can read and organise footage you keep in Downloads.",
    },
)
