"""
mover.py — Move duplicate previews -> trash/ only. Originals are never touched.
Updates ImageRecord.path in-place so the reporter sees new locations.
Writes operations_log.json and supports revert.
"""
from __future__ import annotations

import filecmp
import json
import os
import shutil
import stat
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional


OPS_LOG_VERSION = 1


def _date_subfolder(path: Path, fmt: str) -> str:
    """Return a date-based subfolder name for a file (e.g. '2024-03')."""
    import datetime
    from metadata import extract_date_from_exif, extract_date_from_filename
    dt = None
    if path.exists():
        dt = extract_date_from_exif(path)
    if dt is None:
        dt = extract_date_from_filename(path.name)
    if dt is None:
        try:
            dt = datetime.datetime.fromtimestamp(path.stat().st_mtime)
        except Exception:
            return "unknown_date"
    try:
        return dt.strftime(fmt)
    except Exception:
        return "unknown_date"


def _drive_available(path: Path) -> bool:
    """Return False when the root drive/mount of *path* is not accessible."""
    try:
        return Path(path.anchor).exists()
    except OSError:
        return False


def _safe_exists(path: Path) -> bool:
    """path.exists() that returns False instead of raising on disconnected drives."""
    try:
        return path.exists()
    except OSError:
        return False


def _ensure_trash_dir(trash_dir: Path) -> None:
    """Create trash_dir, raising FileNotFoundError with a helpful message when
    the underlying drive is not connected."""
    try:
        trash_dir.mkdir(parents=True, exist_ok=True)
    except (FileNotFoundError, OSError) as exc:
        drive = Path(trash_dir.anchor)
        if not _drive_available(drive):
            raise FileNotFoundError(
                f"Drive {drive} is not available.\n"
                "Reconnect the drive and try again."
            ) from exc
        raise


def os_trash_available() -> bool:
    """True when the optional send2trash dependency is importable.

    The Recycle Bin path is optional: the app's own trash/ folder remains the
    default and works with no third-party package.
    """
    try:
        import send2trash  # noqa: F401
        return True
    except Exception:
        return False


def uses_recycle_bin(settings) -> bool:
    """True when removed files go to the Recycle Bin and not to trash/."""
    return bool(getattr(settings, "use_os_trash", False)) and os_trash_available()


def has_recycle_bin(path: Path) -> bool:
    """True when Windows keeps *path* in the Recycle Bin after deleting it.

    There is none on network drives and USB sticks, it can be switched off for
    a drive, and a file larger than it is deleted at once.  All of that happens
    without a word, so those files have to go to the trash folder instead.
    """
    if sys.platform != "win32":
        return True
    import ctypes
    import winreg
    try:
        real = path.parent.resolve()
        root = real.anchor
        if not root or ctypes.windll.kernel32.GetDriveTypeW(root) != 3:     # DRIVE_FIXED
            return False
        name = ctypes.create_unicode_buffer(64)
        if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, name, 64):
            return False
        guid = name.value[name.value.index("{"):name.value.index("}") + 1]
        size = path.stat().st_size
    except (OSError, ValueError):
        return False

    def value(hive, key: str, entry: str) -> int:
        try:
            with winreg.OpenKey(hive, key) as opened:
                return int(winreg.QueryValueEx(opened, entry)[0])
        except (OSError, TypeError, ValueError):
            return 0
    policy = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
    volume = (r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
              + "\\" + guid)
    if (value(winreg.HKEY_CURRENT_USER, policy, "NoRecycleFiles")
            or value(winreg.HKEY_LOCAL_MACHINE, policy, "NoRecycleFiles")
            or value(winreg.HKEY_CURRENT_USER, volume, "NukeOnDelete")):
        return False
    room = value(winreg.HKEY_CURRENT_USER, volume, "MaxCapacity")       # in MB
    return not room or size < room * 1024 * 1024


def _send_to_os_trash(path: Path) -> None:
    """Send one file to the OS Recycle Bin / Trash. Raises on failure."""
    import send2trash
    send2trash.send2trash(str(path))


def _delete(path: Path) -> None:
    """Delete *path*, also when it is write-protected."""
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        path.unlink()


def _transfer(src: Path, dest: Path, operation: str = "move") -> "Path | None":
    """Move or copy *src* to *dest*; when that fails, *dest* is as it was before.

    A file already at *dest* is deleted only after the new one is in place.
    Returns where it is when it could not be deleted, else None.
    """
    old = None
    if dest.exists():
        # Still a photo by its name, should the program be closed right here.
        old = _unique_path(dest.with_name(f"{dest.stem}.replaced{dest.suffix}"))
        dest.rename(old)
    try:
        if operation == "copy":
            shutil.copy2(str(src), str(dest))
        else:
            shutil.move(str(src), str(dest))
    except Exception:
        # A locked source is copied and then cannot be deleted, a full disk
        # leaves half a file.  Not when the source is gone: this may be all
        # that is left of it.
        if _safe_exists(src) and _safe_exists(dest):
            _delete(dest)
        if old is not None and not _safe_exists(dest):
            old.rename(dest)
        raise
    if old is not None:
        try:
            _delete(old)
        except OSError as exc:
            print(f"[mover] could not delete the replaced file {old}: {exc}", file=sys.stderr)
            return old
    return None


def belongs_to_raw(sidecar: Path, photo: Path) -> bool:
    """True when *sidecar* holds the edits of a RAW file next to *photo*.

    IMG_1.xmp beside IMG_1.CR2 and IMG_1.JPG is the RAW's: a JPEG keeps its
    edits inside.  It goes where the RAW goes, and stays when the RAW stays.
    """
    return (sidecar.suffix.lower() == ".xmp"
            and photo.suffix.lower() not in ORGANIZE_RAW_EXTENSIONS
            and any(_safe_exists(photo.with_suffix(ext)) for ext in ORGANIZE_RAW_EXTENSIONS))


def _transfer_sidecar(sib: Path, photo_dest: Path, operation: str,
                      log: "OpsLog", entry: dict) -> "Path | None":
    """Bring an edit file next to its photo, under the name the photo has there.

    *entry* goes into *log* before that.  Returns where the file went; None
    when a RAW and its JPEG share it and the other one already brought a copy.
    """
    dest = photo_dest.with_suffix(sib.suffix)
    if operation == "copy" and dest.exists() and filecmp.cmp(sib, dest, shallow=False):
        return None
    dest = _unique_path(dest)
    log.run({**entry, "from": str(sib), "to": str(dest)},
            lambda: _transfer(sib, dest, operation), operation)
    return dest


# ── is the photo to keep still there? ────────────────────────────────────────

def _unchanged(path: Path, size: "Optional[int]", written: float) -> bool:
    """True when *path* still is the file that was scanned.  0 is "unknown"."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    # Some drives round the time to two seconds.
    return ((not size or st.st_size == size)
            and (not written or abs(st.st_mtime - written) <= 2))


def _same_file(a: Path, b: Path) -> bool:
    try:
        first, second = os.stat(a), os.stat(b)
    except OSError:
        return False
    # Two hard links are two names of their own: one of them may go.
    return bool(first.st_ino) and first.st_nlink < 2 and (
        (first.st_dev, first.st_ino, first.st_size, first.st_mtime_ns)
        == (second.st_dev, second.st_ino, second.st_size, second.st_mtime_ns))


def pixels(rec) -> int:
    """0 when unknown."""
    return (getattr(rec, "width", 0) or 0) * (getattr(rec, "height", 0) or 0)


def least_pixels(own: int, kept: "Iterable[int]") -> float:
    """How large a kept copy has to be to stand in for a duplicate with *own*
    pixels: about as large, or as the largest one the scan kept.  A thumbnail
    that is still there does not replace the photo."""
    return 0.9 * min(own, max(kept, default=0))


def _why_not(rec, group, chosen: "set[Path]") -> str:
    """Why the duplicate *rec* has to stay, or ""."""
    if not _unchanged(rec.path, getattr(rec, "file_size", 0), getattr(rec, "written", 0.0)):
        return "was changed after it was scanned. " + (
            "Scan again." if getattr(rec, "written", 0.0) else
            "Scan again, with \"Skip file change check\" turned off.")
    if not group.originals:
        return ""
    least = least_pixels(pixels(rec), [pixels(r) for r in group.originals])
    kept = [r for r in group.originals if r.path not in chosen]
    itself = None
    for r in kept:                          # the first good one is enough
        if (not pixels(r) or pixels(r) >= least) and _unchanged(
                r.path, getattr(r, "file_size", 0), getattr(r, "written", 0.0)):
            if not _same_file(r.path, rec.path):
                return ""
            itself = r.path
    if itself:
        return f"stays, because it is the file to keep itself: {itself}"
    names = ", ".join(r.path.name for r in (kept or group.originals)[:3])
    return f"stays, because the file to keep is gone or was changed: {names}. Scan again."


def safe_to_remove(groups: Iterable, paths: "Iterable[Path]") -> "tuple[list[Path], list[str]]":
    """Split *paths* into (duplicates that may go, reasons for the others).

    Between the scan and the move a photo can be deleted, replaced or edited by
    another program.  A duplicate may only go while the file it is a copy of is
    there and still the one that was compared.
    """
    paths = list(dict.fromkeys(paths))
    chosen = set(paths)
    reasons: "dict[Path, str]" = {}
    for group in groups:
        for rec in group.previews or []:
            if (rec.path in chosen and rec.path not in reasons
                    and _safe_exists(rec.path)):        # the move names missing ones
                why = _why_not(rec, group, chosen)
                if why:
                    reasons[rec.path] = f"{rec.path.name}: {why}"
    return [p for p in paths if p not in reasons], list(reasons.values())


def trash_files(
    paths: List[Path],
    trash_dir: Path,
    dry_run: bool = False,
    use_os_trash: bool = False,
    moved_out: Optional[list] = None,
    log_folder: Optional[Path] = None,
) -> tuple[int, list]:
    """
    Move explicit file paths to trash_dir, or to the OS Recycle Bin.
    Originals are never touched — only the caller-selected paths are moved.
    Returns (moved_count, error_list).
    Appends operations to operations_log.json in trash_dir.parent, or in
    *log_folder*.

    Args:
        moved_out: receives ``(from, to)`` for every file that was moved (or
            would be, in a dry run); *to* is None for the Recycle Bin.
        use_os_trash: send files to the OS Recycle Bin instead of trash_dir.
            NOTE: operations logged this way record ``to: "<os-trash>"`` and are
            deliberately NOT revertable by revert_operations -- the app cannot
            know where the OS put the file. Recovery is through the Recycle Bin.
            Falls back to the trash_dir behaviour when send2trash is missing, so
            a missing optional dependency can never silently skip the move, and
            for files Windows would delete for good (see has_recycle_bin).

    Raises UndoLogBusy when the undo log cannot be opened or written and nothing
    was moved yet; later on the rest stays and *error_list* says why.
    """
    with undo_lock(log_folder or trash_dir.parent):
        return _trash_files(paths, trash_dir, dry_run, use_os_trash, moved_out, log_folder)


def _trash_files(paths, trash_dir, dry_run, use_os_trash, moved_out, log_folder):
    if use_os_trash and not os_trash_available():
        use_os_trash = False   # degrade to the folder move rather than failing

    if not dry_run:
        if use_os_trash:
            # No trash/ folder is needed, but the operations log still lives in
            # its parent and that directory may not exist yet. Without this the
            # log is silently dropped and the run leaves no audit trail.
            try:
                trash_dir.parent.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                print(f"[mover] could not create {trash_dir.parent}: {exc}",
                      file=sys.stderr)
        else:
            _ensure_trash_dir(trash_dir)

    moved = 0
    errors: list[str] = []
    log = None if dry_run else OpsLog(log_folder or trash_dir.parent)

    for i, p in enumerate(paths):
        if not _safe_exists(p):
            errors.append(f"{p.name}: file not found")
            continue

        dest = (None if use_os_trash and has_recycle_bin(p)
                else _unique_path(trash_dir / p.name))
        if log is not None:
            op = {"type": "trash", "from": str(p),
                  "to": "<os-trash>" if dest is None else str(dest)}
            if dest is None:
                op["os_trash"] = True
            try:
                if dest is not None and use_os_trash:
                    _ensure_trash_dir(trash_dir)
                log.run(op, lambda: (_send_to_os_trash(p) if dest is None
                                     else _transfer(p, dest)))
            except UndoLogBusy as exc:
                if not moved:
                    raise
                errors += [str(exc), *(f"{q.name}: not moved" for q in paths[i + 1:])]
                break
            except Exception as exc:
                errors.append(f"{p.name}: {exc}")
                continue
        moved += 1
        if moved_out is not None:
            moved_out.append((p, dest))

    if log is not None and log.operations:
        log.save()

    return moved, errors


def recycled_count(ops_log_path: Path) -> int:
    """How many files of this log are in the Windows Recycle Bin, where
    "Revert" cannot get them.  Those restored by hand do not count."""
    with undo_lock(ops_log_path.parent):
        operations = OpsLog(ops_log_path.parent, append=True).operations
    return sum(1 for op in operations if op.get("os_trash") and op.get("status") == "moved"
               and not _safe_exists(Path(op["from"])))


def move_groups(
    groups: List,
    output_folder: Path,
    dry_run: bool = False,
    use_os_trash: bool = False,
    moved_out: Optional[list] = None,
    problems: Optional[list] = None,
) -> tuple[int, int]:
    """
    Move duplicate previews to trash/ only, or to the Recycle Bin with
    *use_os_trash* (see trash_files). Originals are never touched, and a
    duplicate stays when its original is gone (see safe_to_remove).
    Returns (moved_count, error_count).
    Writes operations_log.json in output_folder.

    *moved_out* receives ``(from, to)`` as in trash_files, *problems* a line for
    every file that stayed.  Raises UndoLogBusy like trash_files.
    """
    with undo_lock(output_folder):
        return _move_groups(groups, output_folder, dry_run, use_os_trash,
                            [] if moved_out is None else moved_out,
                            [] if problems is None else problems)


def _move_groups(groups, output_folder, dry_run, use_os_trash, moved_out, problems):
    trash_dir = output_folder / "trash"
    use_os_trash = use_os_trash and os_trash_available()

    if not dry_run:
        if use_os_trash:                    # the log needs a folder, trash/ comes later
            output_folder.mkdir(parents=True, exist_ok=True)
        else:
            _ensure_trash_dir(trash_dir)

    moved_previews = 0
    error_count = 0
    log = None if dry_run else OpsLog(output_folder)
    # Ambiguous groups are flagged for manual review — never move their files
    jobs = [(group, preview) for group in groups
            if not getattr(group, "is_ambiguous", False) for preview in group.previews]
    chosen = {preview.path for _group, preview in jobs}

    for i, (group, preview) in enumerate(jobs):
        op = {
            "group_id": getattr(group, "group_id", "unknown"),
            "type": "preview",
            "from": str(preview.path),
            "to": "",
        }
        there = _safe_exists(preview.path)
        why = _why_not(preview, group, chosen) if there else "file not found"
        if why:
            op["status"] = f"skipped: {why}"
            if log is not None:
                log.add(op)
            problems.append(f"{preview.path.name}: {why}")
            error_count += 1
            continue
        if log is None:
            moved_previews += 1
            continue

        source, dest = preview.path, None
        if use_os_trash and has_recycle_bin(source):
            op.update(to="<os-trash>", os_trash=True)
        else:
            dest = _unique_path(trash_dir / source.name)
            op.update(to=str(dest))
        try:
            if dest is not None and use_os_trash:
                _ensure_trash_dir(trash_dir)
            log.run(op, lambda: (_send_to_os_trash(source) if dest is None
                                 else _transfer(source, dest)))
        except UndoLogBusy as exc:
            if not moved_previews:
                raise
            problems.append(f"{count_left(len(jobs) - i)} not moved. {exc}")
            error_count += len(jobs) - i
            break
        except Exception as exc:
            problems.append(f"{source.name}: {exc}")
            error_count += 1
            continue
        moved_previews += 1
        moved_out.append((source, dest))
        if dest is not None:
            preview.path = dest

    if log is not None:
        log.save()

    return moved_previews, error_count


def count_left(n: int) -> str:
    return f"{n:,} file was" if n == 1 else f"{n:,} files were"


# ── Standalone "Organize by Date" engine ─────────────────────────────────────
# Used by the dedicated Organize-by-Date tab.  No coupling to the duplicate
# pipeline — operates directly on a source folder, optional destination
# folder, and a small set of explicit knobs.

# Sidecar extensions that travel with their image (RAW edits, iPhone .aae, etc.)
SIDECAR_EXTENSIONS = {".xmp", ".aae"}

# The formats the organize tab handles are the ones the scanner handles.
from media_formats import (  # noqa: E402
    IMAGE_EXTENSIONS as ORGANIZE_IMAGE_EXTENSIONS,
    RAW_EXTENSIONS as ORGANIZE_RAW_EXTENSIONS,
    walk_files,
)


def _resolve_date(
    path: Path,
    use_exif: bool,
    use_filename: bool,
    use_mtime: bool,
):
    """Return the first detectable date for *path* per configured priority,
    or None if every enabled source returns nothing."""
    import datetime as _dt
    from metadata import extract_date_from_exif, extract_date_from_filename

    if use_exif and path.exists():
        try:
            dt = extract_date_from_exif(path)
            if dt:
                return dt
        except Exception:
            pass
    if use_filename:
        try:
            dt = extract_date_from_filename(path.name)
            if dt:
                return dt
        except Exception:
            pass
    if use_mtime:
        try:
            return _dt.datetime.fromtimestamp(path.stat().st_mtime)
        except Exception:
            pass
    return None


def _resolve_conflict(dest: Path, policy: str, own: "set[str]") -> "Path | None":
    """
    Apply the conflict policy when *dest* already exists.  Changes no file.

    *own* holds the photos of this run (see :func:`_real`): the ones being
    sorted and the ones already placed.  "overwrite" is meant for older files
    in the target, so it never replaces one of those.

    Returns:
      * a Path to write to ("rename" appends _1, _2, …; "overwrite" returns
        ``dest`` unchanged, see :func:`_transfer`)
      * None when policy is "skip" and the destination already exists
        (caller should record as skipped and move on).
    """
    if not dest.exists():
        return dest
    if policy == "skip":
        return None
    if policy == "overwrite" and dest.is_file() and _real(dest) not in own:
        return dest
    # default → rename
    return _unique_path(dest)


def organize_by_date_standalone(
    src_folder: Path,
    out_folder: "Path | None",
    *,
    in_place: bool,
    operation: str,                  # "move" | "copy"
    date_format: str,
    use_exif: bool,
    use_filename: bool,
    use_mtime: bool,
    unknown_folder: str,
    conflict_policy: str,            # "rename" | "skip" | "overwrite"
    recursive: bool,
    include_raw: bool,
    move_sidecars: bool,
    dry_run: bool,
    progress_cb=None,                # progress(msg, done, total, phase_name)
    stop_flag: "list[bool] | None" = None,
) -> dict:
    """
    Walk *src_folder*, classify each image by date, and move or copy it into
    a date-named subfolder.

    Returns a result dict with counters and an operations list.  Writes
    ``operations_log.json`` next to the chosen destination root so the
    standard :func:`revert_operations` continues to work.  ``problem`` in the
    result says why a run ended early, ``lost_folders`` what could not be read.
    """
    with undo_lock(src_folder if in_place or out_folder is None else out_folder):
        return _organize(
            src_folder, out_folder, in_place, operation, date_format, use_exif,
            use_filename, use_mtime, unknown_folder, conflict_policy, recursive,
            include_raw, move_sidecars, dry_run, progress_cb, stop_flag)


def _organize(src_folder, out_folder, in_place, operation, date_format, use_exif,
              use_filename, use_mtime, unknown_folder, conflict_policy, recursive,
              include_raw, move_sidecars, dry_run, progress_cb, stop_flag) -> dict:
    src_folder = Path(src_folder)
    if not src_folder.exists() or not src_folder.is_dir():
        raise FileNotFoundError(f"Source folder not found: {src_folder}")

    # Resolve destination root
    if in_place:
        dest_root = src_folder
    else:
        if out_folder is None:
            raise ValueError("out_folder is required when in_place=False")
        dest_root = Path(out_folder)
        if not dry_run:
            dest_root.mkdir(parents=True, exist_ok=True)

    # Build the file extension whitelist
    exts = set(ORGANIZE_IMAGE_EXTENSIONS)
    if include_raw:
        exts |= ORGANIZE_RAW_EXTENSIONS

    # ── Phase 1: discover candidate files ────────────────────────────────
    if progress_cb:
        progress_cb("Scanning source folder…", 0, 0, "Scanning")

    # The walk of the scan: photos in a Recycle Bin or in the app's own trash
    # folder were removed, they are not sorted back in.
    lost: list[Path] = []
    files = [path for _folder, path in walk_files(src_folder, exts, recursive, lost=lost)]

    total = len(files)
    if total == 0:
        if progress_cb:
            progress_cb("No images found.", 0, 0, "Done")
        return {
            "scanned": 0, "moved": 0, "copied": 0, "skipped": 0,
            "errors": 0, "no_date": 0, "operations": [], "dry_run": dry_run,
            "dest_root": str(dest_root), "problem": "",
            "lost_folders": [str(p) for p in lost],
        }

    # ── Phase 2: organize ────────────────────────────────────────────────
    # A run of its own: "Revert last run" must not touch an earlier one.
    log = None if dry_run else OpsLog(dest_root, new_run=True)
    operations: list[dict] = [] if log is None else log.operations
    moved = copied = skipped = errors = no_date = 0
    sidecar_count = 0
    left_overs: list[str] = []          # replaced files that could not be deleted
    sidecar_errors: list[str] = []
    problem = ""
    real_folder = {d: d.resolve() for d in {p.parent for p in files}}
    own = {_norm(real_folder[p.parent] / p.name) for p in files}

    for i, src_path in enumerate(files):
        if stop_flag and stop_flag[0]:
            break
        if progress_cb and (i % 25 == 0 or i == total - 1):
            progress_cb(f"Organizing {i + 1:,} / {total:,}…", i, total, "Organizing")

        dt = _resolve_date(src_path, use_exif, use_filename, use_mtime)
        if dt is None:
            sub = unknown_folder or "unknown_date"
            no_date += 1
        else:
            try:
                sub = dt.strftime(date_format)
            except Exception:
                sub = unknown_folder or "unknown_date"
                no_date += 1

        dest_dir = dest_root / sub
        dest = dest_dir / src_path.name

        # Skip when source is already in the correct folder
        if dest_dir.resolve() == src_path.parent.resolve():
            skipped += 1
            operations.append({
                "type": "organize", "op": operation,
                "from": str(src_path), "to": str(dest),
                "status": "skipped: already in target folder",
            })
            continue

        resolved = _resolve_conflict(dest, conflict_policy, own)
        if resolved is None:
            skipped += 1
            operations.append({
                "type": "organize", "op": operation,
                "from": str(src_path), "to": str(dest),
                "status": "skipped: target exists (conflict=skip)",
            })
            continue
        dest = resolved

        op = {
            "type": "organize", "op": operation,
            "from": str(src_path), "to": str(dest),
        }
        if dry_run:
            op["status"] = "dry_run"
            if operation == "move":
                moved += 1
            else:
                copied += 1
            operations.append(op)
        else:
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                own.add(_real(dest))        # only now: Windows may shorten a new folder's name
                left_over = log.run(
                    op, lambda: _transfer(src_path, dest, operation), operation)
                if left_over is not None:
                    left_overs.append(str(left_over))
                if operation == "copy":
                    copied += 1
                else:
                    moved += 1

                # Co-locate sidecars (xmp / aae)
                if move_sidecars:
                    for ext in SIDECAR_EXTENSIONS:
                        sib = src_path.with_suffix(ext)
                        if not sib.exists():
                            # Try uppercase too (camera default on some bodies)
                            sib_u = src_path.with_suffix(ext.upper())
                            sib = sib_u if sib_u.exists() else None
                        if (sib is None or not sib.exists()
                                or belongs_to_raw(sib, src_path)):
                            continue
                        try:
                            if _transfer_sidecar(
                                    sib, dest, operation, log,
                                    {"type": "organize_sidecar", "op": operation}):
                                sidecar_count += 1
                        except UndoLogBusy as exc:
                            sidecar_errors.append(str(sib))
                            raise
                        except Exception as exc:
                            sidecar_errors.append(f"{sib}: {exc}")
            except UndoLogBusy as exc:
                if not moved + copied:
                    raise
                problem = str(exc)
                break
            except Exception:
                errors += 1                 # the log has the reason

    if log is not None and operations:
        log.save()

    if progress_cb:
        progress_cb("Done.", total, total, "Done")

    return {
        "scanned": total,
        "moved": moved,
        "copied": copied,
        "skipped": skipped,
        "errors": errors,
        "no_date": no_date,
        "sidecars": sidecar_count,
        "left_overs": left_overs,
        "sidecar_errors": sidecar_errors,
        "operations": operations,
        "dry_run": dry_run,
        "dest_root": str(dest_root),
        "problem": problem,
        "lost_folders": [str(p) for p in lost],
    }


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _real(path: Path) -> str:
    """Like _norm, with junctions and mapped drives in the folder resolved."""
    return _norm(path.parent.resolve() / path.name)


def revert_operations(
    ops_log_path: Path,
    group_ids: Optional[list[str]] = None,
    paths: "Optional[Iterable[Path]]" = None,
    restored_out: Optional[list] = None,
) -> tuple[int, int]:
    """
    Move files recorded in operations_log.json back.

    Without *group_ids* and *paths* everything in the log goes back.  *paths*
    limits it to these files, given by their old or their present location.
    Returns (reverted_count, error_count).  *restored_out* receives
    ``(old location, location in the trash, where it is now)`` per file.
    """
    with undo_lock(ops_log_path.parent):
        return _revert(OpsLog(ops_log_path.parent, append=True),
                       group_ids, paths, restored_out)


def _revert(log: "OpsLog", group_ids=None, paths=None, restored_out=None) -> "tuple[int, int]":
    wanted = None if paths is None else {_norm(p) for p in paths}
    reverted = 0
    errors = 0

    # Newest first: when a name was used twice, the later file has to leave
    # before the earlier one can have its place back.
    for op in reversed(log.operations):
        if op.get("status") not in ("moved", "moving"):
            continue
        if group_ids is not None and op.get("group_id") not in group_ids:
            continue
        if wanted is not None and not (
                {_norm(op.get("from", "")), _norm(op.get("to", ""))} & wanted):
            continue
        if op.get("os_trash"):
            # Sent to the OS Recycle Bin: there is no destination path to move
            # back from. Skip rather than count as an error -- this is a known
            # limitation of that mode, not a failure, and reporting it as an
            # error would make a successful revert look broken.
            continue

        src = Path(op["to"])    # where it currently is
        dst = Path(op["from"])  # where it should go back

        if op["status"] == "moving" and (_safe_exists(dst) or not _safe_exists(src)):
            continue            # the program was closed before this move happened
        if not _safe_exists(src):
            errors += 1
            continue

        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dest = _unique_path(dst)
            _transfer(src, dest)
            reverted += 1
            op["status"] = "reverted"
            if restored_out is not None:
                restored_out.append((dst, src, dest))
        except Exception:
            errors += 1

    if reverted:
        log.save()
    return reverted, errors


def ops_log_path(output_folder: Path) -> Path:
    """Return the canonical path for operations_log.json."""
    return output_folder / "operations_log.json"


class UndoLogBusy(OSError):
    """The undo log cannot be read or replaced, so nothing may be moved."""

    def __init__(self, path: Path, reason: str = "") -> None:
        super().__init__(
            f"The undo list cannot be written:\n{path}\n{reason}\n"
            "Free some disk space or choose another output folder. "
            "Files are only moved when they can be brought back." if reason else
            f"The undo list is in use by another program or cannot be opened:\n{path}\n"
            "Close that program and try again. Nothing was moved.")


_folder_locks: "dict[str, threading.RLock]" = {}
_folder_locks_guard = threading.Lock()


def undo_lock(folder: "Path | str") -> "threading.RLock":
    """Held while files are moved or brought back, one per undo log.

    Two threads with a log each in memory overwrite what the other has noted:
    files moved during a "Revert All" could never be brought back.
    """
    with _folder_locks_guard:
        return _folder_locks.setdefault(_norm(folder), threading.RLock())


def undo_log_in_use(folder: "Path | str") -> bool:
    """For the window's own thread, which must not wait for a long move."""
    lock = undo_lock(folder)
    if lock.acquire(blocking=False):
        lock.release()
        return False
    return True


# How often and how long to wait for a program that holds the log, for example
# a virus scanner that has just noticed the new file.
_LOG_TRIES, _LOG_WAIT = 5, 0.2


def _retry(call):
    """Run *call*, again after a short wait while another program is in the way."""
    for left in range(_LOG_TRIES - 1, -1, -1):
        try:
            return call()
        except FileNotFoundError:
            raise
        except OSError:
            if not left:
                raise
            time.sleep(_LOG_WAIT)


# Status in the undo log before and after a transfer.  Revert undoes moves
# only; copies stay.
_STATUS = {"move": ("moving", "moved"), "copy": ("copying", "copied")}


class OpsLog:
    """operations_log.json: what was moved where since the last scan.

    * Every batch is added to what the log already holds.  The review can move
      files several times, and "Revert All" has to bring all of them back.
    * A new scan starts a new log (see :func:`start_new_run`); the previous one
      stays next to it under its date.
    * Each move is noted in a small journal *before* it happens, so nothing is
      forgotten when the program or the PC goes down half way.
    """

    def __init__(self, folder: Path, new_run: bool = False, append: bool = False,
                 name: str = "operations_log.json") -> None:
        self.path = folder / name
        self._journal_path = self.path.with_suffix(".journal")
        self._journal = None
        data, self._damaged = self._read()
        self.operations: list[dict] = data.get("operations", [])
        # Set when a newer scan has started; reverting is still possible.
        self.finished = bool(data.get("finished"))
        if not append and self.path.exists() and (
                new_run or self.finished or self._damaged):
            self._set_aside()
            self.operations, self.finished = [], False

    def _read(self) -> "tuple[dict, bool]":
        """(contents, damaged), including moves only the journal knows."""
        data: dict = {}
        damaged = False
        try:
            data = json.loads(_retry(lambda: self.path.read_text(encoding="utf-8")))
            if not isinstance(data, dict) or not isinstance(data.get("operations", []), list):
                data, damaged = {}, True
        except FileNotFoundError:
            pass
        except OSError as exc:              # not damaged: its entries still count
            raise UndoLogBusy(self.path) from exc
        except ValueError:
            damaged = True
        try:
            # Cut off inside a letter: only that line is lost.
            lines = self._journal_path.read_text(
                encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        known = data.setdefault("operations", [])
        for line in lines:
            try:
                number, op = json.loads(line)
            except ValueError:
                continue                    # cut off in the middle of writing
            else:
                while len(known) <= number:
                    known.append({"status": "not recorded"})
                known[number] = op
        return data, damaged

    def _set_aside(self) -> None:
        if self._journal_path.exists() and not self._damaged:
            self.save()                     # fold in what only the journal knows
        try:
            stamp = datetime.fromtimestamp(self.path.stat().st_mtime)
            aside = self.path.with_name(f"operations_log_{stamp:%Y-%m-%d_%H%M%S}.json")
            _retry(lambda: os.replace(self.path, _unique_path(aside)))
            if self._damaged and self.operations:
                # The journal still knows these moves; they get a log of their own.
                self._write(_unique_path(aside))
                self._journal_path.unlink()
        except OSError as exc:              # a new log would overwrite this one
            raise UndoLogBusy(self.path) from exc

    def run(self, op: dict, action: Callable, kind: str = "move") -> Any:
        """Do *action*, which moves or copies the file *op* describes.

        Written down before it starts.  When that is not possible, on a full
        disk for example, UndoLogBusy is raised and nothing is moved.
        """
        before, after = _STATUS[kind]
        op["status"] = before
        self.operations.append(op)
        number = len(self.operations) - 1
        try:
            if self._journal is None:
                if not self.path.exists():
                    self._write()           # so that the log exists from now on
                self._journal = open(self._journal_path, "a", encoding="utf-8")
            self._put(number)
        except (OSError, ValueError) as exc:
            self.operations.pop()
            self._close_journal()
            raise UndoLogBusy(self.path, getattr(exc, "strerror", "") or str(exc)) from exc
        try:
            result = action()
            op["status"] = after
            return result
        except Exception as exc:
            op["status"] = f"error: {exc}"
            raise
        finally:
            self._note(number)

    def add(self, op: dict) -> None:
        """Record something that needs no undo, or has already happened."""
        self.operations.append(op)
        self._note(len(self.operations) - 1)

    def _put(self, number: int) -> None:
        # Plain ASCII: Windows allows file names that UTF-8 cannot hold.
        self._journal.write(json.dumps([number, self.operations[number]]) + "\n")
        self._journal.flush()

    def _note(self, number: int) -> None:
        """Write the present state of one move.  Without it the entry stays at
        "moving", which is enough to bring the file back."""
        if self._journal is None:
            return
        try:
            self._put(number)
        except (OSError, ValueError):
            pass

    def _close_journal(self) -> None:
        journal, self._journal = self._journal, None
        if journal is not None:
            try:
                journal.close()
            except OSError:                 # a full disk, once more
                pass

    def _write(self, place: Optional[Path] = None) -> None:
        """Replace the file in one step: a half-written log is worth nothing."""
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({
            "version": OPS_LOG_VERSION,
            "timestamp": datetime.now().isoformat(),
            "finished": self.finished,
            "operations": self.operations,
        }, indent=2), encoding="utf-8")
        os.replace(temp, place or self.path)

    def save(self) -> None:
        try:
            self._write()
        except OSError as exc:              # the journal still has everything
            print(f"[mover] could not write {self.path}: {exc}", file=sys.stderr)
            return
        self._close_journal()
        try:
            self._journal_path.unlink(missing_ok=True)
        except OSError:
            pass


def start_new_run(output_folder: Path) -> None:
    """Call when a scan starts.  The next move opens a fresh log; until then
    the files of the previous scan can still be reverted."""
    if not _safe_exists(ops_log_path(output_folder)):
        return
    with undo_lock(output_folder):
        try:
            log = OpsLog(output_folder, append=True)
        except UndoLogBusy as exc:          # the next move adds to the old log
            print(f"[mover] {exc}", file=sys.stderr)
            return
        if not log._damaged:
            log.finished = True
            log.save()


class MovedFiles:
    """What was moved for one scan result, wherever it went.

    "Revert All" brings back exactly these.  The undo logs alone do not know
    that: one log can hold the files of another scan, a new scan puts it aside,
    and "Change Folder" in the review starts one somewhere else.
    """

    def __init__(self) -> None:
        self._went: "dict[Path, tuple[Optional[Path], Path]]" = {}
        self._guard = threading.Lock()      # filled by workers, read by the window

    def add(self, went: "Iterable[tuple[Path, Optional[Path]]]", log_folder: Path) -> None:
        """*went* is what trash_files() and move_groups() hand out."""
        with self._guard:
            self._went.update({src: (dest, Path(log_folder)) for src, dest in went})

    def clear(self) -> None:
        with self._guard:
            self._went.clear()

    def in_trash(self) -> "dict[Path, Path]":
        """Old place -> place in the trash, for files the app can bring back."""
        with self._guard:
            return {src: dest for src, (dest, _f) in self._went.items() if dest is not None}

    def everything(self) -> "dict[Path, Optional[Path]]":
        """The same with the files in the Recycle Bin, which have None."""
        with self._guard:
            return {src: dest for src, (dest, _f) in self._went.items()}

    def now(self, path: Path) -> Path:
        """Where the file from *path* is, to show a picture of it."""
        with self._guard:
            return self._went.get(path, (None, None))[0] or path

    def in_bin(self) -> int:
        """How many files wait in the Windows Recycle Bin."""
        with self._guard:
            gone = [src for src, (dest, _f) in self._went.items() if dest is None]
        return sum(1 for src in gone if not _safe_exists(src))

    def forget(self, old: "Iterable[Path]") -> None:
        with self._guard:
            for src in old:
                self._went.pop(src, None)

    def revert(self, paths: "Optional[Iterable[Path]]" = None,
               restored_out: Optional[list] = None) -> "tuple[int, int, str]":
        """Bring files back, all of them or *paths* (old or present place).

        Returns (brought back, failed, what went wrong).  Those that failed
        stay on the list for another try.
        """
        wanted = None if paths is None else {_norm(p) for p in paths}
        with self._guard:
            by_folder: "dict[Path, list[Path]]" = {}
            for src, (dest, folder) in self._went.items():
                if dest is not None and (
                        wanted is None or {_norm(src), _norm(dest)} & wanted):
                    by_folder.setdefault(folder, []).append(dest)
        back: list = []
        failed, problem = 0, ""
        for folder, places in by_folder.items():
            try:
                done, lost = _revert_from_any_log(folder, places, back)
            except OSError as exc:
                failed, problem = failed + len(places), str(exc)
                continue
            failed += lost
        self.forget(old for old, _trash, _now in back)
        if restored_out is not None:
            restored_out += back
        return len(back), failed, problem


def _revert_from_any_log(folder: Path, places: "list[Path]", back: list) -> "tuple[int, int]":
    """Bring back the files at *places* in the trash, also when a newer scan
    has put the log with them aside.  Returns (brought back, failed)."""
    with undo_lock(folder):
        left = {_norm(p): p for p in places}
        before = len(back)
        names = ["operations_log.json", *sorted(
            (p.name for p in folder.glob("operations_log_*.json")), reverse=True)]
        for name in names:
            if not left:
                break
            log = OpsLog(folder, append=True, name=name)
            if log._damaged:
                continue
            start = len(back)
            _revert(log, paths=left.values(), restored_out=back)
            for _old, trash, _now in back[start:]:
                left.pop(_norm(trash), None)
        return len(back) - before, len(left)


def _unique_path(path: Path) -> Path:
    """Return path if it doesn't exist, otherwise add _1, _2, ... suffix."""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1
