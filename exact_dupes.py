"""
exact_dupes.py — find byte-identical files before anything gets decoded.

A photo library accumulates literal copies: "IMG_2201 (1).jpg", a folder
duplicated onto a second drive, an import run twice. Perceptual hashing finds
them, but it pays full price for each one -- decode, resize, four rotation
hashes, a histogram -- to rediscover something a file comparison settles in a
few milliseconds.

This module identifies those clusters so the scanner can hash one member and
copy the result to the rest. It changes speed only: byte-identical files
produce byte-identical hashes, so the groups the scan reports are the same
either way. That property is what makes the feature safe, and it is what the
calibration golden master checks.

Cost control matters as much as the saving, because a wasted read makes warm
scans slower rather than faster:

  * Files with a unique size are never opened at all. Size comes from one
    stat, and no two byte-identical files can differ in size.
  * A size collision is settled first by a partial digest (the first and last
    64 KB), which for the common case of same-size-different-content files
    reads 128 KB instead of the whole file.
  * The full read happens only when the partial digest also collides. For
    files of 128 KB or less the partial digest already covered every byte, so
    no second pass is needed.

Reused for video: scanner.find_video_duplicates calls find_clone_map() too,
once per (extension, size) bucket, to confirm the most common real video
duplicate (an exact copy) before falling back to perceptual frame hashing.
Nothing here is image-specific -- paths are opened generically -- but a
change made with only the image caller in mind (a different call cadence,
an assumption about typical file sizes) could affect video matching without
that being obvious from this file alone. The ``sizes`` parameter exists
specifically for the video caller: every member of one bucket already
shares a known size, so passing it in skips a redundant stat() per file.
"""
from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

__all__ = ["CHUNK", "clone_record", "find_clone_map", "partial_digest", "full_digest"]

CHUNK = 64 * 1024
_READ_BLOCK = 1024 * 1024
_DIGEST_SIZE = 16   # 128-bit blake2b: collision risk is not the failure mode here


def partial_digest(path: "Path | str", size: int) -> str:
    """Digest of the first and last CHUNK bytes, salted with the size.

    For files of 2*CHUNK or less this covers every byte, so the caller can
    treat it as a full content digest (see `find_clone_map`).
    """
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    h.update(str(size).encode("ascii"))
    with open(path, "rb") as fh:
        h.update(fh.read(CHUNK))
        if size > CHUNK:
            fh.seek(max(CHUNK, size - CHUNK))
            h.update(fh.read(CHUNK))
    return h.hexdigest()


def full_digest(path: "Path | str", stop_flag: "Optional[list]" = None) -> str:
    """Digest of the whole file.

    find_clone_map already checks stop_flag between files, but a genuine
    video duplicate is exactly the pair whose partial digest matched and so
    escalates to a full read (the size<=2*CHUNK shortcut only applies to
    small files) -- for a multi-GB video pair, that single read could
    otherwise make Stop block for as long as one full hash takes, with no
    checkpoint at all inside it. Checked once per _READ_BLOCK (1 MB):
    negligible next to the disk read itself, and more than fine-grained
    enough that Stop's added latency here is in the same ballpark as every
    other Stop-check point in this codebase.

    Raises InterruptedError (a stdlib OSError subclass) when stopped
    mid-read, so the existing ``except OSError: continue`` in find_clone_map
    already handles it correctly with no caller-side change: an interrupted
    digest is treated exactly like an unreadable file -- skipped, no
    byte-identity conclusion drawn for it.
    """
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(_READ_BLOCK), b""):
            if stop_flag and stop_flag[0]:
                raise InterruptedError("full_digest stopped mid-read")
            h.update(block)
    return h.hexdigest()


def _size_of(path: "Path | str") -> "Optional[int]":
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def find_clone_map(
    paths: "Sequence[Any]",
    candidates: "Optional[Iterable[int]]" = None,
    sizes: "Optional[Sequence[Optional[int]]]" = None,
    stop_flag: "Optional[list]" = None,
) -> "dict[int, int]":
    """Map each byte-identical duplicate's index to its representative's.

    The representative is always the *lowest* index in its cluster, which lets
    a sequential caller materialise a clone the moment it reaches it: the
    original has necessarily been processed already.

    Only indices in *candidates* are considered (default: all of them), so a
    caller can exclude files it will not hash anyway -- ones already in the
    library cache, for instance, where there is no decode to save.

    Unreadable files are dropped from consideration rather than raising: this
    is an optimisation, and a file that cannot be opened here will be reported
    properly by the hasher a moment later.
    """
    # Sorted so the representative is always the lowest index, regardless of
    # the order a caller happens to list *candidates* in -- the contract this
    # docstring promises, not an accident of the current caller's ordering.
    idxs = list(range(len(paths))) if candidates is None else sorted(candidates)
    if len(idxs) < 2:
        return {}

    by_size: "dict[int, list[int]]" = defaultdict(list)
    for i in idxs:
        size = sizes[i] if sizes is not None else _size_of(paths[i])
        if not size:
            continue   # unreadable, or empty: nothing to compare
        by_size[size].append(i)

    clone_map: "dict[int, int]" = {}
    for size, bucket in by_size.items():
        if len(bucket) < 2:
            continue   # a unique size cannot be a byte-identical duplicate
        if stop_flag and stop_flag[0]:
            return clone_map

        by_partial: "dict[str, list[int]]" = defaultdict(list)
        for i in bucket:
            if stop_flag and stop_flag[0]:
                return clone_map
            try:
                by_partial[partial_digest(paths[i], size)].append(i)
            except OSError:
                continue

        for digest, group in by_partial.items():
            if len(group) < 2:
                continue
            if size <= 2 * CHUNK:
                # The partial digest already read the whole file.
                clusters: "dict[str, list[int]]" = {digest: group}
            else:
                clusters = defaultdict(list)
                for i in group:
                    if stop_flag and stop_flag[0]:
                        return clone_map
                    try:
                        clusters[full_digest(paths[i], stop_flag=stop_flag)].append(i)
                    except OSError:
                        continue

            for members in clusters.values():
                if len(members) < 2:
                    continue
                rep = members[0]
                for other in members[1:]:
                    clone_map[other] = rep

    return clone_map


def clone_record(rep: Any, path: "Path", mtime: "Optional[float]" = None) -> Any:
    """Build a record for *path* from its byte-identical representative.

    Everything derived from content is copied verbatim, which is exactly what
    hashing the file again would have produced. Three fields must not be:

      * ``path`` -- the whole point;
      * ``mtime`` -- two copies of one file routinely have different
        timestamps, and the keep-newest / keep-oldest strategies read it;
      * ``companions`` -- a per-path list that is appended to in place later,
        so a shared list would leak one file's RAW sibling onto every copy.

    The histogram is copied for the same aliasing reason, cheaply.

    dataclasses.replace() copies every OTHER field by reference, which is
    only safe because every one of them is immutable today (int/float/bool/
    hash-object/Optional[datetime]). A future ImageRecord field added as a
    mutable type (another list, a dict) would be silently aliased across
    every clone unless handled here explicitly, the same way companions and
    histogram already are -- see
    tests/test_exact_dupes.py::test_clone_record_handles_exactly_the_known_imagerecord_fields,
    which fails by name if ImageRecord's field set ever changes, forcing
    that decision instead of a silent gap.
    """
    from dataclasses import replace

    written = 0.0
    if mtime is None:
        try:
            st = os.stat(path)
            # min(mtime, ctime) is the scanner's own rule (see _hash_image): a
            # copy's mtime is often inherited from the source while its ctime
            # is the copy date, and the earlier of the two is the better guess
            # at "when did this photo first exist here".  A clone computed by a
            # different rule would rank differently under keep-oldest.
            mtime = min(st.st_mtime, st.st_ctime)
            written = st.st_mtime
        except OSError:
            mtime = getattr(rep, "mtime", 0.0)

    hist = getattr(rep, "histogram", None)
    return replace(
        rep,
        path=Path(path),
        mtime=mtime,
        written=written,
        companions=[],
        histogram=list(hist) if hist else hist,
    )
