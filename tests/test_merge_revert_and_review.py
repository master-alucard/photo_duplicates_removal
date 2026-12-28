"""Merge and its review: undo over several merges, missing drives and files,
what the user has unticked, and folders the user calls "trash"."""
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import library
import main as app_main
import merger
import mover
import report_viewer
from config import Settings
from test_merge_tab import _names, _state, _stop_after, _view, tab                # noqa: F401
from test_photo_safety import _copy, _photo
from test_report_viewer import _get_root
from test_revert_and_recycle_bin import app, window                               # noqa: F401
from test_scan_characterization import _isolated_library                          # noqa: F401
from test_undo_and_result_state import _real_thread, _threads


def _tree(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*.jpg"))


def _apply_in_review(viewer):
    """Move Duplicates of the review; returns (moved, kept, errors)."""
    got = []
    viewer._show_results_panel = lambda *a, **k: got.append(a)
    viewer._on_apply()
    _get_root().update()
    return got[0]


# ── Revert Merge ─────────────────────────────────────────────────────────────

def test_a_merge_done_in_two_parts_can_be_reverted_completely(tab, monkeypatch):
    before = _tree(tab.phone)
    tab._start_merge_scan()
    with monkeypatch.context() as m:
        _stop_after(m, tab, 2)
        tab._merge_apply()
    tab._start_merge_scan()
    tab._merge_apply()
    tab._merge_revert()
    assert "Click Revert Merge again for the 2 files of the merge before" \
        in tab._merge_phase_label.get()
    tab.asked.clear()
    tab._merge_revert()
    assert "2 files of an earlier merge" in str(tab.asked)
    assert _tree(tab.phone) == before


def test_a_scan_between_apply_and_trash_hides_nothing_from_revert(tab):
    before = _tree(tab.phone)
    tab._start_merge_scan()
    tab._merge_apply()
    mover.start_new_run(tab.main)
    tab._merge_trash()
    tab._merge_revert()
    tab._merge_revert()
    assert _tree(tab.phone) == before


def test_a_copy_merge_does_not_hide_the_merge_before(tab, tmp_path):
    before = _tree(tab.phone)
    tab._start_merge_scan()
    tab._merge_apply()
    _photo(tmp_path / "Cam" / "c.jpg", 77)
    tab._merge_source_folders[:] = [str(tmp_path / "Cam")]
    tab._merge_mode_var.set("nondestructive")
    tab._start_merge_scan()
    tab._merge_apply()
    tab.asked.clear()
    tab._merge_revert()
    assert "earlier merge" in str(tab.asked) and "1 copied file will stay" in str(tab.asked)
    assert _tree(tab.phone) == before


def test_files_of_the_last_merge_that_are_gone_do_not_block_the_one_before(tab, tmp_path):
    before = _tree(tab.phone)
    tab._start_merge_scan()
    tab._merge_apply()
    _photo(tmp_path / "Cam" / "c.jpg", 77)
    tab._merge_source_folders[:] = [str(tmp_path / "Cam")]
    tab._start_merge_scan()
    tab._merge_apply()
    (tab.main / "c.jpg").unlink()
    tab._merge_revert()
    assert _tree(tab.phone) == before


def _organize(folder, out=None, fmt="%Y", **more):
    return mover.organize_by_date_standalone(
        folder, out, in_place=out is None, operation=more.pop("op", "move"), date_format=fmt,
        use_exif=False, use_filename=False, use_mtime=True, unknown_folder="u",
        conflict_policy="rename", recursive=True, include_raw=False, move_sidecars=True,
        dry_run=False, **more)


def test_a_file_that_cannot_go_back_does_not_block_the_merge_before(tab, tmp_path):
    before = _tree(tab.phone)
    tab._start_merge_scan()
    tab._merge_apply()
    stick = tmp_path / "Usb"
    _photo(stick / "c.jpg", 77)
    tab._merge_source_folders[:] = [str(stick)]
    tab._start_merge_scan()
    tab._merge_apply()
    stick.rmdir()
    stick.write_bytes(b"")              # its folder cannot be made
    tab._merge_revert()
    assert "of the merge before" in tab._merge_phase_label.get()
    assert (tab.main / "c.jpg").exists()
    tab._merge_revert()
    assert _tree(tab.phone) == before
    tab.asked.clear()
    tab._merge_revert()                 # now the one that is stuck again
    assert "1 file of the last merge" in str(tab.asked)


def test_a_copied_photo_with_the_same_name_stays(tab, tmp_path):
    tab._start_merge_scan()
    tab._merge_apply()
    _organize(tab.main)
    other = _photo(tmp_path / "Cam" / "new0.jpg", 78).read_bytes()
    tab._merge_source_folders[:] = [str(tmp_path / "Cam")]
    tab._merge_mode_var.set("nondestructive")
    tab._start_merge_scan()
    tab._merge_apply()
    tab.notes.clear()
    tab._merge_revert()
    assert (tab.main / "new0.jpg").read_bytes() == other
    assert not any(p.read_bytes() == other for p in tab.phone.rglob("*.jpg"))
    assert "Revert that run first" in str(tab.notes)


def test_photos_never_change_places_over_several_runs(tab, tmp_path):
    mine = _photo(tab.phone / "2026" / "IMG_1.jpg", 60).read_bytes()
    before = _tree(tab.phone)
    tab._merge_subfolder_var.set(True)
    try:
        tab._start_merge_scan()
        tab._merge_apply()
    finally:
        tab._merge_subfolder_var.set(False)
    _organize(tab.main, fmt="%Y-%m")
    place = tab.main / "2026" / "IMG_1.jpg"
    other = _photo(tmp_path / "Cam" / "IMG_1.jpg", 61).read_bytes()
    _organize(tmp_path / "Cam", tab.main, fmt="2026")
    assert place.read_bytes() == other
    tab._merge_revert()
    tab.date_org_in_place_var.set(False)
    tab.date_org_out_var.set(str(tab.main))
    for _ in range(3):
        tab._revert_date_org_run()
    assert (tmp_path / "Cam" / "IMG_1.jpg").read_bytes() == other
    tab._merge_revert()
    assert (tab.phone / "2026" / "IMG_1.jpg").read_bytes() == mine
    assert _tree(tab.phone) == before


def test_a_file_that_is_back_does_not_belong_to_a_later_run(tmp_path):
    """The later run's own file is gone, and its place is free again."""
    first, second = tmp_path / "A", tmp_path / "B"
    mine = _photo(first / "2026" / "p.jpg", 5).read_bytes()
    _organize(first, fmt="%Y-%m")
    _photo(second / "p.jpg", 6)
    _organize(second, first, fmt="2026")
    (first / "2026" / "p.jpg").unlink()
    left = mover.organize_moves(first)
    assert left.earlier
    mover.revert_operations(left.log, paths=left.places)
    assert (first / "2026" / "p.jpg").read_bytes() == mine
    assert mover.organize_moves(first).places == []


def _merge(tab, source):
    tab._merge_source_folders[:] = [str(source)]
    tab._start_merge_scan()
    tab._merge_apply()


def _revert_last_run(tab):
    tab.date_org_in_place_var.set(True)
    tab.date_org_src_var.set(str(tab.main))
    tab._revert_date_org_run()


def _in_use(monkeypatch, name):
    real = mover.shutil.move

    def move(a, *rest, **more):
        if Path(a).name == name:
            raise PermissionError(13, "in use")
        return real(a, *rest, **more)
    monkeypatch.setattr(mover.shutil, "move", move)


@pytest.mark.parametrize("old_log", [False, True])
def test_photos_put_back_by_hand_can_be_reverted(tab, old_log):
    """Up to version 1.4.4 the undo log does not know the size of a file."""
    before = _tree(tab.phone)
    _merge(tab, tab.phone)
    if old_log:
        log = mover.OpsLog(tab.main, append=True)
        for op in log.operations:
            op.pop("is", None)
        log.save()
    _organize(tab.main)
    for p in list(tab.main.glob("2*/*.jpg")):
        p.rename(tab.main / p.name)
    tab._merge_revert()
    assert _tree(tab.phone) == before


def test_a_photo_restored_from_the_recycle_bin_can_be_reverted(tab, monkeypatch, tmp_path):
    before = _tree(tab.phone)
    _merge(tab, tab.phone)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _p: True)
    monkeypatch.setattr(mover, "os_trash_available", lambda: True)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: Path(p).rename(tmp_path / "bin.jpg"))
    mover.trash_files([tab.main / "new0.jpg"], tab.main / "trash", use_os_trash=True)
    (tmp_path / "bin.jpg").rename(tab.main / "new0.jpg")
    tab._merge_revert()
    assert _tree(tab.phone) == before


def test_a_photo_in_use_is_tried_again_before_older_runs_need_its_place(
        tab, monkeypatch, tmp_path):
    (tab.main / "a.jpg").rename(tab.main / "IMG.jpg")
    mine = (tab.main / "IMG.jpg").read_bytes()
    _organize(tab.main, fmt="%Y")
    other = _photo(tmp_path / "Cam" / "IMG.jpg", 61).read_bytes()
    _merge(tab, tmp_path / "Cam")
    _organize(tab.main, fmt="%Y-%m")
    with monkeypatch.context() as m:
        _in_use(m, "IMG.jpg")
        _revert_last_run(tab)
    for _ in range(2):
        _revert_last_run(tab)
        tab._merge_revert()
    _revert_last_run(tab)
    assert (tmp_path / "Cam" / "IMG.jpg").read_bytes() == other
    assert (tab.main / "IMG.jpg").read_bytes() == mine


def test_a_photo_that_came_back_under_another_name_is_found(tab, tmp_path):
    """Cameras use the same names again: the old place is taken by then."""
    before = _tree(tab.phone)
    _merge(tab, tab.phone)
    _organize(tab.main)
    other = _photo(tmp_path / "Cam" / "new0.jpg", 62).read_bytes()
    _organize(tmp_path / "Cam", tab.main, fmt=".", op="copy")
    assert (tab.main / "new0.jpg").read_bytes() == other
    _revert_last_run(tab)               # the copy stays, the run before goes back
    assert (tab.main / "new0_1.jpg").exists()
    tab._merge_revert()
    assert _tree(tab.phone) == before
    assert (tab.main / "new0.jpg").read_bytes() == other


def test_the_users_own_photo_stays_when_the_merged_one_was_edited(tab):
    _merge(tab, tab.phone)
    with open(tab.main / "new0.jpg", "ab") as f:
        f.write(b"rotated")
    edited = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    _revert_last_run(tab)
    tab._merge_revert()
    assert (tab.main / "new0.jpg").read_bytes() == own
    assert (tab.phone / "new0.jpg").read_bytes() == edited


def test_a_photo_put_back_by_hand_and_edited_stays_and_is_named(tab):
    """Nothing tells it from a photo of the user's own with that name."""
    _merge(tab, tab.phone)
    _organize(tab.main)
    next(tab.main.glob("2*/new0.jpg")).rename(tab.main / "new0.jpg")
    with open(tab.main / "new0.jpg", "ab") as f:
        f.write(b"rotated")
    left = mover.merge_moves(tab.main)
    assert (left.places, left.elsewhere) == ([], 3)       # two are still sorted
    tab._merge_revert()
    assert (tab.main / "new0.jpg").read_bytes().endswith(b"rotated")


def _revert_everything(tab):
    for _ in range(4):
        _revert_last_run(tab)
        tab._merge_revert()


def test_the_users_own_photo_stays_after_two_organize_runs(tab):
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    _organize(tab.main, fmt="%Y-%m")
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    tab._merge_revert()                             # out of turn
    assert (tab.main / "new0.jpg").read_bytes() == own
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged
    assert (tab.main / "new0.jpg").read_bytes() == own


def test_a_photo_sorted_after_the_merged_one_is_not_taken_for_it(tab):
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    first = _photo(tab.main / "new0.jpg", 95).read_bytes()
    _organize(tab.main)
    second = _photo(tab.main / "new0.jpg", 96).read_bytes()
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged
    main = [p.read_bytes() for p in tab.main.rglob("*.jpg")]
    assert first in main and second in main


def test_the_users_own_photo_stays_when_the_merged_one_was_deleted(tab):
    _merge(tab, tab.phone)
    _organize(tab.main)
    next(tab.main.glob("2*/new0.jpg")).unlink()
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    tab._merge_revert()
    assert (tab.main / "new0.jpg").read_bytes() == own


def test_a_photo_in_use_does_not_mix_up_two_others(tab, monkeypatch):
    """Sorted in place: 2023/x goes to 2025, then 2024/x takes its name."""
    a, b = (_photo(tab.main / year / "x.jpg", n) for year, n in (("2023", 60), ("2024", 61)))
    first, second = a.read_bytes(), b.read_bytes()
    os.utime(a, (1_750_000_000,) * 2)
    os.utime(b, (1_686_000_000,) * 2)
    _organize(tab.main)
    assert (tab.main / "2023" / "x.jpg").read_bytes() == second
    real = mover.shutil.move

    def move(source, *rest, **more):
        if Path(source).read_bytes() == second:
            raise PermissionError(13, "in use")
        return real(source, *rest, **more)
    with monkeypatch.context() as m:
        m.setattr(mover.shutil, "move", move)
        _revert_last_run(tab)
    _revert_everything(tab)
    assert (tab.main / "2024" / "x.jpg").read_bytes() == second
    assert first in [p.read_bytes() for p in (tab.main / "2023").glob("x*.jpg")]


def test_edits_follow_their_photo_through_two_reverts(tab):
    (tab.phone / "new0.xmp").write_bytes(b"edits")
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    _photo(tab.main / "new0.jpg", 95)
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged
    assert (tab.phone / "new0.xmp").read_bytes() == b"edits"


def _own_photo_stays_and_all_goes_home(tab, merged):
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    tab._merge_revert()                             # out of turn
    assert (tab.main / "new0.jpg").read_bytes() == own
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged
    assert (tab.main / "new0.jpg").read_bytes() == own


def test_a_change_of_the_time_zone_does_not_mix_up_the_runs(tab, monkeypatch):
    """The names of older undo lists have the local time."""
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    real = mover.datetime

    class West(real):
        @classmethod
        def fromtimestamp(cls, t, tz=None):
            return real.fromtimestamp(t - 7 * 3600, tz)
    monkeypatch.setattr(mover, "datetime", West)
    _organize(tab.main, fmt="%Y-%m")
    _organize(tab.main, fmt="%Y/%m")
    _own_photo_stays_and_all_goes_home(tab, merged)


def test_a_clock_that_was_fast_does_not_mix_up_the_runs(tab, monkeypatch):
    fast = [0]
    clock = SimpleNamespace(sleep=time.sleep, monotonic=time.monotonic,
                            time=lambda: time.time() + fast[0])
    monkeypatch.setattr(mover, "time", clock)
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    fast[0] = 86400
    _organize(tab.main)
    _revert_last_run(tab)
    fast[0] = 0
    _organize(tab.main, fmt="%Y-%m")
    _own_photo_stays_and_all_goes_home(tab, merged)


def test_a_photo_put_back_by_hand_and_sorted_again_goes_home(tab):
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    next(tab.main.glob("2*/new0.jpg")).rename(tab.main / "new0.jpg")
    _organize(tab.main)
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged


def test_changed_edits_go_with_the_photo_that_was_put_back(tab):
    (tab.phone / "new0.xmp").write_bytes(b"edits")
    _merge(tab, tab.phone)
    _organize(tab.main)
    for name in ("new0.jpg", "new0.xmp"):
        next(tab.main.glob(f"2*/{name}")).rename(tab.main / name)
    (tab.main / "new0.xmp").write_bytes(b"more edits")
    tab._merge_revert()
    assert (tab.phone / "new0.jpg").exists()
    assert (tab.phone / "new0.xmp").read_bytes() == b"more edits"


def test_the_users_own_photo_stays_when_the_merged_one_is_in_the_recycle_bin(tab, monkeypatch):
    _merge(tab, tab.phone)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _p: True)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: Path(p).unlink())
    mover.start_new_run(tab.main)
    mover.trash_files([tab.main / "new0.jpg"], tab.main / "trash", use_os_trash=True)
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    tab._merge_revert()
    assert (tab.main / "new0.jpg").read_bytes() == own


def test_a_revert_that_was_cut_off_is_known(tab, monkeypatch):
    """Killed after the merged photo was back in Main under another name."""
    class Killed(BaseException):
        pass
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _organize(tab.main)
    own = _photo(tab.main / "new0.jpg", 95).read_bytes()
    left = mover.organize_moves(tab.main)
    real = mover._transfer

    def transfer(source, dest, *rest, **more):
        if not Path(source).exists() or merged not in [
                p.read_bytes() for p in tab.main.glob("2*/*.jpg")]:
            raise Killed
        return real(source, dest, *rest, **more)
    with monkeypatch.context() as m:
        m.setattr(mover, "_transfer", transfer)
        try:
            mover.revert_operations(left.log, paths=left.places)
        except Killed:
            pass
    _revert_everything(tab)
    assert (tab.phone / "new0.jpg").read_bytes() == merged
    assert (tab.main / "new0.jpg").read_bytes() == own


def test_edits_wait_with_their_photo(tab):
    """A later run has taken another photo from the old place: until that one
    is back, neither the photo nor its edit file goes."""
    (tab.phone / "new0.xmp").write_bytes(b"edits")
    _merge(tab, tab.phone)
    _photo(tab.phone / "new0.jpg", 95)
    _organize(tab.phone, tab.main)
    names = {p.name for p in mover.merge_moves(tab.main).places}
    assert not names & {"new0.jpg", "new0.xmp"}


def test_two_photos_for_one_old_name_keep_their_edits(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    log = mover.OpsLog(tmp_path)
    for folder in ("a", "b"):
        for suffix, kind in ((".jpg", "organize"), (".xmp", "organize_sidecar")):
            old = tmp_path / f"x{suffix}"
            if folder == "b" and suffix == ".xmp":
                old.write_bytes(b"edits of b")
            elif suffix == ".jpg":
                old.write_bytes(folder.encode())
            else:
                continue
            new = tmp_path / folder / old.name
            log.run({"type": kind, "from": str(old), "to": str(new)},
                    lambda old=old, new=new: old.rename(new))
    (tmp_path / "x.jpg").write_bytes(b"own")
    (tmp_path / "x.xmp").write_bytes(b"own edits")
    (tmp_path / "x_1.jpg").write_bytes(b"own too")
    log.save()
    assert mover.revert_operations(log.path) == (3, 0)
    assert (tmp_path / "x_2.jpg").read_bytes() == b"b"
    assert (tmp_path / "x_2.xmp").read_bytes() == b"edits of b"
    assert (tmp_path / "x_3.jpg").read_bytes() == b"a"


def test_an_older_scan_does_not_block_a_merge(tab):
    """The camera has used the name again, and a scan trashed that photo."""
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    for name, number in (("new0.jpg", 90), ("other.jpg", 91)):
        mover.start_new_run(tab.main)
        mover.trash_files([_photo(tab.phone / name, number)], tab.main / "trash")
    tab._merge_revert()
    assert (tab.phone / "new0.jpg").read_bytes() == merged


@pytest.mark.parametrize("suffix", [".xmp", ".AAE"])
def test_edits_keep_the_name_of_their_photo(tab, suffix):
    (tab.phone / f"new0{suffix}").write_bytes(b"edits")
    _merge(tab, tab.phone)
    merged = (tab.main / "new0.jpg").read_bytes()
    _photo(tab.phone / "new0.jpg", 90)              # another photo by now
    tab._merge_revert()
    assert (tab.phone / "new0_1.jpg").read_bytes() == merged
    assert (tab.phone / f"new0_1{suffix}").read_bytes() == b"edits"
    assert not (tab.phone / f"new0{suffix}").exists()


def test_a_new_merge_forgets_what_could_not_be_reverted_before(tab, monkeypatch, tmp_path):
    _merge(tab, tab.phone)
    _photo(tmp_path / "One" / "c.jpg", 70)
    _merge(tab, tmp_path / "One")
    with monkeypatch.context() as m:
        _in_use(m, "c.jpg")
        tab._merge_revert()
    (tab.main / "c.jpg").rename(tmp_path / "One" / "c.jpg")
    _photo(tmp_path / "Two" / "c.jpg", 71)
    _merge(tab, tmp_path / "Two")
    tab._merge_revert()
    assert (tmp_path / "Two" / "c.jpg").exists() and (tab.main / "new0.jpg").exists()


def test_an_older_merge_without_files_is_not_offered(tab, tmp_path):
    _merge(tab, tab.phone)
    _photo(tmp_path / "One" / "c.jpg", 70)
    _merge(tab, tmp_path / "One")
    for p in tab.main.glob("new*.jpg"):
        p.unlink()
    tab._merge_revert()
    assert "again" not in tab._merge_phase_label.get().replace("merge again", "")


# ── a drive or a file is missing ─────────────────────────────────────────────

def test_the_review_ends_when_the_drive_of_the_duplicates_is_gone(tab, monkeypatch):
    tab._start_merge_scan()
    viewer = _view(tab)
    phone = str(tab.phone).lower()
    monkeypatch.setattr(merger.MergeExecutor, "_drive_ok",
                        staticmethod(lambda p: not str(p).lower().startswith(phone)))
    got = []
    worker = _real_thread(target=lambda: got.append(viewer._trash_cb(
        [p for p, _ in tab._merge_plan.duplicates()], [])), daemon=True)
    worker.start()
    worker.join(5)
    try:
        assert not worker.is_alive()
        assert not mover.undo_log_in_use(tab.main)
        assert got[0][0] == 0 and "drive is not connected" in got[0][1][0]
    finally:
        monkeypatch.setattr(merger.MergeExecutor, "_drive_ok", staticmethod(lambda _p: True))
        worker.join(3)


def test_a_missing_duplicate_is_reported_by_the_review(tab):
    tab._start_merge_scan()
    viewer = _view(tab)
    (tab.phone / "a copy.jpg").unlink()
    moved, kept, errors = _apply_in_review(viewer)[:3]
    assert (moved, kept) == (0, 0) and "a copy.jpg" in errors[0]


def test_a_missing_duplicate_is_reported_by_the_tab(tab):
    tab._start_merge_scan()
    tab._merge_apply()
    (tab.phone / "a copy.jpg").unlink()
    tab.notes.clear()
    tab._merge_trash()
    assert "a copy.jpg" in str(tab.notes)


def test_another_photo_under_the_name_of_a_duplicate_stays(tab):
    tab._start_merge_scan()
    tab._merge_apply()
    _photo(tab.phone / "a copy.jpg", 123)
    tab.notes.clear()
    tab._merge_trash()
    assert (tab.phone / "a copy.jpg").exists()
    assert "changed after the scan" in str(tab.notes)


def test_duplicates_can_go_before_the_main_folder_exists(tab, tmp_path):
    tab._merge_main_var.set(str(tmp_path / "NewMain"))
    _copy(tab.phone / "new0.jpg", tab.phone / "new0 copy.jpg")
    tab._start_merge_scan()
    moved, _kept, errors = _apply_in_review(_view(tab))[:3]
    assert moved == 1 and not errors


# ── what the user has decided in the review ──────────────────────────────────

def test_unticked_groups_stay_and_are_named(tab):
    tab._start_merge_scan()
    viewer = _view(tab)
    viewer._ensure_group_vars(0)
    viewer._group_vars[0].set(False)
    viewer._on_close_cb()
    viewer = _view(tab)
    viewer._ensure_group_vars(0)
    assert viewer._group_vars[0].get() is False
    viewer._on_close_cb()
    tab._merge_apply()
    assert tab._merge_duplicates_left() == ([], 1)
    assert _state(tab._merge_trash_btn) == "disabled"
    tab._merge_trash()
    assert (tab.phone / "a copy.jpg").exists()


def test_not_a_duplicate_stays_while_the_others_go(tab):
    _copy(tab.phone / "new0.jpg", tab.phone / "new0 copy.jpg")
    tab._start_merge_scan()
    viewer = _view(tab)
    index = next(i for i, g in enumerate(viewer._groups)
                 if g.previews[0].path.name == "a copy.jpg")
    viewer._ensure_group_vars(index)
    viewer._image_vars[index, "prev", 0].set(False)
    viewer._remember_not_duplicates(index)
    viewer._on_close_cb()
    tab._merge_apply()
    tab.asked.clear()
    tab._merge_trash()
    assert "1 file that you kept in the report stays" in str(tab.asked)
    assert "1 file that you kept in the report" in tab._merge_phase_label.get()
    assert (tab.phone / "a copy.jpg").exists()
    assert len(_tree(tab.phone / "trash")) == 1


def test_a_keep_rule_of_the_review_survives_the_merge(tab):
    """Apply gives the files other places, and the kept splits know paths."""
    _copy(tab.phone / "new0.jpg", tab.phone / "new0 copy.jpg")
    tab._start_merge_scan()
    viewer = _view(tab)
    for i in range(len(viewer._groups)):
        viewer._ensure_group_vars(i)
    viewer._snapshot_pristine_split()
    for g in viewer._groups:
        g.originals, g.previews = list(g.previews), list(g.originals)
    viewer._on_close_cb()
    assert tab._merge_selection_cache["splits"]
    tab._merge_apply()
    splits = tab._merge_selection_cache["splits"]
    paths = {p for sides in splits.values() for side in sides for p in side}
    assert paths and all(Path(p).exists() for p in paths)
    assert _view(tab)._pristine_split


def test_a_new_scan_closes_the_step_after_the_last_merge(tab):
    tab._start_merge_scan()
    tab._merge_apply()
    _photo(tab.phone / "n9.jpg", 91)
    tab._start_merge_scan()
    _view(tab)._on_close_cb()
    assert _state(tab._merge_trash_btn) == "disabled"


# ── folders ──────────────────────────────────────────────────────────────────

def test_the_users_own_trash_folder_is_still_scanned(tab):
    _photo(tab.phone / "trash" / "mine.jpg", 88)
    tab._start_merge_scan()
    _apply_in_review(_view(tab))
    assert _tree(tab.phone / "trash") == ["mine.jpg"]
    assert _tree(tab.phone / "trash_1") == ["a copy.jpg"]
    tab._start_merge_scan()
    names = [r.path.name for r in tab._merge_all_records]
    assert "mine.jpg" in names and "a copy.jpg" not in names


def test_the_users_own_trash_folder_stays_theirs_when_it_is_emptied(tab):
    _copy(tab.main / "a.jpg", tab.phone / "trash" / "a mine.jpg")
    tab._merge_mode_var.set("nondestructive")
    tab._start_merge_scan()
    _apply_in_review(_view(tab))
    assert _tree(tab.phone / "trash") == []
    assert _tree(tab.phone / "trash_1") == ["a copy.jpg", "a mine.jpg"]
    tab._merge_revert()
    assert _tree(tab.phone / "trash") == ["a mine.jpg"]
    tab._start_merge_scan()
    assert "a mine.jpg" in [r.path.name for r in tab._merge_all_records]


def test_the_same_trash_folder_is_used_again(tab):
    tab._start_merge_scan()
    _apply_in_review(_view(tab))
    _copy(tab.main / "a.jpg", tab.phone / "a again.jpg")
    tab._start_merge_scan()
    _apply_in_review(_view(tab))
    assert _tree(tab.phone / "trash") == ["a again.jpg", "a copy.jpg"]
    assert not (tab.phone / "trash_1").exists()


def test_subfolders_that_were_not_opened_are_named(tab):
    _photo(tab.phone / "sub" / "deep.jpg", 71)
    tab._merge_recursive_var.set(False)
    try:
        tab._start_merge_scan()
        tab._merge_apply()
        assert "1 subfolder" in tab._merge_phase_label.get()
        assert any(str(tab.phone / "sub") in text for _title, text in tab.notes)
    finally:
        tab._merge_recursive_var.set(True)


def test_a_subfolder_that_is_a_source_itself_is_not_left_behind(tab):
    _photo(tab.phone / "in" / "deep.jpg", 71)
    tab._merge_source_folders[:] = [str(tab.phone), str(tab.phone / "in")]
    tab._merge_recursive_var.set(False)
    try:
        tab._start_merge_scan()
        assert not tab._merge_left
    finally:
        tab._merge_recursive_var.set(True)


def test_updating_a_folder_that_is_not_there_keeps_its_hashes(tmp_path):
    for i in range(3):
        _photo(tmp_path / "d" / f"{i}.jpg", i)
    (tmp_path / "lib").mkdir()
    lib = library.Library(tmp_path / "lib")
    library.update_folder(lib, tmp_path / "d", Settings())
    (tmp_path / "d").rename(tmp_path / "off")
    with pytest.raises(FileNotFoundError):
        library.update_folder(lib, tmp_path / "d", Settings())
    assert len(lib.load_cache(str(tmp_path / "d"))) == 3
