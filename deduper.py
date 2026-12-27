"""
deduper.py — command-line mode for Image Deduper (Mantis #130).

Runs the exact same scan pipeline as the GUI (scanner.collect_images ->
scanner.find_groups) and, optionally, the exact same trash move
(mover.move_groups) without opening a window.

Usage:
    python deduper.py --scan <folder> [--threshold 0-100] [--auto-move-trash]
                      [--out <folder>] [--json FILE|-]

Behaviour:
    * Without --auto-move-trash the run is a DRY RUN: duplicate groups are
      reported on stdout and no file is touched.
    * With --auto-move-trash, duplicate files (the copies the GUI would
      pre-select for trashing) are moved to <out>/trash/ and the move is
      logged to <out>/operations_log.json, so the GUI's Revert keeps working.
    * Originals are never touched.  Ambiguous groups are never auto-moved
      (mover.move_groups skips them) — they are reported for manual review.
    * --threshold is a similarity percentage (0-100), per the ticket example
      "--threshold 90".  Internally the app uses a 64-bit pHash Hamming
      distance (settings.threshold, GUI default 2 ~= 97% similarity), so the
      CLI converts:  distance = round((100 - pct) * 64 / 100).
      Example: 90 -> 6 bits.  When --threshold is omitted, the value from
      settings.json is used unchanged.
    * All other tuning comes from settings.json, exactly like the GUI, and
      the persistent library hash cache is reused when available.
    * --json writes the whole result (settings used, per-group keep/trash
      lists, summary totals) as a JSON document; "-" means stdout, and then
      the human-readable report goes to stderr so stdout stays pipeable.
      Exporting never moves anything by itself.
    * Remembered "not a duplicate" decisions made in the GUI review screen
      are applied here too, so a scripted run proposes what a GUI run
      would.  --no-remembered ignores them for one run without erasing
      them.
    * Image formats only — video duplicate detection stays GUI-only.

Exit codes:
    0 — scan completed (duplicates found or not)
    1 — fatal error, or --auto-move-trash finished with move errors
    2 — bad command-line usage (argparse)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable

import false_positives
from config import Settings, load_settings, user_data_path
from media_formats import VIDEO_EXTENSIONS, skip_name_set, walk_files
from mover import move_groups, ops_log_path, start_new_run
from scanner import DuplicateGroup, collect_images, find_groups, scan_skip_paths

SETTINGS_PATH = user_data_path("settings.json")

_PHASH_BITS = 64


def similarity_to_hamming(pct: int) -> int:
    """Convert a 0-100 similarity percentage to a pHash Hamming distance.

    100% similarity -> 0 bits of allowed difference; 0% -> all 64 bits.
    The ticket example --threshold 90 maps to round(10% of 64) = 6 bits.
    """
    bits = round((100 - pct) * _PHASH_BITS / 100)
    return max(0, min(_PHASH_BITS, bits))


def _load_library_cache(folder: Path) -> dict:
    """Load the persistent hash cache for *folder*, mirroring the GUI scan
    worker.  Returns an empty dict when the library is unavailable."""
    try:
        from library import Library, get_library_dir
        lib = Library.load(get_library_dir())
        return lib.load_cache_merged(str(folder.resolve()))
    except Exception as exc:
        print(f"[warn] library cache unavailable: {exc}", file=sys.stderr)
        return {}


def _make_progress_cb():
    """Console progress callback (ProgressCb signature), throttled to at most
    one line per second per phase, written to stderr so stdout stays a clean
    machine-readable report."""
    state = {"phase": "", "last": 0.0}

    def cb(msg: str, done: int, total: int, phase: str) -> None:
        now = time.monotonic()
        phase_changed = phase != state["phase"]
        finished = total > 0 and done >= total
        if not (phase_changed or finished or now - state["last"] >= 1.0):
            return
        state["phase"] = phase
        state["last"] = now
        if total > 0:
            print(f"[{phase}] {done:,}/{total:,}", file=sys.stderr)
        else:
            print(f"[{phase}] {msg}", file=sys.stderr)

    return cb


def _fmt_size(nbytes: int) -> str:
    value = float(nbytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024


def _print_groups(groups: list[DuplicateGroup], stream=None) -> tuple[int, int, int]:
    """Print every duplicate group to stdout.

    Returns (movable_files, movable_bytes, ambiguous_groups) where "movable"
    counts the previews of non-ambiguous groups — exactly the set
    mover.move_groups would move.
    """
    stream = stream if stream is not None else sys.stdout
    movable_files = 0
    movable_bytes = 0
    ambiguous = 0

    for group in groups:
        tags = []
        if group.is_series:
            tags.append("series")
        if group.is_ambiguous:
            tags.append("ambiguous: manual review, not auto-moved")
            ambiguous += 1
        tag_str = f"  [{', '.join(tags)}]" if tags else ""
        n_files = len(group.originals) + len(group.previews)
        print(f"\nGroup {group.group_id or '?'} ({n_files} files){tag_str}",
              file=stream)
        for rec in group.originals:
            print(f"  keep : {rec.path}  ({rec.width}x{rec.height}, "
                  f"{_fmt_size(rec.file_size)})", file=stream)
        for rec in group.previews:
            print(f"  trash: {rec.path}  ({rec.width}x{rec.height}, "
                  f"{_fmt_size(rec.file_size)})", file=stream)
            if not group.is_ambiguous:
                movable_files += 1
                movable_bytes += rec.file_size

    return movable_files, movable_bytes, ambiguous


def _groups_to_dict(groups: "list[DuplicateGroup]", scan_folder: Path,
                    out_folder: Path, settings, records_scanned: int,
                    unread: "Iterable[Path]" = (), lost: "Iterable[Path]" = (),
                    videos_skipped: int = 0) -> dict:
    """Build the JSON-serialisable result document.

    Deliberately records the settings that produced the result: a grouping is
    only meaningful alongside the threshold it came from, and support tickets
    are unanswerable without it.
    """
    def _rec(r) -> dict:
        return {
            "path": str(r.path),
            "width": r.width,
            "height": r.height,
            "file_size": r.file_size,
            "phash": str(r.phash) if r.phash is not None else None,
            "is_video": bool(getattr(r, "is_video", False)),
        }

    out_groups = []
    for g in groups:
        out_groups.append({
            "group_id": g.group_id,
            "is_series": bool(g.is_series),
            "is_ambiguous": bool(g.is_ambiguous),
            "keep": [_rec(r) for r in g.originals],
            "trash": [_rec(r) for r in g.previews],
        })

    movable = sum(len(g["trash"]) for g in out_groups if not g["is_ambiguous"])
    reclaimable = sum(
        r["file_size"]
        for g in out_groups if not g["is_ambiguous"] for r in g["trash"]
    )

    return {
        "schema": 1,
        "generated": datetime.now().isoformat(timespec="seconds"),
        "scan_folder": str(scan_folder),
        "output_folder": str(out_folder),
        "settings": {
            "threshold": settings.threshold,
            "use_rawpy": bool(getattr(settings, "use_rawpy", False)),
            "keep_all_formats": bool(getattr(settings, "keep_all_formats", True)),
            "recursive": bool(getattr(settings, "recursive", True)),
        },
        "summary": {
            "files_scanned": records_scanned,
            "groups": len(out_groups),
            "movable_files": movable,
            "reclaimable_bytes": reclaimable,
            "ambiguous_groups": sum(1 for g in out_groups if g["is_ambiguous"]),
            "videos_not_compared": videos_skipped,
        },
        "unreadable_files": [str(p) for p in unread],
        "unreadable_folders": [str(p) for p in lost],
        "groups": out_groups,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deduper.py",
        description="Image Deduper CLI: scan a folder for duplicate images "
                    "and optionally move the duplicates to a trash folder. "
                    "Without --auto-move-trash this is a dry run: duplicates "
                    "are reported and nothing is moved.",
    )
    parser.add_argument(
        "--scan", required=True, metavar="FOLDER",
        help="Directory to scan for duplicate images (recursive per "
             "settings.json, default recursive).",
    )
    parser.add_argument(
        "--threshold", type=int, default=None, metavar="PCT",
        help="Similarity threshold as a percentage, 0-100 (e.g. 90). "
             "Converted internally to a pHash Hamming distance: "
             "round((100 - PCT) * 64 / 100). Omitted = use settings.json.",
    )
    parser.add_argument(
        "--auto-move-trash", action="store_true",
        help="Move detected duplicate files to <out>/trash/ instead of only "
             "reporting them. Originals are never touched; ambiguous groups "
             "are skipped. The move is logged to operations_log.json and can "
             "be reverted from the GUI.",
    )
    parser.add_argument(
        "--out", default=None, metavar="FOLDER",
        help="Output folder for trash/ and operations_log.json "
             "(default: the --scan folder).",
    )
    parser.add_argument(
        "--no-remembered", action="store_true",
        help="Ignore the review screen's remembered \"not a duplicate\" "
             "decisions for this run. They stay recorded; this only stops "
             "them being applied, which is useful when checking whether a "
             "past decision is still right.",
    )
    parser.add_argument(
        "--json", default=None, metavar="FILE",
        help="Write the full scan result to FILE as JSON. Use '-' for stdout "
             "(the human-readable report then goes to stderr so the JSON stays "
             "machine-readable).",
    )
    return parser


def main(argv: "list[str] | None" = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # A file name the console cannot show must not stop the run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")

    if args.threshold is not None and not 0 <= args.threshold <= 100:
        parser.error("--threshold must be between 0 and 100")

    scan_folder = Path(args.scan)
    if not scan_folder.exists() or not scan_folder.is_dir():
        print(f"ERROR: scan folder not found: {scan_folder}", file=sys.stderr)
        return 1

    out_folder = Path(args.out) if args.out else scan_folder
    trash_dir = out_folder / "trash"

    settings: Settings = load_settings(SETTINGS_PATH)
    if args.threshold is not None:
        settings.threshold = similarity_to_hamming(args.threshold)

    # With --json -, stdout must carry nothing but the JSON document, or the
    # caller cannot pipe it. Everything human-readable goes to stderr instead.
    _banner = sys.stderr if args.json == "-" else sys.stdout
    print("Image Deduper - CLI mode", file=_banner)
    print(f"  scan folder : {scan_folder}", file=_banner)
    print(f"  threshold   : {settings.threshold} bits (pHash Hamming distance)"
          + (f" (from --threshold {args.threshold}%)"
             if args.threshold is not None else " (from settings.json)"),
          file=_banner)
    print(f"  mode        : {'AUTO-MOVE to ' + str(trash_dir) if args.auto_move_trash else 'dry run (report only)'}",
          file=_banner)

    # Guard the percent-vs-Hamming confusion trap: someone typing the GUI's
    # Hamming value (e.g. 2) as --threshold gets 2% similarity = 63 bits of
    # tolerance, which groups nearly everything. Only dangerous combined with
    # --auto-move-trash, so gate exactly that combination.
    if (args.auto_move_trash and args.threshold is not None
            and args.threshold < 50):
        print(f"WARNING: --threshold {args.threshold} means "
              f"{args.threshold}% similarity ({settings.threshold} bits of "
              "pHash tolerance) - almost any two images would be grouped as "
              "duplicates. If you meant a pHash Hamming distance, note that "
              "--threshold takes a PERCENTAGE (e.g. 97 corresponds to the "
              "GUI default of 2 bits).", file=sys.stderr)
        if sys.stdin is not None and sys.stdin.isatty():
            answer = input("Move files with this threshold anyway? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                print("Aborted.", file=sys.stderr)
                return 2
        else:
            print("Refusing to auto-move non-interactively with "
                  "--threshold below 50. Re-run without --auto-move-trash "
                  "to preview the groups first.", file=sys.stderr)
            return 2

    # ── scan (same pipeline as the GUI scan worker) ──────────────────────
    progress_cb = _make_progress_cb()
    lib_cache = _load_library_cache(scan_folder)

    # Never rescan our own output artifacts (same skip set as the GUI).
    skip_paths = scan_skip_paths(out_folder)

    try:
        records = collect_images(
            scan_folder, skip_paths, settings,
            progress_cb=progress_cb,
            library_cache=lib_cache,
            trust_library=False,
            failed_paths=(unread := []),
            lost_folders=(lost := []),
        )
        videos_skipped = len(walk_files(
            scan_folder, VIDEO_EXTENSIONS, settings.recursive, skip_paths,
            skip_name_set(settings)))
        groups, _ = find_groups(records, settings, progress_cb=progress_cb)
    except Exception as exc:
        print(f"ERROR: scan failed: {exc}", file=sys.stderr)
        return 1

    # Apply the review screen's remembered "not a duplicate" decisions so a
    # scripted run proposes the same set a GUI run would. Respects the GUI's
    # own toggle (settings.json's apply_remembered_nonduplicates) as well as
    # --no-remembered, so turning the checkbox off in the GUI has the same
    # effect on a CLI run against that settings file, not just in the GUI.
    if not args.no_remembered and getattr(settings, "apply_remembered_nonduplicates", True):
        _fp_store = false_positives.load_default()
        if _fp_store:
            _before = len(groups)
            groups = false_positives.filter_groups(groups, _fp_store)
            print(f"[info] remembered non-duplicates: {len(_fp_store)} pair(s), "
                  f"{_before - len(groups)} group(s) suppressed", file=sys.stderr)

    # ── report ───────────────────────────────────────────────────────────
    # JSON export runs before the human report so a write failure cannot be
    # mistaken for a scan failure, and so "-" can push the human report to
    # stderr while stdout stays pure JSON.
    if args.json:
        doc = _groups_to_dict(groups, scan_folder, out_folder, settings,
                              len(records), unread, lost, videos_skipped)
        payload = json.dumps(doc, indent=2, ensure_ascii=False)
        if args.json == "-":
            print(json.dumps(doc, indent=2))        # ASCII, for any code page
            _report = sys.stderr
        else:
            try:
                Path(args.json).parent.mkdir(parents=True, exist_ok=True)
                Path(args.json).write_text(payload, encoding="utf-8", errors="backslashreplace")
                print(f"JSON written      : {args.json}", file=sys.stderr)
            except Exception as exc:
                print(f"ERROR: could not write JSON to {args.json}: {exc}",
                      file=sys.stderr)
                return 1
            _report = sys.stdout
    else:
        _report = sys.stdout

    print(f"\nScanned images    : {len(records):,}", file=_report)
    for path in unread:
        print(f"Could not read    : {path}", file=_report)
    for path in lost:
        print(f"Could not open    : {path} (folder)", file=_report)
    if videos_skipped:
        print(f"Videos            : {videos_skipped:,} not compared "
              "(only the app compares videos)", file=_report)
    if not groups:
        print("Duplicate groups  : 0", file=_report)
        print("\nNo duplicates found"
              + (" among the files that could be read." if unread or lost else "."),
              file=_report)
        return 0

    movable_files, movable_bytes, ambiguous = _print_groups(groups, _report)

    print(f"\nDuplicate groups  : {len(groups):,}"
          + (f" ({ambiguous:,} ambiguous, skipped from auto-move)"
             if ambiguous else ""), file=_report)
    print(f"Duplicate files   : {movable_files:,}", file=_report)
    print(f"Reclaimable space : {_fmt_size(movable_bytes)}", file=_report)

    # ── move (optional) ──────────────────────────────────────────────────
    if not args.auto_move_trash:
        print("\nDry run: nothing was moved. "
              "Re-run with --auto-move-trash to move duplicates to trash/.", file=_report)
        return 0

    try:
        start_new_run(out_folder)
        problems: list = []
        moved, errors = move_groups(groups, out_folder, dry_run=False, problems=problems)
    except Exception as exc:
        print(f"ERROR: move failed: {exc}", file=sys.stderr)
        return 1

    print(f"\nMoved {moved:,} duplicate file(s) to {trash_dir}"
          + (f" ({errors:,} errors)" if errors else ""), file=_report)
    for line in problems:
        print(f"  not moved: {line}", file=sys.stderr)
    print(f"Operations log    : {ops_log_path(out_folder)} (revertable from the GUI)",
          file=_report)
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
