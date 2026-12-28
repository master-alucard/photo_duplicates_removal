"""What must never cost a photo: files that only look like a second copy
(Mantis #4012) and moves that could not be undone (#4009)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import media_formats
import merger
import mover
from config import Settings, load_settings
from merger import MergeExecutor, build_merge_plan, only_new_files, scan_folders
from mover import (
    UndoLogBusy, move_groups, ops_log_path, organize_by_date_standalone,
    revert_operations, trash_files,
)
from report_viewer import ticked_groups
from scan_pipeline import one_record_per_file
from scan_request import ScanRequest
from scan_state import CustomScanState, ScanState, serialize_record
from scanner import collect_images, find_groups, scan_skip_paths
from test_scan_characterization import (                                # noqa: F401
    _isolated_library, _make_photo, _settings, _WorkerStub)


def _photo(path: Path, seed: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _make_photo(path, seed)
    return path


def _copy(src: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return dest


def _scan(folder: Path, out: Path):
    """(files that were read, groups)"""
    s = Settings()
    records = collect_images(folder, scan_skip_paths(out), s)
    return sorted(r.path for r in records), find_groups(records, s)[0]


def _photos(folder: Path) -> "list[str]":
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.jpg"))


# ── #4012: these are not copies ──────────────────────────────────────────────

@pytest.mark.parametrize("folder", ["$RECYCLE.BIN/S-1-5-21-1", "#recycle", "@Recycle"])
def test_a_deleted_photo_is_not_a_copy(tmp_path, folder):
    live = _photo(tmp_path / "disk" / "Photos" / "IMG_1.jpg")
    _copy(live, tmp_path / "disk" / folder / "$RABC.jpg")
    read, groups = _scan(tmp_path / "disk", tmp_path / "out")
    assert read == [live] and not groups
    done = organize_by_date_standalone(
        tmp_path / "disk", tmp_path / "sorted", in_place=False, operation="copy",
        date_format="%Y", use_exif=False, use_filename=False, use_mtime=True,
        unknown_folder="unknown", conflict_policy="rename", recursive=True,
        include_raw=True, move_sidecars=True, dry_run=True)
    assert done["scanned"] == 1


def _merge(main: Path, source: Path, mode: str = "destructive") -> dict:
    s = Settings()
    records, _problems = scan_folders(main, [source], s)
    records = only_new_files(records, main)
    groups, _ = find_groups(records, s)
    run = MergeExecutor(build_merge_plan(
        records, groups, main, [source], mode, False, "pixels"), None)
    run.apply()
    return run.trash_duplicates()


def test_merge_does_not_count_the_trash_of_a_scan(tmp_path):
    """Main was the output folder of a scan, so it holds that scan's trash."""
    main, phone = tmp_path / "Main", tmp_path / "Phone"
    _photo(main / "other.jpg", 9)
    trash_files([_photo(main / "IMG_1.jpg")], main / "trash")
    _copy(main / "trash" / "IMG_1.jpg", phone / "IMG_1.jpg")
    _merge(main, phone)
    assert (main / "IMG_1.jpg").exists()


@pytest.mark.parametrize("version", ["this", "1.4.3"])
def test_a_scan_does_not_count_the_trash_of_a_merge(tmp_path, version):
    live = _photo(tmp_path / "all" / "Main" / "IMG_1.jpg")
    source = tmp_path / "all" / "Import"
    _copy(live, source / "IMG_1.jpg")
    assert _merge(live.parent, source)["trashed"] == 1
    if version == "1.4.3":              # it left no note in the folder
        for note in (source / "trash").glob("*.txt"):
            note.unlink()
    assert (source / "trash" / "IMG_1.jpg").exists()
    read, groups = _scan(tmp_path / "all", tmp_path / "out")
    assert read == [live] and not groups


def test_a_folder_the_user_named_trash_is_scanned(tmp_path):
    a = _photo(tmp_path / "all" / "a.jpg")
    b = _copy(a, tmp_path / "all" / "Trash" / "b.jpg")
    assert _scan(tmp_path / "all", tmp_path / "out")[0] == sorted([a, b])


def test_also_after_organize_by_date_in_the_same_folder(tmp_path):
    """Its undo log is not about a trash folder."""
    folder = tmp_path / "all"
    _photo(folder / "a.jpg")
    own = _photo(folder / "trash" / "b.jpg", 50)
    done = organize_by_date_standalone(
        folder, None, in_place=True, operation="move", date_format="%Y", use_exif=False,
        use_filename=False, use_mtime=True, unknown_folder="unknown",
        conflict_policy="rename", recursive=False, include_raw=True,
        move_sidecars=True, dry_run=False)
    assert done["moved"] == 1 and ops_log_path(folder).exists()
    assert own in _scan(folder, tmp_path / "out")[0]


def _network_name(path: Path, host: str = "localhost") -> Path:
    """The same folder as a network path; needs the shares Windows makes for
    administrators."""
    path = path.resolve()
    name = Path(f"\\\\{host}\\{path.drive[0]}$" + str(path)[2:])
    if sys.platform != "win32" or not name.exists():
        pytest.skip("no administrator share")
    return name


def test_one_folder_under_two_names_has_no_duplicates(tmp_path):
    for i in range(3):
        _photo(tmp_path / "pics" / f"{i}.jpg", i * 20 + 1)
    for a, b in ((tmp_path / "pics", _network_name(tmp_path / "pics")),
                 (_network_name(tmp_path / "pics"), _network_name(tmp_path / "pics", "127.0.0.1"))):
        records = [r for folder in (a, b) for r in collect_images(folder, set(), Settings())]
        assert len(records) == 6 and len(one_record_per_file(records)) == 3


def test_compare_scan_knows_main_under_another_name(tmp_path):
    """Check is inside Main, but the paths have nothing in common."""
    from scan_pipeline import path_through
    live = _photo(tmp_path / "Main" / "2024" / "a.jpg")
    main = _network_name(live.parent.parent)
    assert path_through(live.parent, main) == main / "2024"
    assert path_through(main / "2024", live.parent.parent) == live.parent
    assert path_through(tmp_path, main) == tmp_path


def test_a_link_is_not_a_copy(tmp_path):
    real = _photo(tmp_path / "in" / "z_real.jpg")
    try:
        os.symlink(real, tmp_path / "in" / "a_link.jpg")
    except OSError:
        pytest.skip("Windows allows links to administrators only")
    read, groups = _scan(tmp_path / "in", tmp_path / "out")
    assert read == [real] and not groups


def test_the_real_file_is_kept_of_a_photo_and_its_link(tmp_path, monkeypatch):
    link, real, other = (tmp_path / n for n in ("a_link.jpg", "z_real.jpg", "other.jpg"))
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)
    assert media_formats.without_links(
        [link, other, real], [str(real), str(other), str(real)]
    ) == ([other, real], [str(other), str(real)])


# ── #4009: no undo record, nothing moves ─────────────────────────────────────

@pytest.fixture
def full_disk(monkeypatch):
    """The undo log cannot be written."""
    import builtins
    write_text, real_open = Path.write_text, builtins.open

    def no_text(self, *a, **k):
        if self.name.startswith("operations_log"):
            raise OSError(28, "No space left on device", str(self))
        return write_text(self, *a, **k)

    def no_open(file, mode="r", *a, **k):
        if "operations_log" in str(file) and mode != "r":
            raise OSError(28, "No space left on device", str(file))
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(Path, "write_text", no_text)
    monkeypatch.setattr(builtins, "open", no_open)
    monkeypatch.setattr(mover, "_LOG_WAIT", 0)


def test_nothing_moves_without_an_undo_record(tmp_path, full_disk):
    photos = [_photo(tmp_path / "in" / f"{i}.jpg", i) for i in range(2)]
    with pytest.raises(UndoLogBusy, match="No space left"):
        trash_files(photos, tmp_path / "out" / "trash")
    assert all(p.exists() for p in photos)


def test_organize_moves_nothing_without_an_undo_record(tmp_path, full_disk):
    photo = _photo(tmp_path / "in" / "a.jpg")
    with pytest.raises(UndoLogBusy):
        organize_by_date_standalone(
            tmp_path / "in", tmp_path / "sorted", in_place=False, operation="move",
            date_format="%Y", use_exif=False, use_filename=False, use_mtime=True,
            unknown_folder="unknown", conflict_policy="rename", recursive=True,
            include_raw=True, move_sidecars=True, dry_run=False)
    assert photo.exists()


def test_merge_moves_nothing_without_an_undo_record(tmp_path, full_disk):
    live = _photo(tmp_path / "Main" / "IMG_1.jpg")
    copy = _copy(live, tmp_path / "Phone" / "IMG_1.jpg")
    new = _photo(tmp_path / "Phone" / "new.jpg", 77)
    _merge(live.parent, copy.parent)
    assert copy.exists() and new.exists()


def test_the_rest_stays_when_the_disk_fills_up(tmp_path, monkeypatch):
    photos = [_photo(tmp_path / "in" / f"{i}.jpg", i) for i in range(3)]
    real = mover.OpsLog._put if hasattr(mover.OpsLog, "_put") else None

    def put(self, number):
        if number:
            raise OSError(28, "No space left on device")
        real(self, number)
    monkeypatch.setattr(mover.OpsLog, "_put", put, raising=False)
    moved, errors = trash_files(photos, tmp_path / "out" / "trash")
    assert moved == 1 and len(errors) >= 2 and [p.exists() for p in photos] == [False, True, True]
    monkeypatch.undo()
    assert revert_operations(ops_log_path(tmp_path / "out")) == (1, 0) and photos[0].exists()


# ── #4009: no copy left, nothing moves ───────────────────────────────────────

@pytest.fixture
def pair(tmp_path):
    """A photo, its copy, and the group a scan made of them."""
    _copy(_photo(tmp_path / "in" / "a.jpg"), tmp_path / "in" / "b.jpg")
    _read, groups = _scan(tmp_path / "in", tmp_path / "out")
    group, = ticked_groups(groups, None)
    return group.originals[0].path, group.previews[0].path, group


def _edit(path: Path) -> None:
    _photo(path, 77)
    later = time.time() + 60
    os.utime(path, (later, later))


@pytest.mark.parametrize("what", [Path.unlink, _edit])
def test_the_last_copy_stays(tmp_path, pair, what):
    kept, copy, group = pair
    what(kept)
    problems: list = []
    assert move_groups([group], tmp_path / "out", problems=problems) == (0, 1)
    assert copy.exists() and copy.name in problems[0] and kept.name in problems[0]


def test_an_edited_duplicate_stays(tmp_path, pair):
    _kept, copy, group = pair
    _edit(copy)
    assert move_groups([group], tmp_path / "out") == (0, 1) and copy.exists()


def test_a_thumbnail_does_not_replace_the_photo(tmp_path):
    """Kept were the big photo and a small one; the big one is gone."""
    from types import SimpleNamespace
    from PIL import Image

    def rec(name, width):
        path = tmp_path / "in" / name
        path.parent.mkdir(exist_ok=True)
        Image.new("RGB", (width, width), "red").save(path)
        return SimpleNamespace(path=path, width=width, height=width,
                               file_size=path.stat().st_size, written=path.stat().st_mtime)
    big, small, copy, thumb = (rec(n, w) for n, w in (
        ("big.jpg", 400), ("small.jpg", 100), ("copy.jpg", 400), ("thumb.jpg", 90)))
    group = SimpleNamespace(originals=[big, small], previews=[copy, thumb], group_id="g1")
    big.path.unlink()
    small_one = thumb.path                  # the record follows the file
    assert move_groups([group], tmp_path / "out") == (1, 1)
    assert copy.path.exists() and not small_one.exists()
    # "Keep the oldest" may keep the smaller one on purpose.
    group = SimpleNamespace(originals=[small], previews=[copy], group_id="g1")
    assert move_groups([group], tmp_path / "out") == (1, 0)


def test_merge_does_not_take_a_small_copy_for_the_photo(tmp_path):
    from PIL import Image
    main, phone = tmp_path / "Main", tmp_path / "Phone"
    big = _photo(phone / "p.jpg")
    with Image.open(big) as im:
        im.resize((1600, 1200), Image.LANCZOS).save(big, quality=95)
        main.mkdir()
        im.save(main / "p.jpg", quality=95)
    twin = _copy(big, phone / "b" / "p.jpg")
    s = Settings()
    records, _problems = scan_folders(main, [phone], s)
    groups, _ = find_groups(records, s)
    run = MergeExecutor(build_merge_plan(
        records, groups, main, [phone], "destructive", False, "pixels"), None)
    run.apply()
    left = [p for p in (big, twin) if p.exists()]
    assert len(left) == 1                       # the other one is in Main now
    for p in main.glob("*.jpg"):
        with Image.open(p) as im:
            wide = im.width
        if wide == 1600:
            p.unlink()                          # and disappears
    run.trash_duplicates()
    assert left[0].exists()


def test_large_groups_do_not_look_at_every_file_for_each(tmp_path, monkeypatch):
    from types import SimpleNamespace
    (tmp_path / "in").mkdir()
    files = [tmp_path / "in" / f"{i}.jpg" for i in range(120)]
    for f in files:
        f.write_text("x")
    recs = [SimpleNamespace(path=f, file_size=1, written=0.0, width=9, height=9) for f in files]
    asked: list = []
    real = mover._unchanged
    monkeypatch.setattr(mover, "_unchanged", lambda *a: (asked.append(1), real(*a))[1],
                        raising=False)
    group = SimpleNamespace(originals=recs[:60], previews=recs[60:], group_id="g1")
    assert move_groups([group], tmp_path / "out") == (60, 0) and len(asked) == 120


def test_skip_file_change_check_can_still_move(tmp_path, _isolated_library):
    """The user said that dates do not count: only the size is compared."""
    from scan_pipeline import collect_folder_records
    src = tmp_path / "in"
    _copy(_photo(src / "a.jpg"), src / "b.jpg")
    collect_folder_records(src, set(), Settings())
    for name in ("a.jpg", "b.jpg"):
        os.utime(src / name, (1_700_000_000, 1_700_000_000))
    records = collect_folder_records(src, set(), Settings(), trust=True)
    groups, _ = find_groups(records, Settings())
    assert move_groups(ticked_groups(groups, None), tmp_path / "out") == (1, 0)


def test_an_untouched_pair_is_moved(tmp_path, pair):
    kept, copy, group = pair
    assert move_groups([group], tmp_path / "out") == (1, 0)
    assert kept.exists() and not copy.exists()


def test_the_review_leaves_the_last_copy(tmp_path, pair, monkeypatch):
    import report_viewer
    from types import SimpleNamespace
    from test_report_viewer import _get_root
    kept, copy, group = pair
    kept.unlink()
    monkeypatch.setattr(report_viewer.threading, "Thread",
                        lambda target, daemon=True: SimpleNamespace(start=target))
    told: list = []
    viewer = report_viewer.ReportViewer(
        _get_root(), [group], settings=Settings(), out_folder=str(tmp_path / "out"),
        on_apply_cb=told.append)
    try:
        viewer._on_apply()
        _get_root().update()
        assert copy.exists()
        assert not told                     # #4011: nothing moved, nothing to report
    finally:
        viewer.destroy()


def test_merge_leaves_the_last_copy(tmp_path):
    live = _photo(tmp_path / "Main" / "IMG_1.jpg")
    copy = _copy(live, tmp_path / "Phone" / "IMG_1.jpg")
    s = Settings()
    records, _problems = scan_folders(live.parent, [copy.parent], s)
    groups, _ = find_groups(records, s)
    run = MergeExecutor(build_merge_plan(
        records, groups, live.parent, [copy.parent], "destructive", False, "pixels"), None)
    run.apply()
    live.unlink()
    done = run.trash_duplicates()
    assert copy.exists() and done["trashed"] == 0 and done["errors"]


# ── #4009: a paused scan looks at the files again ────────────────────────────

def _resume(tmp_path, compare: bool, records: list, **kw) -> _WorkerStub:
    stub, out, src = _WorkerStub(), tmp_path / "out", tmp_path / "in"
    saved = [serialize_record(r) for r in records]
    parents = [0] * len(saved)              # "all of these are one group"
    settings = _settings(src, out)
    if compare:
        main_n = sum(1 for r in records if r.path.parent.name == "main")
        state = CustomScanState(phase="comparing", main_records=saved[:main_n],
                                check_records=saved[main_n:], compare_i=len(saved),
                                union_parent=parents)
        app_main.App._custom_worker(stub, ScanRequest.compare(
            main_folder=src / "main", check_folder=src / "check", out_folder=out,
            settings=settings, resume_state=state, **kw))
    else:
        settings.recursive = True
        app_main.App._worker(stub, ScanRequest.single(
            src=src, out_folder=out, settings=settings, resume_state=ScanState(
                phase="comparing", records=saved, compare_i=len(saved),
                union_parent=parents), **kw))
    assert stub.error_calls == []
    return stub


@pytest.mark.parametrize("compare", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_a_photo_changed_during_a_pause(tmp_path, compare, changed):
    a = _photo(tmp_path / "in" / "main" / "a.jpg")
    b = _copy(a, tmp_path / "in" / "check" / "b.jpg")
    (tmp_path / "in" / "check" / "broken.jpg").write_bytes(b"not a photo")
    records = [r for f in (a, b) for r in collect_images(f.parent, set(), Settings())]
    if changed:
        _edit(b)
    stub = _resume(tmp_path, compare, records)
    groups, broken = ((stub._custom_groups, stub._custom_broken) if compare
                      else (stub.scan_groups, stub._broken_files))
    assert len(groups) == (not changed)
    # #4011: unreadable files were forgotten, and the result said "clean".
    assert [Path(p).name for p in broken] == ["broken.jpg"]


@pytest.mark.parametrize("compare", [False, True])
def test_another_pause_while_the_files_are_looked_at(tmp_path, compare, monkeypatch):
    a = _photo(tmp_path / "in" / "main" / "a.jpg")
    b = _copy(a, tmp_path / "in" / "check" / "b.jpg")
    records = [r for f in (a, b) for r in collect_images(f.parent, set(), Settings())]
    real = app_main.collect_folder_records

    def pause(*args, pause_flag, **kw):
        pause_flag[0] = True
        return real(*args, pause_flag=pause_flag, **kw)[:0]
    monkeypatch.setattr(app_main, "collect_folder_records", pause)
    stub = _resume(tmp_path, compare, records)
    (_text, success, paused), = stub.done_calls
    assert paused and not success


# ── #4009: the Recycle Bin that is none ──────────────────────────────────────

def test_no_recycle_bin_means_the_trash_folder(tmp_path, monkeypatch):
    photo = _photo(tmp_path / "a.jpg")
    gone: list = []
    monkeypatch.setattr(mover, "os_trash_available", lambda: True)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: (gone.append(p), p.unlink()))
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _p: False, raising=False)
    went: list = []
    assert trash_files([photo], tmp_path / "out" / "trash", use_os_trash=True,
                       moved_out=went) == (1, [])
    assert not gone and went == [(photo, tmp_path / "out" / "trash" / "a.jpg")]
    assert revert_operations(ops_log_path(tmp_path / "out")) == (1, 0) and photo.exists()


def test_a_network_folder_has_no_recycle_bin(tmp_path):
    photo = _photo(tmp_path / "a.jpg")
    assert not mover.has_recycle_bin(_network_name(tmp_path) / photo.name)
    assert not mover.has_recycle_bin(tmp_path / "missing" / "b.jpg")


# ── #4009: a setting without a switch ────────────────────────────────────────

def test_an_old_file_cannot_make_the_scan_move_files(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"dry_run": False, "threshold": 2}), encoding="utf-8")
    assert load_settings(path).dry_run
    assert load_settings(path).dry_run      # and it was saved that way
