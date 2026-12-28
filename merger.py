"""
merger.py -- Merge-tab planner and executor.

The PLANNER (build_merge_plan) is pure logic: given image records, options, and
mode it returns a MergePlan.  No I/O, fully unit-testable.

The EXECUTOR (MergeExecutor) applies a plan: moves/copies files, updates the
library cache, writes operations_log.json, and honours drive-disconnect pause.
"""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from media_formats import TRASH_NOTE
from mover import (
    UndoLogBusy, _same_file, _transfer, _transfer_sidecar, _unchanged, _unique_path,
    belongs_to_raw, count_left, least_pixels, pixels, undo_lock,
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class MergeFileOp:
    """One planned file operation."""
    action: str          # "move" | "copy"
    src: Path
    dst: Path
    group_id: str = ""   # duplicate group id, or "" for unique files
    role: str = ""       # "original" | "duplicate" | "unique"
    renamed: bool = False  # True when dst stem was suffixed to avoid collision


@dataclass
class MergePlan:
    """Complete plan produced by the planner; consumed by the executor."""
    mode: str                          # "destructive" | "nondestructive"
    main_folder: Path
    source_folders: List[Path]
    ops: List[MergeFileOp] = field(default_factory=list)

    # Mode B: per-source trash lists  str(src_folder) -> [paths to trash]
    source_trash: dict = field(default_factory=dict)

    # Summary counters (filled by build_merge_plan)
    n_unique: int = 0
    n_groups: int = 0
    n_to_main: int = 0
    n_suffix_renames: int = 0
    # Cumulative file size that the merge will TOUCH on the main drive:
    # - Non-destructive (copy) mode: this is the new disk usage in main.
    # - Destructive (move) mode same drive: bytes are effectively
    #   re-parented, not duplicated, so "added to main" overstates by the
    #   in-source size; the UI shows it as "Total size" honestly.
    # - Destructive cross-drive: copy+delete, so the bytes ARE written to
    #   main before being unlinked from the source.
    space_delta: int = 0

    # Duplicate -> the files it is a copy of, as (path, size, last written).
    # It only goes to the trash while one of them is there, see trash_duplicates.
    # Files much smaller than the duplicate are not on the list.
    copies_of: dict = field(default_factory=dict)
    # Duplicate -> (size, last written) when it was scanned.
    scanned: dict = field(default_factory=dict)

    # Set when the undo log is opened: later steps of this merge continue the
    # same log.
    applied: bool = False

    def duplicates(self) -> "list[tuple[Path, Path]]":
        """(file, its trash folder) for all that "Move Duplicates to Trash" takes."""
        if self.mode == "destructive":
            return [(op.src, op.src.parent / "trash") for op in self.ops
                    if op.role == "duplicate"]
        return [(src, Path(folder) / "trash")
                for folder, files in self.source_trash.items() for src in files]


# ---------------------------------------------------------------------------
# Planner helpers
# ---------------------------------------------------------------------------

def _is_in_folder(path: Path, folder: Path) -> bool:
    """Return True when path is inside folder.

    Uses pure-string normalisation rather than `Path.resolve()` — on Windows
    `resolve()` does parent-traversal I/O even for non-existent paths, and
    this helper is called per-record in the planner's hot loops.  The
    semantic trade-off: symlinks pointing OUT of a folder will not be
    detected as outside (since we don't follow symlinks here) — acceptable
    for photo libraries where symlink traversal is rare.
    """
    try:
        norm_path = os.path.normcase(os.path.normpath(str(path)))
        norm_folder = os.path.normcase(os.path.normpath(str(folder)))
        sep = os.sep
        # Treat folder as a prefix; add trailing sep so /foo doesn't match /foobar
        if not norm_folder.endswith(sep):
            norm_folder_pref = norm_folder + sep
        else:
            norm_folder_pref = norm_folder
        return norm_path == norm_folder.rstrip(sep) or norm_path.startswith(norm_folder_pref)
    except Exception:
        return False


def _pick_original(
    group_paths: List[Path],
    main_folder: Path,
    keep_strategy: str,
    records_by_path: dict,
) -> Path:
    """Pick the canonical original from a duplicate group.

    Priority:
      1. Any member already inside main_folder (pre-existing main file wins).
      2. keep_strategy: 'pixels' -> largest resolution; 'oldest' -> oldest mtime.
    """
    main_members = [p for p in group_paths if _is_in_folder(p, main_folder)]
    if main_members:
        return main_members[0]

    def _pixels(p: Path) -> int:
        rec = records_by_path.get(str(p))
        if rec is None:
            return 0
        return getattr(rec, "width", 0) * getattr(rec, "height", 0)

    def _mtime(p: Path) -> float:
        rec = records_by_path.get(str(p))
        if rec is None:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        return getattr(rec, "mtime", 0.0)

    if keep_strategy == "oldest":
        return min(group_paths, key=_mtime)
    else:
        return max(group_paths, key=_pixels)


def _find_source_root(path: Path, source_folders: List[Path]) -> Path:
    """Return the source folder that contains path p."""
    for sf in source_folders:
        if _is_in_folder(path, sf):
            return sf
    return source_folders[0] if source_folders else path.parent


def only_new_files(records: list, main_folder: Path) -> list:
    """The records without source files that are really files of main.

    A source may lie inside main, and main may be opened through a link or a
    mapped drive.  Such a file has two paths; as a "duplicate" of itself its
    only copy would go to the trash.
    """
    from media_formats import real_names
    from scan_pipeline import one_record_per_file
    main_real = Path(main_folder).resolve()
    records = one_record_per_file(records)
    return [r for name, r in zip(real_names(r.path for r in records), records)
            if _is_in_folder(r.path, main_folder)
            or not _is_in_folder(Path(name), main_real)]


def scan_folders(main_folder: Path, source_folders: "List[Path]", settings,
                 recursive: bool = True, progress_cb: Optional[Callable] = None,
                 stop_flag: Optional[list] = None,
                 on_folder: "Optional[Callable[[Path], None]]" = None,
                 library_cache: Optional[dict] = None) -> "tuple[list, list[str]]":
    """Read all folders of a merge: (records, problems to show).

    *recursive* is the switch for the source folders.  The main folder is
    always read with its subfolders: a photo that is already there must be
    found, otherwise it is merged a second time.  For the same reason a main
    folder that cannot be read at all stops the merge (OSError); one that does
    not exist yet is empty.
    """
    from dataclasses import replace

    from scanner import collect_images
    records: list = []
    problems: list = []
    for folder in [main_folder, *source_folders]:
        if stop_flag and stop_flag[0]:
            break
        is_main = folder is main_folder
        if is_main and not folder.exists():
            continue
        if on_folder is not None:
            on_folder(folder)
        failed: list = []
        lost: list = []
        try:
            records += collect_images(
                folder=folder, skip_paths=set(),
                settings=replace(settings, recursive=is_main or recursive),
                progress_cb=progress_cb, stop_flag=stop_flag,
                failed_paths=failed, lost_folders=lost, library_cache=library_cache)
        except OSError as exc:
            if is_main:
                raise
            problems.append(f"{folder}: {exc.strerror or exc}")
            continue
        problems += [f"{path}: folder could not be opened"
                     + (", so photos in it may be merged a second time" if is_main else "")
                     for path in lost]
        problems += [f"{path}: could not be read" for path in failed]
    return records, problems


def left_in_sources(main_folder: Path, source_folders: "List[Path]", records: list, settings,
                    recursive: bool = True) -> "dict[str, list[Path]]":
    """Files in the source folders that a merge does not touch, by kind: videos,
    RAW photos when these are switched off, photos below the smallest size and
    those that could not be read.  Somebody may delete an "emptied" folder."""
    from media_formats import (
        IMAGE_EXTENSIONS, RAW_EXTENSIONS, VIDEO_EXTENSIONS, RemovedFolders, walk_files,
    )
    listed = {os.path.normcase(os.path.normpath(str(f))) for f in source_folders}
    seen = {os.path.normcase(os.path.normpath(str(r.path))) for r in records}
    left: "dict[str, list[Path]]" = {}
    for folder in source_folders:
        try:
            files = walk_files(folder, {*IMAGE_EXTENSIONS, *RAW_EXTENSIONS, *VIDEO_EXTENSIONS},
                               recursive, lost=[])
        except OSError:
            continue                    # named by scan_folders already
        for _real, path in files:
            key = os.path.normcase(os.path.normpath(str(path)))
            if key in seen or _is_in_folder(path, main_folder):
                continue
            seen.add(key)
            ext = path.suffix.lower()
            kind = ("video" if ext in VIDEO_EXTENSIONS else
                    "RAW photo" if ext in RAW_EXTENSIONS and not settings.use_rawpy else
                    "small or unreadable photo")
            left.setdefault(kind, []).append(path)
        if not recursive:               # not opened, so nobody knows what is in them
            removed = RemovedFolders()
            for path in sorted(p for p in folder.iterdir() if p.is_dir()):
                if not (removed.holds(folder, path.name) or _is_in_folder(path, main_folder)
                        or os.path.normcase(os.path.normpath(str(path))) in listed):
                    left.setdefault("subfolder", []).append(path)
    return left


def groups_as_merged(plan: MergePlan, groups: list) -> list:
    """The groups with what the plan keeps and what it calls a duplicate.  The
    scan's own split can offer a photo of the main folder for the trash."""
    import copy
    extra = {src for src, _folder in plan.duplicates()}
    result = []
    for group in groups:
        if not getattr(group, "is_ambiguous", False):
            members = [*(group.originals or []), *(group.previews or [])]
            group = copy.copy(group)
            group.originals = [r for r in members if r.path not in extra]
            group.previews = [r for r in members if r.path in extra]
        result.append(group)
    return result


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

def build_merge_plan(
    records: list,
    groups: list,
    main_folder: Path,
    source_folders: List[Path],
    mode: str,
    keep_subfolder: bool,
    keep_strategy: str,
) -> MergePlan:
    """Pure-logic planner: produces a MergePlan from records and options.

    No filesystem I/O is performed.  Collision avoidance uses an in-memory
    set of claimed destination paths.
    """
    from media_formats import RAW_EXTENSIONS

    plan = MergePlan(mode=mode, main_folder=main_folder, source_folders=list(source_folders))

    records_by_path: dict[str, object] = {str(r.path): r for r in records}

    # In-memory claimed-destination set to simulate suffix-rename without filesystem I/O
    claimed: set[str] = set()

    # Pre-populate with files already in main (they stay in place)
    for rec in records:
        if _is_in_folder(rec.path, main_folder):
            # Same string-normalisation as _compute_target for the claimed-
            # paths set — avoids a per-record resolve() I/O on Windows.
            claimed.add(os.path.normcase(os.path.normpath(str(rec.path))))

    def _is_cross_format_group(grp) -> bool:
        all_paths = [r.path for r in (grp.originals or [])] + [r.path for r in (grp.previews or [])]
        exts = {p.suffix.lower() for p in all_paths}
        has_raw = bool(exts & RAW_EXTENSIONS)
        has_img = bool(exts - RAW_EXTENSIONS)
        return has_raw and has_img

    def _pick_cross_format_originals(group_paths: List[Path]) -> set:
        """Pick one RAW + one non-RAW original from a cross-format group.

        The previous slice `group_paths[:2]` assumed the first two members
        were the RAW+JPEG pair, but member ordering is just enumeration
        order over (originals, previews) — a group with two JPEGs and one
        RAW could pick both JPEGs and drop the RAW entirely.  Partition
        explicitly by extension so the cross-format invariant ("both
        formats go to main") holds regardless of group size or ordering.
        """
        raw_members = [p for p in group_paths if p.suffix.lower() in RAW_EXTENSIONS]
        img_members = [p for p in group_paths if p.suffix.lower() not in RAW_EXTENSIONS]
        picks = set()
        if raw_members:
            picks.add(str(_pick_original(raw_members, main_folder, keep_strategy, records_by_path)))
        if img_members:
            picks.add(str(_pick_original(img_members, main_folder, keep_strategy, records_by_path)))
        return picks

    def _already_there(record, there: list, several: bool) -> bool:
        """True when main holds, or is about to get, this very picture at about
        the same size.
        Only then may the source copy stay behind.  *several*: the scan kept
        more than one file, so format and content have to agree as well."""
        for m in there:
            if m.width * m.height * 1.1 < record.width * record.height:
                continue
            if not several:
                return True
            if (m.path.suffix.lower() == record.path.suffix.lower()
                    and int(m.phash - record.phash) <= 2):
                return True
        return False

    def _compute_target(src_path: Path, src_root: Path) -> tuple:
        if keep_subfolder:
            try:
                rel = src_path.relative_to(src_root)
            except ValueError:
                rel = Path(src_path.name)
            candidate = main_folder / rel
        else:
            candidate = main_folder / src_path.name

        # Use pure-string normalisation rather than Path.resolve() — the only
        # consumer is the in-memory `claimed` set, and resolve() on a not-yet-
        # existing path still does parent traversal I/O on Windows.
        norm = os.path.normcase(os.path.normpath(str(candidate)))
        if norm not in claimed:
            claimed.add(norm)
            return candidate, False

        stem, suffix, parent = candidate.stem, candidate.suffix, candidate.parent
        counter = 1
        while True:
            new_cand = parent / f"{stem}_{counter}{suffix}"
            norm2 = os.path.normcase(os.path.normpath(str(new_cand)))
            if norm2 not in claimed:
                claimed.add(norm2)
                return new_cand, True
            counter += 1

    # A group that still needs a decision is not a set of duplicates: all of
    # its files are merged like unique ones.  Treating it like the others left
    # all but one file behind, or put them in the source's trash.
    groups = [g for g in groups if not getattr(g, "is_ambiguous", False)]

    # Paths that belong to at least one duplicate group
    grouped_paths: set[str] = set()
    for grp in groups:
        for r in (grp.originals or []):
            grouped_paths.add(str(r.path))
        for r in (grp.previews or []):
            grouped_paths.add(str(r.path))

    # Mode B per-source trash accumulator
    source_trash: dict[str, list] = {str(sf): [] for sf in source_folders}

    n_to_main = 0
    n_suffix_renames = 0
    n_unique = 0
    n_groups_with_source_members = 0
    space_delta = 0

    # --- Process duplicate groups ---
    for grp in groups:
        all_member_paths = [r.path for r in (grp.originals or [])] + [r.path for r in (grp.previews or [])]
        source_members = [p for p in all_member_paths if not _is_in_folder(p, main_folder)]
        if not source_members:
            continue

        n_groups_with_source_members += 1

        if _is_cross_format_group(grp):
            # Both formats go to main — pick one RAW and one non-RAW
            # explicitly, not whichever two happen to be enumerated first.
            originals_set = _pick_cross_format_originals(all_member_paths)
        else:
            orig = _pick_original(all_member_paths, main_folder, keep_strategy, records_by_path)
            originals_set = {str(orig)}

        # The scan may keep more than one file of a group: a CR2 and its DNG,
        # or several shots of a burst.  None of them is a duplicate here.  And
        # when main only has a smaller copy, the better one joins it.
        kept = list(grp.originals or [])
        main_members = [r for r in [*kept, *(grp.previews or [])]
                        if _is_in_folder(r.path, main_folder)]
        if len(kept) > 1 or main_members:
            there = main_members + [r for r in [*kept, *(grp.previews or [])]
                                    if str(r.path) in originals_set]
            originals_set |= {str(r.path) for r in kept if not _already_there(
                r, there, several=len(kept) > 1)}

        kept_files = [r for p in all_member_paths
                      if (r := records_by_path.get(str(p))) is not None
                      and (str(p) in originals_set or _is_in_folder(p, main_folder))]
        kept_sizes = [pixels(r) for r in kept_files]

        for member in source_members:
            if str(member) not in originals_set:
                record = records_by_path.get(str(member))
                least = least_pixels(pixels(record), kept_sizes)
                plan.scanned[str(member)] = (
                    getattr(record, "file_size", 0), getattr(record, "written", 0.0))
                plan.copies_of[str(member)] = [
                    (r.path, getattr(r, "file_size", 0), getattr(r, "written", 0.0))
                    for r in kept_files if not pixels(r) or pixels(r) >= least]
            src_root = _find_source_root(member, source_folders)
            is_orig = str(member) in originals_set

            if is_orig:
                dst, renamed = _compute_target(member, src_root)
                if renamed:
                    n_suffix_renames += 1
                action = "move" if mode == "destructive" else "copy"
                rec = records_by_path.get(str(member))
                size = getattr(rec, "file_size", 0) if rec else 0
                space_delta += size
                plan.ops.append(MergeFileOp(
                    action=action, src=member, dst=dst,
                    group_id=grp.group_id, role="original", renamed=renamed,
                ))
                n_to_main += 1
            else:
                # duplicate: stays in source (Mode A) or flagged for intra-source trash (Mode B)
                if mode == "nondestructive":
                    sf_str = str(_find_source_root(member, source_folders))
                    if sf_str in source_trash:
                        source_trash[sf_str].append(member)
                else:
                    # Mode A: record as a "duplicate" op so trash_duplicates can find them
                    plan.ops.append(MergeFileOp(
                        action="move", src=member, dst=member,  # dst unused for trash
                        group_id=grp.group_id, role="duplicate", renamed=False,
                    ))

    plan.source_trash = source_trash

    # --- Process unique (non-grouped) source files ---
    all_src_paths = [r.path for r in records if not _is_in_folder(r.path, main_folder)]
    for src_path in all_src_paths:
        if str(src_path) in grouped_paths:
            continue
        src_root = _find_source_root(src_path, source_folders)
        dst, renamed = _compute_target(src_path, src_root)
        if renamed:
            n_suffix_renames += 1
        action = "move" if mode == "destructive" else "copy"
        rec = records_by_path.get(str(src_path))
        size = getattr(rec, "file_size", 0) if rec else 0
        space_delta += size
        plan.ops.append(MergeFileOp(
            action=action, src=src_path, dst=dst,
            group_id="", role="unique", renamed=renamed,
        ))
        n_unique += 1
        n_to_main += 1

    plan.n_unique = n_unique
    plan.n_groups = n_groups_with_source_members
    plan.n_to_main = n_to_main
    plan.n_suffix_renames = n_suffix_renames
    plan.space_delta = space_delta

    return plan


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

SIDECAR_EXTENSIONS = {".xmp", ".aae"}


class MergeExecutor:
    """Applies a MergePlan: moves/copies files, updates library cache, writes log."""

    def __init__(
        self,
        plan: MergePlan,
        library,
        *,
        dry_run: bool = False,
        stop_flag: "Optional[list]" = None,
        pause_flag: "Optional[list]" = None,
        # When a drive becomes unreachable mid-merge the executor appends the
        # offending path(s) here and sets pause_flag[0] = True.  The UI poll
        # consumes the list to show a "Reconnect drive X and click Resume"
        # modal.  Cleared by the executor when the drive returns OR by the UI
        # when Cancel is clicked.
        drive_disconnect_paths: "Optional[list]" = None,
        progress_cb: "Optional[Callable]" = None,
        move_sidecars: bool = True,
        # False where nobody could stop the waiting: files on a missing drive
        # are reported instead.
        wait_for_drives: bool = True,
    ) -> None:
        self._plan          = plan
        self._wait          = wait_for_drives
        self._library       = library
        self._dry_run       = dry_run
        self._stop_flag     = stop_flag if stop_flag is not None else [False]
        self._pause_flag    = pause_flag if pause_flag is not None else [False]
        self._drive_disconnect_paths = (
            drive_disconnect_paths if drive_disconnect_paths is not None else []
        )
        self._progress_cb   = progress_cb
        self._move_sidecars = move_sidecars
        self._log = None            # mover.OpsLog, opened with the first entry
        self._completed_ops: int = 0
        self._relocated: "list[tuple[str, str, bool]]" = []     # for the library

    # ---- Public API --------------------------------------------------------

    def apply(self) -> dict:
        """Execute the move/copy phase.  Returns a result dict."""
        with undo_lock(self._plan.main_folder):
            return self._apply()

    def _apply(self) -> dict:
        plan  = self._plan
        # Only move/copy ops (not duplicate placeholders)
        move_ops = [op for op in plan.ops if op.role in ("original", "unique")]
        total = len(move_ops)
        errors: list[str] = []
        went: "list[tuple[Path, Path]]" = []

        for i, op in enumerate(move_ops):
            if not self._may_go_on(op.src, op.dst):
                break
            if self._progress_cb:
                self._progress_cb(
                    f"{'Copying' if op.action == 'copy' else 'Moving'} {i + 1:,} of {total:,}…",
                    i, total)

            if not self._dry_run:
                try:
                    op.dst.parent.mkdir(parents=True, exist_ok=True)
                    # The plan only knows files that were scanned.  A damaged,
                    # small or newer file in main may hold the name.
                    free = _unique_path(op.dst)
                    if free != op.dst:
                        op.dst, op.renamed = free, True
                    self._open_log().run({
                        "type": f"merge_{op.action}",
                        "from": str(op.src), "to": str(op.dst),
                        "group_id": op.group_id, "role": op.role,
                        "renamed": op.renamed,
                    }, lambda: _transfer(op.src, op.dst, op.action), op.action)
                    self._relocated.append((str(op.src), str(op.dst), op.action == "copy"))
                    if op.action == "move":
                        went.append((op.src, op.dst))
                    if self._move_sidecars:
                        self._handle_sidecars(op, errors)
                    self._completed_ops += 1
                except UndoLogBusy as exc:
                    # The next file would fail the same way, after a wait each.
                    errors.append(f"{count_left(total - self._completed_ops)} "
                                  f"left where they are. {exc}")
                    break
                except Exception as exc:
                    errors.append(f"{op.src.name}: {exc}")
            else:
                self._completed_ops += 1

        self._close_log()
        self._update_library()
        return {
            "completed": self._completed_ops,
            "total":     total,
            "errors":    errors,
            "stopped":   self._stop_flag[0] and self._completed_ops < total,
            "moved":     went,          # (from, to)
            "dry_run":   self._dry_run,
        }

    def trash_duplicates(self, only: "Optional[Iterable[Path]]" = None,
                         moved_out: Optional[list] = None) -> dict:
        """Execute the trash phase: the duplicates of the plan, or *only* these
        of them, see :meth:`MergePlan.duplicates`.

        A duplicate stays when the photo it is a copy of is not there any more.
        *moved_out* receives ``(from, to)`` for every file that was moved.
        """
        with undo_lock(self._plan.main_folder):
            return self._trash_duplicates(only, moved_out if moved_out is not None else [])

    def _trash_duplicates(self, only, went: list) -> dict:
        plan    = self._plan
        errors: list[str] = []
        trashed = 0
        now_at = {str(op.src): op.dst for op in plan.ops if op.role != "duplicate"}
        only = None if only is None else set(only)
        todo = [(src, folder) for src, folder in plan.duplicates()
                if only is None or src in only]

        def _copy_exists(src: Path) -> bool:
            kept = plan.copies_of.get(str(src))
            return kept is None or any(
                _unchanged(place, size, written) and not _same_file(place, src)
                for path, size, written in kept
                for place in {path, now_at.get(str(path), path)})

        if todo and not self._dry_run:
            try:                        # the undo list is in it, also before a merge
                plan.main_folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass                    # the undo list says so below

        for i, (src, trash_dir) in enumerate(todo):
            if not self._wait and not self._drive_ok(src):
                errors.append(f"{src}: the drive is not connected")
                continue
            if not self._may_go_on(src):
                break
            if self._progress_cb:
                self._progress_cb(f"Moving duplicate {i + 1:,} of {len(todo):,}…", i, len(todo))
            if not src.exists():
                errors.append(f"{src}: is not there any more")
                continue
            if self._dry_run:
                trashed += 1
                continue
            if not _unchanged(src, *plan.scanned.get(str(src), (0, 0.0))):
                errors.append(f"{src}: stays, because it was changed after the scan")
                continue
            if not _copy_exists(src):
                errors.append(f"{src}: stays, because the photo it is a copy of "
                              "is gone or was changed")
                continue
            try:
                trash_dir = self._trash_place(trash_dir)
                trash_dir.mkdir(parents=True, exist_ok=True)
                self._mark_trash(trash_dir)
                dest = _unique_path(trash_dir / src.name)
                self._open_log().run(
                    {"type": "merge_trash", "from": str(src), "to": str(dest)},
                    lambda: _transfer(src, dest))
                trashed += 1
                went.append((src, dest))
            except UndoLogBusy as exc:
                errors.append(f"The other duplicates were left where they are. {exc}")
                break
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")

        self._close_log()
        return {"trashed": trashed, "total": len(todo), "errors": errors,
                "stopped": self._stop_flag[0], "dry_run": self._dry_run}

    # ---- Helpers -----------------------------------------------------------

    @staticmethod
    def _trash_place(wanted: Path) -> Path:
        """*wanted*, or "trash_1" next to it when the user has a folder "trash"
        of their own there: scans leave out what the note below is in."""
        place, n = wanted, 0
        while place.exists() and not (place / TRASH_NOTE).exists():
            n += 1
            place = wanted.with_name(f"{wanted.name}_{n}")
        return place

    def _mark_trash(self, trash_dir: Path) -> None:
        """Say whose folder this is.  The undo log is in the main folder, and a
        later scan has to know that these photos were removed."""
        note = trash_dir / TRASH_NOTE
        if not note.exists():
            note.write_text(
                "Image Deduper moved these duplicates here during a merge.\n"
                "Scans leave this folder out. The undo list is in:\n"
                f"{self._plan.main_folder}\n", encoding="utf-8")

    @staticmethod
    def _drive_ok(path: Path) -> bool:
        from mover import _drive_available
        return _drive_available(path)

    def _may_go_on(self, *paths: Path) -> bool:
        """Before each file: wait while paused or while a drive is missing,
        instead of skipping the file.  False when the user stopped the run."""
        while self._pause_flag[0] and not self._stop_flag[0]:
            time.sleep(0.2)
        if self._stop_flag[0]:
            return False
        return all(self._drive_ok(p) for p in paths) or self._wait_for_drives(*paths)

    def _wait_for_drives(self, *paths) -> bool:
        """Block until every path's drive is available again, or stop is set.

        Records the unreachable paths and reports once, so that the window can
        say which drive is missing.  "Resume" does not help without the drive.
        """
        missing = [p for p in paths if not self._drive_ok(p)]
        self._drive_disconnect_paths.extend(missing)
        self._pause_flag[0] = True
        if self._progress_cb:
            self._progress_cb("Waiting for the drive to be connected again…", 0, 0)
        while not self._stop_flag[0]:
            if all(self._drive_ok(p) for p in paths):
                self._pause_flag[0] = False
                self._drive_disconnect_paths.clear()
                return True
            time.sleep(0.5)
        return False

    def _update_library(self) -> None:
        """Take the cached hashes along; without them the files are read again."""
        moves, self._relocated = self._relocated, []
        if not self._library or not moves:
            return
        try:
            self._library.follow(moves)
        except Exception as exc:
            print(f"[merger] library not updated: {exc}", file=sys.stderr)

    def _handle_sidecars(self, op: MergeFileOp, errors: "list[str]") -> None:
        for ext in SIDECAR_EXTENSIONS:
            for try_ext in (ext, ext.upper()):
                sib = op.src.with_suffix(try_ext)
                if sib.exists() and not belongs_to_raw(sib, op.src):
                    try:
                        _transfer_sidecar(sib, op.dst, op.action, self._open_log(),
                                          {"type": "merge_sidecar", "group_id": op.group_id})
                    except Exception as _exc:
                        # The photo itself is in place; say which edits are not.
                        errors.append(f"{sib.name}: {_exc}")
                    break

    def _open_log(self):
        """The undo log in the main folder.  Trashing the duplicates after a
        merge continues its log, so that one Revert brings everything back."""
        if self._log is None:
            from mover import OpsLog
            self._log = OpsLog(self._plan.main_folder, new_run=not self._plan.applied)
            self._plan.applied = True
        return self._log

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.save()
