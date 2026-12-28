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

import json
import os
import re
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
    removed = RemovedFolders()
    # Looking up the real path of every folder is slow: only where the name fits.
    skip_path_names = {p.name.lower() for p in skip_paths}

    def _wanted(root: str, d: str) -> bool:
        return d not in skip and not removed.holds(root, d) and not (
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

# Where Windows, network storage and other systems keep deleted files.  What
# lies there is not a copy: the scan would keep it and offer the real photo.
_BIN_FOLDERS = _ALWAYS_CLOSED | {
    "recycler", "recycled", "#recycle", "@recycle", "$recycle", ".trashes"}

TRASH_FOLDER = "trash"
# Written into trash folders that have no undo log next to them (Merge).
TRASH_NOTE = "moved here by Image Deduper.txt"
UNDO_LOG = "operations_log"


def _logs_trash(log: Path) -> bool:
    """True when this undo log is about duplicates, or cannot be read."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    if log.suffix.lower() != ".json":           # the journal, one move per line
        return '"type": "trash"' in text or '"type": "preview"' in text
    try:
        return any(op.get("type") in ("trash", "preview")
                   for op in json.loads(text)["operations"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return True


class RemovedFolders:
    """Recognises folders whose files were deleted already, by their place.

    That is every Recycle Bin, and a folder "trash" the app itself has filled:
    an undo log next to it says so, or the note of a merge in it.  A folder the
    user has named "trash" is a folder like any other, also when the log of an
    Organize by Date is next to it.
    """

    def __init__(self) -> None:
        self._merged: "set[str]" = set()    # trash folders named in undo logs

    def holds(self, parent: "str | Path", name: str) -> bool:
        """True when the folder *name* in *parent* is one of these."""
        low = name.lower()
        if low in _BIN_FOLDERS or low.startswith(".trash-"):
            return True
        if not re.fullmatch(TRASH_FOLDER + r"(_\d+)?", low):
            return False
        try:
            return (os.path.exists(os.path.join(parent, name, TRASH_NOTE))
                    or low == TRASH_FOLDER and any(_logs_trash(Path(parent, n)) for n in os.listdir(parent)
                           if n.lower().startswith(UNDO_LOG)))
        except OSError:
            return False

    def learn(self, folder: "str | Path", files: "Iterable[str]") -> None:
        """Read the undo logs among *files*.  Merges up to version 1.4.3 left
        no note in the trash folders next to the source files."""
        for name in files:
            if name.lower().startswith(UNDO_LOG) and name.lower().endswith(".json"):
                try:
                    data = json.loads(Path(folder, name).read_text(encoding="utf-8"))
                    self._merged.update(
                        os.path.normcase(os.path.dirname(op["to"]))
                        for op in data["operations"] if op.get("type") == "merge_trash")
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    pass

    def was_merged(self, path: Path) -> bool:
        """True for a file in a trash folder that :meth:`learn` has found."""
        return bool(self._merged) and any(
            os.path.normcase(str(p)) in self._merged for p in path.parents)


def skip_name_set(settings) -> "set[str]":
    """The folder names of the "Skip folder names" field."""
    return {s.strip() for s in settings.skip_names.split(",") if s.strip()}


def walk_files(folder: Path, extensions: "Collection[str]", recursive: bool = True,
               skip_paths: "Collection[Path]" = (), skip_names: "Collection[str]" = (),
               lost: "Optional[list[Path]]" = None) -> "list[tuple[Path, Path]]":
    """``(real folder, file)`` for every file of these types in *folder*.

    A subfolder that cannot be opened is added to *lost*: without that its
    photos look as if they did not exist.  When *folder* itself cannot be read,
    or its drive goes away meanwhile, this raises OSError.  Recycle Bins and
    the app's own trash folders are left out, see :class:`RemovedFolders`.
    """
    folder = Path(folder)
    closed: "list[Path]" = []

    def failed(exc: OSError) -> None:
        where = Path(exc.filename or folder)
        if where == folder:
            raise exc
        closed.append(where)

    found = []
    removed = RemovedFolders()
    for root, dirs, files in os.walk(folder, onerror=failed):
        real = Path(root).resolve()
        removed.learn(root, files)
        found += [(real, Path(root) / f) for f in files if suffix_of(f) in extensions]
        if not recursive:
            break
        dirs[:] = [d for d in dirs if d not in skip_names
                   and not removed.holds(root, d)
                   and (real / d).resolve() not in skip_paths]
    found = [(real, path) for real, path in found if not removed.was_merged(path)]
    if closed and not folder.exists():
        raise OSError(f"The drive or folder is no longer available: {folder}")
    if lost is not None:
        lost += [p for p in closed
                 if not _ALWAYS_CLOSED & {part.lower() for part in p.parts}]
    return found


def without_links(paths: "list[Path]", real: "list[str]") -> "tuple[list[Path], list[str]]":
    """Drop links to files that are in the list themselves.

    *real* holds the resolved path of each of *paths*.  A link next to its
    photo looked like a second copy, and the photo itself was offered.
    """
    best: "dict[str, int]" = {}
    for i, (path, name) in enumerate(zip(paths, real)):
        key = os.path.normcase(name)
        if key not in best or (path.is_symlink() < paths[best[key]].is_symlink()):
            best[key] = i
    if len(best) == len(paths):
        return paths, real
    keep = sorted(best.values())
    return [paths[i] for i in keep], [real[i] for i in keep]


def real_names(paths: "Iterable[Path]") -> "list[str]":
    """The one true path of each file, whatever link or drive led to it.

    Folders are looked up, each once, and files only when they are links:
    asking for every file is slow, above all on a network drive.
    """
    folders: "dict[Path, tuple[Path, Optional[set[str]]]]" = {}
    names = []
    for p in map(Path, paths):
        if p.parent not in folders:
            folders[p.parent] = p.parent.resolve(), _links_in(p.parent)
        real, links = folders[p.parent]
        names.append(str(p.resolve() if links is None or os.path.normcase(p.name) in links else real / p.name))
    return names


def _links_in(folder: Path) -> "Optional[set[str]]":
    """Names of the links in *folder*, or None when it cannot be listed."""
    try:
        with os.scandir(folder) as entries:
            return {os.path.normcase(e.name) for e in entries if e.is_symlink()}
    except FileNotFoundError:
        return set()
    except OSError:
        return None
