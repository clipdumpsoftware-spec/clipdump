# clipdump

A free, open-source Mac app that sorts your footage into a clean folder library. Point it at a memory card, a folder or an SSD, check what it found, then press **Organise**.

clipdump copies a card to your drives and checks every copy (so you can trust it before you format the card), works out what each clip is, and files it into folders you choose. It never changes your original files unless you pick **Move**, and every run can be undone.

## Install

1. Download `clipdump.dmg` from the [latest release](https://github.com/clipdumpsoftware-spec/clipdump/releases/latest).
2. Open it and drag **clipdump** into Applications.

It needs a Mac with Apple silicon (M1 or newer) running macOS 12 or later. Everything it needs is inside the app, and it works offline. The only optional online features are the neighbourhood-name lookup and the scene-tagging model download, and both only run when you ask.

## What it does

- **Offloads cards safely.** Copies a card to one or two drives and checks every file by checksum. The card is only ever read.
- **Works out what each clip is.** A-Roll or B-Roll (from speech), orientation, camera, resolution, frame rate, colour profile (V-Log, S-Log, D-Log, Apple Log and more), shoot, location and date. Anything it isn't sure about is flagged, never presented as certain.
- **Lets you check and fix it.** Browse clips in a grid, play them, change any category one at a time or in bulk, exclude clips, and undo.
- **Files everything into folders you choose.** Drag folder levels into any order, optionally rename files from a template, and save setups as presets. Copy is the default.
- **Never overwrites, always undoable.** Copies are checked before they count, and every run has an undo log.
- **Hands off to DaVinci Resolve.** Exports a catalogue CSV and a Resolve metadata CSV.
- **Optional auto-tags.** People tags (Interview, Talking head) and scene tags (Landscape, Food and more), off by default and fully offline.
- **Private.** Everything runs on your Mac. The only online features are opt-in.

For every category, shortcut and setting, see the **[full guide](docs/GUIDE.md)**.

## Where clipdump keeps its data

Settings, thumbnails, analysis results and the player's preview copies live in `~/Library/Application Support/clipdump`. Re-scanning the same files is near-instant because results are cached. Every Organise run writes an undo log to `<destination>/.clipdump/`.

## Known limits (v1)

- **A/B roll is a heuristic.** Talking over B-roll, music or a loud crowd can fool it. That's why every card has an **A | B** toggle and the keyboard shortcuts (`A`, `B`, `X`, arrows) exist.
- **Colour profile:** some cameras don't record which log curve they used. When that happens clipdump makes an educated guess, and those clips show up under the *Profile guessed* filter. Select them and fix them in one go with *Colour profile ▾*.
- **Location:** the LUMIX doesn't write GPS into video. Location comes from your iPhone clips in the same shoot, or you type it into the shoot header.
- **Shoot names:** the date is always year-month-day (*2026-11-07*), so shoot folders sort by date in Finder. There's no setting for other date styles.

## Licence

clipdump is free and open source under the [GNU General Public License, version 3 or later](LICENSE). Copyright (C) 2026 tasvisuals. You may use, share and change it; versions you share must stay open under the same licence. There is no warranty. Always keep your own backup of footage before sorting it.

The name "clipdump" and the logo are not covered by this licence and are not licensed for reuse. See [TRADEMARKS.md](TRADEMARKS.md). If you share a modified version, please give it a different name and logo.

## Credits & licences

Open-source tools and typefaces are bundled with clipdump. Their licences are in `licences/` and inside the app (Settings › Licences, or `clipdump.app/Contents/Resources/licences`).

- [FFmpeg](https://ffmpeg.org) 9.0 (via imageio-ffmpeg): GPL 2.0 or later, because this build includes x264 and x265. It runs as a separate program. Its licence and exact source versions, with checksums, are in `licences/FFmpeg.txt`, and copies of the source are attached to each release.
- [ExifTool](https://exiftool.org) by Phil Harvey: same terms as Perl (Artistic License or GPL)
- MediaInfoLib (via pymediainfo): BSD 2-Clause
- WebRTC VAD (via webrtcvad-wheels): MIT and BSD 3-Clause
- pywebview (with PyObjC, Bottle, proxy_tools): BSD / MIT
- Python: PSF License
- [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) face detection model (`models/`): MIT
- [ONNX Runtime](https://onnxruntime.ai): MIT (with its own third-party notices)
- [NumPy](https://numpy.org): BSD 3-Clause
- [SigLIP](https://huggingface.co/google/siglip-base-patch16-224) scene model by Google: Apache 2.0. **Not bundled**: downloaded only when the user presses *Download scene tagging model*, from a pinned version, checksum-verified (`licences/SigLIP.txt`)
- [SentencePiece](https://github.com/google/sentencepiece): Apache 2.0

