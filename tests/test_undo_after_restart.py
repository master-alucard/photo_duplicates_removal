"""Moved files can be brought back on every tab, also after a restart; and the
smaller points of the review of 1.4.4."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import media_formats
import mover
import scan_state
from library import FileRecord, Library
from media_formats import real_names, without_links
from mover import MovedFiles, merge_moves, ops_log_path, revert_operations, trash_files
from test_photo_safety import _copy, _photo
from test_report_viewer import _get_root
from test_revert_and_recycle_bin import app, no_wait, window            # noqa: F401
from test_scan_characterization import _isolated_library               # noqa: F401
from test_undo_and_result_state import (                                # noqa: F401
    _compare, _copies, _fails_for, _review, _scan, _threads, real_app, shots)


def _state(button) -> str:
    return str(button["state"])


def _restart(app) -> None:
    """Close the program and open it again."""
    mover._lists.clear()
    app.scan_groups, app._solo_originals, app._last_scan_info = [], [], {}
    app._custom_groups, app._custom_history_entry = [], None
    app._scan_selection_cache = app._custom_selection_cache = None
    app._moves, app._custom_moves = MovedFiles(), MovedFiles()
    app._custom_unread_videos, app._unread_videos = [], []
    app.settings.custom_out_folder = getattr(app, "_custom_last_scan_out", "")
    for button in (app.accept_btn, app.revert_all_btn, app._cr_accept_btn, app._cr_revert_btn):
        app_main._mat_disable(button)
    app._check_last_results()
    app._check_custom_last_results()


# ── Scan ─────────────────────────────────────────────────────────────────────

def test_revert_all_after_a_restart(real_app, shots):
    _scan(real_app, shots)
    real_app._accept_and_move()
    assert _copies(shots) == 1
    _restart(real_app)
    assert len(real_app.scan_groups) == 2 and real_app._last_scan_info["applied"]
    assert _state(real_app.revert_all_btn) == "normal"
    assert _state(real_app.accept_btn) == "disabled"        # nothing is left to move
    real_app._revert_all()
    assert _copies(shots) == 3
    assert _state(real_app.revert_all_btn) == "disabled"
    _restart(real_app)                                      # and that is remembered too
    assert _state(real_app.revert_all_btn) == "disabled"
    assert _state(real_app.accept_btn) == "normal"
    real_app._accept_and_move()
    assert _copies(shots) == 1


def test_a_half_finished_move_after_a_restart(real_app, shots, monkeypatch):
    _scan(real_app, shots)
    free = _fails_for(monkeypatch, real_app.scan_groups[0].previews[0].path.name)
    real_app._accept_and_move()
    free.append(1)
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == _state(real_app.accept_btn) == "normal"
    real_app._accept_and_move()                             # only the rest
    assert _copies(shots) == 1 and len(list((shots / "out" / "trash").iterdir())) == 2
    real_app._revert_all()
    assert _copies(shots) == 3


def test_files_that_came_back_meanwhile_are_not_listed(real_app, shots):
    """With "Revert Last Run" of the Organize tab, for example."""
    _scan(real_app, shots)
    real_app._accept_and_move()
    assert revert_operations(ops_log_path(shots / "out")) == (2, 0)
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "disabled"
    assert _state(real_app.accept_btn) == "normal"


def test_a_move_that_stops_half_way_is_remembered(real_app, shots, monkeypatch):
    """The results said that nothing was moved."""
    _scan(real_app, shots)
    real = app_main.move_groups

    def stops(groups, out, **kw):
        real(groups[:1], out, **kw)
        raise OSError("the drive is gone")
    monkeypatch.setattr(app_main, "move_groups", stops)
    real_app._accept_and_move()
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "normal"
    real_app._revert_all()
    assert _copies(shots) == 3


def test_results_of_an_older_version_still_load(real_app, shots):
    import json
    _scan(real_app, shots)
    saved = scan_state.results_path(shots / "out")
    data = json.loads(saved.read_text(encoding="utf-8"))
    del data["id"], data["unread_videos"]
    saved.write_text(json.dumps(data), encoding="utf-8")
    _restart(real_app)
    assert _state(real_app.accept_btn) == "normal"


def test_the_recycle_bin_after_a_restart(tmp_path):
    went, back = tmp_path / "went.jpg", _photo(tmp_path / "back.jpg")
    moves, file = MovedFiles(), tmp_path / "scan_moved.json"
    moves.keep_in(file, "1")
    moves.add([(went, None), (back, None)], tmp_path)
    mover._lists.clear()
    assert not MovedFiles.kept_in(file, "2").everything()   # of another scan
    again = MovedFiles.kept_in(file, "1")
    assert list(again.everything()) == [went] and again.in_bin() == 1


# ── the list belongs to its files ───────────────────────────────────────────

def _same_names(shots) -> Path:
    """The copy in Check gets the name of one that the Scan moves."""
    there = shots / "Check" / "0 copy.jpg"
    os.rename(shots / "Check" / "again.jpg", there)
    return there


@pytest.mark.parametrize("restart", [False, True])
def test_a_trash_name_used_again(real_app, shots, restart):
    """The trash was emptied, then Compare Scan moved a file to the same name.
    Revert All on the Scan tab brought that one back."""
    check = _same_names(shots)
    _scan(real_app, shots)
    real_app._accept_and_move()
    for p in (shots / "out" / "trash").glob("*.jpg"):
        p.unlink()
    _compare(real_app, shots)
    real_app._custom_accept_and_move()
    if restart:
        _restart(real_app)
    real_app._revert_all()
    assert not check.exists() and not (shots / "Main" / "copies" / "0 copy.jpg").exists()
    assert not any("Check" in str(r.path) for g in real_app.scan_groups for r in g.previews)
    real_app._custom_revert_all()
    assert check.exists()


def test_a_trash_name_used_again_after_revert_last_run(real_app, shots):
    check = _same_names(shots)
    _scan(real_app, shots)
    real_app._accept_and_move()
    revert_operations(ops_log_path(shots / "out"))
    _compare(real_app, shots)
    real_app._custom_accept_and_move()
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "disabled"
    assert not check.exists() and _state(real_app._cr_revert_btn) == "normal"


def test_an_older_entry_for_the_same_place_is_not_used(tmp_path):
    """The later file cannot go back, so the earlier entry must not take it."""
    first, second = _photo(tmp_path / "1" / "a.jpg", 1), _photo(tmp_path / "2" / "a.jpg", 2)
    trash = tmp_path / "out" / "trash"
    trash_files([first], trash)
    (trash / "a.jpg").unlink()
    trash_files([second], trash)
    assert revert_operations(ops_log_path(tmp_path / "out"), paths=[first]) == (0, 1)
    assert not first.exists() and (trash / "a.jpg").exists()


def test_new_scan_during_a_move(real_app, shots, monkeypatch):
    _scan(real_app, shots)
    _compare(real_app, shots)
    real = app_main.move_groups

    def clicked(*a, **k):
        try:
            return real(*a, **k)
        finally:
            real_app._new_scan_prompt()
            real_app._new_custom_scan()
    monkeypatch.setattr(app_main, "move_groups", clicked)
    real_app._accept_and_move()
    assert _state(real_app.revert_all_btn) == "disabled"        # nothing on screen
    assert _copies(shots) == 1 and not real_app.scan_groups
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "normal"
    real_app._custom_accept_and_move()
    _restart(real_app)
    assert _state(real_app._cr_revert_btn) == "normal"
    real_app._revert_all()
    real_app._custom_revert_all()
    assert _copies(shots) == 3


def test_the_results_open_in_another_program(real_app, shots):
    _scan(real_app, shots)
    with open(shots / "out" / "scan_results.json", "rb"):
        real_app._accept_and_move()
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "normal"


def test_the_list_open_in_another_program_for_a_moment(tmp_path):
    """A virus scanner, for example."""
    import threading
    file, moves = tmp_path / "scan_moved.json", MovedFiles()
    moves.add([(tmp_path / "a.jpg", None)], tmp_path)
    moves.keep_in(file, "1")
    held = open(file, "rb")
    threading.Timer(0.3, held.close).start()
    moves.add([(tmp_path / "b.jpg", None)], tmp_path)
    mover._lists.clear()
    assert len(MovedFiles.kept_in(file, "1").everything()) == 2


@pytest.mark.parametrize("to_bin", [False, True])
def test_closed_in_the_middle_of_a_move(real_app, shots, monkeypatch, to_bin):
    """The list was only written after the last file."""
    class Closed(BaseException):
        pass

    def closes(self, went, folder):
        raise Closed
    _scan(real_app, shots)
    monkeypatch.setattr(real_app.settings, "use_os_trash", to_bin)
    monkeypatch.setattr(mover, "os_trash_available", lambda: to_bin)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _p: True)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: os.unlink(p))
    with monkeypatch.context() as m:
        m.setattr(MovedFiles, "add", closes)
        with pytest.raises(Closed):
            real_app._accept_and_move()
    assert _copies(shots) == 1
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "normal"
    assert len(real_app._moves.everything()) == 2
    if to_bin:
        assert real_app._moves.in_bin() == 2
    else:
        real_app._revert_all()
        assert _copies(shots) == 3


def test_files_reverted_elsewhere_can_be_moved_again(real_app, shots):
    _scan(real_app, shots)
    real_app._accept_and_move()
    revert_operations(ops_log_path(shots / "out"))
    _restart(real_app)
    assert all(r.path.exists() for g in real_app.scan_groups for r in g.previews)
    real_app._accept_and_move()
    assert _copies(shots) == 1, real_app.notes


def test_a_file_that_came_back_under_another_name(real_app, shots):
    _scan(real_app, shots)
    real_app._accept_and_move()
    old = [r for r in real_app._moves.in_trash()][0]
    _photo(old, 91)                                 # a new photo has the name
    real_app._revert_all()
    _restart(real_app)
    assert all(r.path.exists() and r.path != old
               for g in real_app.scan_groups for r in g.previews)
    real_app._accept_and_move()
    assert old.exists()


def test_a_second_click_on_revert_all(real_app, shots, monkeypatch):
    """The list was empty by then, and the whole log was reverted."""
    _scan(real_app, shots)
    _compare(real_app, shots)
    real_app._accept_and_move()
    real_app._custom_accept_and_move()
    real, seen = app_main.generate_report, []

    def report(*a, **k):
        if not seen:
            seen.append(_state(real_app.revert_all_btn))
            real_app._revert_all()
        return real(*a, **k)
    monkeypatch.setattr(app_main, "generate_report", report)
    real_app._revert_all()
    assert seen == ["disabled"] and not (shots / "Check" / "again.jpg").exists()


def test_another_folder_and_a_restart(real_app, shots, monkeypatch):
    """"Change Folder" in the review changes the output folder of the tab."""
    import report_viewer
    _threads(monkeypatch, report_viewer, lambda work: work())
    for name in ("last_results_folder", "custom_last_results_folder"):
        monkeypatch.setattr(real_app.settings, name, "")
    _scan(real_app, shots)
    (shots / "out2").mkdir()
    viewer = _review(real_app, shots)
    try:
        viewer._settings = real_app.settings
        monkeypatch.setattr(type(real_app.settings), "save", lambda *_a: None, raising=False)
        monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **_k: str(shots / "out2"))
        viewer._on_change_folder()
        viewer._on_apply()
        _get_root().update()
    finally:
        viewer.destroy()
    assert real_app.settings.out_folder == str(shots / "out2") and _copies(shots) == 1
    _restart(real_app)
    assert _state(real_app.revert_all_btn) == "normal"
    real_app._revert_all()
    assert _copies(shots) == 3


def test_a_changed_split_after_a_restart(real_app, shots, monkeypatch):
    """The user kept the copy instead; the scan's results do not say so."""
    import report_viewer
    _threads(monkeypatch, report_viewer, lambda work: work())
    _scan(real_app, shots)
    viewer = _review(real_app, shots)
    try:
        viewer._snapshot_pristine_split()
        group = real_app.scan_groups[0]
        group.originals, group.previews = group.previews[:1], group.originals[:1]
        kept, moved = group.originals[0].path, group.previews[0].path
        viewer._on_apply()
        _get_root().update()
    finally:
        viewer.destroy()
    assert kept.exists() and not moved.exists()
    _restart(real_app)
    group = real_app.scan_groups[0]
    assert [r.path for r in group.originals] == [kept]
    assert [r.path for r in group.previews] == [moved]


def test_a_newer_scan_keeps_its_list(tmp_path):
    """A move for the older result ends after the new scan was saved."""
    file, old, new = tmp_path / "scan_moved.json", MovedFiles(), MovedFiles()
    old.keep_in(file, "1")
    new.keep_in(file, "2")
    new.add([(tmp_path / "b.jpg", None)], tmp_path)
    old.add([(tmp_path / "a.jpg", None)], tmp_path)
    mover._lists.clear()
    assert list(MovedFiles.kept_in(file, "2").everything()) == [tmp_path / "b.jpg"]


# ── Compare Scan ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("restart", [False, True])
def test_revert_all_in_compare_scan(real_app, shots, restart):
    _compare(real_app, shots)
    assert _state(real_app._cr_revert_btn) == "disabled"
    real_app._custom_accept_and_move()
    assert not (shots / "Check" / "again.jpg").exists()
    if restart:
        _restart(real_app)
        assert _state(real_app._cr_accept_btn) == "disabled"
    assert _state(real_app._cr_revert_btn) == "normal"
    real_app._custom_revert_all()
    assert (shots / "Check" / "again.jpg").exists(), real_app.notes
    assert _state(real_app._cr_revert_btn) == "disabled"
    assert _state(real_app._cr_accept_btn) == "normal"
    assert not real_app._scan_history[-1]["applied"]
    assert "no files were moved" in Path(real_app._custom_report_path).read_text(encoding="utf-8")
    real_app._custom_accept_and_move()
    assert not (shots / "Check" / "again.jpg").exists()


# ── Merge ────────────────────────────────────────────────────────────────────

@pytest.fixture
def merged(real_app, tmp_path, monkeypatch):
    """merge(mode) merges Phone, with one copy and one new photo, into Main."""
    from test_photo_safety import _merge
    main, phone = tmp_path / "Main", tmp_path / "Phone"
    _copy(_photo(main / "a.jpg", 1), phone / "a.jpg")
    _photo(phone / "new.jpg", 60)
    monkeypatch.setattr(real_app, "_merge_plan", None)
    monkeypatch.setattr(real_app, "_merging", False)
    monkeypatch.setattr(app_main.messagebox, "showinfo",
                        lambda title, text, **_k: real_app.notes.append((title, text)))
    real_app._merge_main_var.set(str(main))

    def merge(mode="destructive"):
        _merge(main, phone, mode=mode)
        return main, phone
    return merge


def test_revert_merge(real_app, merged):
    main, phone = merged()
    assert not list(phone.glob("*.jpg"))
    real_app._merge_revert()                # nothing but the folder is known
    assert sorted(p.name for p in phone.glob("*.jpg")) == ["a.jpg", "new.jpg"], real_app.notes
    assert [p.name for p in main.glob("*.jpg")] == ["a.jpg"]
    assert not real_app._merging and "new Merge Scan" in real_app._merge_phase_label.get()
    assert _state(real_app._merge_scan_btn) == "normal"
    real_app._merge_revert()
    assert real_app.notes[-1][0] == "Nothing to Revert"


def test_revert_a_merge_that_copied(real_app, merged):
    main, phone = merged("nondestructive")
    real_app._merge_revert()                # its duplicate was in the trash
    assert (phone / "a.jpg").exists() and (main / "new.jpg").exists()
    real_app._merge_revert()
    title, text = real_app.notes[-1]
    assert title == "Nothing to Revert" and "originals were never moved" in text
    assert (main / "new.jpg").exists() and (phone / "new.jpg").exists()


def test_revert_merge_leaves_other_moves_alone(real_app, merged, tmp_path):
    main, _phone = merged()
    other = _photo(tmp_path / "x.jpg", 99)
    trash_files([other], main / "trash")    # goes into the same log
    assert len(merge_moves(main)[1]) == 2
    real_app._merge_revert()
    assert not other.exists()


def test_revert_merge_after_other_work_in_the_main_folder(real_app, merged, tmp_path):
    """Organize and scans put the undo log of the merge aside."""
    main, phone = merged()
    mover.start_new_run(main)
    trash_files([_photo(tmp_path / "x.jpg", 99)], main / "trash")
    real_app._merge_revert()
    assert (phone / "new.jpg").exists() and (phone / "a.jpg").exists(), real_app.notes


def test_revert_merge_says_when_a_photo_was_replaced(real_app, merged, tmp_path, monkeypatch):
    """Another photo, or the same one saved by an editor: only the user knows."""
    main, phone = merged()
    shutil.move(main / "new.jpg", tmp_path / "sorted.jpg")
    other = _photo(main / "new.jpg", 77)
    st = os.stat(other)
    # Windows gives a file made at once under the same name the old creation time.
    real = mover._identity
    monkeypatch.setattr(mover, "_identity", lambda p: (
        [st.st_size + 1, st.st_mtime + 9, 5.0] if p == other else real(p)))
    asked: list = []
    monkeypatch.setattr(app_main.messagebox, "askyesno",
                        lambda _title, text, **_k: asked.append(text) or True)
    real_app._merge_revert()
    assert "1 file was edited or replaced since" in asked[0]
    assert (phone / "a.jpg").exists() and (phone / "new.jpg").exists()


def test_an_edited_photo_goes_back(tmp_path):
    photo = _photo(tmp_path / "in" / "a.jpg")
    trash_files([photo], tmp_path / "out" / "trash")
    with open(tmp_path / "out" / "trash" / "a.jpg", "ab") as f:
        f.write(b"more")
    assert revert_operations(ops_log_path(tmp_path / "out")) == (1, 0)


def test_a_photo_saved_by_an_editor_goes_back(tmp_path):
    """Many editors write a new file and swap the two, so nothing is the same."""
    photo = _photo(tmp_path / "in" / "a.jpg")
    trash_files([photo], tmp_path / "out" / "trash")
    there, log = tmp_path / "out" / "trash" / "a.jpg", ops_log_path(tmp_path / "out")
    assert mover.replaced_since(log) == 0
    time.sleep(0.05)
    new = there.with_name("~a.tmp")
    new.write_bytes(there.read_bytes() + b"edited")
    os.replace(new, there)
    assert mover.replaced_since(log) == mover.replaced_since(log, [there]) == 1
    assert mover.replaced_since(log, [photo.with_name("b.jpg")]) == 0
    assert revert_operations(log) == (1, 0) and photo.read_bytes().endswith(b"edited")


def test_a_place_used_twice_in_one_log(tmp_path):
    a, b, c, d = (tmp_path / n for n in "abcd")
    a.write_bytes(b"1")
    d.write_bytes(b"22")
    log = mover.OpsLog(tmp_path)
    for src, dest in ((a, b), (b, c), (d, b)):
        log.run({"type": "x", "from": str(src), "to": str(dest)},
                lambda s=src, t=dest: mover._transfer(s, t))
    log.save()
    assert revert_operations(ops_log_path(tmp_path)) == (3, 0)
    assert a.read_bytes() == b"1" and d.read_bytes() == b"22"


# ── the second look at the undo list ─────────────────────────────────────────

@pytest.mark.parametrize("applied", [True, False])
def test_rejected_groups_stay_rejected_after_a_restart(real_app, shots, monkeypatch, applied):
    """Move Duplicates offered exactly what the user had unticked."""
    import report_viewer
    _threads(monkeypatch, report_viewer, lambda work: work())
    _scan(real_app, shots)
    viewer = _review(real_app, shots)
    rejected = real_app.scan_groups[0].previews[0].path
    try:
        for n in range(2):
            viewer._ensure_group_vars(n)
        viewer._group_vars[0].set(False)
        viewer._on_group_toggle(0)
        if applied:
            viewer._on_apply()
            _get_root().update()
        viewer.keep_choices()
    finally:
        viewer.destroy()
    _restart(real_app)
    assert _state(real_app.accept_btn) == ("disabled" if applied else "normal")
    real_app._accept_and_move()
    assert rejected.exists()
    viewer = app_main.ReportViewer(             # and the review shows it that way
        _get_root(), real_app.scan_groups, settings=real_app.settings,
        out_folder=str(shots / "out"), moves=real_app._moves,
        selection_cache=real_app._scan_selection_cache)
    try:
        viewer._ensure_group_vars(0)
        assert viewer._group_vars[0].get() is False
    finally:
        viewer.destroy()


def test_a_ticked_unsure_group_can_be_moved_after_a_restart(real_app, shots, monkeypatch):
    _scan(real_app, shots)
    real = scan_state.load_results

    def unsure(out):
        result = real(out)
        for group in result["groups"]:
            group.is_ambiguous = True
        return result
    monkeypatch.setattr(scan_state, "load_results", unsure)
    _restart(real_app)
    assert _state(real_app.accept_btn) == "disabled"
    real_app._moves.keep_review({"groups": {0: True}, "images": {"(0, 'prev', 0)": True}})
    _restart(real_app)
    assert _state(real_app.accept_btn) == "normal"


def _closed_during_a_move(app, shots, monkeypatch):
    class Closed(BaseException):
        pass

    def closes(*_a):
        raise Closed
    _scan(app, shots)
    with monkeypatch.context() as m:
        m.setattr(MovedFiles, "add", closes)
        with pytest.raises(Closed):
            app._accept_and_move()
    assert _copies(shots) == 1


@pytest.mark.parametrize("missing", ["photos", "trash"])
def test_a_drive_that_is_missing_at_the_next_start(real_app, shots, monkeypatch, missing):
    """The drive dropped out during the move, which is why it stopped."""
    _closed_during_a_move(real_app, shots, monkeypatch)
    part = "Main" if missing == "photos" else "out"
    file = shots / "out" / "scan_moved.json"
    data, real = json.loads(file.read_text(encoding="utf-8")), mover._safe_exists

    class Drive(type(Path())):              # each folder is a drive of its own
        @property
        def anchor(self):
            return "drive " + ("out" if "out" in self.parts else "Main")

        def glob(self, pattern):
            return Path(str(self)).glob(pattern)
    with monkeypatch.context() as m:
        m.setattr(mover, "Path", Drive)
        m.setattr(mover, "_safe_exists", lambda p: (
            str(p) != "drive " + part if str(p).startswith("drive ")
            else part not in Path(p).parts and real(p)))
        moves = MovedFiles()
        moves._file, moves._scan = Path(file), data["scan"]
        mover._lists[mover._norm(file)] = moves
        moves._load(data)
    assert not moves.everything()
    assert json.loads(file.read_text(encoding="utf-8"))["under_way"]
    _restart(real_app)                      # connected again
    assert _state(real_app.revert_all_btn) == "normal"
    real_app._revert_all()
    assert _copies(shots) == 3


def test_a_log_in_use_at_the_next_start(real_app, shots, monkeypatch, no_wait):
    _closed_during_a_move(real_app, shots, monkeypatch)
    real = Path.read_text
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(
            PermissionError(13, "in use")) if self.name == "operations_log.json"
            else real(self, *a, **k))
        _restart(real_app)
    _restart(real_app)
    real_app._revert_all()
    assert _copies(shots) == 3


def test_a_list_in_use_is_not_overwritten(tmp_path, monkeypatch, no_wait):
    file = tmp_path / "scan_moved.json"
    first = MovedFiles()
    first.keep_in(file, "1")
    first.add([(tmp_path / "a.jpg", None)], tmp_path)
    first.keep_review({"groups": {0: False}})
    mover._lists.clear()
    real, busy = Path.read_text, [True]
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(
        PermissionError(13, "in use")) if busy and self.name == file.name else real(self, *a, **k))
    second = MovedFiles.kept_in(file, "1")
    second.add([(tmp_path / "b.jpg", None)], tmp_path)      # still in use
    busy.clear()
    second.add([(tmp_path / "c.jpg", None)], tmp_path)
    mover._lists.clear()
    third = MovedFiles.kept_in(file, "1")
    assert sorted(p.name for p in third.everything()) == ["a.jpg", "b.jpg", "c.jpg"]
    assert third.review == {"groups": {0: False}}


def test_a_split_that_was_reset_stays_reset_in_night_mode(real_app, shots):
    _scan(real_app, shots)
    keep = real_app.scan_groups[0].originals[0].path
    viewer = _review(real_app, shots)
    viewer._invert_groups()
    cache = viewer.keep_choices()                           # "Back"
    viewer.destroy()
    assert real_app.scan_groups[0].originals[0].path != keep
    viewer = app_main.ReportViewer(
        _get_root(), real_app.scan_groups, settings=real_app.settings,
        out_folder=str(shots / "out"), moves=real_app._moves, selection_cache=cache)
    viewer._reset_scan_split()
    host, real_app._results_viewer_host = real_app._results_viewer_host, SimpleNamespace(
        winfo_children=lambda: [viewer])
    try:
        real_app._keep_review_choices()
    finally:
        real_app._results_viewer_host = host
        viewer.destroy()
    real_app._check_last_results()                          # the window is built again
    assert real_app.scan_groups[0].originals[0].path == keep


def test_revert_last_run_updates_the_results_on_screen(real_app, shots, monkeypatch):
    """Revert All failed for every file, and nothing could be moved again."""
    monkeypatch.setattr(app_main.messagebox, "showinfo", lambda *_a, **_k: None)
    _scan(real_app, shots)
    real_app._accept_and_move()
    assert _state(real_app.revert_all_btn) == "normal"
    real_app.date_org_in_place_var.set(True)
    real_app.date_org_src_var.set(str(shots / "out"))
    real_app._revert_date_org_run()
    assert _copies(shots) == 3
    assert _state(real_app.revert_all_btn) == "disabled"
    assert not real_app._last_scan_info["applied"]
    real_app._accept_and_move()
    assert _copies(shots) == 1


def test_results_without_an_id_are_told_apart(real_app, shots):
    _scan(real_app, shots)
    path = scan_state.results_path(shots / "out")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["id"]
    ids = []
    for n in range(2):
        path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(path, ns=(n * 10**9, n * 10**9))
        ids.append(scan_state.load_results(shots / "out")["id"])
    assert all(ids) and ids[0] != ids[1]


def test_a_merge_revert_that_misses_a_file(real_app, merged):
    main, phone = merged()
    (main / "new.jpg").unlink()
    real_app._merge_plan = SimpleNamespace(main_folder=main, applied=True)
    real_app._merge_revert()
    assert (phone / "a.jpg").exists() and real_app._merge_plan is None
    assert "Not Everything" in real_app.notes[-1][0]


# ── write-protected files, videos, links, the library ────────────────────────

@pytest.fixture
def other_drive(monkeypatch):
    def rename(*_a, **_k):
        raise OSError(18, "another drive")
    monkeypatch.setattr(shutil.os, "rename", rename)


def test_a_write_protected_photo_goes_to_another_drive(tmp_path, other_drive):
    photo = _photo(tmp_path / "in" / "a.jpg")
    data = photo.read_bytes()
    os.chmod(photo, stat.S_IREAD)
    out = tmp_path / "out"
    assert trash_files([photo], out / "trash") == (1, [])
    assert not photo.exists()
    assert revert_operations(ops_log_path(out)) == (1, 0)
    assert photo.read_bytes() == data and not os.stat(photo).st_mode & stat.S_IWRITE
    os.chmod(photo, stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="an open file can be deleted there")
def test_write_protected_and_in_use(tmp_path, other_drive):
    photo = _photo(tmp_path / "in" / "a.jpg")
    os.chmod(photo, stat.S_IREAD)
    with open(photo, "rb"):
        moved, errors = trash_files([photo], tmp_path / "out" / "trash")
    assert moved == 0 and errors and photo.exists()
    assert not os.stat(photo).st_mode & stat.S_IWRITE       # as it was
    assert not list((tmp_path / "out" / "trash").glob("*.jpg"))
    os.chmod(photo, stat.S_IWRITE)


def test_half_a_copy_never_costs_the_photo(tmp_path, monkeypatch):
    photo = _photo(tmp_path / "in" / "a.jpg")
    data = photo.read_bytes()

    def half(_src, dest):
        Path(dest).write_bytes(data[:10])
        raise PermissionError(13, "denied")
    monkeypatch.setattr(mover.shutil, "move", half)
    os.chmod(photo, stat.S_IREAD)
    try:
        assert trash_files([photo], tmp_path / "out" / "trash")[0] == 0
        assert photo.read_bytes() == data
    finally:
        os.chmod(photo, stat.S_IWRITE)


@pytest.fixture
def review(monkeypatch):
    """Stands in for the review; the list gets what it was opened with."""
    opened: list = []
    monkeypatch.setattr(app_main.messagebox, "showinfo", lambda *_a, **_k: None)
    monkeypatch.setattr(app_main, "ReportViewer", type("Review", (), {
        "__init__": lambda self, *a, **k: opened.append(k), "pack": lambda self, **_k: None}))
    return opened


@pytest.mark.parametrize("compare", [False, True])
def test_a_revert_in_the_review_is_remembered(real_app, shots, review, compare):
    (_compare if compare else _scan)(real_app, shots)
    if compare:
        real_app._custom_accept_and_move()
        real_app._custom_open_inapp_report()
    else:
        real_app._accept_and_move()
        real_app._open_inapp_report()
    button = real_app._cr_revert_btn if compare else real_app.revert_all_btn
    review[-1]["moves"].revert()
    review[-1]["on_close_cb"]()
    _restart(real_app)
    assert _state(button) == "disabled"
    assert not (real_app._custom_moves if compare else real_app._moves).everything()


@pytest.mark.parametrize("compare", [False, True])
def test_unreadable_videos_in_the_review_after_a_restart(real_app, shots, review, compare):
    (_compare if compare else _scan)(real_app, shots)
    out, video = shots / "out", shots / "Main" / "x.mp4"
    if compare:
        scan_state.save_custom_results([], [], 1, 1, out, unread_videos=[video])
    else:
        scan_state.save_results(real_app.scan_groups, [], [], 4, out, unread_videos=[video])
    _restart(real_app)
    (real_app._custom_open_inapp_report if compare else real_app._open_inapp_report)()
    assert review[-1]["broken_files"] == [video], real_app.notes


def test_unreadable_videos_are_named(tmp_path, monkeypatch):
    import video_scan
    from config import Settings
    from scan_pipeline import find_video_groups
    monkeypatch.setattr(video_scan, "ffmpeg_works", lambda: True)
    for i in range(5):
        (tmp_path / f"clip{i}.mp4").write_bytes(b"no video %d" % i)
    found = find_video_groups([tmp_path], set(), Settings())
    assert sorted(p.name for p in found.unread) == [f"clip{i}.mp4" for i in range(5)]
    assert "5 videos could not be read" in found.note and "clip0.mp4" in found.note
    assert found.note.endswith("and 2 more")


def test_links_are_followed_and_other_files_are_not_asked(tmp_path):
    photo = _photo(tmp_path / "a" / "photo.jpg")
    link = tmp_path / "b" / "link.jpg"
    link.parent.mkdir()
    try:
        link.symlink_to(photo)
    except OSError:
        pytest.skip("links need a right that this account does not have")
    assert real_names([link.with_name("LINK.JPG")])[0].endswith("photo.jpg") or os.name != "nt"
    paths = [photo, link]
    assert without_links(paths, real_names(paths))[0] == [photo]


def test_paths_are_looked_up_by_folder(tmp_path, monkeypatch):
    paths = [tmp_path / "a" / f"{i}.jpg" for i in range(50)]
    (tmp_path / "a").mkdir()
    asked = []
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve",
                        lambda self, *a, **k: asked.append(self) or real(self, *a, **k))
    assert real_names(paths) == [str(p) for p in paths] and len(asked) == 1
    # A folder that cannot be listed: every file is asked, as before.
    monkeypatch.setattr(media_formats.os, "scandir",
                        lambda _f: (_ for _ in ()).throw(PermissionError()))
    assert real_names(paths) == [str(p) for p in paths] and len(asked) == 52


def test_the_library_is_written_once_per_folder(tmp_path, monkeypatch):
    phone, main = tmp_path / "Phone", tmp_path / "Main"
    phone.mkdir(), main.mkdir()
    lib = Library(tmp_path / "lib")
    names = [str(phone / f"{i}.jpg") for i in range(20)]
    blank = {n: FileRecord(path=n, mtime=1, size=2, phash="", dhash="", width=1, height=1,
                           brightness=0.0, histogram="") for n in names}
    lib.save_cache(str(phone), blank)
    writes = []
    real = lib.save_cache
    monkeypatch.setattr(lib, "save_cache", lambda f, c: writes.append(f) or real(f, c))
    lib.follow([(n, str(main / Path(n).name), i == 0) for i, n in enumerate(names)])
    assert sorted(writes) == sorted([str(main), str(phone)])
    assert list(lib.load_cache(str(phone))) == names[:1]        # that one was copied
    assert len(lib.load_cache(str(main))) == 20
    entry = lib.load_cache(str(phone))[names[0]]
    assert entry.path == names[0]                               # and has its own entry
    # Not cached: what the library knows about an earlier file there is wrong.
    lib.follow([(str(phone / "other.jpg"), str(main / "0.jpg"), False)])
    assert len(lib.load_cache(str(main))) == 19


# ── what the window does with it ─────────────────────────────────────────────

@pytest.mark.parametrize("moved_by_the_scan", [False, True])
def test_the_review_really_moves_and_only_once(real_app, shots, monkeypatch, moved_by_the_scan):
    """Whatever the dry-run setting says, and not again what the scan has moved."""
    import report_viewer
    _threads(monkeypatch, report_viewer, lambda work: work())
    real_app.settings.dry_run = True
    _scan(real_app, shots, dry_run=not moved_by_the_scan)
    assert _copies(shots) == (1 if moved_by_the_scan else 3)
    viewer = _review(real_app, shots)
    try:
        viewer._on_apply()
        _get_root().update()
    finally:
        viewer.destroy()
    assert _copies(shots) == 1
    assert len(list((shots / "out" / "trash").glob("*.jpg"))) == 2


def test_compare_scan_counts_a_file_once(real_app, shots):
    """The Check folder is inside the Main folder."""
    from scan_request import ScanRequest
    from test_scan_characterization import _settings
    real_app._custom_stop_flag[0] = real_app._custom_pause_flag[0] = False
    main, check, out = shots / "Main", shots / "Main" / "copies", shots / "out"
    real_app._custom_worker(ScanRequest.compare(
        main, check, out, _settings(main, out, recursive=True)))
    paths = [r.path for g in real_app._custom_groups for r in [*g.originals, *g.previews]]
    assert len(paths) == len(set(paths)) == 4, real_app.notes


# ── what is on the screen ────────────────────────────────────────────────────

def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def test_the_other_half_of_a_switch_has_an_outline(app):
    for mode in ("quick", "advanced"):
        app._mode_var.set(mode)
        halves = [w for w in _walk(app._scan_mode_card) if isinstance(w, tk.Radiobutton)]
        assert len(halves) == 2
        bg = {w["value"]: str(w.master["bg"]) for w in halves}
        assert bg.pop(mode) == app_main._BTN_PRIMARY
        assert list(bg.values()) == [app_main._M_HINT5]


def test_series_detection_is_explained():
    from info_texts import INFO_TEXTS
    assert "disable_series" in INFO_TEXTS


def test_scroll_to_shows_the_section(window):
    outer, body = app_main._scrollable_frame(window.root)
    try:
        for i in range(30):
            tk.Frame(body, height=80, width=50).pack()
        inside = tk.Frame(body)
        inside.pack()
        section = tk.Frame(inside, height=80, width=50)
        section.pack()
        for i in range(30):
            tk.Frame(body, height=80, width=50).pack()
        canvas = body.master
        window.root.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))
        app_main._scroll_to(section)
        assert abs(canvas.canvasy(0) - (inside.winfo_y() - 8)) < 12
    finally:
        outer.destroy()
