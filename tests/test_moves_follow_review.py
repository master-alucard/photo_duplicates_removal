"""tests/test_moves_follow_review.py -- only what the user ticked is moved.

Accept & Move looked at the scan result alone, so it moved files that had been
un-ticked in the review, and after a keep rule in a Compare Scan even files of
the main folder.
"""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import mover
import report_viewer as rv
from config import Settings
from scan_pipeline import compare_roles, reclassify_compare_groups
from test_report_viewer import _get_root, _make_group


@pytest.fixture(scope="module")
def root():
    return _get_root()


@pytest.fixture
def shots(tmp_path):
    """Four groups on disk, the last two unsure."""
    groups = [_make_group(1, 1, i) for i in range(4)]
    for i, g in enumerate(groups):
        for r, name in ((g.originals[0], f"g{i}_a.jpg"), (g.previews[0], f"g{i}_b.jpg")):
            r.path = tmp_path / "src" / name
            r.path.parent.mkdir(exist_ok=True)
            r.path.write_text(name)
            r.file_size = len(name)
        g.is_ambiguous = i > 1
    return groups


@pytest.fixture
def viewer(root, shots, tmp_path, monkeypatch):
    for name in ("askyesno", "askokcancel"):
        monkeypatch.setattr(rv.messagebox, name, lambda *a, **k: True)
    class Now:
        """A thread that runs at once: tkinter takes calls from other threads
        only while its main loop runs, and there is none here."""
        def __init__(self, target, args=(), kwargs=None, **_):
            self.run = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self.run()
    monkeypatch.setattr(rv, "threading", SimpleNamespace(
        Thread=Now, Semaphore=threading.Semaphore))
    made = []

    def make(**kw):
        v = rv.ReportViewer(root, shots, settings=Settings(), on_close_cb=lambda: None,
                            out_folder=str(tmp_path / "out"), **kw)
        made.append(v)
        return v
    yield make
    for v in made:
        v.destroy()


def _until(root, done, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        root.update()
        if done():
            return
        time.sleep(0.01)
    raise AssertionError("nothing happened")


def _move(root, v, expect: int):
    before = len(v._trashed_paths)
    v._on_apply()
    _until(root, lambda: len(v._trashed_paths) >= before + expect)


def _names(groups):
    return [r.path.name for g in groups for r in g.previews]


class TestTickedGroups:
    def test_never_reviewed(self, shots):
        assert _names(rv.ticked_groups(shots, None)) == ["g0_b.jpg", "g1_b.jpg"]

    def test_ticks_of_the_review(self, viewer, shots):
        v = viewer()
        for i in range(4):
            v._ensure_group_vars(i)
        v._group_vars[0].set(False)
        v._on_group_toggle(0)
        v._group_vars[2].set(True)
        v._on_group_toggle(2)
        chosen = rv.ticked_groups(shots, v.export_selection_cache())
        assert _names(chosen) == ["g1_b.jpg", "g2_b.jpg"]
        assert not any(g.is_ambiguous for g in chosen)      # or move_groups skips them
        assert shots[2].is_ambiguous                        # the result itself is untouched

    def test_moved_files_are_left_out_but_a_missing_drive_is_not(self, shots):
        shots[0].previews[0].path.unlink()
        shots[1].previews[0].path = Path(r"Q:/gone/b.jpg")
        assert _names(rv.ticked_groups(shots, None)) == ["b.jpg"]

    def test_keep_rule_survives_groups_loaded_again(self, viewer, shots):
        """Night Mode reads the results from disk, in the order of the scan."""
        import copy
        fresh = [copy.copy(g) for g in shots]
        v = viewer()
        v._invert_groups()
        v._ensure_group_vars(0)
        v._group_vars[0].set(False)
        v._on_group_toggle(0)
        cache = v.export_selection_cache()
        assert _names(rv.ticked_groups(fresh, cache)) == ["g1_a.jpg"]
        again = rv.ReportViewer(v.master, fresh, settings=Settings(), selection_cache=cache)
        again._reset_scan_split()
        assert fresh[1].previews[0].path.name == "g1_b.jpg"
        again.destroy()


class TestMainFolderIsNeverTrashed:
    @pytest.fixture
    def compare(self, shots, tmp_path):
        main, check = tmp_path / "main", tmp_path / "check"
        for g in shots:
            g.is_ambiguous = False
            for r, folder in ((g.originals[0], main), (g.previews[0], check)):
                folder.mkdir(exist_ok=True)
                r.path = r.path.rename(folder / r.path.name)
            g.previews[0].mtime = g.originals[0].mtime + 100
        roles = compare_roles(main, check)
        return lambda p: roles(p)[0]

    @pytest.mark.parametrize("change", [
        lambda v: v._invert_groups(), lambda v: v._apply_keep_rule("newest")])
    def test_rules_leave_it_on_the_keep_side(self, viewer, shots, compare, change):
        v = viewer(protected=compare)
        change(v)
        assert _names(shots) == [f"g{i}_b.jpg" for i in range(4)]

    def test_rules_still_choose_between_check_files(self, viewer, shots, compare):
        extra = _make_group(1, 1, 9).previews[0]
        extra.path = shots[0].previews[0].path.with_name("newer.jpg")
        extra.mtime = shots[0].previews[0].mtime + 100
        shots[0].originals.append(extra)
        v = viewer(protected=compare)
        v._apply_keep_rule("newest")
        assert _names(shots[:1]) == ["g0_b.jpg"]

    def test_refused_again_just_before_the_move(self, shots, compare):
        for g in shots:
            g.originals, g.previews = g.previews, g.originals
        assert rv.ticked_groups(shots, None, compare) == []

    def test_nested_folders(self, tmp_path):
        main, check = tmp_path / "Photos", tmp_path / "Photos" / "2024"
        assert compare_roles(main, check)(check / "a.jpg") == (False, True)
        assert compare_roles(check, main)(check / "a.jpg") == (True, False)


class TestSelectAll:
    def test_unsure_groups_need_a_second_click(self, viewer):
        v = viewer()
        v._select_all()
        assert [v._group_vars[i].get() for i in range(4)] == [True, True, False, False]
        assert not v._image_vars[(2, "prev", 0)].get()
        assert "2 unsure" in v._status_lbl.cget("text")
        v._select_all()
        assert all(v._group_vars[i].get() for i in range(4))

    def test_a_tick_in_between_starts_over(self, viewer):
        v = viewer()
        v._select_all()
        v._on_group_toggle(0)
        v._select_all()
        assert not v._group_vars[2].get()


class TestButtonsAndRevert:
    def test_unsure_groups_can_be_moved_after_the_first_round(self, root, viewer, shots):
        v = viewer()
        _move(root, v, 2)
        assert v._apply_btn.winfo_manager() and v._revert_frame.winfo_manager()
        for i in (2, 3):
            v._group_vars[i].set(True)
            v._on_group_toggle(i)
        _move(root, v, 2)
        assert not v._apply_btn.winfo_manager()
        v._on_revert_all()
        _until(root, lambda: not v._trashed_paths)
        assert all(r.path.exists() for g in shots for r in g.previews)
        assert v._apply_btn.winfo_manager() and not v._revert_frame.winfo_manager()

    def test_move_button_is_placed_before_the_numbers(self, root, viewer):
        v = viewer()
        _move(root, v, 2)
        v._on_revert_all()
        _until(root, lambda: not v._trashed_paths)
        slaves = v._header_frame.pack_slaves()
        assert slaves.index(v._apply_btn) < slaves.index(v._header_info)

    def test_revert_selected(self, root, viewer, shots):
        v = viewer()
        _move(root, v, 2)
        v._restore_review()
        v._group_vars[1].set(False)
        v._on_group_toggle(1)
        v._on_revert_selected()
        _until(root, lambda: len(v._trashed_paths) == 1)
        assert shots[0].previews[0].path.exists()
        assert not shots[1].previews[0].path.exists()

    def test_a_file_that_did_not_come_back_keeps_its_mark(self, root, viewer, shots, tmp_path):
        v = viewer()
        _move(root, v, 2)
        (tmp_path / "out" / "trash" / "g0_b.jpg").unlink()
        v._on_revert_all()
        _until(root, lambda: len(v._trashed_paths) == 1)
        assert v._trashed_paths == {shots[0].previews[0].path}

    def test_files_moved_by_the_scan_are_shown_where_they_are_again(
            self, root, viewer, shots, tmp_path):
        old = shots[0].previews[0].path
        moves = mover.MovedFiles()
        with moves.moving([old], tmp_path / "out") as went:
            mover.move_groups(shots, tmp_path / "out", moved_out=went)
        v = viewer(ops_log_path=mover.ops_log_path(tmp_path / "out"), moves=moves)
        assert shots[0].previews[0].path != old
        v._on_revert_all()
        _until(root, lambda: shots[0].previews[0].path == old)


class TestAcceptAndMove:
    """The button on the results page, with the ticks of a closed review."""

    @pytest.fixture
    def press(self, shots, tmp_path, monkeypatch):
        import main
        from unittest.mock import MagicMock
        asked, moved = [], []
        monkeypatch.setattr(main.messagebox, "askyesno",
                            lambda _title, text, **_k: asked.append(text) or True)
        monkeypatch.setattr(main.messagebox, "showinfo", lambda *a, **k: None)
        monkeypatch.setattr(main.error_handler, "show_info", lambda *a, **k: None)
        monkeypatch.setattr(main, "generate_report", lambda *a, **k: None)
        monkeypatch.setattr(main, "_mat_disable", lambda *_a: None)
        monkeypatch.setattr(main.threading, "Thread", lambda target, **_k: SimpleNamespace(
            start=target))
        monkeypatch.setattr(main, "move_groups", lambda groups, *_a, **_k: (
            moved.extend(_names(groups)), (len(moved), 0))[1])

        def run(cache, compare=None):
            app = MagicMock()
            app._last_scan_out_folder = app._custom_last_scan_out = str(tmp_path)
            app.scan_groups = app._custom_groups = shots
            app._scan_selection_cache = app._custom_selection_cache = cache
            if compare:
                app._custom_scan_folders = compare
                app._is_main_folder_file = lambda: main.App._is_main_folder_file(app)
                main.App._custom_accept_and_move(app)
            else:
                main.App._accept_and_move(app)
            return moved, asked
        return run

    def test_unticked_group_stays(self, viewer, press):
        v = viewer()
        v._ensure_group_vars(0)
        v._group_vars[0].set(False)
        v._on_group_toggle(0)
        moved, asked = press(v.export_selection_cache())
        assert moved == ["g1_b.jpg"] and "Move 1 duplicate" in asked[0]

    def test_nothing_ticked_asks_nothing(self, press):
        assert press({"groups": {i: False for i in range(4)}}) == ([], [])

    def test_compare_scan_refuses_main_folder_files(self, shots, press, tmp_path):
        main, check = tmp_path / "main", tmp_path / "check"
        for g in shots[:2]:
            for r, folder in ((g.previews[0], main), (g.originals[0], check)):
                folder.mkdir(exist_ok=True)
                r.path = r.path.rename(folder / r.path.name)
        assert press(None, (str(main), str(check))) == ([], [])


def test_every_theme_colour_reaches_the_module():
    """A name missing from the "global" lines keeps its light colour."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(rv._apply_theme))
    known = {n for node in ast.walk(tree) if isinstance(node, ast.Global) for n in node.names}
    assigned = {t.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                for t in node.targets if isinstance(t, ast.Name) and t.id.startswith("_")}
    assert assigned - known - {"_t"} == set()


def test_night_mode_forgets_closed_widgets(root):
    from tkinter import ttk
    import main
    from ttkbootstrap.publisher import Channel, Publisher
    box = ttk.Combobox(root)
    Publisher.subscribe(name=str(box), func=lambda *_a: None, channel=Channel.TTK)
    main._forget_destroyed_widgets(root)
    names = lambda: [s.name for s in Publisher.get_subscribers(Channel.TTK)]
    assert str(box) in names()
    path = str(box)
    box.destroy()
    Publisher.subscribe(name=path, func=lambda *_a: None, channel=Channel.TTK)
    main._forget_destroyed_widgets(root)
    assert path not in names()


def test_calibration_text_is_readable_in_night_mode():
    """Fixed near-white boxes under the white text of the dark theme."""
    source = (Path(rv.__file__).parent / "calibration_window.py").read_text(encoding="utf-8")
    assert "#fafafa" not in source


def test_keep_rules_work_on_converted_videos(viewer, shots):
    """Keep all formats is about photos; a .mov and its .mp4 are copies."""
    g = shots[0]
    for r, ext in ((g.originals[0], ".mov"), (g.previews[0], ".mp4")):
        r.is_video, r.path = True, r.path.with_suffix(ext)
    g.previews[0].mtime = g.originals[0].mtime + 100
    v = viewer()
    v._apply_keep_rule("newest")
    assert g.originals[0].path.suffix == ".mp4"


def test_unreadable_heic_says_what_to_install(viewer, root):
    def texts(w):
        out = [str(w.cget("text"))] if w.winfo_class() == "Label" else []
        return out + [t for c in w.winfo_children() for t in texts(c)]
    plain, heic = viewer(broken_files=[Path("a.jpg")]), viewer(broken_files=[Path("b.HEIC")])
    for v, expected in ((plain, False), (heic, True)):
        v._render_page(0)
        assert any("HEVC Video Extensions" in t for t in texts(v)) == expected


def test_calibrate_button_has_a_line_of_its_own(viewer):
    v = viewer()
    v._toggle_fp_calib(0)
    assert v._fp_calib_row.winfo_manager() and v._fp_calib_btn.master is v._fp_calib_row
    v._toggle_fp_calib(0)
    assert not v._fp_calib_row.winfo_manager()
