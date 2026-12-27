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
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional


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


def _transfer_sidecar(sib: Path, photo_dest: Path, operation: str) -> "Path | None":
    """Bring an edit file next to its photo, under the name the photo has there.

    Returns where it went; None when a RAW and its JPEG share the file and the
    other one already brought a copy."""
    dest = photo_dest.with_suffix(sib.suffix)
    if operation == "copy" and dest.exists() and filecmp.cmp(sib, dest, shallow=False):
        return None
    dest = _unique_path(dest)
    _transfer(sib, dest, operation)
    return dest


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
            a missing optional dependency can never silently skip the move.
    """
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

    for p in paths:
        if not _safe_exists(p):
            errors.append(f"{p.name}: file not found")
            continue

        dest = None if use_os_trash else _unique_path(trash_dir / p.name)
        if log is not None:
            op = {"type": "trash", "from": str(p),
                  "to": "<os-trash>" if dest is None else str(dest),
                  "status": "moving"}
            if dest is None:
                op["os_trash"] = True
            number = log.begin(op)
            try:
                if dest is None:
                    _send_to_os_trash(p)
                else:
                    _transfer(p, dest)
                op["status"] = "moved"
            except Exception as exc:
                errors.append(f"{p.name}: {exc}")
                op["status"] = f"error: {exc}"
            log.note(number)
            if op["status"] != "moved":
                continue
        moved += 1
        if moved_out is not None:
            moved_out.append((p, dest))

    if log is not None and log.operations:
        log.save()

    return moved, errors


def recycled_count(ops_log_path: Path) -> int:
    """How many files of this log are in the Windows Recycle Bin, where
    "Revert" cannot get them."""
    return sum(1 for op in OpsLog(ops_log_path.parent, append=True).operations
               if op.get("os_trash") and op.get("status") == "moved")


def move_groups(
    groups: List,
    output_folder: Path,
    dry_run: bool = False,
    use_os_trash: bool = False,
) -> tuple[int, int]:
    """
    Move duplicate previews to trash/ only, or to the Recycle Bin with
    *use_os_trash* (see trash_files). Originals are never touched.
    Returns (moved_count, error_count).
    Writes operations_log.json in output_folder.
    """
    trash_dir = output_folder / "trash"
    use_os_trash = use_os_trash and os_trash_available()

    if not dry_run:
        if use_os_trash:
            output_folder.mkdir(parents=True, exist_ok=True)     # for the log
        else:
            _ensure_trash_dir(trash_dir)

    moved_previews = 0
    error_count = 0
    log = None if dry_run else OpsLog(output_folder)

    for group in groups:
        # Ambiguous groups are flagged for manual review — never move their files
        if getattr(group, "is_ambiguous", False):
            continue

        group_id = getattr(group, "group_id", "unknown")

        for preview in group.previews:
            op = {
                "group_id": group_id,
                "type": "preview",
                "from": str(preview.path),
                "to": "",
            }
            if not _safe_exists(preview.path):
                op["status"] = "skipped: file not found"
                if log is not None:
                    log.add(op)
                error_count += 1
                continue
            if log is None:
                moved_previews += 1
                continue

            if use_os_trash:
                op.update(to="<os-trash>", os_trash=True, status="moving")
            else:
                dest = _unique_path(trash_dir / preview.path.name)
                op.update(to=str(dest), status="moving")
            number = log.begin(op)
            try:
                if use_os_trash:
                    _send_to_os_trash(preview.path)
                else:
                    _transfer(preview.path, dest)
                    preview.path = dest
                moved_previews += 1
                op["status"] = "moved"
            except Exception as exc:
                op["status"] = f"error: {exc}"
                error_count += 1
            log.note(number)

    if log is not None:
        log.save()

    return moved_previews, error_count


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
    standard :func:`revert_operations` continues to work.
    """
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

    files: list[Path] = []
    if recursive:
        iterator = src_folder.rglob("*")
    else:
        iterator = src_folder.iterdir()

    # Skip date-target subfolders that we'd create ourselves so re-running
    # the operation in-place doesn't churn already-organized files.
    for p in iterator:
        if stop_flag and stop_flag[0]:
            break
        try:
            if not p.is_file():
                continue
            if p.suffix.lower() not in exts:
                continue
            files.append(p)
        except Exception:
            continue

    total = len(files)
    if total == 0:
        if progress_cb:
            progress_cb("No images found.", 0, 0, "Done")
        return {
            "scanned": 0, "moved": 0, "copied": 0, "skipped": 0,
            "errors": 0, "no_date": 0, "operations": [], "dry_run": dry_run,
            "dest_root": str(dest_root),
        }

    # ── Phase 2: organize ────────────────────────────────────────────────
    # A run of its own: "Revert last run" must not touch an earlier one.
    log = None if dry_run else OpsLog(dest_root, new_run=True)
    operations: list[dict] = [] if log is None else log.operations
    moved = copied = skipped = errors = no_date = 0
    sidecar_count = 0
    left_overs: list[str] = []          # replaced files that could not be deleted
    sidecar_errors: list[str] = []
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
            op["status"] = "moving" if operation == "move" else "copying"
            number = log.begin(op)
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                own.add(_real(dest))        # only now: Windows may shorten a new folder's name
                left_over = _transfer(src_path, dest, operation)
                if left_over is not None:
                    left_overs.append(str(left_over))
                if operation == "copy":
                    copied += 1
                else:
                    moved += 1
                op["status"] = "moved" if operation == "move" else "copied"
                log.note(number)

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
                            sib_dest = _transfer_sidecar(sib, dest, operation)
                            if sib_dest is None:
                                continue
                            sidecar_count += 1
                            log.add({
                                "type": "organize_sidecar", "op": operation,
                                "from": str(sib), "to": str(sib_dest),
                                "status": "moved" if operation == "move" else "copied",
                            })
                        except Exception as exc:
                            sidecar_errors.append(f"{sib}: {exc}")
                            log.add({
                                "type": "organize_sidecar", "op": operation,
                                "from": str(sib), "to": str(dest.with_suffix(sib.suffix)),
                                "status": f"error: {exc}",
                            })
            except Exception as exc:
                op["status"] = f"error: {exc}"
                errors += 1
                log.note(number)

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
    log = OpsLog(ops_log_path.parent, append=True)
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

    def __init__(self, path: Path) -> None:
        super().__init__(
            f"The undo list is in use by another program or cannot be opened:\n{path}\n"
            "Close that program and try again. Nothing was moved.")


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


class OpsLog:
    """operations_log.json: what was moved where since the last scan.

    * Every batch is added to what the log already holds.  The review can move
      files several times, and "Revert All" has to bring all of them back.
    * A new scan starts a new log (see :func:`start_new_run`); the previous one
      stays next to it under its date.
    * Each move is noted in a small journal *before* it happens, so nothing is
      forgotten when the program or the PC goes down half way.
    """

    def __init__(self, folder: Path, new_run: bool = False, append: bool = False) -> None:
        self.path = ops_log_path(folder)
        self._journal_path = self.path.with_name("operations_log.journal")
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
            lines = self._journal_path.read_text(encoding="utf-8").splitlines()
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
            _retry(lambda: os.replace(self.path, _unique_path(self.path.with_name(
                f"operations_log_{stamp:%Y-%m-%d_%H%M%S}.json"))))
        except OSError as exc:              # a new log would overwrite this one
            raise UndoLogBusy(self.path) from exc

    def begin(self, op: dict) -> int:
        """Note a move that is about to happen; returns its number."""
        self.operations.append(op)
        number = len(self.operations) - 1
        if self._journal is None:
            self.save()                     # so that the log exists from now on
            try:
                self._journal = open(self._journal_path, "a", encoding="utf-8")
            except OSError as exc:
                print(f"[mover] no journal: {exc}", file=sys.stderr)
        self.note(number)
        return number

    def add(self, op: dict) -> None:
        """Record something that needs no undo, or has already happened."""
        self.operations.append(op)
        self.note(len(self.operations) - 1)

    def note(self, number: int) -> None:
        """Write the present state of one move."""
        if self._journal is None:
            return
        try:
            self._journal.write(json.dumps([number, self.operations[number]],
                                           ensure_ascii=False) + "\n")
            self._journal.flush()
        except (OSError, ValueError):
            pass

    def _write(self) -> None:
        """Replace the file in one step: a half-written log is worth nothing."""
        temp = self.path.with_name("operations_log.tmp")
        temp.write_text(json.dumps({
            "version": OPS_LOG_VERSION,
            "timestamp": datetime.now().isoformat(),
            "finished": self.finished,
            "operations": self.operations,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    def save(self) -> None:
        try:
            self._write()
        except OSError as exc:              # the journal still has everything
            print(f"[mover] could not write {self.path}: {exc}", file=sys.stderr)
            return
        if self._journal is not None:
            self._journal.close()
            self._journal = None
        try:
            self._journal_path.unlink(missing_ok=True)
        except OSError:
            pass


def start_new_run(output_folder: Path) -> None:
    """Call when a scan starts.  The next move opens a fresh log; until then
    the files of the previous scan can still be reverted."""
    if not _safe_exists(ops_log_path(output_folder)):
        return
    try:
        log = OpsLog(output_folder, append=True)
    except UndoLogBusy as exc:              # the next move adds to the old log
        print(f"[mover] {exc}", file=sys.stderr)
        return
    if not log._damaged:
        log.finished = True
        log.save()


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
