"""A merge from the window: its review, Stop, Pause, a missing drive, closing
(#4017, #4018), and what the window allows meanwhile (#4020)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import merger
import mover
import report_viewer
from report_viewer import ReportViewer
from test_photo_safety import _copy, _photo
from test_report_viewer import _get_root
from test_revert_and_recycle_bin import app, window                     # noqa: F401
from test_scan_characterization import _isolated_library               # noqa: F401
from test_undo_and_result_state import _real_thread, _threads


def _state(button) -> str:
    return str(button["state"])


@pytest.fixture
def tab(app, monkeypatch, tmp_path):
    """Main has a.jpg; Phone a larger and a smaller copy of it and 3 new photos."""
    main, phone = tmp_path / "Main", tmp_path / "Phone"
    a = _photo(main / "a.jpg", 1)
    _copy(a, phone / "a copy.jpg")
    for n in range(3):
        _photo(phone / f"new{n}.jpg", 50 + n)
    asked: list = []
    monkeypatch.setattr(app_main.messagebox, "askyesno",
                        lambda title, text, **_k: asked.append(text) or True)
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(app_main.messagebox, name,
                            lambda title, text, **_k: app.notes.append((title, text)))
    monkeypatch.setattr(app_main, "_set_sleep_prevention", lambda _on: None)
    monkeypatch.setattr(threading, "Thread", _real_thread)      # the scanner needs them
    _threads(monkeypatch, app_main, lambda work: work())
    _threads(monkeypatch, report_viewer, lambda work: work())
    monkeypatch.setattr(app, "_merge_source_folders", [str(phone)])
    app._merge_main_var.set(str(main))
    app._merge_mode_var.set("destructive")
    app.asked, app.main, app.phone = asked, main, phone
    yield app
    for w in app._merge_viewer_host.winfo_children():
        w.destroy()
    app._merge_plan, app._merge_groups, app._merge_left = None, [], {}
    app._closing = False


def _names(folder: Path) -> "list[str]":
    return sorted(p.name for p in folder.glob("*.jpg"))


def _view(tab) -> ReportViewer:
    tab._merge_open_inapp_report()
    viewer, = (w for w in tab._merge_viewer_host.winfo_children()
               if isinstance(w, ReportViewer))
    return viewer


# ── the review of a merge ────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["destructive", "nondestructive"])
@pytest.mark.parametrize("applied", [False, True])
def test_the_review_never_moves_a_photo_of_main(tab, mode, applied):
    tab._merge_mode_var.set(mode)
    tab._start_merge_scan()
    if applied:
        tab._merge_apply()
    before = _names(tab.main)
    viewer = _view(tab)
    viewer._invert_groups()                         # tries to trash the kept ones
    viewer._on_apply()
    _get_root().update()
    assert _names(tab.main) == before
    # The duplicate went to the merge's own trash, and Revert Merge knows it.
    assert not (tab.phone / "a copy.jpg").exists()
    assert (tab.phone / "trash" / "a copy.jpg").exists()
    tab._merge_revert()
    assert (tab.phone / "a copy.jpg").exists(), tab.notes
    assert _names(tab.main) == (["a.jpg"] if mode == "destructive" else before)


def test_the_copy_in_main_is_never_offered(tab):
    """The scan keeps the larger file, which can be the one in the source."""
    from PIL import Image
    big = Image.open(tab.phone / "a copy.jpg")
    big.resize((big.width * 2, big.height * 2)).save(tab.phone / "a copy.jpg", quality=95)
    tab._start_merge_scan()
    for group in tab._merge_groups:
        assert not [r for r in group.previews if r.path.parent == tab.main]


def test_the_review_does_not_touch_the_scan_folder(tab, tmp_path):
    tab.settings.out_folder = str(tmp_path / "out")
    tab._start_merge_scan()
    viewer = _view(tab)
    assert "next to each duplicate" in viewer._destination_text()
    assert _state(viewer._change_folder_btn) == "disabled"
    viewer._on_apply()
    _get_root().update()
    assert not (tmp_path / "out" / "trash").exists()


def test_a_review_can_take_its_move_back(tab):
    tab._start_merge_scan()
    viewer = _view(tab)
    viewer._on_apply()
    _get_root().update()
    assert not (tab.phone / "a copy.jpg").exists()
    viewer._do_revert(None)
    _get_root().update()
    assert (tab.phone / "a copy.jpg").exists()


def test_after_a_revert_nothing_can_be_moved_from_the_old_review(tab):
    tab._start_merge_scan()
    tab._merge_apply()
    tab._merge_revert()
    viewer = _view(tab)
    viewer._on_apply()
    _get_root().update()
    assert (tab.phone / "a copy.jpg").exists() and _names(tab.main) == ["a.jpg"]


# ── Stop, Pause and the drive ────────────────────────────────────────────────

@pytest.mark.parametrize("when", ["scan_folders", "find_groups"])
def test_stop_during_the_merge_scan(tab, monkeypatch, when):
    """The tab hung until the app was started again."""
    import scanner
    module = merger if when == "scan_folders" else scanner
    real = getattr(module, when)

    def stops(*args, **kwargs):
        assert _state(tab._merge_pause_btn) == "disabled"       # has no effect here
        tab._merge_stop()
        return real(*args, **kwargs)
    monkeypatch.setattr(module, when, stops)
    tab._start_merge_scan()
    assert not tab._merging and tab._merge_plan is None
    assert tab._merge_phase_label.get() == "Merge scan stopped. Nothing was changed."
    monkeypatch.undo()


def _stop_after(monkeypatch, tab, files: int):
    real, seen = merger._transfer, []

    def transfer(*args, **kwargs):
        seen.append(1)
        if len(seen) == files:
            tab._merge_stop()
        return real(*args, **kwargs)
    monkeypatch.setattr(merger, "_transfer", transfer)


def test_stop_during_apply_says_how_far_it_came(tab, monkeypatch):
    tab._start_merge_scan()
    with monkeypatch.context() as m:
        _stop_after(m, tab, 1)
        tab._merge_apply()
    assert tab._merge_phase_label.get().startswith(
        "Stopped: 1 of 3 files moved. Start Merge Scan again for the rest.")
    assert len(_names(tab.main)) == 2
    tab._merge_trash()                              # the old Stop is over
    assert not (tab.phone / "a copy.jpg").exists()


def test_stop_while_paused_and_the_next_step(tab, monkeypatch):
    tab._start_merge_scan()
    real = merger.MergeExecutor._may_go_on

    def pauses(self, *paths):
        tab._merge_pause()
        assert "Reconnect" not in tab._merge_phase_label.get()
        tab._merge_stop()
        return real(self, *paths)
    with monkeypatch.context() as m:
        m.setattr(merger.MergeExecutor, "_may_go_on", pauses)
        tab._merge_apply()
    assert "Stopped: 0 of 3" in tab._merge_phase_label.get()
    tab._merge_trash()
    assert "Pause" in tab._merge_pause_btn["text"]
    assert not (tab.phone / "a copy.jpg").exists()


@pytest.mark.parametrize("step", ["apply", "trash"])
def test_a_missing_drive_is_reported_while_it_is_missing(tab, monkeypatch, step):
    tab._start_merge_scan()
    if step == "trash":
        tab._merge_apply()
    missing, asked = [True], []
    monkeypatch.setattr(merger.MergeExecutor, "_drive_ok",
                        staticmethod(lambda _p: not missing))
    monkeypatch.setattr(merger.time, "sleep", lambda _s: None)

    def dialog(_title, text, **_k):
        assert missing
        asked.append(text)
        tab._merge_pause()                          # Resume alone does not help
        missing.clear()
        return True
    monkeypatch.setattr(app_main.messagebox, "askokcancel", dialog)
    tab._merge_apply() if step == "apply" else tab._merge_trash()
    assert len(asked) == 1 and not tab._merging
    assert len(_names(tab.main)) == 4
    assert (tab.phone / "a copy.jpg").exists() == (step == "apply")


def test_resume_without_the_drive_keeps_waiting(tmp_path, monkeypatch):
    run = merger.MergeExecutor(SimpleNamespace(), None)
    back = iter([False, False, False, False, True, True])
    monkeypatch.setattr(run, "_drive_ok", lambda _p: next(back))
    monkeypatch.setattr(merger.time, "sleep", lambda _s: run._pause_flag.__setitem__(0, False))
    assert run._may_go_on(tmp_path)


# ── what the user is told ────────────────────────────────────────────────────

def test_files_the_merge_does_not_touch_are_named(tab, monkeypatch):
    (tab.phone / "clip.mp4").write_bytes(b"x")
    (tab.phone / "shot.nef").write_bytes(b"x")
    _photo(tab.phone / "tiny.jpg", 9)
    monkeypatch.setattr(tab.settings, "use_rawpy", False)
    from PIL import Image
    Image.new("RGB", (20, 20)).save(tab.phone / "tiny.jpg")
    monkeypatch.setattr(tab.settings, "min_dimension", 100)
    (tab.main / "own.mp4").write_bytes(b"x")
    tab._start_merge_scan()
    assert {k: [p.name for p in v] for k, v in tab._merge_left.items()} == {
        "video": ["clip.mp4"], "RAW photo": ["shot.nef"],
        "small or unreadable photo": ["tiny.jpg"]}
    tab._merge_apply()
    title, text = tab.notes[-1]
    assert title == "Files left in the source folders"
    assert "1 video, 1 RAW photo, 1 small or unreadable photo" in text and "clip.mp4" in text


def test_the_question_before_apply_has_the_size(tab):
    _photo(tab.phone / "a2.jpg", 90)
    _copy(tab.phone / "a2.jpg", tab.phone / "a3.jpg")
    tab._merge_source_folders[:] = [str(tab.phone)]
    for n in range(3):
        (tab.phone / f"new{n}.jpg").unlink()
    tab._start_merge_scan()                         # only an original of a group moves
    assert tab._merge_plan.space_delta > 0
    tab._merge_apply()
    assert "Total size: 0 KB" not in tab.asked[-1]


def test_the_card_follows_the_merge(tab, monkeypatch):
    says = lambda: tab._merge_card_title["text"]                         # noqa: E731
    tab._start_merge_scan()
    assert says() == "Scan complete. Review the plan, then click Apply Merge."
    with monkeypatch.context() as m:
        _stop_after(m, tab, 1)
        tab._merge_apply()
    assert says() == "Merge stopped. Start Merge Scan again for the rest."
    tab._start_merge_scan()
    tab._merge_apply()
    assert says() == "Merge applied."
    tab._merge_revert()
    assert says() == "Merge reverted. Start Merge Scan again before the next merge."
    tab._start_merge_scan()
    tab._merge_apply()
    tab._start_merge_scan()
    assert says() == "Scan complete. There is nothing to merge."


def test_trash_is_offered_only_for_duplicates(tab):
    tab._start_merge_scan()
    assert _state(tab._merge_trash_btn) == "disabled"       # as before: after Apply
    tab._merge_apply()
    assert _state(tab._merge_trash_btn) == "normal"
    tab._merge_trash()
    assert _state(tab._merge_trash_btn) == "disabled"
    (tab.phone / "trash" / "a copy.jpg").unlink()
    _photo(tab.phone / "new9.jpg", 99)
    tab._start_merge_scan()
    tab._merge_apply()
    assert _state(tab._merge_trash_btn) == "disabled"


def test_progress_of_trash_and_revert(tab, monkeypatch):
    seen = []
    monkeypatch.setattr(tab, "_on_merge_progress", lambda *a: seen.append(a[0]))
    tab._start_merge_scan()
    tab._merge_apply()
    seen.clear()
    tab._merge_trash()
    assert any("duplicate 1 of 1" in text for text in seen)
    seen.clear()
    tab._merge_revert()
    assert "Reverting the merge…" in seen


# ── the rest of the window ───────────────────────────────────────────────────

def test_settings_are_closed_while_a_merge_runs(tab, monkeypatch):
    seen = []

    def look(*_a, **_k):
        seen.append(str(tab._nb.tab(tab._tab_settings, "state")))
    monkeypatch.setattr(tab, "_on_merge_progress", look)
    tab._start_merge_scan()
    tab._merge_apply()
    tab._merge_trash()
    tab._merge_revert()
    assert seen and set(seen) == {"disabled"}
    assert str(tab._nb.tab(tab._tab_settings, "state")) == "normal"


@pytest.mark.parametrize("answer", [True, False])
def test_closing_during_a_merge_asks_and_waits(tab, monkeypatch, answer):
    closed, waiting = [], []
    monkeypatch.setattr(tab.root, "destroy", lambda: closed.append(tab._merging))
    monkeypatch.setattr("os._exit", lambda _code: None)
    monkeypatch.setattr(app_main.messagebox, "askyesno",
                        lambda title, _t, **_k: answer or title != "Files Are Being Moved")
    tab._start_merge_scan()
    real, after, calls = merger._transfer, tab.root.after, []

    def transfer(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            monkeypatch.setattr(tab.root, "after", lambda ms, call, *a: (
                waiting.append(call) if ms == 150 else after(ms, call, *a)))
            tab._on_window_close()
            assert not closed
        return real(*args, **kwargs)
    monkeypatch.setattr(merger, "_transfer", transfer)
    tab._merge_apply()
    for call in waiting:
        call()
    assert closed == ([False] if answer else [])
    assert len(calls) == (1 if answer else 3)


@pytest.mark.parametrize("seed", ["1", "3"])
def test_night_mode_does_not_depend_on_the_order_of_styles(tmp_path, seed):
    """ttkbootstrap builds its registered styles again from a set, so a style
    error came and went with the hash seed.  A new process, because the seed
    is fixed when Python starts."""
    code = (
        "import sys, tkinter as tk; sys.path.insert(0, sys.argv[1])\n"
        "import main; root = tk.Tk(); root.withdraw(); errors = []\n"
        "root.report_callback_exception = lambda *a: errors.append(a)\n"
        "app = main.App(root)\n"
        "for _ in range(2):\n"
        "    app.dark_mode_var.set(not app.dark_mode_var.get())\n"
        "    root.update()\n"
        "    root.update_idletasks()\n"
        "assert not errors, errors\n"
        "print('fine')\n")
    done = subprocess.run(
        [sys.executable, "-c", code, str(Path(app_main.__file__).parent)],
        capture_output=True, text=True, timeout=100, cwd=tmp_path,
        env={**os.environ, "PYTHONHASHSEED": seed, "APPDATA": str(tmp_path)})
    assert "fine" in done.stdout, done.stderr[-1500:]
