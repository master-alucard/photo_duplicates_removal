"""
media_formats.py -- the one list of file types the app knows about.

These sets used to be written out by hand in scanner.py, mover.py and
merger.py, and the folder counters in main.py / library_tab.py only looked at
one of them.  The copies drifted: a RAW type accepted in one place was
invisible in another, and a folder of videos or RAW files was announced as
"0 images found" before the scan even started.  Everything imports from here
now, so adding a format is a one-line change.

No third-party imports: this module must stay importable from anywhere.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

# Formats Pillow opens by itself.
_PILLOW_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".webp",
    ".tiff", ".tif", ".gif", ".avif", ".jp2", ".mpo",
})

# HEIF family: phones (.heic/.heif) and Canon / Sony cameras (.hif).
# Pillow has no decoder for these; see media_decode.register_heif().
HEIF_EXTENSIONS = frozenset({".heic", ".heif", ".hif"})

IMAGE_EXTENSIONS = _PILLOW_EXTENSIONS | HEIF_EXTENSIONS

# Every still-photo RAW container LibRaw reads, by brand.
RAW_EXTENSIONS = frozenset({
    ".cr2", ".cr3", ".crw",             # Canon
    ".nef", ".nrw",                     # Nikon
    ".arw", ".srf", ".sr2", ".arq",     # Sony
    ".dng",                             # Adobe / Pixel / iPhone ProRAW / Leica / drones
    ".raf",                             # Fujifilm
    ".orf", ".ori",                     # Olympus / OM System
    ".rw2", ".raw",                     # Panasonic (and old Leica .raw)
    ".rwl",                             # Leica
    ".pef", ".ptx",                     # Pentax
    ".srw",                             # Samsung
    ".x3f",                             # Sigma
    ".3fr", ".fff",                     # Hasselblad / Imacon
    ".iiq", ".cap",                     # Phase One
    ".mos", ".mef",                     # Leaf / Mamiya
    ".mrw",                             # Minolta
    ".erf",                             # Epson
    ".dcr", ".kdc", ".k25", ".dcs",     # Kodak
    ".gpr",                             # GoPro
    ".bay",                             # Casio
})

VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".m4v", ".webm",
    ".flv", ".3gp", ".3g2", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg",
    ".rm", ".rmvb", ".vob", ".divx", ".asf", ".f4v", ".ogv", ".insv",
})


# Different endings of one and the same format.
_SAME_FORMAT = {".jpeg": ".jpg", ".jpe": ".jpg", ".jfif": ".jpg", ".tiff": ".tif",
                ".heif": ".heic", ".hif": ".heic"}


def format_of(path: "Path | str") -> str:
    """The file type as "Keep all formats" means it: .jpeg is .jpg."""
    ext = suffix_of(path)
    return _SAME_FORMAT.get(ext, ext)


def suffix_of(path: "Path | str") -> str:
    return os.path.splitext(str(path))[1].lower()


def is_raw(path: "Path | str") -> bool:
    return suffix_of(path) in RAW_EXTENSIONS


def is_heif(path: "Path | str") -> bool:
    return suffix_of(path) in HEIF_EXTENSIONS


def is_video(path: "Path | str") -> bool:
    return suffix_of(path) in VIDEO_EXTENSIONS


def count_media(
    folder: "Path | str",
    recursive: bool = True,
    skip_names: "Iterable[str]" = (),
    stop_flag: "Optional[list]" = None,
) -> "dict[str, int]":
    """Count what a scan of *folder* would look at, by file name only.

    Returns ``{"photos": n, "raw": n, "videos": n}``.  Unreadable subfolders
    are skipped, exactly as the scan itself does.
    """
    skip = set(skip_names)
    counts = {"photos": 0, "raw": 0, "videos": 0}

    def _tally(names: "Iterable[str]") -> None:
        for name in names:
            ext = suffix_of(name)
            if ext in IMAGE_EXTENSIONS:
                counts["photos"] += 1
            elif ext in RAW_EXTENSIONS:
                counts["raw"] += 1
            elif ext in VIDEO_EXTENSIONS:
                counts["videos"] += 1

    if recursive:
        for _root, dirs, files in os.walk(folder):
            if stop_flag and stop_flag[0]:
                break
            dirs[:] = [d for d in dirs if d not in skip]
            _tally(files)
    else:
        try:
            with os.scandir(folder) as it:
                _tally(e.name for e in it if e.is_file())
        except OSError:
            pass
    return counts


def describe_counts(counts: "dict[str, int]", raw_on: bool = True,
                    videos_on: bool = True) -> str:
    """One readable line: "1,204 photos, 56 RAW, 78 videos".

    File types that are switched off are named as such instead of being left
    out, so a user can see why files in the folder will not be compared.
    """
    parts = []
    n = counts.get("photos", 0)
    if n or not (counts.get("raw") or counts.get("videos")):
        parts.append(f"{n:,} photo{'' if n == 1 else 's'}")
    n = counts.get("raw", 0)
    if n:
        parts.append(f"{n:,} RAW" + ("" if raw_on else " (off)"))
    n = counts.get("videos", 0)
    if n:
        parts.append(f"{n:,} video{'' if n == 1 else 's'}"
                     + ("" if videos_on else " (off)"))
    return ", ".join(parts)
