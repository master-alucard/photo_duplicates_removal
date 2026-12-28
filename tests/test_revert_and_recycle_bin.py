"""Revert All, a locked undo log and the Recycle Bin option (#3992, #3996)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import mover
import report_viewer
from mover import (
    UndoLogBusy, move_groups, ops_log_path, recycled_count, revert_operations,
    start_new_run, trash_files,
)
from report_viewer import follow_restored
from test_report_viewer import _get_root, _make_viewer
from test_scan_options import _texts


def _file(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _group(folder: Path, n: int = 0):
    rec = lambda name: SimpleNamespace(path=_file(folder / name, name), file_size=len(name))
    return SimpleNamespace(group_id=f"g{n}", is_ambiguous=False, is_series=False,
                           originals=[rec(f"keep{n}.jpg")], previews=[rec(f"copy{n}.jpg")])


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(mover, "_LOG_WAIT", 0)


@pytest.fixture
def bin_(monkeypatch):
    """A stand-in for the Recycle Bin; the real one is never used in tests."""
    gone = []

    def send(path):
        gone.append(Path(path))
        Path(path).unlink()
    monkeypatch.setattr(mover, "_send_to_os_trash", send)
    monkeypatch.setattr(mover, "os_trash_available", lambda: True)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _path: True)
    return gone


def _on_disk(viewer, folder: Path) -> Path:
    """Give the first group of *viewer* real files; returns the copy."""
    for rec in (*viewer._groups[0].originals, *viewer._groups[0].previews):
        rec.path = _file(folder / rec.path.name, rec.path.name)
        rec.file_size = rec.path.stat().st_size
    copies = viewer._groups[0].previews
    del copies[1:]
    return copies[0].path


# ── the undo log ─────────────────────────────────────────────────────────────

def _locked(monkeypatch, what: str):
    """Another program holds the log: it cannot be read, or not be renamed."""
    if what == "read":
        real = Path.read_text

        def read_text(self, *a, **k):
            if self.name == "operations_log.json":
                raise PermissionError(13, "in use")
            return real(self, *a, **k)
        monkeypatch.setattr(Path, "read_text", read_text)
    else:
        real = mover.os.replace

        def replace(src, dst):
            if Path(src).name == "operations_log.json":
                raise PermissionError(13, "in use")
            return real(src, dst)
        monkeypatch.setattr(mover.os, "replace", replace)


@pytest.mark.parametrize("what", ["read", "rename"])
def test_a_locked_log_is_never_overwritten(tmp_path, monkeypatch, no_wait, what):
    out = tmp_path / "out"
    trash_files([_file(tmp_path / "a.jpg")], out / "trash")
    start_new_run(out)
    moves = lambda: json.loads(ops_log_path(out).read_text(encoding="utf-8"))["operations"]
    before = moves()
    second = _file(tmp_path / "b.jpg")
    with monkeypatch.context() as m:
        _locked(m, what)
        with pytest.raises(UndoLogBusy):
            trash_files([second], out / "trash")
        start_new_run(out)                  # a scan may still start
    assert second.exists() and moves() == before
    assert revert_operations(ops_log_path(out)) == (1, 0)
    assert (tmp_path / "a.jpg").exists()


def test_a_short_lock_is_waited_for(tmp_path, monkeypatch, no_wait):
    out = tmp_path / "out"
    trash_files([_file(tmp_path / "a.jpg")], out / "trash")
    real, calls = Path.read_text, []

    def read_text(self, *a, **k):
        if self.name == "operations_log.json":
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)
    trash_files([_file(tmp_path / "b.jpg")], out / "trash")
    assert revert_operations(ops_log_path(out)) == (2, 0)


# ── the Recycle Bin ──────────────────────────────────────────────────────────

def test_accept_and_move_follows_the_setting(tmp_path, bin_):
    groups = [_group(tmp_path / "pics", n) for n in range(2)]
    copies = [g.previews[0].path for g in groups]
    out = tmp_path / "out"
    assert move_groups(groups, out, use_os_trash=True) == (2, 0)
    assert bin_ == copies and not (out / "trash").exists()
    assert recycled_count(ops_log_path(out)) == 2
    assert revert_operations(ops_log_path(out)) == (0, 0)
    assert {op["to"] for op in json.loads(
        ops_log_path(out).read_text(encoding="utf-8"))["operations"]} == {"<os-trash>"}


@pytest.fixture
def at_once(monkeypatch):
    """The review's worker runs in place of being a thread."""
    monkeypatch.setattr(report_viewer.threading, "Thread",
                        lambda target, daemon=True: SimpleNamespace(start=target))


def test_the_review_does_not_offer_revert_for_the_recycle_bin(tmp_path, bin_, at_once):
    viewer = _make_viewer(_get_root(), n_groups=1)
    try:
        viewer._settings.use_os_trash = True
        copy = _on_disk(viewer, tmp_path)
        viewer._out_folder = str(tmp_path / "out")
        viewer._on_apply()
        _get_root().update()
        text = "\n".join(_texts(viewer._results_frame))
        assert "Moved to Recycle Bin" in text and "restore them there" in text
        assert "Trash folder" not in text
        assert not viewer._revert_frame.winfo_manager()
        assert viewer._moves.everything() == {copy: None} and not viewer._moves.in_trash()
    finally:
        viewer.destroy()


def test_the_review_still_offers_revert_for_the_trash_folder(tmp_path, at_once):
    viewer = _make_viewer(_get_root(), n_groups=1)
    try:
        copy = _on_disk(viewer, tmp_path)
        viewer._out_folder = str(tmp_path / "out")
        viewer._on_apply()
        _get_root().update()
        assert "Trash folder:" in "\n".join(_texts(viewer._results_frame))
        assert viewer._revert_frame.winfo_manager()
        assert viewer._moves.in_trash() == {copy: tmp_path / "out" / "trash" / copy.name}
    finally:
        viewer.destroy()


# ── Revert All in the main window ────────────────────────────────────────────

@pytest.fixture(scope="module")
def window():
    app = app_main.App(_get_root())
    app.root.update_idletasks()
    return app


@pytest.fixture
def app(window, monkeypatch, tmp_path):
    notes = []
    monkeypatch.setattr(app_main.messagebox, "askyesno", lambda *a, **k: True)
    for name in ("show_info", "show_error", "show_warning"):
        monkeypatch.setattr(app_main.error_handler, name,
                            lambda _p, title, text, **_k: notes.append((title, text)))
    monkeypatch.setattr(window, "_save_scan_history", lambda: None)
    monkeypatch.setattr(app_main.webbrowser, "open", lambda *_a: None)
    # The worker runs at once, and so does what it hands to the window.
    monkeypatch.setattr(app_main.threading, "Thread",
                        lambda target, daemon: SimpleNamespace(start=target))
    monkeypatch.setattr(window.root, "after", lambda _ms, call, *a: call(*a))
    monkeypatch.setattr(app_main, "generate_report", lambda *a, **k: None)
    window.notes = notes
    (tmp_path / "out").mkdir()
    window._solo_originals, window.scan_records = [], []
    window._scan_selection_cache = None
    window._moves = mover.MovedFiles()
    window._last_scan_info = {"src_folder": "x", "total_files": 4, "groups": 1}
    return window


def test_revert_all_uses_the_folder_of_the_scan(app, tmp_path):
    group = _group(tmp_path / "pics")
    copy = group.previews[0].path
    app.scan_groups = [group]
    app._last_scan_out_folder = str(tmp_path / "out")
    app.settings.out_folder = str(tmp_path / "changed since")
    app._accept_and_move()
    assert not copy.exists() and app._last_scan_info["applied"]
    app._revert_all()
    assert copy.exists() and group.previews[0].path == copy
    assert not app._last_scan_info["applied"]
    assert str(app.accept_btn["state"]) == "normal"
    app._accept_and_move()                  # and it can be moved again
    assert not copy.exists()


def test_revert_all_covers_another_folder_chosen_in_the_review(app, tmp_path):
    app.scan_groups = [_group(tmp_path / "pics")]
    app._last_scan_out_folder = str(tmp_path / "out")
    moved, older = _file(tmp_path / "m.jpg"), _file(tmp_path / "older.jpg")
    other = tmp_path / "other"
    trash_files([older], other / "trash")
    went = []
    trash_files([moved], other / "trash", moved_out=went)
    app._moves.add(went, other)             # as the review does
    app._revert_all()
    # Only what this review moved; that log may hold more than this scan.
    assert moved.exists() and not older.exists()


def test_revert_all_explains_the_recycle_bin(app, tmp_path, bin_):
    app.scan_groups = [_group(tmp_path / "pics")]
    app._last_scan_out_folder = str(tmp_path / "out")
    app.settings.use_os_trash = True
    try:
        app._accept_and_move()
    finally:
        app.settings.use_os_trash = False
    assert len(bin_) == 1
    app._revert_all()
    assert "Recycle Bin" in app.notes[-1][1] and app._last_scan_info["applied"]


def test_a_locked_log_is_named(app, tmp_path, monkeypatch, no_wait):
    group = _group(tmp_path / "pics")
    app.scan_groups = [group]
    app._last_scan_out_folder = str(tmp_path / "out")
    app._accept_and_move()
    _locked(monkeypatch, "read")
    app._revert_all()
    assert "in use by another program" in app.notes[-1][1]


def test_follow_restored_uses_the_new_name(tmp_path):
    group = _group(tmp_path)
    old = group.previews[0].path
    now = old.with_name("copy0_1.jpg")
    follow_restored([group], [], [(old, tmp_path / "trash" / "copy0.jpg", now)])
    assert group.previews[0].path == now


@pytest.mark.parametrize("logged", [True, False])
def test_bringing_one_file_back_never_overwrites(tmp_path, at_once, logged):
    """A new file took the place meanwhile: both are kept."""
    viewer = _make_viewer(_get_root(), n_groups=1)
    try:
        original = _file(tmp_path / "pics" / "a.jpg", "old")
        out = tmp_path / "out"
        trash_files([original], out / "trash")
        in_trash = next((out / "trash").rglob("a.jpg"))
        _file(original, "new")
        viewer._ops_log_path = ops_log_path(out) if logged else None
        item = {"original": original, "trash": in_trash, "bin": False}
        viewer._manual_trashed_items.append(item)
        viewer._on_revert_manual_item(item)
        assert original.read_text() == "new"
        assert sorted(p.read_text() for p in original.parent.iterdir()) == ["new", "old"]
        assert not in_trash.exists() and not viewer._manual_trashed_items
        if logged:                      # "Revert All" must not look for it again
            assert revert_operations(ops_log_path(out)) == (0, 0)
    finally:
        viewer.destroy()
