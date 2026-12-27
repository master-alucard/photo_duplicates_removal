"""
scanner.py — Image collection and duplicate-group detection via perceptual hashing.
v2 rewrite with aspect-ratio guard, brightness guard, dual-hash, histogram intersection,
series detection, RAW companion matching, and pause/resume support.
"""
from __future__ import annotations

import datetime
import re
import sys as _sys
import time as _time
from collections import defaultdict
import numpy as _np
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Container, Iterable, List, Literal, Optional

# ── Recursion-depth safety net ───────────────────────────────────────────────
# Raise Python's default 1 000-frame recursion limit when scanning very large
# image collections.  Most code paths in this module are iterative (BK-tree
# query/insert, _split_oversized_bucket work-queue, union-find with path
# compression), but defensive numerics inside dependencies (numpy / Pillow
# format plugins) and any future contributor mistakes still benefit from a
# bigger headroom on a 64-bit Python.  The chosen value is well below the
# native C-stack limit on Windows / Linux / macOS so we won't blow the stack.
_MIN_RECURSION_LIMIT = 5000
try:
    if _sys.getrecursionlimit() < _MIN_RECURSION_LIMIT:
        _sys.setrecursionlimit(_MIN_RECURSION_LIMIT)
except Exception:
    # setrecursionlimit can fail on exotic interpreters — keep the default.
    pass

from PIL import Image, ImageOps
import imagehash

from config import Settings
from metadata import (
    count_metadata_fields,
    extract_date_from_filename,
    extract_date_from_exif,
    extract_date_from_exif_from_img,
)

from media_formats import (  # noqa: F401  (re-exported: many callers import from here)
    skip_name_set,
    HEIF_EXTENSIONS,
    IMAGE_EXTENSIONS,
    RAW_EXTENSIONS,
    VIDEO_EXTENSIONS,
    format_of,
    walk_files,
    without_links,
)
import media_decode

# Teach Pillow to open HEIC/HEIF/HIF before the first scan.  Without this every
# such photo failed to open although the extension was on the supported list.
media_decode.register_heif()

KeepStrategy = Literal["pixels", "oldest"]
ProgressCb = Callable[[str, int, int, str], None]

# Files in the same dimension bucket with pHash distance ≤ this value are
# treated as exact duplicates (same image saved twice) — only the best copy
# is kept.  Files with pHash > this value are genuine burst/series shots and
# all are kept as originals.  Calibration data shows 0 for exact dupes and
# ≥ 3 for genuinely different shots, so 2 is a clean separator.
_EXACT_DUP_PHASH = 2

# Use BK-tree candidate filtering when the collection exceeds this size.
# Lowered from 200: BK-tree is O(n log n) vs brute-force O(n²), and 50 images
# is already enough to see a speedup. 200 was leaving medium-sized scans on the
# slow path unnecessarily.
_BKTREE_THRESHOLD = 50

# When comparing RAW vs JPEG file dimensions, allow up to this relative
# difference before declaring them "different resolutions".  rawpy decodes
# the full sensor area (including a few border pixels) so a Canon M100 CR2
# decodes to 6024×4020 while the camera JPEG is 6000×4000 — 0.4% difference.
# 2 % is a safe upper bound that still distinguishes full-res from downscaled.
_CROSS_FORMAT_DIM_TOL = 0.02

# Cross-format histogram floor — DISABLED (set to 0.0).
#
# Rationale: rawpy's default postprocess(use_camera_wb=True, output_bps=8)
# maps sensor data linearly to 8-bit without the camera's tone curve / S-curve,
# producing images ~2× brighter (brightness ≈ 196/255) compared to the
# camera-generated JPEG (brightness ≈ 92/255).  This brightness difference
# collapses histogram intersection to 0.000–0.243 for true same-shot RAW+JPEG
# pairs — all below the former floor of 0.25 — causing every cross-format
# duplicate to be missed.
#
# The pHash + cross_format_threshold_factor guards already handle false-positive
# discrimination (different scenes always have pHash distance > 10 bits).
_CROSS_FORMAT_HIST_FLOOR = 0.0

# Base threshold used when computing the absolute cross-format pHash threshold.
#
# ``cross_format_threshold_factor`` (default 6.0) was calibrated at threshold=2:
#   effective CF threshold = 2 * 6.0 = 12 bits
# This covers all true RAW+JPEG pairs (max intra-group pHash=12) while staying
# below the inter-group safety gap (min inter-group pHash=20).
#
# Using the user's current ``settings.threshold`` as the base would cause the CF
# threshold to scale linearly with the sweep value during calibration (e.g.
# threshold=4 → cf_thr=24, which overlaps the inter-group gap and chains unrelated
# landscape shots together via single-linkage union-find).
_CF_BASE_THRESHOLD: int = 2

# Maximum pHash distance allowed for cross-format pairs in embedded-thumb mode.
#
# rawpy.extract_thumb() returns the camera-generated JPEG preview so the hash
# closely matches the companion camera JPEG.  Measured across 31 Canon EOS M100
# RAW+JPEG pairs in calibration_cf:
#   max intra-pair pHash (same shot)  = 2 bits   (thumbnail compression drift)
#   min inter-pair pHash (diff shot)  = 4 bits   (consecutive burst frames)
#
# Safety gap = 4 - 2 = 2 bits.  Threshold of 3 sits in the middle: covers every
# true pair while rejecting consecutive-shot false positives at distance = 4.
#
# This is a fixed physical constant — intentionally NOT scaled by the user's
# threshold slider.  Using settings.threshold (default 2, user-visible range
# 1-20) would let the user accidentally widen the window past the inter-group
# gap (≥ 4 bits) and chain consecutive burst shots into one group, exactly the
# Group-19 bug that this constant was introduced to prevent.
_CF_EMBEDDED_THUMB_MAX_PHASH: int = 3

# Same comparison when the JPEG lies on its side relative to the RAW.  Real
# pairs measure 0 bits here (the pixels are the same, only turned).
_CF_TURNED_MAX_PHASH: int = 2

# ── Low-entropy dHash guard ───────────────────────────────────────────────────
#
# Night-sky photos and other near-uniform images (>95% black pixels) have
# pHash that collapses to 0 across consecutive shots even when the moon or
# other subject has moved noticeably.  pHash=0 normally means "definitely
# identical" and the dHash check is skipped.  This creates a blind spot: two
# different shots of the same scene (pHash=0) get merged when dHash would
# have blocked them.
#
# Guard: when BOTH images in a candidate pair have histogram entropy below
# _LOW_ENTROPY_THR (their histograms are dominated by 1-2 bins) AND pHash=0
# AND dHash ≥ _LOW_ENTROPY_DHASH_THR, the pair is rejected.
#
# Calibration data (Calibration JPEG set, 418 GT groups):
#   Intra-group low-entropy pairs (byte-identical copies):
#     pHash=0, dHash=0 consistently
#   Inter-group wrong-merge low-entropy pairs (different shots, pHash collapsed):
#     pHash=0, dHash=4-6
#
# Threshold _LOW_ENTROPY_DHASH_THR=3 catches all observed false merges
# (dHash≥4) while passing all legitimate intra-group pairs (dHash≤2).
# Entropy threshold 3.0 nats separates low-entropy images (moon shots,
# solid-colour images) from normal photographic content.
_LOW_ENTROPY_THR:       float = 3.0   # Shannon entropy in nats (96-bin RGB histogram)
_LOW_ENTROPY_DHASH_THR: int   = 3     # dHash bits at which low-entropy pairs are rejected

# ── Hashing performance constants ────────────────────────────────────────────
#
# Pre-downscale every image to at most _HASH_WORKING_SIZE pixels on its longest
# side before hashing.  imagehash.phash internally resizes to 32×32 (LANCZOS)
# anyway; starting from 1024-max is ~40× faster than starting from 24 MP and
# produces numerically-equivalent hashes (≤ 1-bit drift, well below detection
# thresholds).  Memory per thread drops from ~300 MB to ~6 MB for RAW/24MP JPEG.
_HASH_WORKING_SIZE = 1024

# When the scan folder lives on an HDD (seek-sensitive), cap parallel readers to
# this value to prevent seek-thrash and reduce disk overheating.  Purely CPU-bound
# work (pHash on a pre-downscaled image) is light enough that 4 threads saturate
# a modern SSD / NVMe without thrashing an HDD (2 sequential decoders + 2 CPU-only
# workers is a good balance for mixed drives).  Users with slow spinning disks can
# override via Settings → scan_threads = 1.
_HDD_THREAD_CAP = 4


# ── BK-tree for fast nearest-neighbour hash lookup ────────────────────────────

def _hamming(a: int, b: int) -> int:
    """Popcount of XOR — counts differing bits between two integers.

    Uses int.bit_count() (Python 3.11+) which is implemented in C and
    ~3× faster than the equivalent ``bin(a ^ b).count('1')`` string path.
    Falls back to the string path on older interpreters so tests pass on 3.10.
    """
    try:
        return (a ^ b).bit_count()
    except AttributeError:  # Python < 3.11
        return bin(a ^ b).count('1')


class _BKTree:
    """Burkhard-Keller tree keyed by Hamming distance.

    Reduces candidate lookup from O(n) to O(log n) average for small thresholds
    in a 64-bit hash space.  For threshold=2 this eliminates >99% of unnecessary
    _can_be_similar calls on large collections.
    """
    __slots__ = ("_root",)

    def __init__(self) -> None:
        # Each node is [hash_int, record_idx, {distance: child_node}]
        self._root: "list | None" = None

    def insert(self, hash_int: int, idx: int) -> None:
        node: list = [hash_int, idx, {}]
        if self._root is None:
            self._root = node
            return
        cur = self._root
        while True:
            d = _hamming(hash_int, cur[0])
            if d not in cur[2]:
                cur[2][d] = node
                return
            cur = cur[2][d]

    def query(self, hash_int: int, threshold: int) -> list:
        """Return indices of all entries within Hamming distance ≤ threshold."""
        if self._root is None:
            return []
        results: list = []
        stack = [self._root]
        while stack:
            cur = stack.pop()
            d = _hamming(hash_int, cur[0])
            if d <= threshold:
                results.append(cur[1])
            lo = d - threshold
            hi = d + threshold
            for dist, child in cur[2].items():
                if lo <= dist <= hi:
                    stack.append(child)
        return results


@dataclass
class ImageRecord:
    path: Path
    width: int
    height: int
    file_size: int
    phash: imagehash.ImageHash
    dhash: imagehash.ImageHash
    mtime: float
    brightness: float               # mean pixel brightness 0.0-255.0
    histogram: list[float]          # 96-value normalized (32 bins x 3 RGB channels)
    companions: list[Path] = field(default_factory=list)  # RAW companion paths
    metadata_count: int = 0         # number of EXIF fields
    # Rotation hashes (None when record came from an old cache / serialised state)
    phash_r90:  "Optional[imagehash.ImageHash]" = None
    phash_r180: "Optional[imagehash.ImageHash]" = None
    phash_r270: "Optional[imagehash.ImageHash]" = None
    # Video flag — True for records created by collect_videos().  width/height=0,
    # phash holds the thumbnail frame hash (or zero-hash if extraction failed).
    is_video: bool = False
    # EXIF capture date/time (DateTimeOriginal).  None when unavailable (RAW postprocess
    # path, PNG, non-EXIF formats, old library cache entries).  Used by the cross-format
    # date guard in _can_be_similar to prevent same-subject photos from different days
    # from being chained into one group via the lenient cross-format pHash threshold.
    exif_date: "Optional[datetime.datetime]" = None
    # RAW files only: where the hashed picture came from (media_decode.RAW_*).
    # Decides which match threshold applies against a camera JPEG.
    hash_source: str = ""
    # Which optional values are real, see library.FileRecord.measured.
    measured: str = ""
    # Videos only: length in seconds, None when unknown.
    duration: "Optional[float]" = None
    # When the file was last written, to notice a change after the scan; ``mtime``
    # above is the earlier of that and the creation time.  0.0 when unknown.
    written: float = 0.0
    # Videos only: what was read from the file (video_match.VideoInfo).
    video: "Optional[object]" = field(default=None, repr=False, compare=False)

    @property
    def pixels(self) -> int:
        return self.width * self.height

    def size_label(self) -> str:
        mb = self.file_size / (1024 * 1024)
        return f"{mb:.2f} MB" if mb >= 1 else f"{self.file_size // 1024} KB"

    def dim_label(self) -> str:
        if self.is_video:
            return "  ".join(p for p in (
                f"{self.width}x{self.height}" if self.width else "Video",
                self.length_label()) if p)
        mp = self.pixels / 1_000_000
        return f"{self.width}x{self.height}  ({mp:.1f} MP)"

    def length_label(self) -> str:
        """Length of a video as ``0:07`` or ``1:02:03``; "" when unknown."""
        if not self.duration:
            return ""
        s = max(1, round(self.duration))
        h, m, s = s // 3600, s % 3600 // 60, s % 60
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

    def date_label(self) -> str:
        import datetime
        try:
            return datetime.datetime.fromtimestamp(self.mtime).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return "Unknown date"


@dataclass
class DuplicateGroup:
    originals: List[ImageRecord]
    previews: List[ImageRecord] = field(default_factory=list)
    is_series: bool = False
    is_ambiguous: bool = False   # uncertain matches — not moved, flagged for review
    group_id: str = ""           # e.g., "g0001"
    # Why is_ambiguous is set, for display next to the ambiguous badge
    # (Mantis #2747). Optional and empty by default so every existing
    # DuplicateGroup(...) call site across the codebase stays valid
    # unchanged. Currently populated only by find_video_duplicates, which
    # is also currently the only source with more than one possible reason
    # to eventually distinguish -- image ambiguity (ambiguous_detection)
    # has no reason text yet.
    ambiguous_reason: str = ""


# ── histogram computation ─────────────────────────────────────────────────────

# Stands for "not measured" (Quick mode): the brightness check then lets all pass.
_NO_BRIGHTNESS: float = 128.0


def _compute_histogram(img: Image.Image) -> list[float]:
    """
    Compute a 96-value normalized histogram (32 bins x 3 RGB channels).
    Returns values in [0.0, 1.0] range (per-channel sum = 1.0).

    Vectorized via numpy: ~6× faster than the equivalent pure-Python loop for
    the 768-element input that PIL.Image.histogram() produces.
    """
    if img.mode != "RGB":
        img = img.convert("RGB")

    raw = img.histogram()   # 768 values: 256 per channel
    # Reshape to (3, 256), normalize each channel to sum=1, then bin 256→32
    arr = _np.array(raw, dtype=_np.float32).reshape(3, 256)
    totals = arr.sum(axis=1, keepdims=True).clip(min=1)
    arr /= totals
    # Downsample 256 bins → 32 bins (sum 8 adjacent bins per bucket)
    binned = arr.reshape(3, 32, 8).sum(axis=2)
    return binned.ravel().tolist()


def _compute_brightness(img: Image.Image) -> float:
    """Return mean pixel brightness 0.0-255.0."""
    gray = img if img.mode == "L" else img.convert("L")
    return float(_np.asarray(gray, dtype=_np.float32).mean())


def _histogram_entropy(histogram: "list[float]") -> float:
    """Shannon entropy (nats) of a 96-bin RGB histogram.

    High (~4-5 nats) for natural images with diverse pixel values.
    Low (<2 nats) for near-uniform images (all-black night-sky shots,
    solid-colour screenshots, blank pages).

    Used by the low-entropy dHash guard in _can_be_similar: images where
    pHash collapses to 0 even across different shots (because >95% of pixels
    are the same colour) are given an extra dHash check.
    """
    if not histogram:
        return 0.0
    arr = _np.array(histogram, dtype=_np.float64)
    s = arr.sum()
    if s <= 0:
        return 0.0
    arr /= s
    nz = arr[arr > 0]
    return float(-_np.sum(nz * _np.log(nz)))


# ── thread-count resolution ──────────────────────────────────────────────────

def _resolve_thread_count(settings: Settings, folder: Path) -> int:
    """Determine hashing thread count from settings + drive type of *folder*.

    Priority:
      1. ``settings.scan_threads > 0`` → user's explicit override (respected as-is).
      2. ``settings.io_parallelism == "ssd"`` → full CPU parallelism (for NVMe / SATA SSD).
      3. ``settings.io_parallelism == "hdd"`` → single reader (for HDD / network drives).
      4. ``settings.io_parallelism == "auto"`` (default) → probe the drive type
         and cap at ``settings.hdd_thread_cap`` (default 2) when the drive is
         ``fixed`` / ``removable`` / ``network`` / ``unknown``.

    Why ``fixed`` is treated as possibly-HDD: on Windows, both HDDs and SSDs
    report as ``fixed`` via ``GetDriveTypeW`` — there is no reliable cheap
    detection.  The cap of 2 threads still saturates an SSD for pHash work
    (which is CPU-bound after pre-downscaling) while completely eliminating
    HDD seek-thrash and thermal load.  Users with SSD can override by setting
    ``io_parallelism="ssd"`` in Settings or by setting ``scan_threads`` to
    their preferred value.
    """
    import os as _os
    cpu_n = max(1, (_os.cpu_count() or 1))

    explicit = getattr(settings, "scan_threads", 0) or 0
    if explicit > 0:
        return min(explicit, cpu_n * 2)  # cap against insane values

    mode = getattr(settings, "io_parallelism", "auto")
    hdd_cap = max(1, int(getattr(settings, "hdd_thread_cap", _HDD_THREAD_CAP)))

    if mode == "ssd":
        return cpu_n
    if mode == "hdd":
        return 1

    # "auto" — probe drive type
    try:
        from library import get_drive_info
        dt = get_drive_info(folder).drive_type
    except Exception:
        dt = "unknown"

    # Spinning / networked / unknown → conservative cap.
    # NVMe/SATA SSDs still return "fixed" on Windows; we prefer the safe default.
    if dt in ("fixed", "removable", "network", "unknown", "cdrom"):
        return min(cpu_n, hdd_cap)
    return cpu_n


# ── collection ───────────────────────────────────────────────────────────────

def scan_skip_paths(out_folder: Path) -> "set[Path]":
    """Return the canonical set of paths a scan must never walk: the output
    folder itself plus its ``results/`` and ``trash/`` subfolders.

    Shared by the GUI scan workers and the CLI so the skip set can't drift
    between entry points (a future artifact written under the output folder
    must be excluded everywhere at once).
    """
    return {
        out_folder.resolve(),
        (out_folder / "results").resolve(),
        (out_folder / "trash").resolve(),
    }


# Cap on futures held in flight at once during hashing. Submitting every
# future for a 10k+ file scan up front holds every in-flight ImageRecord
# (plus pre-downscaled PIL images) simultaneously, driving RSS toward 1-2 GB
# and triggering Windows memory pressure on very large scans.
_HASH_BATCH_SIZE = 500


def _clone_record(rep: ImageRecord, path: Path) -> ImageRecord:
    """Record for a byte-identical copy of *rep* (see exact_dupes.py)."""
    from exact_dupes import clone_record
    return clone_record(rep, path)


def _measured(settings: Settings) -> str:
    """Which of dHash, histogram and brightness a scan with *settings* reads."""
    return "".join(letter for letter, used in (
        ("d", settings.use_dual_hash), ("h", settings.use_histogram),
        ("b", settings.dark_protection)) if used)


def _cache_covers(cached, path: Path, settings: Settings) -> bool:
    """False when the entry lacks something this scan compares.

    Quick mode leaves out some values and stores a stand-in; the full scan
    used to take those for real.
    """
    if path.suffix.lower() in RAW_EXTENSIONS:
        return True                         # RAW files always get all values
    has = getattr(cached, "measured", "")
    if not has:
        # Written by a version before 1.4.3: recognise the stand-ins.
        has = "".join((
            "d" if cached.dhash.strip("0") else "",
            "h" if cached.histogram else "",
            "b" if cached.brightness != _NO_BRIGHTNESS else ""))
    return set(_measured(settings)) <= set(has)


def _from_cache(cached, path: Path, settings: Settings,
                checked: bool = True) -> "Optional[ImageRecord]":
    """The record a fresh read of *path* would give, or None: too small."""
    if settings.min_dimension > 0 and max(
            cached.width, cached.height) < settings.min_dimension:
        return None
    rec = cached.to_image_record()
    rec.path = path             # the cache knows it by its real path
    # Not compared with the file: whether it is another one now is unknown.
    rec.written = cached.mtime if checked else 0.0
    if not settings.dark_protection and path.suffix.lower() not in RAW_EXTENSIONS:
        rec.brightness = _NO_BRIGHTNESS
    return rec


def collect_images(
    folder: Path,
    skip_paths: set[Path],
    settings: Settings,
    progress_cb: Optional[ProgressCb] = None,
    stop_flag: Optional[list[bool]] = None,
    pause_flag: Optional[list[bool]] = None,
    failed_paths: Optional[list] = None,
    library_cache: "Optional[dict]" = None,
    trust_library: bool = False,
    lost_folders: Optional[list] = None,
) -> List[ImageRecord]:
    """
    Walk folder, compute phash/dhash/histogram/brightness for every qualifying image.
    RAW files are either hashed (if use_rawpy) or stem-matched to their JPEG siblings.

    Args:
        library_cache:  Optional dict[str, FileRecord] keyed by resolved absolute path
                        string.  When supplied, cache hits avoid PIL/imagehash entirely.
                        After the scan the dict is updated in-place with every freshly
                        hashed record so subsequent scans benefit from the new entries.
        trust_library:  When True, cached entries are used without checking file
                        modification time / size (useful for "skip change check" mode).
                        When False (default) each cached entry is validated via
                        FileRecord.is_stale() before being trusted.
    """
    skip_names_set = skip_name_set(settings)

    # ── discovery ──────────────────────────────────────────────────────────

    all_image_paths: list[Path] = []
    # Every RAW file found, in walk order.  This used to be a dict keyed by
    # (folder, stem), so two RAWs of one shot -- IMG_1.CR2 next to the
    # IMG_1.DNG converted from it -- overwrote each other and one of them was
    # never scanned at all.
    raw_files: "list[tuple[tuple[Path, str], Path]]" = []

    for root_path, fpath in walk_files(
            folder, IMAGE_EXTENSIONS | RAW_EXTENSIONS, settings.recursive,
            skip_paths, skip_names_set, lost_folders):
        if fpath.suffix.lower() in RAW_EXTENSIONS:
            raw_files.append(((root_path, fpath.stem.lower()), fpath))
        else:
            all_image_paths.append(fpath)

    # If use_rawpy, also add RAW paths to process queue
    rawpy_available = False
    if settings.use_rawpy:
        try:
            import rawpy  # type: ignore  # noqa: F401
            rawpy_available = True
        except ImportError:
            rawpy_available = False

    if settings.use_rawpy and rawpy_available:
        all_image_paths.extend(raw_path for _key, raw_path in raw_files)
    _raw_modes = media_decode.accepted_raw_modes(
        getattr(settings, "raw_use_embedded_thumb", True))

    # Pre-resolve every path once in the main thread so worker threads never call
    # path.resolve() (which on Windows invokes GetFinalPathNameByHandleW — a
    # syscall per file) under thread-pool contention.  For N=10,000 files this
    # saves several seconds of cumulative syscall overhead; for N=100k it can
    # save 30–60 s.
    resolved_strs: "list[str]" = [str(p.resolve()) for p in all_image_paths]
    all_image_paths, resolved_strs = without_links(all_image_paths, resolved_strs)

    total = len(all_image_paths)
    records: list[ImageRecord] = []
    # Build stem -> record map for RAW companion matching
    stem_to_record: dict[tuple[Path, str], ImageRecord] = {}

    n_threads = _resolve_thread_count(settings, folder)

    # Derive parent Paths from resolved strings — string slicing, no syscall.
    parent_resolved: "list[Path]" = [Path(s).parent for s in resolved_strs]

    # Tracks (resolved_str, ImageRecord) pairs that were freshly hashed (not from
    # cache) so we can write them back into library_cache after collection.
    _freshly_hashed: "list[tuple[str, ImageRecord]]" = []

    # ── byte-identical pre-pass ──────────────────────────────────────────
    # Literal copies are common in photo libraries and cost a full decode each
    # to rediscover.  Hash one member of every byte-identical cluster and copy
    # the result to the rest; see exact_dupes.py for why this cannot change
    # which groups are reported.  Files already in the library cache are left
    # out: there is no decode to save there, so reading them would be a pure
    # loss on a warm scan.
    clone_map: "dict[int, int]" = {}
    if getattr(settings, "exact_duplicate_prepass", True) and total > 1:
        try:
            from exact_dupes import find_clone_map
            _prepass_candidates = [
                i for i in range(total)
                if library_cache is None or resolved_strs[i] not in library_cache
            ]
            if len(_prepass_candidates) > 1:
                if progress_cb:
                    progress_cb("Checking for exact copies\u2026", 0, total,
                                "Hashing")
                clone_map = find_clone_map(
                    all_image_paths,
                    candidates=_prepass_candidates,
                    stop_flag=stop_flag,
                )
        except Exception:
            clone_map = {}   # optimisation only: never fail a scan over it

    def _hash_one(args: tuple) -> "tuple[int, Path, Optional[ImageRecord], Optional[Exception], bool]":
        """Hash worker.

        Checks stop_flag at entry so cancelled-but-queued futures exit almost
        immediately without touching the disk.  In-flight tasks already past
        the check finish their current file (at most ``n_threads`` files).
        """
        i, path = args

        # ── early-exit on stop/pause (fast path — don't even stat the file) ──
        if (stop_flag and stop_flag[0]) or (pause_flag and pause_flag[0]):
            return i, path, None, None, False

        # ── cache lookup ──────────────────────────────────────────────────
        # Use the pre-resolved string (computed once in the main thread) instead
        # of calling path.resolve() here — eliminates a syscall per worker call.
        if library_cache is not None:
            cached = library_cache.get(resolved_strs[i])
            if cached is not None:
                # For RAW files, invalidate cache entries that were hashed with
                # a different raw_use_embedded_thumb setting to prevent stale
                # hashes after the user toggles the fast-path option.
                if (path.suffix.lower() in RAW_EXTENSIONS
                        and cached.hash_mode not in _raw_modes):
                    cached = None
                # Rotation hashes are unconditional in the current hasher; an
                # empty phash_r90 means the entry was written by a pre-rotation
                # code version.  Treat as stale so rotated duplicates aren't
                # silently missed after the user upgrades.  Respects
                # trust_library: when the user has explicitly said "trust this
                # cache, skip freshness checks", we honor it.  ``getattr`` keeps
                # us safe against fake cache stubs used in tests.
                if (
                    cached is not None
                    and not trust_library
                    and not getattr(cached, "phash_r90", None)
                ):
                    cached = None
                if cached is not None and not _cache_covers(cached, path, settings):
                    cached = None
            if cached is not None and (trust_library or not cached.is_stale(path)):
                try:
                    return i, path, _from_cache(
                        cached, path, settings, checked=not trust_library), None, True
                except Exception:
                    pass  # corrupted cache entry → fall through to fresh hash

        # Check again after cache lookup — the stat() in is_stale() can be slow
        if (stop_flag and stop_flag[0]) or (pause_flag and pause_flag[0]):
            return i, path, None, None, False

        # ── fresh hash (with single retry for stale handles after sleep) ──
        try:
            ext = path.suffix.lower()
            if ext in RAW_EXTENSIONS and settings.use_rawpy and rawpy_available:
                rec = _hash_raw(path, settings)
            else:
                rec = _hash_image(path, settings)
            return i, path, rec, None, False
        except (OSError, IOError):
            # File handle may be stale after system sleep — retry once
            try:
                ext = path.suffix.lower()
                if ext in RAW_EXTENSIONS and settings.use_rawpy and rawpy_available:
                    rec = _hash_raw(path, settings)
                else:
                    rec = _hash_image(path, settings)
                return i, path, rec, None, False
            except Exception as exc2:
                return i, path, None, exc2, False
        except Exception as exc:
            return i, path, None, exc, False

    if n_threads > 1:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import gc
        completed = 0
        pool = ThreadPoolExecutor(max_workers=n_threads)
        try:
            ordered: dict[int, Optional[ImageRecord]] = {}
            ordered_cache_hit: dict[int, bool] = {}
            _interrupted = False
            # Rate-limit progress callbacks: emit at most 20 updates/sec.
            # Without this, a warm library cache can produce 10,000+ callbacks/sec
            # which — in the old root.after(0, ...) pattern — hammered the Tcl
            # lock.  Even with the new poll-ticker, limiting to 20/sec keeps the
            # main thread free for UI events.
            _last_cb: float = 0.0
            _CB_INTERVAL: float = 0.05  # seconds between progress updates

            indexed_paths = [
                (i, p) for i, p in enumerate(all_image_paths)
                if i not in clone_map
            ]
            for batch_start in range(0, len(indexed_paths), _HASH_BATCH_SIZE):
                if _interrupted:
                    break
                if stop_flag and stop_flag[0]:
                    break
                if pause_flag and pause_flag[0]:
                    break

                # Submit at most one batch of futures at a time -- see
                # _HASH_BATCH_SIZE.
                batch = indexed_paths[batch_start:batch_start + _HASH_BATCH_SIZE]
                futures = {}
                for i, path in batch:
                    if stop_flag and stop_flag[0]:
                        break
                    if pause_flag and pause_flag[0]:
                        break
                    futures[pool.submit(_hash_one, (i, path))] = i

                for fut in as_completed(futures):
                    if stop_flag and stop_flag[0]:
                        _interrupted = True
                        break
                    if pause_flag and pause_flag[0]:
                        _interrupted = True
                        break
                    try:
                        idx, path, rec, exc, was_cache_hit = fut.result()
                    except Exception:
                        completed += 1
                        continue
                    completed += 1
                    if progress_cb:
                        _now = _time.monotonic()
                        if _now - _last_cb >= _CB_INTERVAL or completed == total:
                            progress_cb(f"Hashing {path.name}", completed, total, "Hashing")
                            _last_cb = _now
                    if exc is not None:
                        if failed_paths is not None:
                            failed_paths.append(path)
                    elif rec is not None:
                        ordered[idx] = rec
                        ordered_cache_hit[idx] = was_cache_hit

                # Drop this batch's future objects (each retains its result --
                # an ImageRecord plus any pre-downscaled PIL image -- until
                # garbage collected) and force collection so RSS doesn't creep
                # across a 10k+ file scan.
                futures.clear()
                gc.collect()

            if _interrupted:
                # Cancel queued futures immediately — do NOT wait for in-flight
                # to drain (in-flight tasks check the flag at entry and return
                # quickly anyway, so wait=True below is near-instant).
                pool.shutdown(wait=False, cancel_futures=True)
        finally:
            # Idempotent — drains the (now empty or fast-exiting) queue.
            pool.shutdown(wait=True)

        # Materialise the clones from their representatives.  Done before the
        # assembly loop below so they take part in record order, RAW companion
        # matching and library write-back exactly as hashed records do.
        for _clone_i, _rep_i in clone_map.items():
            _rep = ordered.get(_rep_i)
            if _rep is None:
                # The representative failed or was cancelled; its byte-identical
                # copies would fail the same way, so report them rather than
                # dropping them silently.
                if failed_paths is not None and not _interrupted:
                    failed_paths.append(all_image_paths[_clone_i])
                continue
            ordered[_clone_i] = _clone_record(
                _rep, all_image_paths[_clone_i])
            ordered_cache_hit[_clone_i] = False   # not yet in the cache

        if clone_map and progress_cb and not _interrupted:
            # Clones were never submitted, so ``completed`` stopped short of
            # ``total``; report the files that were genuinely accounted for.
            progress_cb("Hashing complete", total, total, "Hashing")

        for idx in sorted(ordered):
            rec = ordered[idx]
            if rec is None:
                continue
            records.append(rec)
            stem_key = (parent_resolved[idx], all_image_paths[idx].stem.lower())
            stem_to_record[stem_key] = rec
            if not ordered_cache_hit.get(idx, True):
                _freshly_hashed.append((resolved_strs[idx], rec))
    else:
        _last_cb_seq: float = 0.0
        _CB_INTERVAL_SEQ: float = 0.05
        _seq_by_index: "dict[int, ImageRecord]" = {}
        for i, path in enumerate(all_image_paths):
            if stop_flag and stop_flag[0]:
                break
            if pause_flag and pause_flag[0]:
                break

            if progress_cb:
                _now_seq = _time.monotonic()
                if _now_seq - _last_cb_seq >= _CB_INTERVAL_SEQ or i + 1 == total:
                    progress_cb(f"Hashing {path.name}", i + 1, total, "Hashing")
                    _last_cb_seq = _now_seq

            # A byte-identical copy of an earlier file: find_clone_map always
            # names the lowest index as representative, so it is already done.
            if i in clone_map:
                _rep = _seq_by_index.get(clone_map[i])
                if _rep is None:
                    if failed_paths is not None:
                        failed_paths.append(path)
                    continue
                rec = _clone_record(_rep, path)
                records.append(rec)
                _seq_by_index[i] = rec
                stem_to_record[(parent_resolved[i], path.stem.lower())] = rec
                _freshly_hashed.append((resolved_strs[i], rec))
                continue

            try:
                rec = None
                was_cache_hit = False

                # ── cache lookup (sequential) ─────────────────────────────
                if library_cache is not None:
                    cached = library_cache.get(resolved_strs[i])
                    if cached is not None:
                        if (path.suffix.lower() in RAW_EXTENSIONS
                                and cached.hash_mode not in _raw_modes):
                            cached = None
                        if (
                            cached is not None
                            and not trust_library
                            and not getattr(cached, "phash_r90", None)
                        ):
                            cached = None
                        if cached is not None and not _cache_covers(cached, path, settings):
                            cached = None
                    if cached is not None and (trust_library or not cached.is_stale(path)):
                        try:
                            rec = _from_cache(cached, path, settings,
                                              checked=not trust_library)
                            was_cache_hit = True
                        except Exception:
                            rec = None  # fall through to fresh hash

                # ── fresh hash ────────────────────────────────────────────
                if rec is None:
                    ext = path.suffix.lower()
                    if ext in RAW_EXTENSIONS and settings.use_rawpy and rawpy_available:
                        rec = _hash_raw(path, settings)
                    else:
                        rec = _hash_image(path, settings)

                if rec is None:
                    continue

                records.append(rec)
                _seq_by_index[i] = rec
                stem_key = (parent_resolved[i], path.stem.lower())
                stem_to_record[stem_key] = rec
                if not was_cache_hit:
                    _freshly_hashed.append((resolved_strs[i], rec))

            except Exception as exc:
                if progress_cb:
                    progress_cb(f"  Skip {path.name}: {exc}", i + 1, total, "Hashing")
                if failed_paths is not None:
                    failed_paths.append(path)

    # ── attach RAW companions (stem matching) ────────────────────────────

    if not (settings.use_rawpy and rawpy_available):
        for key, raw_path in raw_files:
            if key in stem_to_record:
                stem_to_record[key].companions.append(raw_path)

    # ── write freshly-hashed records back into library_cache ─────────────
    # This keeps the caller's cache dict up-to-date so the next scan can
    # benefit from the new entries without needing a separate save step.

    if library_cache is not None and _freshly_hashed:
        try:
            from library import FileRecord as _FileRecord
            for fh_resolved, fh_rec in _freshly_hashed:
                try:
                    st_mtime = fh_rec.written or Path(fh_resolved).stat().st_mtime
                    library_cache[fh_resolved] = _FileRecord.from_image_record(
                        fh_rec, st_mtime=st_mtime
                    )
                except Exception:
                    pass  # best-effort; don't let a stat failure abort the scan
        except ImportError:
            pass  # library module not available — cache write-back skipped

    return records


def _downscaled_for_hashing(img: "Image.Image") -> "Image.Image":
    """Return *img* downscaled in-place to at most ``_HASH_WORKING_SIZE`` pixels
    on its longest side (preserving aspect ratio), or the original unchanged if
    it already fits within that size.

    imagehash.phash will further downscale this to 32×32 via LANCZOS.  Starting
    from 1024-max instead of the full-res image saves ~40× on rotation hashes
    with ≤ 1-bit drift on the final 64-bit pHash (well below any threshold).

    IMPORTANT: this mutates *img* when a resize is needed.  Callers must capture
    width/height and any other data from *img* BEFORE calling this function and
    must not use the original image object for anything else afterwards.  Both
    ``_hash_image`` and ``_hash_raw`` already follow this contract.
    """
    w, h = img.size
    if max(w, h) <= _HASH_WORKING_SIZE:
        return img
    # thumbnail() operates in-place — no copy needed; saves ~6 MB per thread
    # on 24 MP images and eliminates one full decompressed-buffer allocation.
    img.thumbnail((_HASH_WORKING_SIZE, _HASH_WORKING_SIZE), Image.LANCZOS)
    return img


def _hash_image(path: Path, settings: Settings) -> Optional[ImageRecord]:
    """Open a regular image and compute all hash/feature data.

    Performance notes:
      • JPEG draft mode: ``img.draft("RGB", (W, H))`` is called immediately
        after ``Image.open()`` (before any pixel access).  For a 24 MP JPEG
        libjpeg will decode at 1/8 scale, reducing decode time by ~4-8× and
        memory by ~64×.  The downscaled image is visually identical to the
        full-res source for pHash purposes.
      • The image is pre-downscaled to ``_HASH_WORKING_SIZE`` before any hash
        computation — full-res 24 MP buffers are never held in RAM, and the
        three rotation hashes cost ~40× less CPU than before.
      • EXIF metadata count is read from the already-open PIL image (no second
        file open via count_metadata_fields(path) as in earlier versions).
    """
    with Image.open(path) as img:
        # Capture the declared file dimensions BEFORE draft mode is applied.
        # img.size after Image.open() but before img.load() reads from the
        # file header and gives the *true* source dimensions.  After draft()
        # and load() img.size returns the smaller decoded dimensions (e.g.
        # 3000×2000 for a 6000×4000 JPEG decoded at 1/2 scale), which would
        # make the JPEG appear as a preview-sized copy of its NEF companion.
        file_w, file_h = img.size

        # JPEG draft mode — must be set BEFORE the first pixel access.
        # exif_transpose() triggers img.load() internally, so draft must
        # come first.  Only effective for JPEG; silently ignored by other formats.
        # The HEIF plugin supports the same shortcut.
        if getattr(img, "format", None) in ("JPEG", "HEIF"):
            img.draft("RGB", (_HASH_WORKING_SIZE, _HASH_WORKING_SIZE))

        # EXIF metadata count and capture date — read BEFORE exif_transpose, which
        # strips the orientation tag.  EXIF is parsed from the file header during
        # open() without triggering pixel load, so this is safe after draft().
        metadata_count = 0
        if settings.collect_metadata or settings.prefer_rich_metadata:
            from metadata import count_metadata_fields_from_img
            metadata_count = count_metadata_fields_from_img(img)

        # Always extract EXIF date (needed for cross-format date guard regardless
        # of collect_metadata setting).  Falls back to None for non-EXIF formats.
        exif_date = extract_date_from_exif_from_img(img)

        img = ImageOps.exif_transpose(img)
        img.load()

        if img.mode not in ("RGB", "RGBA", "L", "P"):
            img = img.convert("RGB")
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")

        draft_w, draft_h = img.size

        # Recover original dimensions from the pre-draft file size, correcting
        # for any EXIF rotation that exif_transpose() may have applied.
        # Strategy: compare aspect ratios to detect whether w and h were swapped.
        #   • If scale_x ≈ scale_y  → no rotation (or 180°) — use file_w, file_h.
        #   • If scale_x ≈ draft_w/file_h → 90°/270° rotation — swap file dims.
        if file_w > 0 and file_h > 0 and draft_w > 0 and draft_h > 0:
            err_normal  = abs(draft_h / file_h  - draft_w / file_w)
            err_rotated = abs(draft_h / file_w  - draft_w / file_h)
            if err_rotated < err_normal:
                w, h = file_h, file_w   # exif_transpose swapped width↔height
            else:
                w, h = file_w, file_h   # no swap (0° or 180°)
        else:
            w, h = draft_w, draft_h     # fallback for zero-dimension edge cases

        if settings.min_dimension > 0 and max(w, h) < settings.min_dimension:
            return None

        rgb = img if img.mode == "RGB" else img.convert("RGB")
        # Pre-downscale once; reuse for all pHash/dHash/histogram/brightness/rotation work.
        work = _downscaled_for_hashing(rgb)

        ph = imagehash.phash(work)
        dh = imagehash.dhash(work) if settings.use_dual_hash else imagehash.ImageHash(_np.zeros((8, 8), dtype=bool))
        hist = _compute_histogram(work) if settings.use_histogram else []
        brightness = _compute_brightness(work) if settings.dark_protection else _NO_BRIGHTNESS
        # Rotation hashes — rotate the downscaled working image (90°/180°/270°
        # are exact axis flips, no interpolation needed).
        ph_r90  = imagehash.phash(work.rotate(90,  expand=True))
        ph_r180 = imagehash.phash(work.rotate(180, expand=True))
        ph_r270 = imagehash.phash(work.rotate(270, expand=True))

    stat = path.stat()
    mtime = min(stat.st_mtime, stat.st_ctime)

    return ImageRecord(
        path=path, width=w, height=h,
        file_size=stat.st_size,
        phash=ph, dhash=dh,
        mtime=mtime,
        written=stat.st_mtime,
        brightness=brightness,
        histogram=hist,
        metadata_count=metadata_count,
        phash_r90=ph_r90, phash_r180=ph_r180, phash_r270=ph_r270,
        exif_date=exif_date,
        measured=_measured(settings) or "-",
    )


def _hash_raw(path: Path, settings: Settings) -> Optional[ImageRecord]:
    """Hash a RAW file from an upright picture of it.

    media_decode.load_raw() picks the picture: the camera's embedded JPEG
    preview when there is a usable one (30-80x faster than developing the
    sensor data, and it looks like the camera's own JPEG), a half-size
    development otherwise, and any JPEG found inside the file when LibRaw does
    not know the camera.  Which one was used is kept in ``hash_source``.

    Width and height are the full resolution, upright, so RAW+JPEG dimension
    matching works regardless of the decode path.
    """
    pic = media_decode.load_raw(
        path, use_embedded=getattr(settings, "raw_use_embedded_thumb", True))
    img, full_w, full_h = pic.image, pic.width, pic.height

    # Read the date BEFORE mode conversion: .convert("RGB") strips metadata.
    # The embedded preview carries the camera's EXIF block; a developed picture
    # has none, so fall back to reading the RAW container itself (most are
    # TIFF-based and Pillow can parse their tags).
    raw_exif_date = extract_date_from_exif_from_img(img)
    if raw_exif_date is None:
        raw_exif_date = extract_date_from_exif(path)

    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    if settings.min_dimension > 0 and max(full_w, full_h) < settings.min_dimension:
        return None

    # Pre-downscale once for all hash/feature work.
    work = _downscaled_for_hashing(img)

    ph = imagehash.phash(work)
    dh = imagehash.dhash(work)
    hist = _compute_histogram(work)
    brightness = _compute_brightness(work)
    ph_r90  = imagehash.phash(work.rotate(90,  expand=True))
    ph_r180 = imagehash.phash(work.rotate(180, expand=True))
    ph_r270 = imagehash.phash(work.rotate(270, expand=True))

    stat = path.stat()
    mtime = min(stat.st_mtime, stat.st_ctime)

    return ImageRecord(
        path=path, width=full_w, height=full_h,
        file_size=stat.st_size,
        phash=ph, dhash=dh,
        mtime=mtime,
        written=stat.st_mtime,
        brightness=brightness,
        histogram=hist,
        metadata_count=0,
        phash_r90=ph_r90, phash_r180=ph_r180, phash_r270=ph_r270,
        exif_date=raw_exif_date,
        hash_source=pic.source,
    )


# ── similarity guards ─────────────────────────────────────────────────────────

def _same_dimensions(a: ImageRecord, b: ImageRecord, tol_pct: float) -> bool:
    """True if width and height of a and b are within tol_pct of each other."""
    if not (a.width and a.height and b.width and b.height):
        return False
    tol = tol_pct / 100.0
    return (abs(a.width  - b.width)  / max(a.width,  b.width)  <= tol and
            abs(a.height - b.height) / max(a.height, b.height) <= tol)


def _shot_together(a: ImageRecord, b: ImageRecord) -> bool:
    """True when a RAW and a photo carry a sign of being the same shot: the
    same capture second, or -- when one of them has no date -- the same name.
    Two numbers of one camera series (IMG_0041, IMG_0042) are two shots."""
    name_a, name_b = (re.fullmatch(r"(.*?)(\d+)", r.path.stem.lower())
                      for r in (a, b))
    if (name_a and name_b and name_a[1] == name_b[1] and name_a[2] != name_b[2]):
        return False
    if a.exif_date is not None and b.exif_date is not None:
        return abs((a.exif_date - b.exif_date).total_seconds()) < 1
    return a.path.stem.lower() == b.path.stem.lower()


def _same_picture(a: ImageRecord, b: ImageRecord) -> bool:
    """Same content in the same format, upright or turned (not: next shot of
    a burst)."""
    distances = [int(a.phash - b.phash)]
    distances += [int(a.phash - h) for h in (b.phash_r90, b.phash_r180, b.phash_r270)
                  if h is not None]
    distances += [int(h - b.phash) for h in (a.phash_r90, a.phash_r180, a.phash_r270)
                  if h is not None]
    return min(distances) <= _EXACT_DUP_PHASH


def _can_be_similar(a: ImageRecord, b: ImageRecord, settings: Settings) -> bool:
    """
    Apply all layered similarity guards. ALL must pass for the images to be considered
    visually similar. Returns True only if every guard passes.

    Same-dimension pairs (potential series/edited shots) use a higher pHash threshold
    so JPEG quality variation doesn't prevent them from being grouped — _classify_group
    will then promote them all to originals via series detection.

    Cross-format pairs (RAW vs JPEG) use a more lenient threshold because rawpy
    demosaicing produces a slightly different rendering than the camera's own JPEG
    processor — typical pHash distance is 3-8 bits even for the same shot.
    """
    # 1. Aspect ratio guard (valid for all pairs including cross-format).
    #    Also accept the reciprocal AR so that 90°/270° rotated copies pass
    #    (portrait vs landscape versions of the same image).
    ar_a = a.width / a.height if a.height else 1.0
    ar_b = b.width / b.height if b.height else 1.0
    ar_tol = settings.ar_tolerance_pct / 100
    ar_diff_normal  = abs(ar_a - ar_b) / max(ar_a, ar_b, 0.001)
    ar_diff_rotated = abs(ar_a - 1.0 / ar_b) / max(ar_a, 1.0 / ar_b, 0.001) if ar_b else 1.0
    if min(ar_diff_normal, ar_diff_rotated) > ar_tol:
        return False

    # Detect cross-format pairs (RAW vs non-RAW or vice versa).
    # RAW demosaicing differs from camera JPEG rendering, so we relax several
    # guards by the cross_format_threshold_factor (default 2.0).
    a_is_raw = a.path.suffix.lower() in RAW_EXTENSIONS
    b_is_raw = b.path.suffix.lower() in RAW_EXTENSIONS
    cross_format = a_is_raw != b_is_raw
    cf_factor = (
        getattr(settings, "cross_format_threshold_factor", 2.0)
        if cross_format else 1.0
    )

    # Cross-format EXIF date guard.
    # Same-shot RAW+JPEG pairs share identical DateTimeOriginal timestamps.
    # Photos of the same scene taken on different days (or different sessions)
    # can still pass the lenient cross-format pHash threshold (12 bits) even
    # though they are genuinely different images — e.g., a recurring landscape
    # shot at the same location.  Reject any cross-format pair whose EXIF dates
    # differ by more than 5 minutes: a genuine RAW+JPEG pair shot by the same
    # camera will always have timestamps within a few seconds of each other.
    if cross_format:
        a_date = getattr(a, "exif_date", None)
        b_date = getattr(b, "exif_date", None)
        if a_date is not None and b_date is not None:
            if abs((a_date - b_date).total_seconds()) > 300:
                return False

    # 2. Brightness guard — relax for cross-format: RAW white balance differs from JPEG
    if abs(a.brightness - b.brightness) > settings.brightness_max_diff * cf_factor:
        return False

    # 3. pHash — use a more lenient threshold for same-dimension pairs so that
    #    burst/series shots (which may differ by quality) still get grouped.
    #    _classify_group will keep all same-size members as originals.
    same_dims = _same_dimensions(a, b, settings.series_tolerance_pct)
    if same_dims:
        eff_threshold = int(settings.threshold * settings.series_threshold_factor)
    else:
        eff_threshold = settings.threshold

    # Cross-format pairs get an additional threshold relaxation on top of series scaling.
    #
    # Two modes, with different calibrated constants:
    #
    # Postprocess mode (raw_use_embedded_thumb=False):
    #   rawpy.postprocess() decodes the full sensor without the camera's tone curve,
    #   producing brightness ~2× higher than the camera JPEG engine.  This brightness
    #   difference causes pHash to drift by up to 12 bits on real Canon EOS M100 pairs.
    #   cf_abs_threshold = _CF_BASE_THRESHOLD * cf_factor = 2 * 6.0 = 12 bits.
    #   Must NOT scale with user threshold (at threshold=4, 4*6=24 exceeds the
    #   20-bit inter-group safety gap, causing false-positive chaining).
    #
    # Embedded-thumb mode (raw_use_embedded_thumb=True):
    #   rawpy.extract_thumb() returns the camera's own JPEG preview — essentially the
    #   same rendering as the companion camera JPEG.  Measured max intra-pair pHash
    #   distance across 35 Canon EOS M100 pairs = 2 bits (thumbnail compression only).
    #   The regular eff_threshold would be sufficient at default threshold=2, but the
    #   user can raise the threshold slider above the 4-bit inter-shot safety gap.
    #   We therefore CAP eff_threshold at _CF_EMBEDDED_THUMB_MAX_PHASH (3 bits) so
    #   consecutive burst shots (inter-shot pHash = 4) are always blocked.
    if cross_format:
        # The record knows which picture was really hashed.  The setting alone
        # is not enough: a RAW without a usable preview is developed even when
        # previews are preferred, and holding it to the preview threshold
        # meant it could never match its own JPEG.
        raw_source = (a if a_is_raw else b).hash_source
        if raw_source:
            use_embedded = raw_source == media_decode.RAW_EMBEDDED
        else:
            use_embedded = getattr(settings, "raw_use_embedded_thumb", True)
        if use_embedded:
            # Embedded-thumb path: the camera's own JPEG preview is nearly identical
            # to the companion camera JPEG so true-pair pHash ≤ 2 bits.  Cap the
            # threshold at _CF_EMBEDDED_THUMB_MAX_PHASH (3 bits) regardless of the
            # user's threshold slider.  This prevents consecutive burst shots taken
            # seconds apart (inter-shot pHash = 4 bits) from being chained into the
            # same group as a different RAW+JPEG pair (the "Group-19 false chain" bug).
            eff_threshold = min(eff_threshold, _CF_EMBEDDED_THUMB_MAX_PHASH)
        elif _shot_together(a, b):
            # Postprocess path: use the large fixed CF threshold.  Not without a
            # sign that both are one shot: in a burst the next picture is just as
            # close to a developed RAW.
            cf_abs_threshold = int(_CF_BASE_THRESHOLD * cf_factor)
            eff_threshold = max(eff_threshold, cf_abs_threshold)

    if settings.dark_protection:
        if a.brightness < settings.dark_threshold or b.brightness < settings.dark_threshold:
            eff_threshold = max(1, int(eff_threshold * settings.dark_tighten_factor))

    # Rotation-aware pHash: check all orientations of both images.
    # We check b's rotations vs a's upright hash AND a's rotations vs b's upright
    # hash, so it doesn't matter which image is the "rotated" one.
    #
    # Cross-format pairs use only the direct (upright) pHash — no rotation-aware
    # matching.  Rationale: a genuine RAW+JPEG duplicate of the same shot will
    # always have a very small direct pHash distance (0-4 bits) because both
    # files are rendered from the same sensor data with only minor tone-mapping
    # differences.  Allowing rotation-aware comparison for CF pairs creates
    # serious false positives: two unrelated landscape photos shot from the
    # same location on different days can have phash_norm=22-36 (clearly
    # different) but phash_rot=2-4 (accidentally rotation-similar), causing
    # them to be incorrectly grouped as duplicates.  The direct pHash check
    # at cf_abs_threshold=12 bits is sufficient for all genuine CF pairs.
    dist_normal = a.phash - b.phash
    if cross_format:
        phash_dist = dist_normal
        is_rotated = False
        # Exception: RAW and JPEG lying differently (one portrait, one
        # landscape).  The RAW is always upright; a JPEG that went through a
        # tool which dropped its orientation tag is not.  Only quarter turns,
        # only when the shapes themselves say so, and with a tighter limit, so
        # the accidental look-alikes described above stay out.
        if (a.width > a.height) != (b.width > b.height):
            raw_rec, jpg_rec = (a, b) if a_is_raw else (b, a)
            turned = [h - jpg_rec.phash
                      for h in (raw_rec.phash_r90, raw_rec.phash_r270)
                      if h is not None]
            if turned and min(turned) <= _CF_TURNED_MAX_PHASH:
                phash_dist = min(turned)
    else:
        # Low-entropy rotation guard:
        # Near-uniform images (night-sky photos, solid-colour screenshots) have pHash
        # patterns that are nearly symmetric under rotation — e.g., a tiny moon on a
        # black field produces a pHash that at 180° accidentally resembles a different
        # night-sky shot.  For such pairs, a rotation-aware min distance of 4-6 bits
        # triggers the rotation floor (6 bits) even though the images are genuinely
        # different (direct pHash = 28-36).  This is a false rotation match caused by
        # accidental pHash symmetry, NOT a real rotated duplicate.
        #
        # Fix: for low-entropy pairs, use only the direct pHash distance (no rotation
        # search).  Calibration data (418 GT groups) confirms zero legitimate
        # low-entropy rotation pairs, so this change has no recall cost.
        #
        # This mirrors the reasoning applied to cross-format pairs: both cases involve
        # image types where rotation-aware matching produces consistent false positives.
        both_low_entropy = (
            bool(a.histogram) and bool(b.histogram)
            and _histogram_entropy(a.histogram) < _LOW_ENTROPY_THR
            and _histogram_entropy(b.histogram) < _LOW_ENTROPY_THR
        )
        if both_low_entropy:
            phash_dist = dist_normal
            is_rotated = False
        else:
            # b's rotations vs a's upright hash
            dist_r90    = (a.phash - b.phash_r90)  if b.phash_r90  is not None else dist_normal
            dist_r180   = (a.phash - b.phash_r180) if b.phash_r180 is not None else dist_normal
            dist_r270   = (a.phash - b.phash_r270) if b.phash_r270 is not None else dist_normal
            # a's rotations vs b's upright hash (symmetric — needed when a is the rotated copy)
            dist_ar90   = (a.phash_r90  - b.phash) if a.phash_r90  is not None else dist_normal
            dist_ar180  = (a.phash_r180 - b.phash) if a.phash_r180 is not None else dist_normal
            dist_ar270  = (a.phash_r270 - b.phash) if a.phash_r270 is not None else dist_normal
            phash_dist  = min(dist_normal, dist_r90, dist_r180, dist_r270,
                              dist_ar90, dist_ar180, dist_ar270)
            is_rotated  = phash_dist < dist_normal   # True when a rotation gives a closer match

    # JPEG DCT re-encoding at a different orientation introduces up to ~6 bits of
    # pHash drift even for pixel-identical content.  Apply a rotation-lenient
    # threshold floor so that 90°/180°/270°-rotated JPEG duplicates are not
    # filtered out.  rotation_threshold_factor=3.0 (default) → floor = 2×3 = 6 bits.
    #
    # IMPORTANT: the floor is an absolute bit count, not a multiple of the current
    # threshold.  Using settings.threshold × factor would explode during calibration
    # (which sweeps threshold up to 20), making the floor 60 bits and causing all
    # same-dimension pairs to look like rotation duplicates (O(n²) performance hit).
    # The JPEG re-encoding drift is a fixed physical property (~6 bits), independent
    # of whatever threshold the user or calibrator has chosen.
    if is_rotated:
        _base = 2  # default threshold — rotation drift is relative to this, not the sweep value
        rotation_floor = int(_base * getattr(settings, "rotation_threshold_factor", 3.0))
        eff_threshold = max(eff_threshold, rotation_floor)

    if phash_dist > eff_threshold:
        return False

    # 4. dHash — also scale for same-dimension pairs.
    # Skipped for cross-format pairs (rawpy demosaicing produces very different
    # directional gradients vs the camera JPEG engine).
    # Skipped for rotation matches: dHash is directional and not rotation-invariant —
    # a 90°-rotated copy will always fail a naive dHash check.
    # Normally skipped when pHash == 0: a definitive identity signal; dHash would
    # only add false negatives due to JPEG quality / denoising differences.
    #
    # Exception — low-entropy dHash guard:
    # Near-uniform images (night-sky photos, solid-colour screenshots) have pHash
    # that collapses to 0 even across DIFFERENT shots: >95% of pixels are black,
    # so the 8×8 pHash grid sees only background.  For such image pairs, pHash=0
    # is NOT a reliable identity signal, but dHash still captures directional
    # gradient differences (e.g. moon position changed → gradient changed).
    # When BOTH images have histogram entropy below _LOW_ENTROPY_THR AND dHash ≥
    # _LOW_ENTROPY_DHASH_THR, we apply the dHash gate even though pHash=0.
    #
    # Calibration data (Calibration JPEG set, 418 GT groups):
    #   Intra-group low-entropy pairs (same shot saved twice): dHash=0 always.
    #   Inter-group false-merge low-entropy pairs (different shots): dHash=4-6.
    # Threshold=3 rejects dHash≥4 while passing dHash≤2.
    #
    # Threshold multiplier is 1.0 (not 1.5) to match eff_threshold exactly.
    # Rationale (Group-24 false-chain bug):
    #   Consecutive burst-shot same-format pairs (e.g. two CR2s or two JPEGs of a
    #   textured surface taken seconds apart) can have pHash = threshold and dHash =
    #   threshold+1.  With a 1.5× dHash multiplier the dHash check passes and
    #   single-linkage union-find chains both pairs into one group.  Calibration
    #   data shows max dHash for any legitimate same-format non-rotation pair with
    #   pHash > 0 is pHash+0 (i.e., dHash ≤ pHash), so the 1.0× multiplier admits
    #   all true pairs while blocking the one-bit-above-threshold burst-shot edges.
    #
    # Gate is strictly less than (>= rejects): a pair whose dHash exactly equals
    # eff_threshold is borderline and should not be merged.  Calibration data shows
    # the maximum intra-group dHash for any same-format non-rotation pair with
    # pHash > 0 is pHash itself, so the pair sits at or below eff_threshold - 1.
    # Pairs at the boundary (dHash == eff_threshold) are consecutive-burst cross-group
    # edges (e.g. Canon EOS M100 burst: set_024 × set_025 at pHash=4, dHash=4).
    if settings.use_dual_hash and not cross_format and not is_rotated:
        dhash_val = a.dhash - b.dhash

        # Low-entropy guard: apply dHash even when pHash=0 for near-uniform images.
        # See _LOW_ENTROPY_THR / _LOW_ENTROPY_DHASH_THR constants for calibration.
        if dist_normal == 0 and a.histogram and b.histogram:
            ent_a = _histogram_entropy(a.histogram)
            ent_b = _histogram_entropy(b.histogram)
            if (ent_a < _LOW_ENTROPY_THR and ent_b < _LOW_ENTROPY_THR
                    and dhash_val >= _LOW_ENTROPY_DHASH_THR):
                return False

        # Standard dHash gate (pHash > 0 required).
        if dist_normal > 0:
            dhash_thr = eff_threshold * 1.0
            if dhash_val >= dhash_thr:
                return False

    # 5. Histogram intersection.
    #    Cross-format pairs (RAW vs JPEG) use a relaxed floor instead of the full
    #    hist_min_similarity check.  Same-shot RAW vs camera JPEG typically achieves
    #    histogram similarity ≥ 0.40 despite different colour rendering / tone curves;
    #    genuinely different images fall below 0.25.  Without this floor, the lenient
    #    cross-format pHash threshold (10 bits) can false-positive unrelated images.
    if settings.use_histogram and a.histogram and b.histogram:
        intersection = sum(min(x, y) for x, y in zip(a.histogram, b.histogram)) / 3
        if cross_format:
            if intersection < _CROSS_FORMAT_HIST_FLOOR:
                return False
        elif intersection < settings.hist_min_similarity:
            return False

    return True


# ── grouping ──────────────────────────────────────────────────────────────────

def _split_oversized_bucket(
    indices: list[int],
    records: list[ImageRecord],
    settings: Settings,
    cap: int,
    stop_flag: Optional[list[bool]] = None,
) -> list[list[int]]:
    """Break a runaway union-find bucket into tight sub-groups by requiring
    every member to pair-match the bucket's medoid.

    Union-find is *single-linkage* — A joins B's component if *any* existing
    member is pHash-similar enough.  With many near-uniform images (blank
    screenshots, near-black photos, document scans) this chains unrelated
    photos into one mega-group via 1-bit pHash intermediates.  The chain
    breaker: pick the medoid (index with minimum total pHash distance to
    sampled peers) and demand every member pass the full ``_can_be_similar``
    guard against that medoid directly.  Rejected members are processed
    iteratively so a bucket that contains several distinct duplicate clusters
    still surfaces all of them.

    Called only for buckets whose size exceeds ``settings.max_group_size``.
    Small buckets keep their original transitive closure, which is the
    correct semantics for genuine dup groups.

    ``cap <= 0`` is treated as "feature disabled" — the bucket is returned
    unchanged regardless of its size.

    Implemented iteratively (work-queue) rather than recursively to avoid
    Python's call-stack limit.  In the worst case (every medoid matches only
    itself) the old recursive version needed O(n) stack frames — fatal for
    buckets > ~1 000 images.  The iterative version has O(1) stack depth.
    """
    if cap <= 0 or len(indices) <= cap:
        return [list(indices)]

    result:  list[list[int]] = []
    pending: list[list[int]] = [list(indices)]   # work queue
    bits = {i: _np.asarray(records[i].phash.hash, dtype=_np.int64).ravel() for i in indices}

    while pending:
        # Honor Stop between rounds — a giant bucket can need many splits
        # and would otherwise ignore the Stop button for tens of seconds.
        if stop_flag and stop_flag[0]:
            # Return what we have so far so the caller can still surface
            # the partial result if it wants to.  find_groups discards it.
            return result + pending
        bucket = pending.pop()

        # Small enough — keep transitive closure as-is (genuine dup group).
        if len(bucket) <= cap:
            result.append(bucket)
            continue

        # Sample if huge — O(k) medoid computation for k=200 is plenty.
        if len(bucket) <= 200:
            sample: list[int] = bucket
        else:
            # Deterministic stride sample so the split is reproducible
            # across re-runs (pytest, cache replays, etc.).
            step = max(1, len(bucket) // 200)
            sample = [bucket[i] for i in range(0, len(bucket), step)][:200]

        # Summed Hamming distance of every sampled member to all others, from
        # how often each hash bit is set in the sample.  Same result as
        # subtracting all pairs, which took minutes on a bucket of 1 200.
        rows = _np.stack([bits[i] for i in sample])
        ones = rows.sum(axis=0)
        totals = _np.where(rows == 1, len(sample) - ones, ones).sum(axis=1)
        medoid = sample[int(totals.argmin())]

        # Members that pass the FULL similarity guard against the medoid are
        # kept together; others are queued for another split round.
        kept:     list[int] = [medoid]
        rejected: list[int] = []
        med_rec = records[medoid]
        for idx in bucket:
            if idx == medoid:
                continue
            if _can_be_similar(med_rec, records[idx], settings):
                kept.append(idx)
            else:
                rejected.append(idx)

        # Publish the kept cluster if meaningful.
        if len(kept) >= 2:
            result.append(kept)

        # Queue the rejected remainder for another split round.
        # Termination guarantee: len(rejected) < len(bucket) always because
        # the medoid is always consumed into `kept`.  The work queue strictly
        # shrinks every iteration, so the loop terminates in ≤ n rounds.
        if len(rejected) >= 2:
            pending.append(rejected)
        # Single rejected items have no pair — silently drop (no group).

    return result


def _lean_copies(members: "Iterable[ImageRecord]", settings: Settings) -> "set[Path]":
    """Copies that lost most of their metadata ("Prefer rich metadata").

    Compared are files of one format that are equally good by resolution, or
    by date with "keep oldest".  Under half of the fields of the richest copy
    counts as lost.  A field more or less says nothing: an app that compresses
    a photo often adds one of its own.
    """
    if not settings.prefer_rich_metadata:
        return set()
    equals: "dict[tuple, list[ImageRecord]]" = defaultdict(list)
    for r in members:
        if not r.is_video:
            equals[(format_of(r.path), *_sort_key(r, settings)[:-2])].append(r)
    lean: "set[Path]" = set()
    for same in equals.values():
        if len(same) < 2:
            continue
        # 0 may also mean "not counted": saved by a scan without this option.
        counts = [r.metadata_count or count_metadata_fields(r.path) for r in same]
        lean |= {r.path for r, n in zip(same, counts) if 2 * n < max(counts)}
    return lean


def _sort_key(r: ImageRecord, settings: Settings, lean: "Container[Path]" = ()):
    """Return sort key so the *best* image sorts first (ascending).

    When keep_all_formats is disabled, RAW files are preferred as originals over
    their JPEG equivalents — they contain more data and are the true camera output.
    raw_priority=0 sorts RAW before JPEG; raw_priority=1 sorts JPEG last.
    """
    strategy = settings.keep_strategy

    # RAW preference: 0 = RAW (keep), 1 = non-RAW (may be trashed as duplicate)
    # Only applied when not keeping all formats — in keep_all_formats mode both
    # RAW and JPEG are already kept as separate originals.
    if not getattr(settings, "keep_all_formats", True):
        raw_priority = 0 if r.path.suffix.lower() in RAW_EXTENSIONS else 1
    else:
        raw_priority = 0  # no preference — format split is handled by _split_by_format

    if strategy == "oldest":
        # Try EXIF date first, then filename date, then mtime.
        # Use -file_size as tiebreaker so the larger (higher-quality) file wins
        # when two images share the same timestamp (e.g. burst or exact duplicates).
        if settings.sort_by_exif_date:
            dt = extract_date_from_exif(r.path)
            if dt is not None:
                return (raw_priority, dt.timestamp(), r.path in lean, -r.file_size)
        if settings.sort_by_filename_date:
            dt = extract_date_from_filename(r.path.name)
            if dt is not None:
                return (raw_priority, dt.timestamp(), r.path in lean, -r.file_size)
        return (raw_priority, r.mtime, r.path in lean, -r.file_size)
    # pixels strategy: prefer more pixels, then the copy that still has its
    # metadata (see _lean_copies), then larger file size as tiebreaker.
    # This ensures that between two same-resolution files (pHash=0 exact duplicates)
    # the less-compressed (larger file) copy is consistently chosen as the original.
    return (raw_priority, -r.pixels, r.path in lean, -r.file_size)


def find_groups(
    records: list[ImageRecord],
    settings: Settings,
    progress_cb: Optional[ProgressCb] = None,
    stop_flag: Optional[list[bool]] = None,
    pause_flag: Optional[list[bool]] = None,
    resume_state=None,   # ScanState instance if resuming
    kept_formats_out: "Optional[list]" = None,
) -> tuple[list[DuplicateGroup], Optional[object]]:
    """
    Group visually similar images, apply series detection, and classify originals vs previews.

    Returns (groups, partial_state_or_none).
    partial_state_or_none is a ScanState if paused mid-comparison, else None.

    A photo that exists as RAW and JPEG with "Keep all formats" on is matched
    but is no group, because nothing goes to the trash.  Each such set of files
    is added to *kept_formats_out*, so that the caller can say so instead of
    looking as if the RAW file had not been recognised.
    """
    n = len(records)

    # Initialize union-find, possibly from resumed state
    if resume_state and resume_state.union_parent and len(resume_state.union_parent) == n:
        parent = list(resume_state.union_parent)
        start_i = resume_state.compare_i
    else:
        parent = list(range(n))
        start_i = 0

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        px, py = find(x), find(y)
        if px != py:
            parent[px] = py

    # Maximum effective threshold used across all pair types.
    # Series pairs use a multiplied threshold; cross-format RAW/JPEG pairs use
    # cross_format_threshold_factor; rotation pairs use rotation_threshold_factor.
    # We query the BK-tree with the widest radius and let _can_be_similar apply
    # the exact per-pair logic.
    #
    # Fix #164: the cross-format BK-tree query radius must use _CF_BASE_THRESHOLD
    # (a fixed constant = 2) rather than settings.threshold.  _can_be_similar uses
    # cf_abs_threshold = _CF_BASE_THRESHOLD * cf_factor (fixed at 12 bits for the
    # default cf_factor=6.0).  Using settings.threshold * cf_factor would produce a
    # query radius that grows with the user's threshold slider (e.g. threshold=10 →
    # radius=60), causing the BK-tree to return thousands of false candidates that
    # single-linkage union-find then chains into giant groups of unrelated images.
    _cf_abs_query_thr = int(
        _CF_BASE_THRESHOLD * getattr(settings, "cross_format_threshold_factor", 6.0)
    )
    _max_query_thr = max(
        settings.threshold,
        int(settings.threshold * getattr(settings, "series_threshold_factor",    1.0)),
        _cf_abs_query_thr,
        int(2 * getattr(settings, "rotation_threshold_factor",  3.0)),  # fixed floor, not scaled
    )

    if n > _BKTREE_THRESHOLD:
        # ── BK-tree fast path ─────────────────────────────────────────────
        # Pre-compute integer hash values for all 4 orientations once.
        # Querying with all rotation hashes ensures rotated copies are found
        # even though the BK-tree is indexed only on the upright phash.
        hash_ints      = [int(str(r.phash), 16) for r in records]
        hash_ints_r90  = [
            int(str(r.phash_r90),  16) if r.phash_r90  is not None else hash_ints[i]
            for i, r in enumerate(records)
        ]
        hash_ints_r180 = [
            int(str(r.phash_r180), 16) if r.phash_r180 is not None else hash_ints[i]
            for i, r in enumerate(records)
        ]
        hash_ints_r270 = [
            int(str(r.phash_r270), 16) if r.phash_r270 is not None else hash_ints[i]
            for i, r in enumerate(records)
        ]

        bk = _BKTree()
        for i, h in enumerate(hash_ints):
            bk.insert(h, i)

        for i in range(start_i, n):
            if stop_flag and stop_flag[0]:
                return [], None
            if pause_flag and pause_flag[0]:
                from scan_state import ScanState, serialize_record
                partial = ScanState(
                    phase="comparing",
                    records=[serialize_record(r) for r in records],
                    compare_i=i,
                    union_parent=list(parent),
                )
                return [], partial

            if progress_cb and i % 200 == 0:
                progress_cb(
                    f"Comparing {i + 1:,} / {n:,}…",
                    i, n, "Comparing",
                )

            # Query with all 4 rotations to catch rotation-equivalent duplicates
            candidates: set[int] = set(bk.query(hash_ints[i],      _max_query_thr))
            candidates.update(    bk.query(hash_ints_r90[i],  _max_query_thr))
            candidates.update(    bk.query(hash_ints_r180[i], _max_query_thr))
            candidates.update(    bk.query(hash_ints_r270[i], _max_query_thr))
            for j in candidates:
                if j <= i:
                    continue
                if _can_be_similar(records[i], records[j], settings):
                    union(i, j)

        if progress_cb:
            progress_cb("Comparing complete.", n, n, "Comparing")

    else:
        # ── O(n²) brute-force for small collections / resumed scans ───────
        total_comparisons = n * (n - 1) // 2
        done_comparisons  = (
            start_i * (n - start_i) + start_i * (start_i - 1) // 2
            if start_i else 0
        )

        for i in range(start_i, n):
            if stop_flag and stop_flag[0]:
                return [], None
            if pause_flag and pause_flag[0]:
                from scan_state import ScanState, serialize_record
                partial = ScanState(
                    phase="comparing",
                    records=[serialize_record(r) for r in records],
                    compare_i=i,
                    union_parent=list(parent),
                )
                return [], partial

            if progress_cb and i % 10 == 0:
                progress_cb(
                    f"Comparing image {i + 1}/{n}…",
                    done_comparisons, total_comparisons, "Comparing",
                )

            for j in range(i + 1, n):
                done_comparisons += 1
                if _can_be_similar(records[i], records[j], settings):
                    union(i, j)

        if progress_cb:
            progress_cb("Comparing complete.", total_comparisons, total_comparisons, "Comparing")

    # ── bucket by union-find root ────────────────────────────────────────
    buckets: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        buckets[find(i)].append(i)

    groups: list[DuplicateGroup] = []
    group_counter = 0
    grouped_indices: set[int] = set()

    # Runaway-group safety net: when ``max_group_size`` is set, any bucket
    # that grew beyond that cap via union-find chaining is split by the
    # medoid rule.  Prevents a single mega-group of hundreds of unrelated
    # near-uniform images (blank docs, dark photos) from appearing in the
    # results.  Disabled when ``max_group_size`` <= 0.
    _cap = max(0, int(getattr(settings, "max_group_size", 0)))

    for indices in buckets.values():
        # Stop is honored between buckets so giant clusters don't tie up the
        # Stop button while their split + classify is in flight.
        if stop_flag and stop_flag[0]:
            return [], None
        if len(indices) < 2:
            continue

        # Split oversized buckets; otherwise pass the bucket through as-is.
        if _cap > 0 and len(indices) > _cap:
            sub_buckets = _split_oversized_bucket(
                indices, records, settings, _cap, stop_flag=stop_flag,
            )
        else:
            sub_buckets = [indices]

        for sub in sub_buckets:
            if len(sub) < 2:
                continue
            group_counter += 1
            members = [records[i] for i in sub]
            result_group = _classify_group(
                members, settings, f"g{group_counter:04d}", stop_flag=stop_flag,
            )
            if result_group is not None:
                groups.append(result_group)
                grouped_indices.update(sub)
            elif kept_formats_out is not None and settings.keep_all_formats and len(
                    {format_of(r.path) for r in members}) > 1:
                kept_formats_out.append(members)

    # ── Ambiguous detection ───────────────────────────────────────────────
    # Find image pairs whose pHash distance is within (threshold, threshold*factor].
    # These are "borderline" matches — not confidently duplicates, but not clearly
    # different either. We group them and flag as ambiguous for manual review.
    if settings.ambiguous_detection and settings.ambiguous_threshold_factor > 1.0:
        amb_threshold = settings.threshold * settings.ambiguous_threshold_factor
        # Only consider singletons not already in a regular group
        singletons = [i for i in range(n) if i not in grouped_indices]
        m = len(singletons)

        if m >= 2:
            amb_parent = list(range(m))

            def amb_find(x: int) -> int:
                while amb_parent[x] != x:
                    amb_parent[x] = amb_parent[amb_parent[x]]
                    x = amb_parent[x]
                return x

            def amb_union(x: int, y: int) -> None:
                px, py = amb_find(x), amb_find(y)
                if px != py:
                    amb_parent[px] = py

            def _amb_pair_ok(a: ImageRecord, b: ImageRecord) -> bool:
                ar_a = a.width / a.height if a.height else 1.0
                ar_b = b.width / b.height if b.height else 1.0
                if abs(ar_a - ar_b) / max(ar_a, ar_b, 0.001) > settings.ar_tolerance_pct / 100:
                    return False
                if abs(a.brightness - b.brightness) > settings.brightness_max_diff:
                    return False
                pdist = a.phash - b.phash
                return settings.threshold < pdist <= amb_threshold

            if m > _BKTREE_THRESHOLD:
                # BK-tree fast path for ambiguous detection
                sing_hashes = [int(str(records[singletons[si]].phash), 16) for si in range(m)]
                amb_bk = _BKTree()
                for si, h in enumerate(sing_hashes):
                    amb_bk.insert(h, si)
                for si in range(m):
                    for sj in amb_bk.query(sing_hashes[si], int(amb_threshold)):
                        if sj <= si:
                            continue
                        if _amb_pair_ok(records[singletons[si]], records[singletons[sj]]):
                            amb_union(si, sj)
            else:
                for si in range(m):
                    for sj in range(si + 1, m):
                        if _amb_pair_ok(records[singletons[si]], records[singletons[sj]]):
                            amb_union(si, sj)

            amb_buckets: dict[int, list[int]] = defaultdict(list)
            for si in range(m):
                amb_buckets[amb_find(si)].append(si)

            for bucket_si in amb_buckets.values():
                if len(bucket_si) < 2:
                    continue
                group_counter += 1
                members = [records[singletons[si]] for si in bucket_si]
                gid = f"amb{group_counter:04d}"
                groups.append(DuplicateGroup(
                    originals=members,
                    previews=[],
                    is_series=False,
                    is_ambiguous=True,
                    group_id=gid,
                ))

    # ── RAW next to an edited JPEG ────────────────────────────────────────
    # Only when formats are not kept side by side; otherwise nothing would be
    # offered for these files anyway.
    if not settings.keep_all_formats:
        taken = {r.path for g in groups for r in (*g.originals, *g.previews)}
        for raw_rec, other in _same_moment_pairs(
                [r for r in records if r.path not in taken]):
            group_counter += 1
            groups.append(DuplicateGroup(
                originals=[raw_rec],
                previews=[other],
                is_series=False,
                is_ambiguous=True,
                group_id=f"amb{group_counter:04d}",
                ambiguous_reason=(
                    "Taken in the same second, but the picture was edited or "
                    "cropped after the RAW was shot."),
            ))

    return groups, None


# Same capture second and at most this many differing pHash bits.  Crops and
# colour edits of one shot measure 4-12; two different shots start around 20.
_SAME_MOMENT_MAX_PHASH: int = 12


def _same_moment_pairs(
    records: "list[ImageRecord]",
) -> "list[tuple[ImageRecord, ImageRecord]]":
    """Pair leftover RAW files with the photo made from them.

    A cropped or recoloured export looks too different from its RAW for the
    normal comparison, but both carry the same capture time.  Bursts put
    several shots in one second, so each side must also be the other's best
    match.
    """
    by_time: "dict[object, tuple[list, list]]" = {}
    for r in records:
        if r.exif_date is None or r.is_video:
            continue
        raws, others = by_time.setdefault(r.exif_date, ([], []))
        (raws if r.path.suffix.lower() in RAW_EXTENSIONS else others).append(r)

    def distance(raw: ImageRecord, other: ImageRecord) -> int:
        turned = [h for h in (raw.phash, raw.phash_r90, raw.phash_r270)
                  if h is not None]
        return min(int(h - other.phash) for h in turned)

    pairs = []
    for raws, others in by_time.values():
        if not raws or not others:
            continue
        for raw in raws:
            best = min(others, key=lambda o: distance(raw, o))
            if (distance(raw, best) <= _SAME_MOMENT_MAX_PHASH
                    and min(raws, key=lambda r: distance(r, best)) is raw):
                pairs.append((raw, best))
    return pairs


def _classify_group(
    members: list[ImageRecord],
    settings: Settings,
    group_id: str,
    stop_flag: Optional[list[bool]] = None,
) -> Optional[DuplicateGroup]:
    """
    Given a set of similar images, classify each as original or preview.

    Same-dimension handling distinguishes three cases:
      - Exact duplicates (pHash ≤ _EXACT_DUP_PHASH within the bucket): same image
        saved/exported twice.  Keep the best copy (keep_all_formats: the best of
        each file type); trash the rest as duplicates.
      - Cross-format pairs (RAW vs JPEG of the same shot): behaviour depends on
        keep_all_formats.  When True (default), ALL members are kept as originals
        so the group disappears from the review list — nothing is trashable.
        When False, the RAW is the authoritative master (kept) and every non-RAW
        (JPEG/PNG) is marked as a duplicate (preview/trash).
      - Genuine series / burst (pHash > _EXACT_DUP_PHASH, same format): different
        shots at the same resolution.  Keep all; none are previews.

    A member is only a preview if BOTH dimensions are strictly smaller than the best.

    Returns None if no previews were found (nothing to trash).
    """
    lean = _lean_copies(members, settings)
    members_sorted = sorted(members, key=lambda r: _sort_key(r, settings, lean))
    global_best = members_sorted[0]

    # Precompute once per record so the O(n²) same-dimension loop below
    # doesn't repeat ``path.suffix.lower()`` ~n² times for large series
    # buckets (500-member burst → ~250k lower() calls saved).
    is_raw_flags = [r.path.suffix.lower() in RAW_EXTENSIONS for r in members_sorted]

    # ── series / exact-dup detection ─────────────────────────────────────
    series_indices:   set[int] = set()   # genuine burst shots — keep all
    exact_dup_indices: set[int] = set()  # exact same-image copies — trash extras
    is_series = False

    def _keep_best(copies: "list[int]") -> None:
        """Keep the best of several copies of one picture, or with "keep all
        formats" the best of each file type (a JPG and a PNG, a CR2 and the
        DNG made from it).  *copies* is sorted, best first."""
        kept: set[str] = set()
        for idx in copies:
            fmt = format_of(members_sorted[idx].path) if settings.keep_all_formats else ""
            if fmt in kept:
                exact_dup_indices.add(idx)
            else:
                kept.add(fmt)
                # A photo still has to pass the size check below: the best of
                # several small previews is a preview too.
                if is_raw_flags[idx] and settings.keep_all_formats:
                    series_indices.add(idx)

    # ── cross-format detection (always runs, independent of disable_series_detection) ──
    # Fix #158: when disable_series_detection=True the entire dim-bucket block was
    # skipped, which meant RAW+JPEG pairs of the same shot with keep_all_formats=True
    # were never added to series_indices, so they fell through to _is_preview and the
    # JPEG was incorrectly flagged as a duplicate to trash.  Cross-format handling must
    # always run regardless of series detection being enabled or disabled.
    _has_any_raw    = any(is_raw_flags)
    _has_any_nonraw = not all(is_raw_flags)
    _group_is_mixed_format = _has_any_raw and _has_any_nonraw

    if _group_is_mixed_format:
        # Fast path: whole group is cross-format (RAW + non-RAW).  Build a
        # temporary dim-bucket so we can pair each RAW with its JPEG partners
        # using the cross-format dimension tolerance (_CROSS_FORMAT_DIM_TOL).
        tol_cf = _CROSS_FORMAT_DIM_TOL

        def _cf_same_dim(i: int, j: int) -> bool:
            """True if a RAW+JPEG pair share the same capture resolution."""
            if is_raw_flags[i] == is_raw_flags[j]:
                return False   # same-format pair — not handled here
            a = members_sorted[i]
            b = members_sorted[j]
            if a.width == 0 or a.height == 0 or b.width == 0 or b.height == 0:
                return False
            w_ratio = abs(a.width - b.width) / max(a.width, b.width)
            h_ratio = abs(a.height - b.height) / max(a.height, b.height)
            if w_ratio <= tol_cf and h_ratio <= tol_cf:
                return True
            # Also accept transposed dimensions (portrait RAW vs landscape JPEG)
            w_rot = abs(a.width - b.height) / max(a.width, b.height)
            h_rot = abs(a.height - b.width) / max(a.height, b.width)
            return w_rot <= tol_cf and h_rot <= tol_cf

        cf_parent = list(range(len(members_sorted)))

        def _cf_find(x: int) -> int:
            while cf_parent[x] != x:
                cf_parent[x] = cf_parent[cf_parent[x]]
                x = cf_parent[x]
            return x

        def _cf_union(x: int, y: int) -> None:
            px, py = _cf_find(x), _cf_find(y)
            if px != py:
                cf_parent[px] = py

        for _i in range(len(members_sorted)):
            for _j in range(_i + 1, len(members_sorted)):
                if _cf_same_dim(_i, _j):
                    _cf_union(_i, _j)

        cf_buckets: dict[int, list[int]] = defaultdict(list)
        for _i in range(len(members_sorted)):
            cf_buckets[_cf_find(_i)].append(_i)

        for cf_bucket_indices in cf_buckets.values():
            if len(cf_bucket_indices) < 2:
                continue
            cf_raw_flags = {is_raw_flags[bi] for bi in cf_bucket_indices}
            cf_all_cross = (True in cf_raw_flags and False in cf_raw_flags)
            if not cf_all_cross:
                continue
            # This dimension bucket contains both RAW and non-RAW files.
            # Within each same-format sub-group (all RAWs, or all non-RAWs),
            # exact-duplicate copies must still be handled as duplicates —
            # only the BEST copy of each format is an "original" to keep.
            # Build per-format sorted lists and pick the best of each format.
            keep_all = getattr(settings, "keep_all_formats", True)
            by_ext_cf: dict[str, list[int]] = defaultdict(list)
            for bi in cf_bucket_indices:
                ext = members_sorted[bi].path.suffix.lower()
                by_ext_cf[ext].append(bi)

            for ext, ext_indices in by_ext_cf.items():
                ext_sorted = sorted(ext_indices,
                                    key=lambda bi: _sort_key(members_sorted[bi], settings, lean))
                # Best copy of every shot in this format.  A burst can put
                # several shots into one group, because each RAW resembles the
                # JPEG next to its own; those are not copies of each other.
                kept_here: list[int] = []
                for bi in ext_sorted:
                    if any(_same_picture(members_sorted[bi], members_sorted[k])
                           for k in kept_here):
                        exact_dup_indices.add(bi)
                    else:
                        kept_here.append(bi)
                if keep_all or is_raw_flags[ext_sorted[0]]:
                    series_indices.update(kept_here)
                else:
                    # keep_all=False: a photo goes when the RAW of that very
                    # shot is here, and stays when it is only a neighbour's.
                    raws = [members_sorted[k] for k in cf_bucket_indices
                            if is_raw_flags[k]]
                    for bi in kept_here:
                        photo = members_sorted[bi]
                        if (len(kept_here) == 1 or any(
                                r.path.stem.lower() == photo.path.stem.lower()
                                or _same_picture(r, photo) for r in raws)):
                            exact_dup_indices.add(bi)
                        else:
                            series_indices.add(bi)
            is_series = True

    if not getattr(settings, "disable_series_detection", False):
        tol = settings.series_tolerance_pct / 100.0

        def _same_dim(i: int, j: int) -> bool:
            a = members_sorted[i]
            b = members_sorted[j]
            if a.width == 0 or a.height == 0 or b.width == 0 or b.height == 0:
                return False
            w_ratio = abs(a.width - b.width) / max(a.width, b.width)
            h_ratio = abs(a.height - b.height) / max(a.height, b.height)
            # For cross-format pairs (RAW vs JPEG), use a wider tolerance:
            # rawpy decodes the full sensor area, adding a few border pixels
            # vs the camera JPEG crop (e.g. 6024×4020 vs 6000×4000 = 0.4%).
            effective_tol = (
                max(tol, _CROSS_FORMAT_DIM_TOL)
                if is_raw_flags[i] != is_raw_flags[j] else tol
            )
            if w_ratio <= effective_tol and h_ratio <= effective_tol:
                return True
            # Also check swapped (portrait RAW vs landscape JPEG or vice versa):
            # rawpy may decode a CR2 in portrait orientation (height > width) while
            # the matching camera JPEG is stored as landscape (width > height).
            # e.g. CR2 4020×6024 vs JPEG 6000×4000 — same sensor, axes transposed.
            w_ratio_rot = abs(a.width - b.height) / max(a.width, b.height)
            h_ratio_rot = abs(a.height - b.width) / max(a.height, b.width)
            return w_ratio_rot <= effective_tol and h_ratio_rot <= effective_tol

        # Build dimension buckets (union-find for transitivity)
        dim_parent = list(range(len(members_sorted)))

        def dim_find(x: int) -> int:
            while dim_parent[x] != x:
                dim_parent[x] = dim_parent[dim_parent[x]]
                x = dim_parent[x]
            return x

        def dim_union(x: int, y: int) -> None:
            px, py = dim_find(x), dim_find(y)
            if px != py:
                dim_parent[px] = py

        for i in range(len(members_sorted)):
            # Cheap periodic stop check for very large groups (5000+ members
            # would otherwise tie up the Stop button for several seconds).
            if stop_flag and stop_flag[0] and (i & 0x3F) == 0:
                return None
            for j in range(i + 1, len(members_sorted)):
                if _same_dim(i, j):
                    dim_union(i, j)

        dim_buckets: dict[int, list[int]] = defaultdict(list)
        for i in range(len(members_sorted)):
            dim_buckets[dim_find(i)].append(i)

        for bucket_indices in dim_buckets.values():
            if len(bucket_indices) < 2:
                continue

            recs = [members_sorted[i] for i in bucket_indices]

            # Check whether all pairs in this bucket are visually identical.
            # pHash ≤ _EXACT_DUP_PHASH means "same image, different file" —
            # keep only the best copy and trash the rest.
            # pHash > _EXACT_DUP_PHASH means genuine burst/series shots.
            #
            # We only need the boolean "any pair exceeds _EXACT_DUP_PHASH",
            # not the exact maximum — short-circuit on the first such pair so
            # large genuine-series buckets (e.g. 500-shot bursts) don't pay the
            # full O(n²) cost just to learn they are not exact duplicates.
            exceeds_exact = False
            for a in range(len(recs)):
                if exceeds_exact:
                    break
                ph_a = recs[a].phash
                for b in range(a + 1, len(recs)):
                    if int(ph_a - recs[b].phash) > _EXACT_DUP_PHASH:
                        exceeds_exact = True
                        break

            # A bucket is "all cross-format" when it contains both RAW and
            # non-RAW files — i.e. the same shot in two different file formats.
            raw_flags = {is_raw_flags[bi] for bi in bucket_indices}
            all_cross_format = (True in raw_flags and False in raw_flags)

            if all_cross_format:
                # Cross-format sub-bucket inside series detection: this was already
                # handled by the cross-format block above.  Skip to avoid double-counting
                # (series_indices already contains these members).
                pass
            elif not exceeds_exact:
                # Same picture: keep the best, trash the rest.
                _keep_best(bucket_indices)
            else:
                # Possible series OR rotation-equivalent pair with elevated direct pHash.
                # 180°-rotated JPEG copies have the same dimensions but large direct
                # pHash distance; their rotation-aware minimum distance is small (≤ 6).
                # Detect rotation duplicates by checking if ALL intra-bucket pairs have
                # a rotation-aware minimum distance within the rotation threshold.
                # Fixed physical floor — same reasoning as in _can_be_similar:
                # rotation drift ≤ 6 bits regardless of the calibration threshold.
                _base = 2
                rot_thr = int(_base * getattr(settings, "rotation_threshold_factor", 3.0))

                def _rot_aware_dist(ra: "ImageRecord", rb: "ImageRecord") -> int:
                    d = int(ra.phash - rb.phash)
                    for rh in (rb.phash_r90, rb.phash_r180, rb.phash_r270):
                        if rh is not None:
                            d = min(d, int(ra.phash - rh))
                    for rh in (ra.phash_r90, ra.phash_r180, ra.phash_r270):
                        if rh is not None:
                            d = min(d, int(rh - rb.phash))
                    return d

                all_rotation_pairs = all(
                    _rot_aware_dist(recs[a], recs[b]) <= rot_thr
                    for a in range(len(recs))
                    for b in range(a + 1, len(recs))
                )

                if all_rotation_pairs:
                    # Same image saved at different orientations.  Keep best; trash rest.
                    _keep_best(bucket_indices)
                else:
                    # Possible series / burst.  Union-find is single-linkage, so a
                    # chain A→B→C (each pair ≤ threshold) can end up in the same
                    # bucket even when A and C are visually unrelated.  Guard against
                    # this by requiring every confirmed series member to be within
                    # series_threshold of the bucket medoid — not just of its nearest
                    # neighbour.  Outliers are excluded from series_indices and fall
                    # through to the normal _is_preview check below.
                    series_thr = int(settings.threshold * settings.series_threshold_factor)

                    # Medoid: the member with the smallest total pHash distance to
                    # all others in the bucket (most "central" image).
                    medoid_local = min(
                        range(len(recs)),
                        key=lambda li: sum(
                            int(recs[li].phash - recs[lj].phash)
                            for lj in range(len(recs)) if lj != li
                        ),
                    )
                    med_rec = recs[medoid_local]

                    confirmed_series: list[int] = []
                    for k_local, (bi, rec_bi) in enumerate(zip(bucket_indices, recs)):
                        # Use rotation-aware distance so rotated copies aren't evicted.
                        d = int(med_rec.phash - rec_bi.phash)
                        for rh in (rec_bi.phash_r90, rec_bi.phash_r180, rec_bi.phash_r270):
                            if rh is not None:
                                d = min(d, int(med_rec.phash - rh))
                        # Fix #157: pHash-distance gate alone is insufficient because
                        # _can_be_similar was already satisfied for every member of the
                        # bucket at union-find time (that is how they ended up here).
                        # However the "confirmed series" list re-validates at series_thr
                        # (which may be > threshold when series_threshold_factor > 1).
                        # Apply the full _can_be_similar guard against the medoid so that
                        # images admitted only by the wider series threshold but failing
                        # the brightness / histogram / dHash guards are evicted, preventing
                        # unrelated same-resolution images from being lumped into one series.
                        if d <= series_thr and _can_be_similar(med_rec, rec_bi, settings):
                            confirmed_series.append(bi)

                    if len(confirmed_series) >= 2:
                        is_series = True
                        series_indices.update(confirmed_series)
                    # Members not in confirmed_series are not added to series_indices;
                    # they fall through to _is_preview at the classify stage below.

    # ── classify originals vs previews ───────────────────────────────────
    preview_ratio_gap = 1.0 - settings.preview_ratio

    originals: list[ImageRecord] = []
    previews: list[ImageRecord] = []

    if settings.keep_all_formats:
        originals, previews = _split_by_format(
            members_sorted, global_best, settings, series_indices, exact_dup_indices
        )
    else:
        for idx, member in enumerate(members_sorted):
            if idx in exact_dup_indices:
                previews.append(member)
            elif idx in series_indices:
                originals.append(member)
            elif _is_preview(member, global_best, preview_ratio_gap):
                previews.append(member)
            else:
                originals.append(member)

    # If no previews, this group is all originals (nothing to trash)
    if not previews:
        return None

    return DuplicateGroup(
        originals=originals,
        previews=previews,
        is_series=is_series,
        group_id=group_id,
    )


def _is_preview(member: ImageRecord, best: ImageRecord, ratio_gap: float) -> bool:
    """
    Return True if member should be treated as a duplicate/preview of best.

    Three cases:
    1. Same resolution: all members other than best are previews (burst shots /
       same-quality duplicates). The one with the most pixels (best) is kept;
       the rest are sent to trash.  ratio_gap is ignored because there is no
       meaningful size difference to measure.
    2. Rotation-equivalent: member is the same image at a 90°/270° orientation
       (width and height exactly swapped vs best).  The non-best member is the
       copy to trash; the best (higher quality / larger file) is kept.
    3. Different resolution: member must be strictly smaller in BOTH dimensions
       by at least ratio_gap fraction (original resize/compress workflow).
    """
    if best.width == 0 or best.height == 0:
        return False
    if member is best:
        return False
    # Same-resolution duplicates (burst shots, re-saves, same-quality copies)
    if member.width == best.width and member.height == best.height:
        return True
    # Rotation-equivalent duplicates: 90° or 270°-rotated copies swap w↔h exactly.
    # pHash comparison has already confirmed visual similarity; here we just need
    # to recognise the transposed-dimension signature so the non-best copy is trashed.
    if member.width == best.height and member.height == best.width:
        return True
    # Downscaled / compressed copies
    w_threshold = best.width * (1.0 - ratio_gap)
    h_threshold = best.height * (1.0 - ratio_gap)
    return member.width < w_threshold and member.height < h_threshold


def _split_by_format(
    members: list[ImageRecord],
    global_best: ImageRecord,
    settings: Settings,
    series_indices: set[int],
    exact_dup_indices: set[int],
) -> tuple[list[ImageRecord], list[ImageRecord]]:
    """
    For keep_all_formats mode:
    - Keep the best representative of EACH file extension, but ONLY if it has
      the same dimensions as the global best (i.e., the full-resolution copy).
    - Smaller versions in any format are still treated as previews.
    - Genuine series members (different content, same dims) are always kept.
    - Exact duplicate members (same content, same dims) are trashed.
    """
    by_ext: dict[str, list[tuple[int, ImageRecord]]] = defaultdict(list)
    for idx, m in enumerate(members):
        by_ext[m.path.suffix.lower()].append((idx, m))

    tol = settings.series_tolerance_pct / 100.0
    preview_ratio_gap = 1.0 - settings.preview_ratio

    def _same_size_as_best(r: ImageRecord) -> bool:
        if global_best.width == 0 or global_best.height == 0:
            return False
        w_ratio = abs(r.width - global_best.width) / max(r.width, global_best.width)
        h_ratio = abs(r.height - global_best.height) / max(r.height, global_best.height)
        # Cross-format pairs get a wider tolerance: rawpy decodes a few extra
        # sensor-border pixels so a CR2 decodes larger than the camera JPEG.
        r_is_raw = r.path.suffix.lower() in RAW_EXTENSIONS
        best_is_raw = global_best.path.suffix.lower() in RAW_EXTENSIONS
        effective_tol = (
            max(tol, _CROSS_FORMAT_DIM_TOL)
            if r_is_raw != best_is_raw else tol
        )
        return w_ratio <= effective_tol and h_ratio <= effective_tol

    originals: list[ImageRecord] = []
    previews: list[ImageRecord] = []

    for ext_items in by_ext.values():
        lean = _lean_copies([r for _i, r in ext_items], settings)
        ext_sorted = sorted(ext_items, key=lambda t: _sort_key(t[1], settings, lean))

        # Exact duplicates are always trashed regardless of size
        exact_in_ext    = [(idx, m) for idx, m in ext_sorted if idx in exact_dup_indices]
        series_in_ext   = [(idx, m) for idx, m in ext_sorted if idx in series_indices]
        non_series_in_ext = [
            (idx, m) for idx, m in ext_sorted
            if idx not in series_indices and idx not in exact_dup_indices
        ]

        for _, m in exact_in_ext:
            previews.append(m)

        # Genuine series members of this format are always kept as originals
        for _, m in series_in_ext:
            originals.append(m)

        # For non-series, non-exact-dup members: keep the best if full-resolution
        if non_series_in_ext:
            ns_best_idx, ns_best = non_series_in_ext[0]
            # A format's best copy is kept as an original when it is either:
            #   (a) same-size as the global best (within cross-format tolerance), OR
            #   (b) not small enough to count as a preview under the preview_ratio rule.
            # Case (b) handles cross-format pairs like a 5 700×3 800 camera JPEG matched
            # with a 6 036×4 020 RAW — they differ by ~5 % which exceeds the strict
            # 2 % cross-format dim tolerance but are clearly not preview-sized thumbnails
            # (94 % of full size).  Without this fallback those near-full-res JPEGs were
            # incorrectly trashed even when keep_all_formats=True.
            if _same_size_as_best(ns_best) or not _is_preview(ns_best, global_best, preview_ratio_gap):
                originals.append(ns_best)
            else:
                previews.append(ns_best)
            # Remaining: preview-size check — near-same-size kept as originals.
            # Extra guard for same-dimension files: only trash if pHash is close
            # enough to confirm an exact duplicate.  Different photos taken with
            # the same camera model share identical width×height but have distinct
            # content and must not be trashed as previews.
            for _, m in non_series_in_ext[1:]:
                if _is_preview(m, global_best, preview_ratio_gap):
                    if m.width == global_best.width and m.height == global_best.height:
                        # Same dimensions as best: only trash genuine exact duplicates.
                        if (m.phash - ns_best.phash) <= _EXACT_DUP_PHASH:
                            previews.append(m)   # exact duplicate → trash
                        else:
                            originals.append(m)  # different shot, same camera → keep
                    else:
                        previews.append(m)   # rotation-equivalent or smaller → trash
                else:
                    originals.append(m)

    return originals, previews


# ── Video duplicate detection ─────────────────────────────────────────────────
# Lives in video_scan.py (reading) and video_match.py (rules).  Re-exported here
# because the scan workers and other callers import both kinds from scanner.
from video_scan import collect_videos, find_video_duplicates  # noqa: E402,F401
