# Image Deduper

Find and safely remove duplicate photos and videos from your library.
Built with Python + Tkinter — runs entirely offline on your PC.

**Publisher:** [Katador.net](https://katador.net)
**Contact:** support@katador.net
**License:** MIT

---

## Table of contents

1. [Install on Windows (end-user)](#install-on-windows-end-user)
2. [Run from source (developers)](#run-from-source-developers)
3. [Requirements](#requirements)
4. [Project structure](#project-structure)
5. [How it works](#how-it-works)

---

## Install on Windows (end-user)

1. Go to the [Releases page](https://github.com/master-alucard/photo_duplicates_removal/releases).
2. Download the latest **`ImageDeduper-Setup-x.x.x.exe`**.
3. Run the installer. Windows asks for administrator permission, because the app installs into Program Files.
4. Launch *Image Deduper* from the Start menu or the desktop shortcut.

> **Auto-update:** the app checks GitHub for new releases on startup.
> You can turn this off in the **About** tab.

---

## Run from source (developers)

### 1. Prerequisites

| Tool | Minimum version | Download |
|------|----------------|---------|
| Python | 3.11 or 3.12 | https://python.org/downloads |
| Git | any | https://git-scm.com |

> Python 3.13+ is **not recommended** if you plan to build the installer —
> PyInstaller does not yet support 3.13/3.14.
> For running from source only, 3.13 works fine.

### 2. Clone the repository

```bash
git clone https://github.com/master-alucard/photo_duplicates_removal.git
cd photo_duplicates_removal
```

### 3. Create a virtual environment (recommended)

```bash
# Windows
python -m venv .venv
.venv\Scripts\activate

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
```

### 4. Install dependencies

```bash
pip install -r requirements.txt
pip install --no-deps -r requirements-pillow.txt
```

### 5. Launch the app

```bash
python main.py
```

### 6. Command-line mode (optional)

Run a scan without the GUI:

```bash
# Dry run: report duplicate groups, move nothing
python deduper.py --scan "D:\Photos" --threshold 90

# Move detected duplicates to D:\Photos\trash\ (revertable from the GUI)
python deduper.py --scan "D:\Photos" --threshold 90 --auto-move-trash

# Machine-readable report for scripting (pipe it to jq, feed another tool)
python deduper.py --scan "D:\Photos" --json result.json
python deduper.py --scan "D:\Photos" --json - | jq '.summary'
```

- The CLI scans **photos only**, including HEIC and RAW. Videos are compared
  only in the GUI. RAW files are compared when "Scan RAW photos" is on (the
  default).
- Settings come from `settings.json` next to `deduper.py`, the same file the
  GUI uses when you run it from source. The installed app keeps its own
  settings in `%APPDATA%\ImageDeduper`, and the CLI does not read those. If the
  file does not exist, the defaults are used.
- `--threshold` is a similarity percentage (0-100). Omit it to use the
  value from `settings.json`.
- Without `--auto-move-trash` nothing is moved; the run only reports. With it,
  duplicates go to `<out>/trash/` and the move is logged to
  `operations_log.json` so it can be reverted. Originals are never touched, and
  groups marked "ambiguous" are never moved. The Recycle Bin setting has no
  effect here.
- Remembered "not a duplicate" decisions apply to CLI runs too, so a script
  proposes the same set the GUI would. `--no-remembered` ignores them for a
  single run without erasing anything.
- `--json FILE` writes the full result (the key settings behind it --
  threshold, RAW handling, keep-all-formats, recursive -- plus per-group
  keep/trash lists and summary totals) as JSON. `--json -` writes
  it to stdout and pushes the human-readable report to stderr, so the
  JSON pipes cleanly. Exporting JSON never moves a file on its own;
  combine it with `--auto-move-trash` if a move is wanted.
- `--out FOLDER` changes where `trash/` and the log are created
  (default: the scan folder). To revert a CLI run, open **Organize by Date** in
  the app, choose that folder as the destination (or as the source with
  "in place" on) and press **Revert Last Run**.
  See `python deduper.py --help`.

---

## Requirements

The required packages are listed in `requirements.txt`:

```
Pillow>=10.0.0
imagehash>=4.3.1
piexif>=1.1.3
PyWavelets
numpy
scipy
rawpy>=0.18.0
ttkbootstrap>=1.10,<2
imageio-ffmpeg>=0.5.1
send2trash>=1.8
```

Pillow 13 has important security fixes. It is installed afterwards from
`requirements-pillow.txt`, because ttkbootstrap 1.x asks for an older version.

rawpy is now a standard dependency — it includes the pre-compiled
**LibRaw DLL** so no extra setup is required on Windows.

Install everything at once:

```bash
pip install -r requirements.txt
pip install --no-deps -r requirements-pillow.txt
```

### Verify the installation

```bash
python -c "
from PIL import Image
import imagehash, piexif, pywt, rawpy
print('All dependencies OK — rawpy', rawpy.__version__)
"
```

You should see `All dependencies OK — rawpy x.x.x`.
If you get a `ModuleNotFoundError`, reinstall requirements:

```bash
pip install --upgrade -r requirements.txt
pip install --upgrade --no-deps -r requirements-pillow.txt
```

> **RAW files:** 34 RAW file types are scanned through rawpy, among them `.CR2`,
> `.CR3`, `.NEF`, `.ARW`, `.DNG`, `.RAF`, `.RW2` and `.ORF`. This is on by default
> ("Scan RAW photos").
>
> **HEIC / HEIF:** read through Windows' own codec (the free "HEIF Image
> Extensions" and "HEVC Video Extensions" from the Microsoft Store).
>
> **Videos:** compared by picture and sound with the bundled ffmpeg, so
> converted, compressed and resized copies are found too.

---

## Project structure

```
photo_duplicates_removal/
├── main.py                  # Application entry point and main UI
├── deduper.py               # Command-line mode
├── scanner.py               # Photo discovery and duplicate detection
├── scan_pipeline.py         # Scan steps shared by Scan and Compare Scan
├── scan_request.py          # Input of one scan
├── scan_state.py            # Saved results, pause and resume
├── exact_dupes.py           # Finds byte-identical files first
├── media_formats.py         # The one list of supported file types
├── media_decode.py          # Reads RAW and HEIC files
├── video_scan.py            # Reads videos with ffmpeg and groups copies
├── video_match.py           # Rules that decide if two videos are copies
├── false_positives.py       # Remembered "not a duplicate" decisions
├── selection_rules.py       # Rules of the Keep... menu
├── report_viewer.py         # Review window
├── per_folder_report.py     # Per-folder pages of the review window
├── reporter.py              # HTML report
├── metadata.py              # EXIF reading and metadata export
├── mover.py                 # Trash, revert and Organize by Date
├── merger.py                # Merge tab logic
├── library.py               # Cache of scanned folders
├── library_tab.py           # Library tab
├── calibrator.py            # Calibration search
├── calibration_window.py    # Calibration UI
├── config.py                # Settings and where they are stored
├── about_tab.py             # About page (version, update check, privacy)
├── info_texts.py            # Help texts
├── error_handler.py         # Error dialogs
├── progress_tracker.py      # Progress and time estimate
├── single_instance.py       # Allows only one running copy
├── theme.py, ui_icons.py, ui_animations.py   # Look of the app
├── requirements.txt         # Python dependencies
├── requirements-pillow.txt  # Pillow 13, installed separately
├── image_deduper.spec       # PyInstaller bundle recipe
├── installer/
│   └── installer.iss        # Inno Setup installer recipe
├── docs/
│   └── CHANGELOG.md         # Release notes
├── tests/                   # Test suite
└── .github/
    └── workflows/
        └── build.yml        # GitHub Actions CI/CD pipeline
```

---

## How it works

1. **Scan**: finds all photos, RAW files and videos in the source folder, with subfolders if you want.
2. **Hash** — computes perceptual hashes (pHash + optional dHash) for each image.
   Literal copies are found first by comparing the files themselves, and only
   one member of each byte-identical set is decoded; the rest reuse its
   result. This changes speed, not results. Files with a unique size are
   never opened, so a library without copies pays nothing for the check.
3. **Compare**: groups photos whose hashes are within the similarity threshold.
   Videos of similar length are compared by sound and picture. Pairs the app is
   not sure about start un-ticked and are never moved unless you tick them.
4. **Review** — opens the result viewer where you inspect each group, confirm
   correct matches, mark wrong ones, and select which duplicates to trash.
   The **Keep…** menu in the review toolbar re-picks the copy to keep across
   every group at once — newest, oldest, largest file, highest resolution, or
   shortest path — plus *Invert keep / trash* and *Reset to scan result*.
   These only change what is proposed; nothing moves until you press
   *Move Duplicates*, and *Reset to scan result* always brings back the
   scanner's own choice. With **Keep all formats** on, a rule keeps one copy
   per file format, so a RAW is never traded away for its JPEG.
   Unticking a match and pressing **Not a duplicate** records that pair as
   unrelated. Later scans keep the decision: the file stays on the keep side
   instead of being proposed again. A decision is about the *pair*, so
   "A is not a duplicate of B" leaves A and C matched normally, and it is
   dropped automatically if either file is replaced by one of a different
   size. Clear the list from Settings (*Forget all*) or from the **Keep…**
   menu; turn it off entirely with *Remember "Not a duplicate" decisions
   between scans*.
5. **Trash**: moves only the selected duplicates to a `trash/` subfolder inside
   your output folder. Originals are never touched. To use the Windows
   Recycle Bin instead, turn on the option in Settings, "Trash & Memory". Files
   Windows would delete for good (network folders, USB sticks, files too large
   for the bin) still go to `trash/`. A duplicate stays where it is when the photo
   it is a copy of was deleted or changed after the scan.
6. **Revert**: every move is logged in `operations_log.json` in the output
   folder. *Revert Selected* and *Revert All* in the review window, or
   *Revert All* on the results page of Scan and Compare Scan, put the files back,
   also after a restart of the app. This works until you start a new scan. The
   Merge tab has *Revert Merge* and the Organize by Date tab *Revert Last Run*
   for the folder chosen there. Files sent to the Recycle Bin have to be
   restored from there.
7. **Calibrate** — the built-in calibration tool analyses your specific photo
   library to find the optimal threshold and ratio settings automatically.

### Privacy

All processing happens **on your PC**. No photos, videos, paths or metadata are
sent to any server. The app only contacts GitHub to check for a new version: on
startup (you can turn this off in the **About** tab) and when you press
*Check Now*. The request contains the app name and version.

---

## Contact

| | |
|---|---|
| General / support | support@katador.net |
| Privacy questions | support@katador.net |
| Bug reports | [GitHub Issues](https://github.com/master-alucard/photo_duplicates_removal/issues) |
