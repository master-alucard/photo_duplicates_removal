"""
info_texts.py — Help text for every settings parameter shown in the UI.
"""
from __future__ import annotations


def count_of(n: int, word: str) -> str:
    """``1 file``, ``2 files``, ``1,200 files``."""
    return f"{n:,} {word}{'' if n == 1 else 's'}"


HEIC_HINT = (
    "HEIC photos are usually fine. Windows needs two extensions from the "
    "Microsoft Store to show them: \"HEIF Image Extensions\" and \"HEVC Video "
    "Extensions\". Install both and scan again.")


def unread_notes(files, folders, video_note: str = "") -> "list[str]":
    """What a scan could not look at, one sentence for each kind."""
    notes = []
    if files:
        notes.append(f"{count_of(len(files), 'photo')} could not be read")
    if folders:
        shown = ", ".join(str(f) for f in list(folders)[:3])
        more = f" and {len(folders) - 3:,} more" if len(folders) > 3 else ""
        notes.append(f"{count_of(len(folders), 'folder')} could not be opened: {shown}{more}")
    if video_note:
        notes.append(video_note.rstrip("."))
    return notes


# Each entry: key -> (title, detailed_explanation)
INFO_TEXTS: dict[str, tuple[str, str]] = {
    "threshold": (
        "Similarity Threshold",
        "Controls how visually similar two images must be to be grouped together.\n\n"
        "Lower = stricter (fewer false positives, may miss some real duplicates)\n"
        "Higher = looser (catches more duplicates, risks grouping different images)\n\n"
        "Example: At threshold=10, a 4000x3000 original and its 800x600 preview "
        "will match. At threshold=5, only very close copies match.\n\n"
        "Recommended: 2-12. The default is 2; raise it in small steps if copies are missed."
    ),
    "preview_ratio": (
        "Preview Size Ratio",
        "The per-dimension ratio used to decide if an image is a 'preview' of another.\n\n"
        "An image is only considered a preview if BOTH its width AND height are strictly "
        "smaller than the original's width and height (multiplied by this ratio).\n\n"
        "Example: ratio=0.90 means an image must be less than 90% of the original in "
        "BOTH dimensions to be classified as a preview.\n\n"
        "This ratio is only used for smaller copies. Photos of the same size are "
        "compared by content: nearly identical ones, such as a light edit or the "
        "next shot of a burst, are offered as duplicates and one is kept.\n\n"
        "Recommended: 0.85-0.95."
    ),
    "series_tolerance_pct": (
        "Series Dimension Tolerance",
        "Percentage tolerance when comparing image dimensions for series detection.\n\n"
        "Similar images with the same resolution (within this tolerance) are treated as "
        "a 'series' (burst shots, edits, bracketed exposures) and all are kept. Nearly "
        "identical ones count as copies, and only one is kept.\n\n"
        "Example: tolerance=2% means a 4000x3000 and a 3992x2994 image are treated as "
        "the same resolution.\n\n"
        "Set to 0 for exact matching. Raise to 2-3% for cameras with slight variation.\n\n"
        "Recommended: 0-2%."
    ),
    "series_threshold_factor": (
        "Series Grouping Leniency",
        "Multiplier applied to the similarity threshold when comparing two images that "
        "have the same dimensions (potential series/burst shots).\n\n"
        "Same-size images from the same camera session may have slightly different "
        "hashes due to JPEG quality variation or minor edits. A factor >1 allows "
        "them to be grouped together. Series detection then keeps them all, unless "
        "they are nearly identical; of those only one is kept.\n\n"
        "Example: threshold=10, factor=2.0 → same-size images are compared at "
        "threshold=20 for grouping purposes.\n\n"
        "Lower values are safer (fewer grouping false-positives).\n"
        "Default: 1.0. Recommended: 1.0–2.5."
    ),
    "ar_tolerance_pct": (
        "Aspect Ratio Tolerance",
        "Maximum allowed difference in aspect ratio between two images before they are "
        "excluded from comparison entirely.\n\n"
        "This is a critical false-positive guard: a 6000x4000 landscape (AR=1.50) and "
        "a 3264x1832 portrait (AR=1.78) would produce similar pHash values due to "
        "rescaling, but their aspect ratio difference of 16% would exceed the default "
        "5% tolerance and prevent a false match.\n\n"
        "Formula: |AR_A - AR_B| / max(AR_A, AR_B) <= tolerance%\n\n"
        "Recommended: 3-8%."
    ),
    "dark_protection": (
        "Dark Image Protection",
        "Enable automatic tightening of the similarity threshold for dark images.\n\n"
        "Dark images (low mean brightness) tend to produce false matches because "
        "pHash has less visual information to work with when most pixels are near-black.\n\n"
        "When enabled: if either image's mean brightness is below the Dark Threshold, "
        "the pHash threshold is multiplied by the Dark Tighten Factor (e.g., 0.5 = half).\n\n"
        "Recommended: ON for general photo libraries."
    ),
    "dark_protection_strength": (
        "Protection Strength",
        "How strongly Dark Image Protection tightens the match for dark photos.\n\n"
        "1 = mild, 10 = strongest. A higher value treats more photos as dark and "
        "compares them more strictly.\n\n"
        "Only used when Dark Image Protection is on.\n\n"
        "Default: 5."
    ),
    "dark_threshold": (
        "Dark Image Threshold",
        "Mean pixel brightness (0-255) below which an image is considered 'dark' and "
        "triggers the tighter similarity threshold.\n\n"
        "Example: threshold=40 means images with average brightness below 40/255 "
        "(about 16% brightness) are considered dark.\n\n"
        "Only used when Dark Protection is enabled.\n\n"
        "Recommended: 30-50."
    ),
    "dark_tighten_factor": (
        "Dark Tighten Factor",
        "Multiplier applied to the pHash threshold when a dark image is detected.\n\n"
        "Example: factor=0.5 with threshold=10 means dark images must have a pHash "
        "distance of 5 or less to be grouped (instead of 10).\n\n"
        "Lower values = stricter matching for dark images.\n"
        "Range: 0.1 (very strict) to 1.0 (no tightening)\n\n"
        "Recommended: 0.4-0.6."
    ),
    "use_dual_hash": (
        "Dual Hash (dHash)",
        "Enable a second perceptual hash (dHash) as an additional verification step.\n\n"
        "dHash detects gradient changes between adjacent pixels, making it sensitive to "
        "different kinds of visual differences than pHash.\n\n"
        "When enabled: both pHash AND dHash must pass their thresholds for two images "
        "to be considered similar. This significantly reduces false positives with minimal "
        "impact on true positive detection.\n\n"
        "dHash threshold = pHash threshold * 1.5\n\n"
        "Recommended: ON."
    ),
    "use_histogram": (
        "Histogram Intersection Guard",
        "Enable color histogram comparison as a final verification step.\n\n"
        "Computes a 96-bin RGB histogram (32 bins per channel) for each image and "
        "measures how similar the color distributions are.\n\n"
        "This prevents false matches between images that have similar hashes but "
        "very different color palettes (e.g., a photo of snow vs. a photo of a white wall).\n\n"
        "Intersection similarity must be >= Minimum Histogram Similarity to proceed.\n\n"
        "Recommended: ON."
    ),
    "hist_min_similarity": (
        "Minimum Histogram Similarity",
        "Minimum color histogram intersection similarity (0.0-1.0) required for "
        "two images to be considered duplicates.\n\n"
        "Histogram intersection = sum(min(bin_A, bin_B)) / total_pixels\n\n"
        "1.0 = identical color distributions\n"
        "0.7 = moderately similar (default)\n"
        "0.5 = only broadly similar colors required\n\n"
        "Example: A photo of a sunset (orange/red dominant) and a photo of a forest "
        "(green dominant) would score ~0.3 and be correctly excluded.\n\n"
        "Recommended: 0.65-0.80."
    ),
    "brightness_max_diff": (
        "Max Brightness Difference",
        "Maximum allowed difference in mean pixel brightness (0-255) between two images.\n\n"
        "This guard prevents matching a bright outdoor photo with a dark indoor one, "
        "even if their structural hashes happen to be similar.\n\n"
        "Example: diff=60 means two images must have mean brightness within 60 units "
        "of each other. An image with mean brightness 200 won't match one with 130.\n\n"
        "Recommended: 40-80."
    ),
    "use_rawpy": (
        "RAW Photos",
        "Reads RAW camera files and compares them like any other photo.\n\n"
        "Formats: CR2, CR3, CRW, NEF, NRW, ARW, SR2, SRF, DNG, RAF, ORF, RW2, "
        "PEF, SRW, X3F, 3FR, IIQ, ERF, MRW, KDC, DCR, MEF, MOS, GPR and more.\n\n"
        "ON (default): RAW files are compared with each other and with your JPEG, "
        "HEIC and TIFF photos by what they show, even when the file names differ.  "
        "The picture the camera stored inside the RAW file is used when there is "
        "one, which is fast and matches the camera's own JPEG.\n\n"
        "OFF: a RAW file is only paired with a photo of the same name "
        "(IMG_1234.CR2 + IMG_1234.jpg).  All other RAW files are left alone.\n\n"
        "What happens with a RAW + JPEG pair:\n"
        "  \u2022 Keep All Formats ON: both are kept.\n"
        "  \u2022 Keep All Formats OFF: the RAW is kept, the JPEG is a duplicate.\n\n"
        "RAW support (rawpy) is built into the installed app.\n\n"
        "Recommended: ON."
    ),
    "keep_strategy": (
        "Keep Strategy",
        "Determines which image is kept as the 'original' when duplicates are found.\n\n"
        "'pixels' (default): Keep the image with the most pixels (highest resolution). "
        "Best for quality-focused libraries where you always want the largest version.\n\n"
        "'oldest': Keep the image with the oldest file date (last modified, or the date source chosen in Settings). "
        "Best for chronological organization where the first version is the 'master'.\n\n"
        "Both strategies keep all photos of a series: same size and similar, but not "
        "nearly identical."
    ),
    "keep_all_formats": (
        "Keep All Formats",
        "When enabled, keeps the best representative of each file format, but ONLY for "
        "images that have the same (largest) resolution as the group's best image.\n\n"
        "Example: If a group contains IMG_1234.jpg (4000x3000), IMG_1234.png (4000x3000), "
        "and IMG_1234_thumb.jpg (800x600):\n"
        "  - OFF: Keep only one of the full-size files (the larger one, usually the "
        "PNG), trash the others\n"
        "  - ON: Keep both IMG_1234.jpg AND IMG_1234.png (same full size), "
        "trash only the thumbnail\n\n"
        "Smaller versions in alternative formats are still treated as previews "
        "and moved to trash regardless of this setting.\n\n"
        "Useful when you intentionally keep a PNG for editing and a JPEG for sharing.\n\n"
        "A RAW file and its JPEG are recognised as the same photo, but with this "
        "option ON both stay and no group is shown for them; the result says how "
        "many there were.  Turn it OFF to see them as duplicates (the RAW is kept).\n\n"
        "Recommended: ON (default)."
    ),
    "exact_duplicate_prepass": (
        "Skip re-hashing exact copies",
        "On by default.\n\n"
        "Literal copies of a file - a folder duplicated onto a second "
        "drive, an import run twice, \"IMG_2201 (1).jpg\" - are found by "
        "comparing the files themselves, and only one of each set is "
        "decoded and hashed. The rest reuse that result.\n\n"
        "This changes speed, not results: identical bytes produce identical "
        "hashes either way.\n\n"
        "Files whose size is unique are never opened, so the check costs "
        "nothing on a library without copies. Turn it off only to rule it "
        "out while diagnosing a scan.\n\n"
        "Applies to images only. Video duplicate detection always checks "
        "exact byte content as one of its signals, independent of this "
        "setting -- see \"Find Video Duplicates\" above."
    ),
    "apply_remembered_nonduplicates": (
        "Remembered non-duplicates",
        "On by default.\n\n"
        "In the review screen, \"Not a duplicate\" records a pair of files as "
        "unrelated. Later scans keep that decision: the file stays on the keep "
        "side instead of being proposed for the trash again.\n\n"
        "A decision is about the pair, not the file. Saying A is not a "
        "duplicate of B says nothing about A and C, so C is still matched "
        "normally.\n\n"
        "If a remembered file is replaced by one of a different size the "
        "decision is dropped and the pair is shown again, because it was made "
        "about different content.\n\n"
        "Turning this off shows every match again without forgetting anything. "
        "Use Forget all to clear the list."
    ),
    "use_os_trash": (
        "Send to Recycle Bin",
        "Off by default.\n\n"
        "When off, removed files move to <output>/trash/. That is what makes "
        "Revert work — the app knows exactly where every file went.\n\n"
        "When on, files go to the operating system Recycle Bin instead. That is "
        "more familiar, but the app can no longer restore them: Revert skips "
        "those entries and you recover them from the Recycle Bin yourself.\n\n"
        "Windows has no Recycle Bin for network folders and USB sticks and would "
        "delete those files for good, just like a file that is too large for it. "
        "Such files go to the trash folder instead, and the result says so.\n\n"
        "The trash step of the Merge tab always uses trash folders, whatever is "
        "set here, so that it can be reverted."
    ),
    "prefer_rich_metadata": (
        "Prefer Rich Metadata",
        "When two images have identical resolution and format, prefer the one that "
        "still has its EXIF metadata (camera model, GPS, lens info, etc.).\n\n"
        "Copies sent through messengers often lose it. A copy with less than half "
        "of the fields of the other one counts as such; a small difference does "
        "not matter.\n\n"
        "Tie-breaking order: resolution (if pixels strategy) or date (if oldest), "
        "then metadata, then file size.\n\n"
        "Recommended: ON."
    ),
    "collect_metadata": (
        "Collect EXIF Metadata",
        "Read EXIF metadata from each image during scanning.\n\n"
        "Collected data includes: camera model, lens, ISO, aperture, shutter speed, "
        "GPS coordinates, date/time, and other technical details.\n\n"
        "Used for:\n"
        "  - Rich metadata display in reports and the in-app viewer\n"
        "  - Prefer Rich Metadata tie-breaking\n"
        "  - Metadata export (CSV)\n"
        "  - Sort by EXIF date\n\n"
        "Adds ~15% to scan time. Recommended: ON."
    ),
    "export_csv": (
        "Export Metadata CSV",
        "Write a metadata_export.csv file to the output folder after scanning.\n\n"
        "The CSV contains one row per image in each duplicate group, with columns for:\n"
        "group_id, role (original/preview), filename, path, width, height, "
        "file_size_kb, date_taken, camera_model, lens, iso, aperture, "
        "shutter_speed, and more.\n\n"
        "Useful for batch review in Excel or other spreadsheet tools.\n\n"
        "Recommended: ON."
    ),
    "extended_report": (
        "Extended HTML Report",
        "Include a full EXIF metadata section for each image in the HTML report.\n\n"
        "When enabled, each image card in the report shows a collapsible metadata "
        "panel with all available EXIF fields.\n\n"
        "This makes the report significantly larger (file size) and slower to generate "
        "for large libraries, but provides complete technical information inline.\n\n"
        "Recommended: OFF for large libraries, ON for detailed review."
    ),
    "sort_by_filename_date": (
        "Sort by Filename Date",
        "Extract dates embedded in filenames and use them for sorting within groups.\n\n"
        "Detected patterns include:\n"
        "  - 2024-03-15 or 20240315\n"
        "  - IMG_20240315_120000\n"
        "  - DSC_20240315\n"
        "  - Screenshot_2024-03-15\n\n"
        "When enabled, images within a group are sorted chronologically by filename date "
        "before applying the keep strategy.\n\n"
        "Recommended: ON for phone camera libraries."
    ),
    "sort_by_exif_date": (
        "Sort by EXIF Date",
        "Which date decides what the oldest copy is. It is only used with the "
        "'oldest' keep strategy.\n\n"
        "File date: when the file was last modified.\n"
        "Filename: a date in the file name.\n"
        "EXIF: the time the photo was taken, as stored by the camera.\n\n"
        "A photo without such a date counts with its file date.\n\n"
        "Recommended: ON for DSLR/mirrorless camera libraries."
    ),
    "min_dimension": (
        "Minimum Dimension Filter",
        "Skip images where the longest dimension is smaller than this value (in pixels).\n\n"
        "Example: min_dimension=200 will skip 150x100 thumbnails but include "
        "300x200 images.\n\n"
        "Useful for ignoring tiny icons, favicons, or decorative images that are "
        "too small to be meaningful originals.\n\n"
        "Set to 0 to disable (include all sizes).\n\n"
        "Recommended: 100-300 for photo libraries, 0 for general use."
    ),
    "recursive": (
        "Recursive Subfolder Scan",
        "When enabled, scans all subfolders of the source directory.\n\n"
        "When disabled, only scans the top-level source directory.\n\n"
        "Most photo libraries are organized into subfolders by date, event, or album, "
        "so recursive scanning is usually the right choice.\n\n"
        "The output folder and its subfolders (results/, trash/) are automatically "
        "excluded from scanning even in recursive mode. So are Recycle Bins and "
        "trash folders that this app has filled.\n\n"
        "Recommended: ON."
    ),
    "skip_names": (
        "Skip Folder Names",
        "Comma-separated list of folder names to skip during scanning.\n\n"
        "Any folder matching one of these names (case-sensitive) will be completely "
        "skipped, along with all its subfolders.\n\n"
        "Default: .thumbnails, thumbs, @eaDir, Thumbs\n\n"
        "Common additions:\n"
        "  - .Trash (Linux trash)\n"
        "  - .DS_Store (macOS)\n"
        "  - __pycache__ (Python)\n"
        "  - node_modules (JavaScript)\n\n"
        "Note: The output folder is always skipped automatically."
    ),
    "dry_run": (
        "Dry Run Mode",
        "When enabled, performs the full scan and generates the report but does NOT "
        "move any files.\n\n"
        "Workflow:\n"
        "  1. Enable Dry Run and click Start Scan\n"
        "  2. Review the HTML report — it shows exactly what would be kept vs trashed\n"
        "  3. If the results look correct, click 'Move Duplicates' in the toolbar "
        "to apply the changes (no need to rescan)\n"
        "  4. Or adjust settings and scan again\n\n"
        "Files remain in their original locations until you click 'Move Duplicates'.\n\n"
        "Recommended: ON for first-time use of a new source folder."
    ),
    "date_folder_format": (
        "Date Folder Format",
        "strftime format string used to name the date subfolders.\n\n"
        "Common formats:\n"
        "  %Y-%m      → 2024-03  (year-month, one folder per month)\n"
        "  %Y/%m      → 2024/03  (nested year/month folders)\n"
        "  %Y-%m-%d   → 2024-03-15  (one folder per day)\n"
        "  %Y         → 2024  (one folder per year)\n\n"
        "Used by the Organize-by-Date tab to name each subfolder."
    ),
    "disable_series": (
        "Disable Series Detection",
        "Burst shots and photos taken right after each other look almost the same. "
        "Series detection recognises such a row by its equal picture size and keeps "
        "all of it.\n\n"
        "When this is ticked, photos of a series are treated like any other "
        "duplicates: one is kept and the others are offered for the trash.\n\n"
        "Recommended: OFF. Tick it only when you want to thin out bursts, and look "
        "at the groups before you move anything."
    ),
    "ambiguous_detection": (
        "Ambiguous Match Detection",
        "When enabled, images that are similar but not confidently duplicates are "
        "grouped into separate 'uncertain' groups for manual review.\n\n"
        "A pair is flagged as ambiguous when their pHash distance is BETWEEN the normal "
        "Similarity Threshold and (Threshold × Ambiguous Factor).\n\n"
        "Example: threshold=12, factor=1.5 → pairs with pHash distance 13–18 are "
        "flagged as ambiguous.\n\n"
        "Ambiguous groups are shown with an orange warning badge in the report. "
        "No files are moved from ambiguous groups — you must decide manually.\n\n"
        "Only singletons (images not already in a regular duplicate group) are checked.\n\n"
        "Recommended: OFF for automated runs, ON for careful manual review."
    ),
    "ambiguous_threshold_factor": (
        "Ambiguous Threshold Factor",
        "Multiplier on the Similarity Threshold that defines the upper bound of the "
        "'uncertain' similarity zone.\n\n"
        "Pairs with pHash distance in (threshold, threshold × factor] are marked ambiguous.\n\n"
        "Example: threshold=12, factor=1.5 → ambiguous zone is distance 13–18.\n\n"
        "Lower factor = narrower ambiguous zone (fewer borderline matches flagged).\n"
        "Higher factor = wider zone (more potential matches surfaced for review).\n\n"
        "Only active when Ambiguous Match Detection is enabled.\n\n"
        "Recommended: 1.3–2.0."
    ),
    "mode": (
        "Quick vs Advanced Mode",
        "Quick mode shows only the essential options: source folder, output folder, "
        "and dry run checkbox. All other settings use their saved defaults.\n\n"
        "Advanced mode exposes all detection parameters, keep strategy, metadata "
        "options, and filter settings.\n\n"
        "Your settings are preserved when switching between modes."
    ),

    # ── Organize by Date tab ──────────────────────────────────────────────
    "date_org_op": (
        "Move vs Copy",
        "Choose how files are placed into date subfolders:\n\n"
        "  • Move — relocates the file (source folder is changed). "
        "Faster on the same drive, but the original layout is lost.\n"
        "  • Copy — duplicates the file into the destination, leaving the "
        "source untouched. Needs twice the disk space.\n\n"
        "Tip: Use 'Dry run' first to check the result, then run with 'Move'. "
        "Copy followed by Move leaves two copies of every photo."
    ),
    "date_org_in_place": (
        "Organize in Place vs to Output",
        "  • Organize in original folder — date subfolders are created inside "
        "the source folder itself. Best for libraries already in place that "
        "you want to tidy without moving them anywhere.\n"
        "  • Use a separate destination — files are placed in a clean output "
        "folder. The source folder is left as a flat list (when copying) or "
        "emptied (when moving).\n\n"
        "When 'Copy' is selected, the source folder is never modified."
    ),
    "date_org_use_exif": (
        "Use EXIF DateTimeOriginal",
        "Highest-priority date source — actual capture time stored by the camera. "
        "Available for JPEG, TIFF, and most RAW formats from real cameras.\n\n"
        "Falls back to 'Filename date' or 'File modified time' if the EXIF tag is "
        "missing or unreadable.\n\n"
        "Recommended: ON for camera/phone photo libraries."
    ),
    "date_org_use_filename": (
        "Use Filename Date",
        "Second-priority date source — extracts dates embedded in filenames such as "
        "IMG_20240315_120000.jpg, or Screenshot_2024-03-15.png. Videos are not organized.\n\n"
        "Useful for screenshots, scanned photos, and downloaded files where EXIF "
        "is missing but the filename contains a date.\n\n"
        "Recommended: ON."
    ),
    "date_org_use_mtime": (
        "Use File Modified Time",
        "Last-resort date source — uses the file's last modification timestamp "
        "from the filesystem. Always available but unreliable: copying or "
        "transferring files often resets mtime to the date of the copy.\n\n"
        "Disable this if you prefer files with no detectable date to land in "
        "the 'unknown date' folder rather than under the wrong year.\n\n"
        "Recommended: ON as a fallback, OFF if you only trust EXIF."
    ),
    "date_org_unknown_folder": (
        "Unknown Date Folder Name",
        "Subfolder name used for files where every enabled date source returned "
        "nothing (no EXIF, no filename date, mtime disabled or unreadable).\n\n"
        "Default: 'unknown_date'.\n\n"
        "Use a name that's easy to spot afterwards so you can manually sort "
        "those files later if needed."
    ),
    "date_org_conflict": (
        "Conflict Policy",
        "What to do when a file with the same name already exists in the target "
        "date subfolder:\n\n"
        "  • Rename — append _1, _2, … to the new file's stem (default, safe).\n"
        "  • Skip — leave the existing file in place; the source file is NOT moved.\n"
        "  • Overwrite — replace a file that was there before. Photos of the same run "
        "are never replaced; the second one gets _1.\n\n"
        "Recommended: Rename for safety. Use Overwrite only when re-running on "
        "the same source folder where you trust the source is authoritative."
    ),
    "date_org_recursive": (
        "Recursive Subfolder Scan",
        "When enabled, every subfolder under the source folder is scanned and "
        "all matching files get organized into the destination.\n\n"
        "When disabled, only the top-level directory is scanned.\n\n"
        "Recommended: ON for messy collections, OFF for one-folder cleanup."
    ),
    "date_org_include_raw": (
        "Include RAW Files",
        "When enabled, RAW formats (CR2, CR3, NEF, ARW, DNG, RAF, ORF, RW2, "
        "PEF, SRW, X3F, 3FR) are organized alongside JPEG/PNG.\n\n"
        "When disabled, RAW files are left exactly where they are.\n\n"
        "Tip: Keep this ON together with 'Move sidecars (.xmp/.aae)' so RAW "
        "edits stay attached to their RAW files."
    ),
    "date_org_move_sidecars": (
        "Move/Copy Sidecars (.xmp / .aae)",
        "When enabled, .xmp (RAW edit metadata) and .aae (iPhone Live Photo / "
        "edit metadata) files that share an image's stem are relocated alongside "
        "the image file.\n\n"
        "An .xmp shared by a RAW and a JPEG belongs to the RAW: it goes where "
        "the RAW goes, and stays when RAW files are not included.\n\n"
        "Without this, your RAW edits and Live Photo metadata would be left "
        "behind in the source folder when you organize.\n\n"
        "Recommended: ON."
    ),
    "date_org_dry_run": (
        "Dry Run (Preview Only)",
        "When enabled, NO files are moved or copied. The operation runs to "
        "completion and reports exactly what would happen, so you can verify "
        "the date detection and target folders before committing.\n\n"
        "Disable this checkbox to actually perform the operation.\n\n"
        "The first time you organize a folder, leave Dry Run ON, scan, then "
        "review the per-folder counts before turning it OFF."
    ),
    "include_videos": (
        "Find Video Duplicates",
        "When enabled, the scan also looks for duplicate videos in the source "
        "folder.\n\n"
        "Identical files are always found.  How other videos are compared "
        "depends on the options below.\n\n"
        "Supported formats: MP4, MOV, AVI, MKV, WMV, M4V, WebM, FLV, 3GP, "
        "TS/MTS/M2TS, MPG/MPEG, and more.\n\n"
        "The first scan of a folder reads the videos once.  On an SSD that takes "
        "up to about half a second per clip, on a hard disk longer.  The results "
        "are remembered, so the next scans are much faster."
    ),
    "video_match_content": (
        "Compare Picture and Sound",
        "Compares what the videos show and how they sound.  This finds copies "
        "that were converted to another format, compressed (WhatsApp, Telegram), "
        "or made smaller, even though their size and file type differ.\n\n"
        "ON (default): every pair of videos of similar length is compared.\n\n"
        "OFF: only videos that share the format and / or the exact file size are "
        "compared, as chosen below.\n\n"
        "Some pairs are never marked as duplicates on their own.  They are shown "
        "for you to decide:\n"
        "  \u2022 one copy has no sound,\n"
        "  \u2022 one copy was cropped or has different colours,\n"
        "  \u2022 the picture hardly moves, or is too dark to compare.\n\n"
        "Videos of clearly different length (a trimmed clip) or with a different "
        "soundtrack count as different videos."
    ),
    "video_match_format": (
        "Same Video Format",
        "Only compares videos that have the same file extension (for example, both "
        ".mp4).\n\n"
        "Used only when \"Compare picture and sound\" is OFF.  At least one of "
        "\"Same format\" and \"Same file size\" is on in that case."
    ),
    "video_match_size": (
        "Same File Size",
        "Only compares videos that have exactly the same size in bytes.  This is "
        "fast, but converted or compressed copies are missed, because their size "
        "is always different.\n\n"
        "Used only when \"Compare picture and sound\" is OFF.  At least one of "
        "\"Same format\" and \"Same file size\" is on in that case."
    ),
    "video_use_thumb": (
        "Show Video Thumbnails",
        "Shows a picture from each video in the review screen.\n\n"
        "This does not change which videos are found.  Turn it off to skip "
        "creating the pictures if that is slow on your computer."
    ),
    "merge_keep_subfolder": (
        "Keep Subfolder Structure (Merge tab)",
        "When enabled, each file moved or copied to the main folder preserves "
        "its path relative to its source folder.  For example, "
        "src1/Photos/2024/x.jpg lands at main/Photos/2024/x.jpg.\n\n"
        "When disabled, all files flatten into the main folder root.  Name "
        "collisions are resolved by appending a numeric suffix "
        "(x.jpg -> x_1.jpg, x_2.jpg) -- files are never overwritten.\n\n"
        "ON is appropriate when source folders share a meaningful layout you "
        "want preserved in main.  OFF is appropriate when main folder should "
        "be a single flat consolidation."
    ),
}
