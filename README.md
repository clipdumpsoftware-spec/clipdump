# clipdump

A desktop app that sorts creator footage into a clean folder library. Point it at a card dump, a folder or your T7, check the results, then press **Organise**.

**What it sorts by**

| Category | How it's worked out |
|---|---|
| **A-Roll / B-Roll** | Offline speech detection on each clip's audio. If at least 30% of the clip is sustained speech, it's A-Roll. One click overrides it. |
| **Vertical / Horizontal / Square** | Frame size plus the rotation flag (iPhone clips filmed upright are stored sideways with a rotation flag) |
| **Camera** | Make/model in the file metadata. If that's missing, the file naming (P1000123 = LUMIX, IMG_ = iPhone, DJI_, GoPro…) |
| **Resolution** | 8K / 6K / 5K / 4K / 2.7K / 1440p / 1080p / 720p for video, megapixels for photos |
| **Frame rate** | 24p / 25p / 30p / 50p / 60p / 120p… Anything 48p or above is flagged **Slow-mo** |
| **Colour profile** | Log curves from every major brand: Panasonic **V-Log / V-Log L**, Sony **S-Log3 / S-Log2**, Canon **C-Log3 / C-Log2 / C-Log**, Fujifilm **F-Log2 / F-Log2 C / F-Log**, Nikon **N-Log**, DJI **D-Log 2 / D-Log M / D-Log**, **Apple Log 2 / Apple Log**, GoPro **GP-Log**, Insta360 **I-Log**, Leica **L-Log**, ARRI **LogC4 / LogC3**, RED **Log3G10**, Z CAM **ZLog2**, **Blackmagic Film**, **Samsung Log**. Also **HLG**, **HDR (PQ)** and **Rec.709**. Maker notes are checked and camera sidecar files (Sony XML, DJI SRT) first, then Apple's own log identifiers and colour tags (Apple Log 2 is written with a BT.2020 matrix and no primaries or transfer). A log curve it doesn't know by name is shown as *Log (other)* rather than filed under the wrong one. If nothing names the profile, it guesses the brand's log for untagged 10-bit clips and flags them as *Profile guessed*. You can change any clip, one at a time or in bulk, and choose *Other…* to type a profile clipdump doesn't list (it's remembered under *Yours*). |
| **Shoot** | Clips are grouped by time: a gap of more than 2 hours (adjustable) starts a new shoot. Each shoot's folder is its date plus a title you can type, e.g. *2026-11-07 Cars & Coffee* (see *Naming shoots* below) |
| **Location** | iPhone/drone GPS is turned into a place name. **Offline by default**: a built-in database of cities and towns gives names like "Camden Town". You can also look up finer neighbourhood names online (e.g. "South Bank"). Other clips from the same shoot share the location, so LUMIX clips get one too. |
| **Date / Month** | Recording time. When the camera's embedded time and the file time disagree, clipdump checks one against the other. |
| **Media type** | Video, Photos (JPG/HEIC/RAW), Audio (mic WAVs etc.) |
| **Misfires** | Clips under 2 seconds are set aside in `_Review/` |
| **Content** (optional, off by default) | Settings › Auto-tagging. **People:** suggests **Interview** (two or more faces, steady camera, sustained speech) or **Talking head** (one face, sustained speech), using a tiny face *detector* (YuNet) that finds faces, never who someone is. **Scenes:** suggests **Landscape, City street, Food, Crowd, Product, Interior, Water, Vehicle** or **Nature** from what the shot looks like (Google's SigLIP model, a one-off 206 MB download from Settings, then fully offline). People tags win over scene tags. Everything runs on this Mac; tags are always shown as *suggested*; change any clip, or many at once, with the Content menu or keys `1`–`9`, `0`. |
| **Duplicates** | The same file found twice (e.g. on two cards) is copied only once |
| **Client / Project** (optional) | Typed in at the top of the Organise screen, with a list of recent ones to pick from. Each becomes a folder level you can drag like the others. Left empty, the level is simply skipped (never an "Unknown" folder). |
| **Presets** | Saved folder and naming setups, picked at the top of the Organise screen. Two built in (*General shoot* and *Client project*) plus your own. See *Presets* below. |

**What else it does**

- **Naming shoots:** a shoot's name is its date, taken from its first clip (a shoot that runs past midnight keeps the day it started), plus an optional title: *2026-11-07 Cars & Coffee*. You only ever type the title; the date stays as it is. With no title it's the automatic name, as before: *2026-11-07 Shoot* (*Shoot 1*, *Shoot 2* when a date has several), or the place when clipdump found one.
  - Type a title in the box next to the date at the top of each shoot in Review (it says *Name this shoot*), or in the **Shoots** list on the Organise screen, which also shows how many clips from each shoot are going. Both save as you type, and the folder preview follows along.
  - **Use for all** (on a row with a title) gives every shoot that title. It asks first if other shoots already have their own titles, and the message afterwards has **Undo**.
  - If two shoots would end up with the same name, the later one gets *2*, *3* and so on (*2026-11-07 Cars & Coffee 2*), always in date order, and a note under it says so.
  - Titles become safe folder names: `&` and emoji are fine, but `/`, `:` and other characters a Mac can't use in a name become `-`, dots at the start or end are removed, and titles are cut to 60 characters. A note says when anything was changed.
  - The final name is used everywhere: the shoot folder, the `{shoot}` file-name token, the *Shoot* column of the catalogue CSV, the *Scene* column of the Resolve CSV, and each run's undo log (Settings › History shows the shoots). Presets never store titles, since they change from job to job.
  - Titles are kept while you go back and forth between Review and Organise, and when you scan the same folder again. Changing the shoot gap keeps a title only on a shoot that still starts with the same clip; any title that no longer fits a shoot is listed in a message so you can type it again. Like exclusions, titles are kept while clipdump is open, not saved to disk.
- **Folder structure builder:** drag levels into any order (default `Shoot › A/B Roll › Orientation`; the *Client project* preset puts `Client › Project` on top, skipped until you fill them in) and see a live preview of the folders before anything is touched. An optional top folder such as `{client} - {project}` wraps the whole job.
- **File names (optional, off by default):** build names from a template of clickable tokens: `{client}`, `{project}`, `{job}`, `{date}`, `{shoot}`, `{roll}`, `{camera}`, `{resolution}`, `{fps}`, `{profile}`, `{original}` (the camera's name) and `{seq}` (a zero-padded number). A live example shows the result as you type.
  - Numbers follow capture time, then the camera name. They restart in each folder or run across the whole job, and continue after the highest number already in the destination, so none is reused.
  - Leave out `{original}` and clipdump warns you; the camera's name is then kept in the catalogue CSV and the undo log.
  - Anything typed into a field is made safe for macOS: slashes and colons become `-`, names never start with a dot, and long names are shortened to fit (the camera name and the number are never cut).
  - Never overwrites: a name that's already taken (upper/lower case counts as the same) gets `-1`, `-2` …
- **Presets:** the picker at the top of the Organise screen switches the folder levels, file naming, which job fields are shown and the switches in one go. The preview updates straight away; nothing is copied until you press the Copy/Move button.
  - Built in, read-only (you can duplicate them): **General shoot** (Shoot › A/B Roll › Orientation, how clipdump has always organised, and what a fresh install starts with) and **Client project** (Client › Project › Shoot › A/B Roll › Orientation, with Client and Project skipped while empty).
  - Earlier versions also had *City / reels B-roll* and *Travel / holiday*. Copies you made of them keep working, and if one was your last-used or import preset, clipdump quietly switches to *General shoot*.
  - Your own: **Save as new**, **Update preset**, **Rename**, **Duplicate** and **Delete** (with Undo). Names are unique, ignoring upper/lower case, and up to 60 characters.
  - Change anything after choosing a preset and the picker reads **Custom**, with *Update “<preset name>”* (your own presets) and *Save as new*. Switching away from unsaved changes asks first.
  - A preset never stores Copy or Move (applying one always sets Copy), the Client, Project or reference you typed, or the scan settings. The destination is only stored if you turn on *Remember with preset*.
  - The preset you used last is applied when clipdump reopens. One preset can be marked **Use for new imports**; a new scan switches to it, unless you have unsaved changes.
  - **Export** / **Import** a preset as a small `.json` file to back it up or share it with another Mac. Imported files are checked: unknown settings and folder levels are left out, with a note saying what changed.
  - Every run records which preset it used, shown in Settings › History.
  - Your presets live in `~/Library/Application Support/clipdump/presets.json`. If that file is ever damaged, clipdump starts with the built-in presets and keeps the damaged file as `presets.unreadable-<date>.json`.
- **Choosing which clips to organise:** with nothing ticked, everything goes unless it's excluded (or a duplicate, while *Skip duplicates* is on), and the Review button says **Continue with 65 of 71 clips**. Excluding never deletes anything; the clips just stay where they are.
  - **Only the ticked clips:** with clips ticked, the button says **Continue with 68 selected** and Organise takes only those. Ticked clips that are excluded or duplicates are still skipped, and the selection bar says so (*3 excluded will be skipped*) with **Include them** to bring them in. Misfires still go to *_Review*, as usual. Ticking never changes which clips are excluded, and nothing on disk changes until you press Copy or Move.
  - The Organise screen then says *Organising 68 selected clips of 71* in a accent-tinted line, and the folder preview, the Copy/Move button, the Move question (*Move 68 selected files?* … *The 3 clips you haven't ticked stay where they are*), the results, Settings › History (*68 selected clips*) and the CSVs all count just those clips.
  - **Use all included clips instead** on that line unticks everything, so Organise takes every included clip again; its message has **Undo** to tick them again.
  - Your ticks stay while you go back and forth between Review and Organise, look at other clips, change the shoot gap or undo a Move. They're cleared by **Clear**, `Esc` (once no clip is being viewed), a new scan, **Use all included clips**, or a finished Copy or Move: a selection is for the next run only. A run you stop early keeps them.
  - In a small window the button shortens to **Continue · 68**; its tooltip and screen-reader label still say the whole thing.
  - **Exclude** (`X`) and **Include** (`Shift-X`) in the selection bar act on every selected clip. Include only changes the excluded ones, so it adds them to what's already included.
  - **Excluded clips are easy to find:** their cards are greyed with an *Excluded* label, the **Excluded** chip next to *Flags* shows only them, and **Select all excluded** in the selection bar selects them all so one press of **Include** brings them back.
  - Exclusions stay when you go back and forth between Review and Organise, when you change the shoot gap, and when you scan the same folder again (a clip found again keeps its exclusion; they're kept while clipdump is open, not saved to disk).
  - **Tick boxes:** hover a card (or Tab to it) and a box appears in the top-left of its picture. Ticking it adds the clip to the selection without unselecting the others or changing what the inspector shows; Shift-click a box to tick everything from the last one you ticked. Once anything is ticked, every card shows its box. Each shoot has a **Select all** box, and the selection bar has one for every clip you can see; they show a dash when only some are ticked. `Shift`-click on a card ticks a range and `⌘`-click ticks or unticks one clip.
  - **Viewing a clip versus ticking clips:** clicking a card (or `←` `→`) makes it the *active* clip, the one the inspector and player show. It never ticks or unticks anything, so you can tick a batch and still look through other clips. The active card has a ring in the text colour; ticked cards have an accent border, a tinted body and a ticked box; a clip can be both. `Shift-←` `→` moves and ticks both clips, to grow a run of ticks from the keyboard.
  - **What the bar, `A`, `B` and `X` change:** the ticked clips when any are ticked, otherwise the clip you're viewing (the bar then says *Acting on this clip*). Ticked always wins: if the inspector shows a clip that isn't ticked, the bar says *Not the clip you're viewing* and the inspector's heading says *Viewing (not selected)*. In the narrowest window the bar has no room for that note, but the inspector heading still says it.
  - **`Esc`** steps back one thing at a time: the first press closes the clip you're viewing (and stops playback), the second unticks everything. The inspector's close button and a click on empty space below the clips also close only the clip; the inspector column stays.
  - The **selection bar** under the clips is always there. With nothing ticked or viewed it says how to select, and its buttons are greyed out (hover one to see why). With clips ticked it shows how many, lights up A-Roll or B-Roll when they all share it, and says **Mixed** when they don't. It also has **Select all** (`⌘A`), **Invert selection** (`⌘I`), **Clear** and **Whole shoot**, which sets every video clip in one shoot to A-Roll or B-Roll. In a narrow window, the buttons that don't fit move into **More**.
  - Changing 2 or more clips at once (roll, colour profile, content tag, exclude/include) shows a message with **Undo**, which puts every clip back exactly as it was.
  - **Invert selection** (`⌘I`) swaps which of the visible clips are selected.
  - `X` excludes the whole selection, even when some of it is excluded already; only if all of it is already excluded does it include it again. `Shift-X` always includes the whole selection.
  - The top of the Organise screen always says what will happen, e.g. *Organising 65 of 71 clips. 6 excluded*, with **Review excluded** to jump back to them (or, with clips ticked, *Organising 68 selected clips of 71*).
- **The inspector column (Review)** is always on the right, so the clips never shift when you click one. With no clip chosen it says *Select a clip to preview*.
  - **Collapse it** for more room for the clips: the button at the top of the inspector, or `I`. It folds to a slim strip with a button to bring it back, and clipdump remembers the choice. While it's collapsed, clicking a clip still makes it the one A, B and X change, and `Space` or `Enter` open it in the larger preview.
  - **In a small window** (under about 1200px wide, including the smallest size clipdump allows) an open inspector would leave room for only one column of clips, so it's automatic instead: it opens when you click a clip and folds back to the strip when you close the clip. You can still open or collapse it yourself; that lasts until the window gets bigger.
  - **Keeping your place:** whenever the grid changes shape (collapsing or opening the inspector, the thumbnail size slider, resizing the window, a filter or search, regrouping shoots), the clip you're viewing stays where it was on screen, or the first clip you can see if you're not viewing one. If it can't stay exactly there (near the top or bottom of the list, or a card bigger than the space below it), it's kept fully in view. A filter that hides the clip you're viewing keeps the next clip in its place, and the clip comes back to the same spot when the filter is cleared.
- **Watching and listening to clips (Review):** click a clip and the inspector on the right plays it, with a scrub bar, the time (*0:07 / 0:30*), a sound on/off button and a button for a larger preview. Hearing a clip is the quickest way to tell A-Roll from B-Roll, so sound is on by default and clipdump remembers your volume and mute.
  - **Hover to scrub:** moving the pointer across a card's picture skims through the clip. A small play badge appears too; click it to play in the inspector.
  - **Keys:** `Space` plays or pauses the clip you're viewing (or the only ticked clip, when none is showing), `,` and `.` step one frame, `J` `K` `L` play backwards / pause / play forwards (press `J` or `L` again to go faster, as in DaVinci Resolve), `M` turns the sound on or off, and `←` `→` still move between clips. Viewing another clip, closing the clip, collapsing the inspector or leaving Review stops playback: only one clip ever plays.
  - **Inspector width:** drag the inspector's left edge to make it wider (a bigger player, up to 560px) or narrower (down to 280px). The width is remembered; double-click the edge for the standard size again. With the edge focused (`Tab` to it), `←` `→` resize it and `Return` puts back the standard size. In a small window it never squeezes the clips below about one card's width, and your width comes back when there's room.
- **Larger preview:** double-click a card, press `Enter` (the clip you're viewing, or the only ticked clip), or use the button under the player. `Esc` or `Space` closes it; `←` `→` go to the previous or next clip, and `A`, `B`, `X` mark the clip on screen without closing. It has **Show in Finder** and **Open in default app** (the inspector has them too). Photos show the photo; audio files get the same player without a picture.
  - **Clips that can't play directly** (MXF, AVCHD, or footage too heavy to play smoothly on your Mac) get a small 720p preview copy the first time you play them, with a *Preparing preview…* bar and **Cancel**. Copies are kept in `~/Library/Application Support/clipdump/proxies`, never next to your footage, up to 5 GB (the ones used longest ago go first). **Settings › Previews › Clear previews** deletes them all.
  - **Log footage** (V-Log, S-Log, D-Log, Apple Log …) looks flat and grey in the player. That's expected: the player shows the clip as recorded, with no colour correction, and says *Preview shows the original log image*.
  - **When a clip can't be read,** the player says why in plain English: the drive (e.g. your T7) isn't connected, the file was moved or renamed since the scan, or macOS won't let clipdump read it. **Try again** after plugging the drive back in.
- **Copy or Move:**
  - Copy writes to a temporary `.partial` file and checks the size before it counts as done. You can also turn on full checksum verification.
  - Move is instant on the same drive. Before a move starts, clipdump asks you to confirm, with the exact number of files.
- **Undo:** every run is logged in `<destination>/.clipdump/` and can be undone from the results screen or from Settings › History. Renamed files get their original name and folder back.
- **Safe to re-run:** files that are already in place are skipped, including renamed ones from an earlier run.
- **DaVinci Resolve CSV:** keywords, scene (shoot), shot (A/B) and a description for every clip. With a Client or Project filled in, they're added as columns and keywords; with renaming on, an *Original filename* column is added. *File Name* is always the name on disk. In Resolve, use *File › Import Metadata To › Media Pool* and match by file name.
- **Daylight / Night / Match Mac:** the appearance switch at the bottom of the sidebar. Match Mac follows your system setting live.
- **Camera sidecars travel with their clips:** Sony `M01.XML`, DJI `.SRT` and so on, renamed to match the clip's new name.
- **Camera proxy files can come too:** switch on *Bring camera proxy files along* (What to do with files) and the small low-res copies some cameras record next to each clip (DJI `.LRF`, GoPro and Insta360 `.LRV`) follow their clip, renamed with it, and are undone with it. Off by default; presets remember it. A proxy whose clip isn't there stays where it is.
- **Catalogue CSV** (`clipdump-catalogue-<date>-<time>.csv`) and **Resolve CSV** (`clipdump-resolve-metadata-<date>-<time>.csv`): every technical detail for every clip, which you can open in Excel or Power BI, and metadata DaVinci Resolve can import.

---

## Quick start (on your Mac)

1. Double-click **`Setup.command`** (once). It creates a private Python environment and installs four libraries. If you have `uv` it uses that.
2. Double-click **`Run clipdump.command`**.

ExifTool is **built in** (in `vendor/exiftool`, run with the Perl that ships with every Mac), so there's nothing else to install. It's what reads camera models, maker notes, GPS, photo orientation and offline place names.

> If macOS says the `.command` file "can't be opened", right-click it, choose **Open**, then confirm. Or run `bash Setup.command` in Terminal.

### Build a real `.app`

```bash
bash build_mac.sh
```

This produces `dist/clipdump.app` (drag it to Applications) and `dist/clipdump.dmg`. Python, ffmpeg, MediaInfo, ExifTool and the fonts are all bundled inside, so the app runs on another Mac without installing anything. It's built for **Apple silicon Macs on macOS 12 or later** (set in `clipdump.spec`).

To check a build works (ffmpeg, MediaInfo, ExifTool, speech detection, interface and licence files):

```bash
dist/clipdump.app/Contents/MacOS/clipdump --check
```

### Logo and app icon

The brand artwork is in `assets/`: `clipdump-icon-1024.png` (the app icon), `clipdump-icon.svg` (the same as a vector), `clipdump-mark.svg` (the one-colour mark) and `clipdump-wordmark-light.svg` / `-dark.svg` (the lettering). It's never redrawn by code. After replacing a file, run:

```bash
.venv/bin/python scripts/make_icons.py
```

That copies the app icon to `assets/icon.png` (which `build_mac.sh` turns into the `.icns`), makes the browser-tab icon (`ui/favicon.png`) and pastes the mark into the sidebar in `ui/index.html`, where CSS colours it with theme tokens (`--logo-mark` on `--logo-tile`: the app icon's white on #547AFD in both themes). Don't edit those by hand. `build_mac.sh` runs the script for you, and `python app.py` shows the same icon in the Dock.

**Sharing it with other people:** an app you build yourself runs fine on your own Mac. Before strangers can open it without Gatekeeper warnings, it has to be signed with an Apple Developer ID ($99/year) and notarised. See "Shipping" below.

---

## How it's built (the framework, in plain English)

```
┌───────────────────────── clipdump.app ─────────────────────────┐
│                                                                │
│   Native Mac window  (pywebview → Apple's WebKit, like Safari) │
│        │ shows                                                 │
│        ▼                                                       │
│   ui/index.html + styles.css + app.js   ← the interface        │
│        │ fetch("/api/scan") …                                  │
│        ▼                                                       │
│   clipsort/server.py   ← tiny local web server (127.0.0.1)     │
│        │ calls                                                 │
│        ▼                                                       │
│   The Python engine                                            │
│     scanner.py   find files, run analysis in parallel, shoots  │
│     metadata.py  MediaInfo/ExifTool → camera, res, fps…        │
│     logprofiles.py  log / HDR detection across camera brands   │
│     speech.py    ffmpeg audio → WebRTC VAD → A/B roll          │
│     autotag.py   optional: faces + steadiness + speech → tags  │
│     scenes.py    optional: SigLIP scene tags (model downloaded) │
│     thumbs.py    ffmpeg/sips thumbnails                        │
│     preview.py   filmstrips, preview copies for the player     │
│     geocode.py   GPS → place name (offline, or OpenStreetMap)  │
│     organiser.py plan → copy/move → undo log → CSV exports     │
└────────────────────────────────────────────────────────────────┘
```

**Why this stack?**

- **Python for the engine.** It's the language you already know, and the strongest ecosystem for reading media metadata. Anything you want to add later (a new category, an AI tagger) is a few lines of Python.
- **HTML/CSS for the interface.** It's the quickest way to build a modern, polished UI: cards, drag-and-drop, animations, a dark theme. **pywebview** shows it in a real native Mac window using the system's own WebKit, so the app stays light. It doesn't ship a whole Chrome the way Electron does.
- **A small local server between them.** The UI and engine talk over `http://127.0.0.1` with a random per-launch token, so no other app or website can call it. The player streams clips from the same server (`/media/<clip id>`, with HTTP Range so scrubbing jumps straight to the right part of the file). It only serves clips from the current scan, looked up by their id: it never accepts a file path, so a web page can't use it to read anything else on your Mac. As a bonus, `python app.py --browser` runs the exact same app in your browser, which is handy for development.
- **No system installs needed.** `pymediainfo` ships MediaInfo, `imageio-ffmpeg` ships ffmpeg, `webrtcvad-wheels` ships Google's speech detector, and ExifTool is in `vendor/`. PyInstaller packs it all into one `.app`.
- **Typefaces:** the Mac's own system font (SF Pro) for the interface, and its monospace (SF Mono) only for timecodes, raw metadata and name-template tokens. Nothing is bundled or downloaded.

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

The app's own data (settings, thumbnail cache, analysis cache, and the player's preview copies in `proxies/`) lives in `~/Library/Application Support/clipdump`. The app used to be called ClipSort: the first time it opens, it copies the old `Application Support/ClipSort` folder across (everything except the preview copies, which are remade when needed) and leaves the old folder as it was, so you can delete it yourself once you're happy. Runs organised before the rename keep their undo logs in `<destination>/.clipsort/`; clipdump still lists and undoes them there. Re-scanning the same files is near-instant because results are cached.

---

## Known limits (v1)

- **A/B roll is a heuristic.** Talking over B-roll, music or a loud crowd can fool it. That's why every card has an **A | B** toggle and the keyboard shortcuts (`A`, `B`, `X`, arrows) exist.
- **Colour profile:** some cameras don't record which log curve they used. When that happens clipdump makes an educated guess, and those clips show up under the *Profile guessed* filter. Select them and fix them in one go with *Colour profile ▾*.
- **Location:** the LUMIX doesn't write GPS into video. Location comes from your iPhone clips in the same shoot, or you type it into the shoot header.
- **Shoot names:** the date is always year-month-day (*2026-11-07*), so shoot folders sort by date in Finder. There's no setting for other date styles.

## Shipping (when you're ready to sell or share)

1. Join the Apple Developer Program and create a "Developer ID Application" certificate (Xcode › Settings › Accounts › Manage Certificates).
2. Once, save your notarisation login in the keychain: `xcrun notarytool store-credentials clipdump-notary --apple-id you@example.com --team-id ABCDE12345` (it asks for an app-specific password).
3. Every release: `bash build_mac.sh`, then `bash sign_and_notarise.sh`. The script signs every program and library inside the app with the hardened runtime, runs the self-check, makes a signed `dist/clipdump.dmg`, sends it to Apple, and staples the approval to it.
4. Test the DMG on a Mac (or a new user account) without Homebrew or Python.
5. Sell the DMG via Gumroad / Lemon Squeezy, the same way you would a LUT pack.

No certificate yet? `bash sign_and_notarise.sh --test` does the same signing ad hoc and skips Apple, to prove the app still works once hardened.

## Licence

clipdump is free and open source under the [GNU General Public License, version 3 or later](LICENSE). Copyright (C) 2026 tasvisuals. You may use, share and change it; versions you share must stay open under the same licence. There is no warranty. Always keep your own backup of footage before sorting it.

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

`THIRD-PARTY-LICENSES` lists them all. When you add or upgrade one, update its file in `licences/`, its entry in `licences/licences.json`, and `THIRD-PARTY-LICENSES`.
