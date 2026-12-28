"""Merge and its review: undo over several merges, missing drives and files,
what the user has unticked, and folders the user calls "trash"."""
import sys
import threading
import time
from pathlib import Path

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
