"""Organize by Date from the window: honest results and a live window (#4019)."""
from __future__ import annotations

import os
import sys
import threading
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import mover
from test_revert_and_recycle_bin import app, window                     # noqa: F401
from test_undo_and_result_state import _real_thread, _threads


@pytest.fixture
def tab(app, monkeypatch, tmp_path):
    monkeypatch.setattr(threading, "Thread", _real_thread)
    _threads(monkeypatch, app_main, lambda work: work())
    app.asked = []
    monkeypatch.setattr(app_main.messagebox, "askyesno",
                        lambda _title, text, **_k: app.asked.append(text) or True)
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(app_main.messagebox, name,
                            lambda title, text, **_k: app.notes.append((title, text)))
    monkeypatch.setattr(app_main, "save_settings", lambda *_a: None)
    app.src, app.dest = tmp_path / "in", tmp_path / "sorted"
    app.src.mkdir()
    for month in (1, 2, 3):
        path = app.src / f"p{month}.jpg"
        path.write_bytes(b"x" * month)
        when = datetime(2024, month, 15).timestamp()
        os.utime(path, (when, when))
    app.date_org_src_var.set(str(app.src))
    app.date_org_out_var.set(str(app.dest))
    app.date_org_in_place_var.set(False)
    app.date_org_op_var.set("move")
    app.date_org_dry_var.set(False)
    app.date_org_use_exif_var.set(False)
    app.date_org_use_filename_var.set(False)
    app.date_org_use_mtime_var.set(True)
    yield app
    app._reset_date_org_defaults()
    app.date_org_src_var.set("")
    app.date_org_out_var.set("")


def _files(folder: Path) -> "list[str]":
    return sorted(p.name for p in folder.rglob("*.jpg"))


def _result(tab) -> str:
    return tab._date_org_result_text.get("1.0", "end")


@pytest.mark.parametrize("in_place", [True, False])
def test_without_a_date_source_nothing_starts(tab, in_place):
    tab.date_org_in_place_var.set(in_place)
    tab.date_org_use_mtime_var.set(False)
    tab._start_date_org()
    assert len(tab.notes) == 1 and "date source" in " ".join(tab.notes[0]).lower()
    assert sorted(p.name for p in tab.src.iterdir()) == ["p1.jpg", "p2.jpg", "p3.jpg"]


def test_a_stopped_run_does_not_look_finished(tab, monkeypatch):
    real = mover.shutil.move

    def move(*args, **kwargs):
        tab._stop_date_org()
        return real(*args, **kwargs)
    monkeypatch.setattr(mover.shutil, "move", move)
    tab._start_date_org()
    assert len(_files(tab.dest)) == 1 and len(_files(tab.src)) == 2
    assert tab._date_org_phase_var.get() == "Stopped. 1 file moved."
    assert float(tab._date_org_pbar["value"]) < 100
    assert "the other files are where they were" in _result(tab)


def test_failed_files_are_named(tab, monkeypatch):
    real = mover.shutil.move

    def move(src, *args, **kwargs):
        if Path(src).name == "p2.jpg":
            raise PermissionError(13, "in use")
        return real(src, *args, **kwargs)
    monkeypatch.setattr(mover.shutil, "move", move)
    tab._start_date_org()
    assert "p2.jpg: " in _result(tab)
    assert "p2.jpg: " in tab.notes[-1][1]
    assert (tab.src / "p2.jpg").exists()


def test_each_date_has_its_own_line(tab, monkeypatch):
    monkeypatch.setattr(tab.settings, "date_folder_format", "%Y/%m/%d")
    monkeypatch.setattr(tab, "_collect_settings", lambda: None)
    tab._start_date_org()
    text = _result(tab)
    for month in ("01", "02", "03"):
        assert str(Path("2024", month, "15")) in text


def test_revert_brings_the_files_back_with_progress(tab, monkeypatch):
    tab._start_date_org()
    assert _files(tab.src) == []
    started, seen = [], []
    _threads(monkeypatch, app_main, started.append)
    monkeypatch.setattr(tab, "_date_org_progress_cb",
                        lambda msg, done, total, _phase: seen.append((done, total)))
    tab._revert_date_org_run()
    assert started and _files(tab.src) == []            # not in the window's thread
    assert tab._date_org_running
    started[0]()
    assert _files(tab.src) == ["p1.jpg", "p2.jpg", "p3.jpg"]
    assert not tab._date_org_running and seen and seen[-1][1] == 3
    assert "3 files" in tab.asked[-1]


def test_a_copy_run_does_not_promise_to_move_files_back(tab):
    tab.date_org_op_var.set("copy")
    tab._start_date_org()
    assert len(_files(tab.dest)) == 3
    tab.asked.clear()
    tab._revert_date_org_run()
    assert not tab.asked
    title, text = tab.notes[-1]
    assert title == "Nothing to move back" and str(tab.dest) in text
    assert len(_files(tab.dest)) == len(_files(tab.src)) == 3


def test_the_result_names_what_the_run_did_not_the_switch(tab, monkeypatch):
    real = mover.shutil.move

    def move(*a, **k):
        tab.date_org_op_var.set("copy")
        return real(*a, **k)
    monkeypatch.setattr(mover.shutil, "move", move)
    tab._start_date_org()
    assert "Moved: 3" in _result(tab)


def test_the_run_before_can_be_reverted_after_the_last_one(tab, monkeypatch):
    real = mover.shutil.move
    with monkeypatch.context() as m:
        def move(*a, **k):
            tab._stop_date_org()
            return real(*a, **k)
        m.setattr(mover.shutil, "move", move)
        tab._start_date_org()
    tab._start_date_org()
    tab._revert_date_org_run()
    tab._revert_date_org_run()
    assert len(_files(tab.src)) == 3


def test_a_date_folder_that_cannot_be_made_names_the_file(tab):
    tab.dest.mkdir()
    for name in ("2024-02-15", "2024-02"):
        (tab.dest / name).write_bytes(b"x")
    tab._start_date_org()
    assert _files(tab.src) == ["p2.jpg"]
    assert "p2.jpg" in _result(tab) and "Not every file was organized" in str(tab.notes)
    assert "into date subfolders" not in str(tab.notes)


def test_a_run_stopped_before_its_first_file_does_not_hide_the_one_before(tab, monkeypatch):
    tab._start_date_org()
    assert not _files(tab.src)
    mover.OpsLog(tab.dest, new_run=True)        # what a run does before its first file
    assert not mover.ops_log_path(tab.dest).exists()
    tab._revert_date_org_run()
    assert len(_files(tab.src)) == 3
