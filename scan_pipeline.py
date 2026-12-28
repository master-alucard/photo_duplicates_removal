"""
scan_pipeline.py — Phase implementations shared by the regular scan and the
Compare Scan.

Stage 4 of projects/ImageDeduper/docs/refactor-plan-2026-07.md.

The two scan workers historically carried their own copy of every phase, which
is why the same defect had to be fixed twice (#159/#161, then #2149). Each phase
lands here as one implementation both paths call, so a fix can only be made in
one place.

Phases are plain functions, not App methods: they take their flags and callbacks
as arguments and touch no Tk, so they are unit-testable without a GUI.
"""
from __future__ import annotations

import os

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from library import (
    inject_records_into_cache,
    load_scan_cache,
    writeback_scan_results,
)
from media_formats import format_of, is_raw, real_names
from scanner import collect_images


def _in_folder(path: Path, resolved_folder: Path) -> bool:
    """True when *path* lies inside *resolved_folder* (which must already be
    resolved)."""
    try:
        Path(path).resolve().relative_to(resolved_folder)
        return True
    except ValueError:
        return False


def _file_number(path: Path) -> "Optional[tuple]":
    """What Windows identifies a file by, whatever name leads to it."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    # A disk without file numbers says 0; size and time guard against network
    # drives that hand out the same numbers as another one.
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) if st.st_ino else None


def _keys(records: list) -> "list[str]":
    """For every record a name that is the same whatever path led to the file."""
    return [os.path.normcase(name) for name in real_names(r.path for r in records)]


def one_record_per_file(records: list) -> list:
    """Drop records of a file that is already in the list under another path.

    Two scanned folders can overlap.  Without this a photo is grouped with
    itself and its only copy is offered for the trash.  A network folder can
    have several names (\\\\nas, its address, a drive letter) that no path
    comparison can match, so files on the same disk are also compared by number.
    """
    first: dict = {}
    for name, rec in zip(real_names(r.path for r in records), records):
        first.setdefault(os.path.normcase(name), rec)
    anchors = {os.path.normcase(Path(name).anchor) for name in first}
    if len(anchors) < 2:
        return list(first.values())         # one name for the disk
    disks: dict = {}
    for anchor in anchors:
        number = _file_number(Path(anchor))
        disks.setdefault(number and number[0], []).append(anchor)
    shared = {a for number, same in disks.items() if number is None or len(same) > 1
              for a in same}
    seen, kept = set(), []
    for name, rec in first.items():
        if os.path.normcase(Path(name).anchor) in shared:
            number = _file_number(rec.path)
            if number in seen:
                continue
            if number is not None:
                seen.add(number)
        kept.append(rec)
    return kept


def path_through(folder: Path, other: Path) -> Path:
    """*folder* as a path inside *other* when it is, else *folder*.

    Says for ``\\\\192.168.1.5\\photos\\2024`` and ``Z:\\`` that the first is
    ``Z:\\2024``.  All later checks compare paths, and would take the two for
    different places.
    """
    there = _file_number(other)
    if there is not None:
        for parent in (folder, *folder.parents):
            if _file_number(parent) == there:
                return other / folder.relative_to(parent)
    return folder


def folders_are_nested(a: Path, b: Path) -> bool:
    """True when one folder contains the other (either direction).

    Compare Scan classifies files by folder membership, so overlapping folders
    make a file belong to both roles. Callers warn the user before scanning;
    see reclassify_compare_groups for how the overlap is then resolved.
    Identical folders are not "nested" -- that case is rejected separately.
    """
    a_res, b_res = Path(a).resolve(), Path(b).resolve()
    if a_res == b_res:
        return False
    return _in_folder(a_res, b_res) or _in_folder(b_res, a_res)


def inner_folder_of(a: Path, b: Path) -> "Optional[Path]":
    """Return whichever of *a* / *b* is nested inside the other, else None.

    The inner folder is the more specific one, which is the side that wins when
    a file belongs to both (see reclassify_compare_groups).
    """
    a_res, b_res = Path(a).resolve(), Path(b).resolve()
    if a_res == b_res:
        return None
    if _in_folder(a_res, b_res):
        return a_res
    if _in_folder(b_res, a_res):
        return b_res
    return None


_BETTER_COPY = ("The copy in the Check folder has a higher resolution than the "
                "one in Main. Look before you trash it.")


def _keep_unique_formats(main: list, check: list, keep_all_formats: bool,
                         kept_by_scan: "set[int]") -> "tuple[list, list]":
    """Split Check files into (offered for trash, kept).

    A RAW file is a master: when Main only has the JPEG of that shot, or the
    same shot in another RAW format (a camera CR2 and the DNG made from it),
    the RAW in Check is not a duplicate of it.  With "keep all formats" on a
    photo is not a duplicate of a RAW either, nor is a PNG one of a JPG: what
    the scan kept (*kept_by_scan*, ids) stays when Main lacks that format.
    """
    main_formats = {format_of(r.path) for r in main}
    main_raw_formats = {r.path.suffix.lower() for r in main if is_raw(r.path)}
    main_has_photo = any(not is_raw(r.path) for r in main)
    offered, kept = [], []
    for r in check:
        unique = (r.path.suffix.lower() not in main_raw_formats if is_raw(r.path)
                  else keep_all_formats and (not main_has_photo or (
                      id(r) in kept_by_scan and format_of(r.path) not in main_formats)))
        (kept if unique else offered).append(r)
    return offered, kept


def compare_roles(main_folder: Path, check_folder: Path) -> Callable:
    """Return ``path -> (in main, in check)`` for one Compare Scan.

    When one folder contains the other, a file in the inner one belongs to the
    inner folder only.
    """
    main_res = Path(main_folder).resolve()
    check_res = Path(check_folder).resolve()
    # Resolve the overlap once per scan rather than per file.
    check_inside_main = _in_folder(check_res, main_res) and check_res != main_res
    main_inside_check = _in_folder(main_res, check_res) and check_res != main_res

    def roles(path: Path) -> "tuple[bool, bool]":
        in_main = _in_folder(path, main_res)
        in_check = _in_folder(path, check_res)
        if in_main and in_check:
            # Overlap: award the file to the deeper (more specific) folder.
            if check_inside_main:
                in_main = False
            elif main_inside_check:
                in_check = False
        return in_main, in_check
    return roles


def reclassify_compare_groups(groups: list, main_folder: Path,
                              check_folder: Path,
                              keep_all_formats: bool = False,
                              ) -> "tuple[list, list]":
    """Re-split Compare Scan groups into (cross_folder, within_check).

    THIS IS THE COMPARE SCAN DATA-SAFETY BOUNDARY. Group members are relabeled
    so that:

      * files from the Main (reference) folder become ``originals`` -- the UI
        never offers originals for trashing;
      * files from the Check folder become ``previews`` -- the trash candidates.

    Groups with no Check-folder member are dropped entirely: a duplicate pair
    living only inside Main is not something a Compare Scan may act on.

    Mutates the passed groups in place (as the original inline code did) and
    returns the two buckets so callers can count them separately.

    NESTED FOLDERS (#2298). When one folder contains the other, a file under
    the inner folder is inside both, and previously landed in BOTH lists --
    shown as the surviving original while also being offered for trashing.
    Classification is now exclusive: **the more deeply nested folder wins**,
    because it is the more specific statement of intent. That matches what the
    user means in both directions:

      * Check inside Main  (Main=Photos, Check=Photos/2024): files under 2024
        are the candidates to clean -> Check wins, they stay trashable.
      * Main inside Check  (Main=Photos/2024, Check=Photos): files under 2024
        are the reference -> Main wins, they stay protected.

    Either way no file can be an original and a trash candidate at once.
    """
    roles_of = compare_roles(main_folder, check_folder)

    cross_groups: list = []
    within_check_groups: list = []

    for g in groups:
        members = list(g.originals) + list(g.previews)
        roles = [(r, *roles_of(r.path)) for r in members]
        from_main = [r for r, in_m, _ in roles if in_m]
        from_check = [r for r, _, in_c in roles if in_c]

        if from_main and from_check:
            # Cross-folder match: Main copies are the keepers.
            # An unsure group is only a question: the scan has kept nothing
            # in it yet.  And a converted video is a duplicate.
            kept_by_scan = set() if g.is_ambiguous else {
                id(r) for r in g.originals if not getattr(r, "is_video", False)}
            offered, kept = _keep_unique_formats(
                from_main, from_check, keep_all_formats, kept_by_scan)
            if not offered:
                continue            # nothing here is safe to trash
            g.originals = from_main + kept
            g.previews = offered
            best_main = max(r.width * r.height for r in g.originals)
            if best_main and not g.is_ambiguous and any(
                    r.width * r.height > best_main * 1.1 for r in offered):
                g.is_ambiguous = True
                g.ambiguous_reason = _BETTER_COPY
            cross_groups.append(g)
        elif not from_main and len(from_check) > 1:
            # Duplicates that exist only inside Check: keep the first, offer
            # the rest for trashing.
            # Files the scan itself wanted to keep (the RAW and its JPEG) stay
            # kept; only a group without any candidate falls back to "keep the
            # first".
            if not g.previews:
                g.originals = from_check[:1]
                g.previews = from_check[1:]
            within_check_groups.append(g)
        # else: Main-only (or a lone Check file) -- not a Compare Scan result.

    return cross_groups, within_check_groups


def same_files(before: list, now: list) -> bool:
    """True when both lists hold the same, unchanged files in the same order.

    Only then may a paused comparison go on where it stopped: what it has
    found so far refers to the files by their position in the list.
    """
    def seen(r) -> tuple:
        return str(r.path), r.file_size, getattr(r, "written", 0.0)
    return len(before) == len(now) and all(
        seen(a) == seen(b) and seen(a)[2] for a, b in zip(before, now))


@dataclass
class VideoResult:
    """Outcome of the video part of a scan."""
    groups: list = field(default_factory=list)
    records: "list[list]" = field(default_factory=list)     # one list per folder
    note: str = ""      # what the user has to know; "" when all went well
    unread: "list[Path]" = field(default_factory=list)      # could not be read


class _AnyFlag:
    """Looks like a stop flag, set when any of *flags* is."""

    def __init__(self, *flags: list) -> None:
        self._flags = flags

    def __bool__(self) -> bool:
        return True

    def __getitem__(self, _index: int) -> bool:
        return any(f[0] for f in self._flags)


def find_video_groups(folders: "list[Path]", skip_paths: "set[Path]", settings: Any,
                      progress_cb: Optional[Callable] = None,
                      stop_flag: Optional[list] = None,
                      pause_flag: Optional[list] = None) -> VideoResult:
    """Collect and compare the videos of all *folders* together.

    Never raises: photos were scanned already and their result must survive.
    What went wrong ends up in ``note``.  Both scan workers used to swallow
    every error here, so a scan in which no video was compared looked exactly
    like one without video duplicates.

    Pause ends the step like Stop does; what was read so far is in the cache,
    so the resumed scan gets through it quickly.
    """
    if pause_flag is not None:
        stop_flag = _AnyFlag(stop_flag or [False], pause_flag)
    import video_scan
    from library import get_library_or_none
    result = VideoResult(records=[[] for _ in folders])
    unreadable: "list[Path]" = []
    try:
        library = get_library_or_none()
        for i, folder in enumerate(folders):
            if stop_flag and stop_flag[0]:
                return result
            if progress_cb:
                progress_cb("Collecting videos…", 0, 1, "Videos")
            result.records[i] = video_scan.collect_videos(
                folder, skip_paths, settings, progress_cb=progress_cb,
                stop_flag=stop_flag, library=library, failed_paths_out=unreadable)
        # Nested folders (Compare Scan) list some files twice.
        found = [r for part in result.records for r in part]
        every = dict(zip(_keys(found), found))
        result.groups = video_scan.find_video_duplicates(
            list(every.values()), settings, progress_cb=progress_cb,
            stop_flag=stop_flag, library=library)
    except Exception as exc:
        result.note = f"Videos could not be compared: {exc}"
        return result
    if unreadable and not (stop_flag and stop_flag[0]):
        unread = list(dict.fromkeys(unreadable))
        n = len(unread)
        if n == len(every) and not video_scan.ffmpeg_works():
            result.note = ("Videos were only checked for identical files: the video "
                           "reader (ffmpeg) could not be started.")
        else:
            result.unread = unread
            names = ", ".join(p.name for p in unread[:3])
            more = f" and {n - 3:,} more" if n > 3 else ""
            result.note = (f"{n} video{'s' if n != 1 else ''} could not be read and "
                           f"{'were' if n != 1 else 'was'} only checked for identical "
                           f"files: {names}{more}")
    return result


def compute_solo_originals(records: list, groups: list) -> list:
    """Return the records that landed in no duplicate group.

    These are the "unique" files the review screen shows separately: scanned,
    hashed, and matched against everything else without finding a partner.

    Comparison is on resolved paths, so a record reached via a different but
    equivalent path (junction, trailing separator, case difference on Windows)
    is still recognised as grouped and is not reported as unique.
    """
    grouped = set(_keys([r for g in groups for r in [*g.originals, *g.previews]]))
    return [r for name, r in zip(_keys(records), records) if name not in grouped]


def collect_folder_records(
    folder: Path,
    skip_paths: "set[Path]",
    settings: Any,
    *,
    progress_cb: Optional[Callable] = None,
    stop_flag: Optional[list] = None,
    pause_flag: Optional[list] = None,
    failed_paths: Optional[list] = None,
    trust: bool = False,
    resume_records: Optional[list] = None,
    writeback: bool = True,
    lost_folders: Optional[list] = None,
) -> list:
    """Hash every image in *folder* and return the records.

    Wraps the three steps both scan paths perform per folder: load the library
    cache, hash, and write results back.

    Args:
        trust: skip per-file staleness checks. Pass
            ``LibraryOptions.effective_trust`` -- never a raw user flag, or
            browse mode could serve stale hashes.
        resume_records: records already hashed by an interrupted run. When
            given they are injected into the cache.  A file that was changed
            since then is read again: a pause can last for days.
        writeback: persist results for future scans. The regular scan's resume
            path passes False -- see the note in the caller; kept as a parameter
            rather than normalized so this stays a behavior-preserving change.
        lost_folders: receives subfolders that could not be opened.
    """
    cache, _ = load_scan_cache(folder)

    if resume_records is not None:
        cache = inject_records_into_cache(cache, resume_records)

    lost: list = []
    records = collect_images(
        folder, skip_paths, settings,
        lost_folders=lost,
        progress_cb=progress_cb,
        stop_flag=stop_flag,
        pause_flag=pause_flag,
        failed_paths=failed_paths,
        library_cache=cache,
        trust_library=trust,
    )

    if writeback:
        # A scan that was cut short has not seen every file; what the cache knows
        # about the others stays.
        cut_short = bool(lost) or any(f and f[0] for f in (stop_flag, pause_flag))
        writeback_scan_results(folder, records, cache, complete=not cut_short)
    if lost_folders is not None:
        lost_folders += lost

    return records
