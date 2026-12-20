# Contributing to clipdump

Thanks for helping. clipdump is a Mac app: a Python engine (`clipsort/`) behind a plain HTML/CSS/JavaScript interface (`ui/`), shown in a native window by pywebview. There is no JavaScript framework.

## Run it from source

1. Run `bash Setup.command` once. It makes a private Python environment (with `uv` if you have it).
2. Start it with `.venv/bin/python app.py`, or `.venv/bin/python app.py --browser` to open the same interface in a browser, which is easier to debug.

## Build the app

```bash
bash build_mac.sh
dist/clipdump.app/Contents/MacOS/clipdump --check
```

This makes `dist/clipdump.app` and `dist/clipdump.dmg` for Apple silicon, with Python, ffmpeg, MediaInfo and ExifTool inside. `--check` confirms each bundled tool works. `sign_and_notarise.sh` signs and notarises a build with an Apple Developer ID; `--test` signs ad hoc to check the hardened runtime without one.

## Tests

The tests are in `tests/`, each runnable on its own, for example `.venv/bin/python tests/naming_test.py`. They use synthetic clips and a throwaway home folder, so they never touch real footage. `offload_test.py` makes disk images and needs about 4 GB free.

## Where to change things

**Where to change things**

| I want to… | Edit |
|---|---|
| Tune A-Roll sensitivity | `A_ROLL_RATIO` / `A_ROLL_MIN_SECONDS` in `clipsort/speech.py` |
| Change the misfire length | `MISFIRE_SECONDS` in `clipsort/scanner.py` |
| Add a folder level / category | `LEVELS` + `level_value()` in `clipsort/organiser.py`, plus a facet in `ui/app.js` (`FACETS`) |
| Change the built-in presets | `BUILTINS` in `clipsort/presets.py` (what a preset stores is `BASE`) |
| Add or tweak a log profile | one line in `PROFILES` (and `BRAND_LOG` for a brand guess) in `clipsort/logprofiles.py`, then bump `RULES_VERSION` so cached clips are re-checked |
| Change the Daylight / Night palettes | the two `:root[data-theme=…]` blocks at the top of `ui/styles.css` |
| Tune people tags | the constants at the top of `clipsort/autotag.py`, rules in `suggest_tag()` |
| Add, remove or reword scene tags | `SCENE_TAGS` at the top of `clipsort/scenes.py` (each tag has a few things to look for); thresholds just below it |
| Rename cameras (e.g. "LUMIX S1M2ES" → "S1IIE") | `friendly_camera()` in `clipsort/metadata.py` |
| Change which formats go straight to a preview copy | `needs_proxy()` in `clipsort/preview.py` |
| Change the preview-copy size limit or quality | `PROXY_CACHE_LIMIT`, `PROXY_SHORT_SIDE` and `_proxy_cmd()` in `clipsort/preview.py` |

## Rules to keep

- Never risk someone's footage: Copy is the default, copies go to a `.partial` file and are size-checked before the rename, and every file operation must be undoable and logged.
- Anything that becomes part of a file or folder name goes through `safe_name()`.
- Nothing from the page is trusted: the server only accepts clip ids, never file paths.
- The app stays offline unless the user asks for a lookup or download.

## Logo and icon

Brand artwork is in `assets/` and is not redrawn by code. It is not under the GPL (see `TRADEMARKS.md`). If you change `clipdump-icon-1024.png`, run `.venv/bin/python scripts/make_icons.py` to refresh the app icon, the browser icon and the sidebar mark.

## Third-party licences

When you add or upgrade a bundled tool, update its file in `licences/`, its entry in `licences/licences.json`, and `THIRD-PARTY-LICENSES`.
