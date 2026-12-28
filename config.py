"""
config.py — Settings dataclass with JSON persistence.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Since Python 3.12 the platform module asks the WMI service for the names of
# Windows and of the processor.  On a busy PC the service may never answer, and
# the About tab (built with the window) and imageio_ffmpeg both ask.  Without
# it platform uses the environment and sys.getwindowsversion(), as before 3.12.
if sys.platform == "win32" and hasattr(platform, "_wmi_query"):
    def _no_wmi(*_keys):
        raise OSError("not used")
    platform._wmi_query = _no_wmi

# Increment this when a default value changes for a field that has no UI control
# (i.e. the user cannot change it via the Settings panel).  load_settings uses
# this to detect stale persisted values and overwrite them with the new defaults
# rather than silently running the app with the old wrong value.
#
# Version history:
#   0  — initial (no version field in file); raw_use_embedded_thumb defaulted False,
#         cross_format_threshold_factor had no stable default (was tuned by calib runs)
#   1  — raw_use_embedded_thumb default changed to True (commit 925431d);
#         cross_format_threshold_factor locked to 6.0 (commit 3233345/5f63627)
#   2  — use_rawpy (RAW comparison) is on by default
_SETTINGS_VERSION = 3


@dataclass
class Settings:
    # Internal schema version.  Written to every saved file so load_settings can
    # migrate stale on-disk values when defaults change.  Not shown in the UI.
    settings_version: int = _SETTINGS_VERSION
    mode: str = "quick"                    # "quick" or "advanced"
    src_folder: str = ""
    out_folder: str = ""
    threshold: int = 2                     # pHash similarity threshold
    preview_ratio: float = 0.90            # per-dimension ratio (both w and h must be smaller)
    series_tolerance_pct: float = 0.0      # % tolerance for "same dimensions" series detection
    series_threshold_factor: float = 1.0  # pHash threshold multiplier for same-size images
    ar_tolerance_pct: float = 5.0          # aspect ratio tolerance %
    dark_protection: bool = True
    dark_threshold: float = 40.0
    dark_tighten_factor: float = 0.5
    use_dual_hash: bool = True
    use_histogram: bool = True
    # The three guards as ticked in Settings.  Quick mode sets the ones above
    # from its slider, and Advanced mode has to find its own again.  None = from
    # a version that did not keep them.
    advanced_dark_protection: "bool | None" = None
    advanced_use_dual_hash: "bool | None" = None
    advanced_use_histogram: "bool | None" = None
    hist_min_similarity: float = 0.70
    brightness_max_diff: float = 60.0
    use_rawpy: bool = True                 # compare RAW photos too (off = a RAW only follows the photo of the same name)
    keep_strategy: str = "pixels"          # "pixels" or "oldest"
    keep_all_formats: bool = True
    prefer_rich_metadata: bool = True
    collect_metadata: bool = True
    export_csv: bool = True
    extended_report: bool = False
    sort_by_filename_date: bool = False
    sort_by_exif_date: bool = False
    min_dimension: int = 0
    recursive: bool = True
    skip_names: str = ".thumbnails, thumbs, @eaDir, Thumbs"
    dry_run: bool = True
    # Send trashed files to the OS Recycle Bin instead of <out>/trash/.
    # Off by default: the folder move is what makes Revert possible, and
    # Recycle Bin deletions cannot be undone by the operations log.
    use_os_trash: bool = False
    # Apply the persistent "not a duplicate" list (false_positives.py) to
    # scan results.  On by default: the list is only ever written by an
    # explicit decision in the review screen, so honouring it is what the
    # user asked for.  Turning it off shows every match again without
    # discarding anything already remembered.
    apply_remembered_nonduplicates: bool = True
    # Detect byte-identical files before hashing and reuse one result for
    # the whole cluster (exact_dupes.py).  Speed only: identical bytes
    # produce identical hashes, so the reported groups do not change.
    exact_duplicate_prepass: bool = True
    details_visible: bool = False
    ambiguous_detection: bool = False
    ambiguous_threshold_factor: float = 1.5
    date_folder_format: str = "%Y-%m-%d"     # strftime format for date subfolders (used by Organize tab)
    # ── Organize by Date (standalone tab) ─────────────────────────────────────
    # All date_org_* fields are owned by the new "Organize by Date" tab and are
    # completely independent of the duplicate-removal pipeline.
    date_org_src: str = ""                          # source folder
    date_org_out: str = ""                          # destination root (used when not in-place)
    date_org_in_place: bool = False                 # True = organize within source; False = use date_org_out
    date_org_op: str = "move"                       # "move" or "copy"
    date_org_use_exif: bool = True                  # priority 1: EXIF DateTimeOriginal
    date_org_use_filename: bool = True              # priority 2: date embedded in filename
    date_org_use_mtime: bool = True                 # priority 3: file modification time (last fallback)
    date_org_unknown_folder: str = "unknown_date"   # subfolder name for files with no detectable date
    date_org_conflict: str = "rename"               # "rename" | "skip" | "overwrite"
    date_org_recursive: bool = True
    date_org_include_raw: bool = True               # include CR2/NEF/ARW/DNG/etc in addition to JPEG/PNG
    date_org_move_sidecars: bool = True             # also relocate .xmp/.aae companions next to their image
    date_org_dry_run: bool = True                   # default to safe preview on first launch
    disable_series_detection: bool = False  # skip series promotion in _classify_group
    calib_folder: str = ""                  # last-used calibration folder
    calibrated_threshold: int = 0           # best threshold from last calibration (0 = none)
    calibrated_preview_ratio: float = 0.0  # best preview_ratio from last calibration
    custom_main_folder: str = ""            # Custom Scan: reference folder (never modified)
    custom_check_folder: str = ""           # Custom Scan: folder to search for duplicates
    custom_out_folder: str = ""             # Custom Scan: output/trash folder
    last_results_folder: str = ""           # where the results on the Scan tab are saved
    custom_last_results_folder: str = ""    # the same for Compare Scan
    # ── Video duplicate detection ──────────────────────────────────────────────
    # Default ON so videos are no longer silently skipped (issue #300).
    # Identical files are always found.  With video_match_content on, converted,
    # compressed and resized copies are found too, by comparing sound and
    # picture (rules and measurements: video_match.py).
    include_videos: bool = True             # Also scan for video duplicates
    video_use_thumb: bool = True            # Show a picture of each video in the review screen
    video_match_content: bool = True        # Compare sound + picture: finds converted / resized copies
    # Conditions used when video_match_content is OFF (issue #300).  At least one
    # must be on then, or nothing would be compared.
    video_match_format: bool = True         # Two videos must share the same file extension
    video_match_size: bool = True           # Two videos must have an identical byte count
    # ── Merge tab ─────────────────────────────────────────────────────────────
    # All merge_* fields are owned by the Merge tab and are completely independent
    # of the duplicate-removal scan pipeline.
    merge_main_folder: str = ""               # consolidation target folder
    merge_source_folders: list = field(default_factory=list)  # list of source folder strings
    merge_mode: str = "destructive"           # "destructive" | "nondestructive"
    merge_keep_subfolder: bool = False        # True = preserve relative path structure
    merge_recursive: bool = True              # scan source subfolders recursively
    merge_include_videos: bool = False        # include video files in merge scan
    merge_move_sidecars: bool = True          # co-locate .xmp/.aae companions
    auto_update: bool = True                # Check for updates on startup
    skipped_update_versions: list = field(default_factory=list)  # Versions the user clicked "Skip" on (no popup)
    developer_mode: bool = False            # Show full error details / tracebacks
    cross_format_threshold_factor: float = 6.0  # pHash threshold multiplier for RAW vs JPEG pairs
    rotation_threshold_factor: float = 3.0     # pHash threshold multiplier for rotation-matched pairs
    # JPEG DCT re-encoding at a different orientation introduces up to ~6 bits of pHash
    # drift on photo-like images (quality=85).  factor=3.0 → rotation_thr = 2×3 = 6 → 100% coverage.
    report_page_size: int = 20                     # Groups per page in report viewer
    dark_mode: bool = False                      # Night theme (dark background)
    scan_speed: int = 5                          # 1=quality → 10=speed (quick-mode quality slider)
    scan_threads: int = 0                        # parallel hashing threads (0 = auto, drive-aware)
    io_parallelism: str = "auto"                 # "auto" | "ssd" | "hdd" — controls per-drive read concurrency
    hdd_thread_cap: int = 2                      # max parallel readers when drive is HDD (prevents seek-thrash & overheating)
    raw_use_embedded_thumb: bool = True          # Use rawpy.extract_thumb() for RAW hashing: 30-80x faster, and produces pHash that matches the camera-generated JPEG (same tone curve).
                                                 # Note: changes pHash values vs the old postprocess default — existing RAW cache entries hashed before this change will be treated as stale
                                                 # (their stored hash mode is not in media_decode.accepted_raw_modes()).  False = use rawpy.postprocess() demosaic (legacy behaviour, ~30 bit pHash offset).
    # ── Runaway-group safety net ─────────────────────────────────────────────
    # Single-linkage union-find can chain unrelated images together via 1-bit
    # pHash intermediates, which is common when a collection contains many
    # near-uniform images (blank screenshots, dark photos, document scans).
    # If a raw union-find bucket exceeds ``max_group_size``, scanner splits it
    # by requiring every member to pass the full ``_can_be_similar`` guard
    # against the bucket's medoid (chain-breaker).  Set to 0 to disable.
    max_group_size: int = 50
    # Calibrated on Canon EOS M100 CR2 vs camera JPEG (35 matched pairs, keep_all_formats=False):
    # max intra-group cross-format pHash = 12  (tone-mapped pairs with distinct processing)
    # min inter-group cross-format pHash = 20  → 8-bit safety gap
    # effective cross-format threshold  = 2 × 6 = 12  (covers all true pairs)
    # Note: rawpy postprocess() produces ~2× brighter output than camera JPEG engine;
    # histogram intersection collapses to 0.000-0.243 for true pairs → histogram
    # guard disabled for cross-format (_CROSS_FORMAT_HIST_FLOOR = 0.0 in scanner.py)


DEFAULTS = Settings()


def load_settings(path: Path) -> Settings:
    """Load settings from a JSON file, applying migrations for default changes.

    Returns fresh defaults if the file does not exist or cannot be parsed.

    Migration policy
    ----------------
    When a field's default value changes in code but the field has no UI control
    (the user cannot change it through the Settings panel), stale on-disk values
    would silently override the new default and break detection.  We detect this
    by comparing the file's ``settings_version`` to ``_SETTINGS_VERSION``:

    - ``settings_version`` absent or 0 → v0 file (written before versioning).
      Reset all v0→v1 migrated fields to their current code defaults.
    - ``settings_version`` == current → nothing to do; apply as-is.
    - ``settings_version`` > current → written by a newer build; unknown fields
      are already filtered out by the known-field guard below.
    """
    if not path.exists():
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        # Only apply known fields; ignore unknowns for forward-compatibility
        known = {f for f in Settings.__dataclass_fields__}  # type: ignore[attr-defined]
        filtered = {k: v for k, v in data.items() if k in known}
        s = Settings(**filtered)
        file_version = data.get("settings_version", 0)
        _migrate(s, data)
        if file_version < _SETTINGS_VERSION:
            save_settings(s, path)
        return s
    except Exception:
        return Settings()


def _migrate(s: Settings, raw_data: dict) -> None:
    """Apply in-place migrations based on the on-disk settings_version.

    ``raw_data`` is the raw dict read from JSON (used to detect absent keys).
    """
    file_version = raw_data.get("settings_version", 0)
    defaults = Settings.__new__(Settings)
    # Initialise defaults without calling __init__ so we can read field defaults
    # directly from the class without side effects.
    defaults = Settings()

    if file_version < 1:
        # v0 → v1 migrations
        # ── raw_use_embedded_thumb ──────────────────────────────────────────
        # Default changed from False to True in commit 925431d.  The field has
        # no UI control; any False in a v0 file is the old default, not an
        # intentional user choice.  Reset to the new default (True).
        if not s.raw_use_embedded_thumb:
            s.raw_use_embedded_thumb = defaults.raw_use_embedded_thumb  # True
        # ── cross_format_threshold_factor ───────────────────────────────────
        # Was never settable via the UI.  Calibration runs or manual JSON edits
        # may have left 2.0 in the file (the value used during iteration 3-4
        # calibration).  The correct production default is 6.0 (covers all true
        # RAW+JPEG pairs with an 8-bit safety gap to the inter-group minimum).
        # Any value below 4.0 produces a CF threshold of < 8 bits, which misses
        # pairs where rawpy postprocess gives up to 6-bit pHash drift.
        if s.cross_format_threshold_factor < 4.0:
            s.cross_format_threshold_factor = defaults.cross_format_threshold_factor  # 6.0

    if file_version < 2:
        # v1 -> v2: RAW comparison is on by default now.  It used to be an
        # Advanced-only switch that was off, so RAW files were skipped without
        # a word.  Files saved by older versions hold that old default.
        # Turned on only where it cannot put a camera JPEG in the trash: with
        # "keep all formats" off, a RAW + JPEG pair keeps just the RAW, and
        # that has to stay the user's own decision.
        if not s.use_rawpy and s.keep_all_formats:
            s.use_rawpy = True

    if file_version < 3:
        # v2 -> v3: a scan only shows what it found; moving is a step of its
        # own.  Version 1.0.0 had a switch for "move right after the scan".  It
        # is gone, but its value was still obeyed: files were moved without a
        # question, and no screen said why.
        s.dry_run = True

    if file_version < _SETTINGS_VERSION:
        s.settings_version = _SETTINGS_VERSION


def user_data_path(name: str) -> Path:
    """Where *name* (settings, scan history) is stored.

    From source: next to the code.  The installed app sits in Program Files,
    where a normal user may not write; there everything goes to
    %APPDATA%\\ImageDeduper, the folder the uninstaller asks about.  Older
    versions wrote next to the program, so such a file is copied over once.
    """
    beside_code = Path(__file__).parent / name
    if not getattr(sys, "frozen", False):
        return beside_code
    base = os.environ.get("APPDATA")
    folder = (Path(base) if base else Path.home() / "AppData" / "Roaming") / "ImageDeduper"
    target = folder / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if not target.exists() and beside_code.is_file():
            shutil.copyfile(beside_code, target)
    except OSError:
        pass
    return target


def save_settings(settings: Settings, path: Path) -> None:
    """Serialize settings to a JSON file (see user_data_path)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(asdict(settings), indent=2, ensure_ascii=False),
            encoding="utf-8", errors="backslashreplace",
        )
    except Exception:
        pass
