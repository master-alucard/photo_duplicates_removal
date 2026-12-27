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
from typing import Collection, Iterable, Optional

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
    skip_paths: "Collection[Path]" = (),
) -> "dict[str, int]":
    """Count what a scan of *folder* would look at, by file name only.

    Returns ``{"photos": n, "raw": n, "videos": n}``.  Unreadable subfolders
    are skipped, exactly as the scan itself does.
    """
    skip = set(skip_names)
    # Looking up the real path of every folder is slow: only where the name fits.
    skip_path_names = {p.name.lower() for p in skip_paths}

    def _wanted(root: str, d: str) -> bool:
        return d not in skip and not (
            d.lower() in skip_path_names and Path(root, d).resolve() in skip_paths)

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
        for root, dirs, files in os.walk(folder):
            if stop_flag and stop_flag[0]:
                break
            dirs[:] = [d for d in dirs if _wanted(root, d)]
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


# Windows keeps these closed on every drive; that is no news for anybody.
_ALWAYS_CLOSED = {"system volume information", "$recycle.bin"}


def skip_name_set(settings) -> "set[str]":
    """The folder names of the "Skip folder names" field."""
    return {s.strip() for s in settings.skip_names.split(",") if s.strip()}


def walk_files(folder: Path, extensions: "Collection[str]", recursive: bool = True,
               skip_paths: "Collection[Path]" = (), skip_names: "Collection[str]" = (),
               lost: "Optional[list[Path]]" = None) -> "list[tuple[Path, Path]]":
    """``(real folder, file)`` for every file of these types in *folder*.

    A subfolder that cannot be opened is added to *lost*: without that its
    photos look as if they did not exist.  When *folder* itself cannot be read,
    or its drive goes away meanwhile, this raises OSError.
    """
    folder = Path(folder)
    closed: "list[Path]" = []

    def failed(exc: OSError) -> None:
        where = Path(exc.filename or folder)
        if where == folder:
            raise exc
        closed.append(where)

    found = []
    for root, dirs, files in os.walk(folder, onerror=failed):
        real = Path(root).resolve()
        found += [(real, Path(root) / f) for f in files if suffix_of(f) in extensions]
        if not recursive:
            break
        dirs[:] = [d for d in dirs if d not in skip_names
                   and (real / d).resolve() not in skip_paths]
    if closed and not folder.exists():
        raise OSError(f"The drive or folder is no longer available: {folder}")
    if lost is not None:
        lost += [p for p in closed
                 if not _ALWAYS_CLOSED & {part.lower() for part in p.parts}]
    return found


def real_names(paths: "Iterable[Path]") -> "list[str]":
    """The one true path of each file, whatever link or drive led to it.

    Only folders are looked up, each once: asking for every file is slow.
    """
    folders: "dict[Path, Path]" = {}
    names = []
    for p in map(Path, paths):
        if p.parent not in folders:
            folders[p.parent] = p.parent.resolve()
        names.append(str(folders[p.parent] / p.name))
    return names
