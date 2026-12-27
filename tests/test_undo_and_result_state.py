""""Revert All" brings back every moved file (Mantis #4010), and results,
report and history say what is true (#4011)."""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import mover
import report_viewer
import scan_state
from config import Settings
from mover import ops_log_path, revert_operations, start_new_run, trash_files
from scan_request import ScanRequest
from test_photo_safety import _copy, _photo
from test_report_viewer import _get_root
from test_revert_and_recycle_bin import _locked, app, no_wait, window    # noqa: F401
from test_scan_characterization import (                                # noqa: F401
    _isolated_library, _settings, _WorkerStub)
from test_scan_options import _texts


_real_thread = threading.Thread


def _threads(monkeypatch, module, start) -> None:
    """*start* gets the work of every thread that *module* itself starts; the
    scanner keeps its real ones."""
    shim = SimpleNamespace(**vars(threading))
    shim.Thread = lambda target, daemon=True: SimpleNamespace(start=lambda: start(target))
    monkeypatch.setattr(module, "threading", shim)


# ── the undo log ─────────────────────────────────────────────────────────────

def test_a_move_during_a_revert_can_be_undone(tmp_path, monkeypatch):
    out = tmp_path / "out"
    old = [_photo(tmp_path / "in" / f"old{i}.jpg", i) for i in range(3)]
    new = _photo(tmp_path / "in" / "new.jpg", 50)
    trash_files(old, out / "trash")
    real, started = mover._transfer, threading.Event()

    def slow(*args, **kw):
        if threading.current_thread().name == "revert":
            started.set()
            time.sleep(0.15)
        return real(*args, **kw)
    monkeypatch.setattr(mover, "_transfer", slow)
    revert = threading.Thread(target=revert_operations, args=(ops_log_path(out),), name="revert")
    revert.start()
    started.wait(5)
    assert trash_files([new], out / "trash") == (1, [])
    revert.join()
    assert all(p.exists() for p in old) and not new.exists()
    assert revert_operations(ops_log_path(out)) == (1, 0) and new.exists()


def test_a_journal_cut_off_inside_a_letter(tmp_path):
    """The PC went down while a move of "Фото.jpg" was written down."""
    out = tmp_path / "out"
    photos = [_photo(tmp_path / "in" / f"{n}.jpg", i) for i, n in enumerate("АБ")]
    trash_files(photos, out / "trash")
    journal = out / "operations_log.journal"
    journal.write_bytes('[2, {"type": "preview", "from": "E:/Ф'.encode()[:-1])
    start_new_run(out)
    assert revert_operations(ops_log_path(out)) == (2, 0)
    assert all(p.exists() for p in photos)


def test_a_damaged_log_does_not_lose_the_journal(tmp_path, monkeypatch):
    out = tmp_path / "out"
    photos = [_photo(tmp_path / "in" / f"{i}.jpg", i) for i in range(3)]
    with monkeypatch.context() as m:        # the PC went down before the save
        m.setattr(mover.OpsLog, "save", lambda self: None)
        trash_files(photos[:2], out / "trash")
    log = ops_log_path(out)
    log.write_bytes(b"\0" * 50)
    trash_files(photos[2:], out / "trash")
    back = revert_operations(log)[0]
    for older in out.glob("operations_log_*.json"):
        if older.read_bytes()[:1] == b"{":
            older.replace(log)
            back += revert_operations(log)[0]
    assert back == 3 and all(p.exists() for p in photos)


def test_a_file_name_that_utf8_cannot_hold(tmp_path):
    """Half an emoji: allowed by Windows, and seen on photos from chats."""
    odd = tmp_path / "in" / "IMG \ud83d.jpg"
    try:
        _copy(_photo(tmp_path / "in" / "a.jpg"), odd)
    except OSError:
        pytest.skip("not possible on this disk")
    photos, out = [odd, tmp_path / "in" / "a.jpg"], tmp_path / "out"
    assert trash_files(photos, out / "trash") == (2, [])
    assert revert_operations(ops_log_path(out)) == (2, 0) and all(p.exists() for p in photos)


def test_merge_asks_a_locked_log_once(tmp_path, monkeypatch, no_wait):
    from test_photo_safety import _merge
    main, phone = tmp_path / "Main", tmp_path / "Phone"
    for i in range(4):
        _copy(_photo(main / f"{i}.jpg", i * 20 + 1), phone / f"{i}.jpg")
    trash_files([_photo(tmp_path / "x.jpg", 99)], main / "trash")   # there is a log
    tries: list = []
    real = Path.read_text

    def read_text(self, *a, **k):
        if self.name == "operations_log.json" and sys._getframe(1).f_globals[
                "__name__"] == "mover":
            tries.append(1)
            raise PermissionError(13, "in use")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)
    done = _merge(main, phone)
    assert len(tries) <= 2 * mover._LOG_TRIES       # apply once, trash once
    assert done["trashed"] == 0 and all((phone / f"{i}.jpg").exists() for i in range(4))


# ── the real window, from the scan to the undo ───────────────────────────────

@pytest.fixture
def shots(tmp_path):
    """Two photos with a copy each in Main, one of them in Check as well."""
    for i in range(2):
        a = _photo(tmp_path / "Main" / f"{i}.jpg", i * 40 + 1)
        _copy(a, tmp_path / "Main" / "copies" / f"{i} copy.jpg")
    _copy(tmp_path / "Main" / "0.jpg", tmp_path / "Check" / "again.jpg")
    return tmp_path


@pytest.fixture
def real_app(app, monkeypatch, tmp_path):
    """The window with nothing of an earlier test, and with real reports."""
    from reporter import generate_report
    monkeypatch.setattr(app_main, "generate_report", generate_report)
    monkeypatch.setattr(app_main.messagebox, "showwarning",
                        lambda title, text, **_k: app.notes.append((title, text)))
    monkeypatch.setattr(threading, "Thread", _real_thread)
    _threads(monkeypatch, app_main, lambda work: work())
    monkeypatch.setattr(app, "_scan_history", [])
    for name in ("src_folder", "out_folder", "custom_out_folder", "dry_run", "use_os_trash"):
        monkeypatch.setattr(app.settings, name, getattr(app.settings, name))
    return app


def _scan(app, shots, out="out", **over):
    settings = _settings(shots / "Main", shots / out, recursive=True, **over)
    app.settings.src_folder, app.settings.out_folder = settings.src_folder, settings.out_folder
    app._stop_flag[0] = app._pause_flag[0] = False
    app._moves = type(app._moves)()
    app._worker(ScanRequest.single(shots / "Main", shots / out, settings))
    assert len(app.scan_groups) == 2, (app.notes, app.scan_records)


def _compare(app, shots, out="out"):
    settings = _settings(shots / "Main", shots / out, recursive=True)
    app._custom_stop_flag[0] = app._custom_pause_flag[0] = False
    app._custom_moves = type(app._custom_moves)()
    app._custom_scan_folders = (str(shots / "Main"), str(shots / "Check"))
    app._custom_last_scan_out = str(shots / out)
    app._custom_worker(ScanRequest.compare(
        shots / "Main", shots / "Check", shots / out, settings))
    assert len(app._custom_groups) == 1, app.notes


def _copies(shots) -> int:
    return len(list((shots / "Main" / "copies").glob("*.jpg"))) + len(
        list((shots / "Check").glob("*.jpg")))


def test_two_scans_with_one_output_folder(real_app, shots):
    """The second one starts an undo list of its own."""
    _scan(real_app, shots)
    real_app._accept_and_move()
    assert _copies(shots) == 1
    _compare(real_app, shots)
    real_app._custom_accept_and_move()
    assert _copies(shots) == 0
    real_app._revert_all()
    assert _copies(shots) == 2 and not (shots / "Check" / "again.jpg").exists()
    # And each marks its own entry in the history (#4011).
    assert [e["applied"] for e in real_app._scan_history] == [False, True]


def test_history_marks_the_scan_that_was_moved(real_app, shots):
    _scan(real_app, shots)
    _compare(real_app, shots)
    real_app._accept_and_move()
    assert [e["applied"] for e in real_app._scan_history] == [True, False]


def test_a_failed_move_can_be_tried_again(real_app, shots, monkeypatch, no_wait):
    _scan(real_app, shots)
    _compare(real_app, shots)
    for move, button in ((real_app._accept_and_move, real_app.accept_btn),
                         (real_app._custom_accept_and_move, real_app._cr_accept_btn)):
        with monkeypatch.context() as m:
            # A log is there, and another program holds it.
            ops_log_path(shots / "out").write_text('{"operations": []}', encoding="utf-8")
            _locked(m, "read")
            move()
        assert "in use by another program" in real_app.notes[-1][1]
        assert str(button["state"]) == "normal"
    assert _copies(shots) == 3
    real_app._accept_and_move()
    assert _copies(shots) == 1


def _fails_for(monkeypatch, name: str) -> list:
    """The file *name* is in use until the returned list is not empty."""
    real, free = mover._transfer, []

    def transfer(src, *args, **kw):
        if Path(src).name == name and not free:
            raise PermissionError(13, "in use")
        return real(src, *args, **kw)
    monkeypatch.setattr(mover, "_transfer", transfer)
    return free


@pytest.mark.parametrize("to_bin", [False, True])
def test_a_second_try_moves_only_the_rest(real_app, shots, monkeypatch, to_bin):
    """The files of the first try are in the trash already.  On a second drive
    with a Recycle Bin they even ended up where Revert cannot get them."""
    monkeypatch.setattr(mover, "os_trash_available", lambda: True)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda p: "out" in Path(p).parts,
                        raising=False)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: Path(p).unlink())
    _scan(real_app, shots)
    real_app.settings.use_os_trash = to_bin
    free = _fails_for(monkeypatch, real_app.scan_groups[0].previews[0].path.name)
    real_app._accept_and_move()
    assert _copies(shots) == 2 and str(real_app.accept_btn["state"]) == "normal"
    free.append(1)
    real_app._accept_and_move()
    trash = sorted(p.name for p in (shots / "out" / "trash").iterdir())
    assert len(trash) == 2 and not [n for n in trash if "_1" in n]
    real_app._revert_all()
    assert _copies(shots) == 3
    real_app._accept_and_move()             # and everything can be moved again
    assert _copies(shots) == 1


def test_another_folder_in_the_review_after_a_move(real_app, shots, monkeypatch):
    _threads(monkeypatch, report_viewer, lambda work: work())
    _scan(real_app, shots)
    free = _fails_for(monkeypatch, real_app.scan_groups[0].previews[0].path.name)
    real_app._accept_and_move()
    free.append(1)
    viewer = _review(real_app, shots, "other")
    try:
        viewer._on_apply()
        _get_root().update()
    finally:
        viewer.destroy()
    assert [len(list((shots / out / "trash").iterdir())) for out in ("out", "other")] == [1, 1]
    real_app._revert_all()
    assert _copies(shots) == 3


def test_a_scan_with_a_name_that_utf8_cannot_hold(real_app, shots):
    odd = shots / "Main" / "copies" / "IMG \ud83d.jpg"
    try:
        (shots / "Main" / "copies" / "0 copy.jpg").rename(odd)
    except OSError:
        pytest.skip("not possible on this disk")
    _scan(real_app, shots)
    assert not [n for n in real_app.notes if "Failed" in n[0]]
    saved = scan_state.load_results(shots / "out")
    assert odd in [r.path for g in saved["groups"] for r in g.originals + g.previews]
    from library import load_scan_cache
    assert str(odd) in load_scan_cache(shots / "Main")[0]
    real_app._accept_and_move()
    assert _copies(shots) == 1 and Path(real_app.report_path).exists()
    real_app._revert_all()
    assert odd.exists()


def test_a_scan_does_not_wait_for_a_paused_merge(real_app, shots, monkeypatch):
    said: list = []
    monkeypatch.setattr(app_main.messagebox, "showinfo", lambda _t, text, **_k: said.append(text))
    monkeypatch.setattr(real_app, "_collect_settings", lambda: None)
    monkeypatch.setattr(real_app, "_worker", lambda *_a: said.append("started"))
    real_app.settings.src_folder = str(shots / "Main")
    real_app.settings.out_folder = str(shots / "out")
    ready, done = threading.Event(), threading.Event()

    def merge():
        with mover.undo_lock(shots / "out"):
            ready.set()
            done.wait(10)
    other = _real_thread(target=merge)
    other.start()
    ready.wait(5)
    try:
        real_app._start_scan()
    finally:
        done.set()
        other.join()
    assert len(said) == 1 and "paused merge" in said[0] and not real_app._scanning


def test_one_file_that_does_not_come_back(real_app, shots, monkeypatch):
    _scan(real_app, shots)
    real_app._accept_and_move()
    real, once = mover._transfer, [1]

    def fails_once(*args, **kw):
        if once:
            once.pop()
            raise PermissionError(13, "in use")
        return real(*args, **kw)
    monkeypatch.setattr(mover, "_transfer", fails_once)
    real_app._revert_all()
    assert _copies(shots) == 2
    assert str(real_app.revert_all_btn["state"]) == "normal"
    assert real_app._scan_history[-1]["applied"]        # one is still in the trash
    real_app._revert_all()
    assert _copies(shots) == 3 and not real_app._scan_history[-1]["applied"]


def _review(app, shots, out="out"):
    return report_viewer.ReportViewer(
        _get_root(), app.scan_groups, settings=Settings(), out_folder=str(shots / out),
        **({"moves": app._moves} if hasattr(app, "_moves") else {}))


def test_every_folder_chosen_in_the_review_is_reverted(real_app, shots, monkeypatch):
    _threads(monkeypatch, report_viewer, lambda work: work())
    _scan(real_app, shots)
    viewer = _review(real_app, shots)
    try:
        for i in range(2):
            viewer._out_folder = str(shots / f"other{i}")       # "Change Folder"
            for n in range(2):
                viewer._ensure_group_vars(n)
                viewer._group_vars[n].set(n == i)
                viewer._on_group_toggle(n)
            viewer._on_apply()
            _get_root().update()
            viewer._restore_review()
        assert _copies(shots) == 1
    finally:
        viewer.destroy()
    real_app._revert_all()
    assert _copies(shots) == 3


def test_leaving_the_review_during_a_move(real_app, shots, monkeypatch):
    waiting: list = []
    _threads(monkeypatch, report_viewer, waiting.append)
    _scan(real_app, shots)
    viewer = _review(real_app, shots, "other")
    waiting.clear()                         # the pictures
    viewer._on_apply()
    viewer.destroy()                        # "Back", the files are still moving
    waiting[0]()
    assert _copies(shots) == 1
    real_app._revert_all()
    assert _copies(shots) == 3


def test_older_files_in_the_recycle_bin_do_not_count(real_app, shots, monkeypatch):
    monkeypatch.setattr(mover, "os_trash_available", lambda: True)
    monkeypatch.setattr(mover, "has_recycle_bin", lambda _p: True, raising=False)
    monkeypatch.setattr(mover, "_send_to_os_trash", lambda p: Path(p).unlink())
    _scan(real_app, shots)
    trash_files([_photo(shots / f"old{i}.jpg", 80 + i) for i in range(5)],
                shots / "out" / "trash", use_os_trash=True)
    real_app._accept_and_move()
    real_app._revert_all()
    assert _copies(shots) == 3
    assert real_app._phase_label_var.get() == "Reverted 2 files."


# ── after a restart ──────────────────────────────────────────────────────────

def test_restored_results_keep_their_folder(real_app, shots):
    _scan(real_app, shots)
    real_app._last_scan_out_folder = None                       # a new start
    history = json.loads(json.dumps(real_app._scan_history))
    real_app._scan_history = history + [{"src_folder": "newer", "total_files": 1}]
    real_app._check_last_results()
    assert real_app._last_scan_out_folder == str(shots / "out")
    real_app.settings.out_folder = str(shots / "changed since")
    real_app._accept_and_move()
    assert not (shots / "changed since").exists() and _copies(shots) == 1
    assert [e.get("applied") for e in real_app._scan_history] == [True, None]


def test_restored_compare_results(real_app, shots):
    _compare(real_app, shots)
    # Two copies of one photo in Main alone are a group, but no match.
    saved = scan_state.custom_results_path(shots / "out")
    data = json.loads(saved.read_text(encoding="utf-8"))
    data["groups"].append(data["groups"][0])
    data["n_cross"] = 1
    saved.write_text(json.dumps(data), encoding="utf-8")
    import os
    os.utime(saved, (1_700_000_000, 1_700_000_000))
    real_app._custom_last_scan_out = None
    real_app.settings.custom_out_folder = str(shots / "out")
    real_app._check_custom_last_results()
    assert real_app._custom_last_scan_out == str(shots / "out")
    text = "\n".join(_texts(real_app._tab_custom_results
                            if hasattr(real_app, "_tab_custom_results") else real_app.root))
    when = time.strftime("%Y-%m-%d", time.localtime(1_700_000_000))
    assert when in text


def test_moved_compare_results_do_not_come_back(real_app, shots):
    _compare(real_app, shots)
    assert scan_state.load_custom_results(shots / "out")
    real_app._custom_accept_and_move()
    assert _copies(shots) == 2, real_app.notes
    assert scan_state.load_custom_results(shots / "out") is None


# ── the HTML report ──────────────────────────────────────────────────────────

def _number(html: str, label: str) -> str:
    found = re.search(r'class="val">([^<]*)</div>\s*<div class="lbl">' + label, html)
    return found.group(1) if found else ""


def test_the_report_counts_only_what_was_moved(real_app, shots):
    _scan(real_app, shots)
    real_app._scan_selection_cache = {"groups": {0: False, 1: True}}
    real_app._accept_and_move()
    html = Path(real_app.report_path).read_text(encoding="utf-8")
    assert _number(html, "Files moved") == "1"
    assert html.count(">MOVED<") == 1 and html.count(">STILL THERE<") == 1
    assert html.count("data:image") == 4    # with a picture of the moved one
    real_app._revert_all()
    html = Path(real_app.report_path).read_text(encoding="utf-8")
    assert "FILES MOVED" not in html and "MOVED<" not in html.replace("NO FILES WERE MOVED<", "")


def test_a_locked_log_does_not_cost_the_result(tmp_path, monkeypatch, no_wait):
    """Only damaged files need moving, and that is not possible."""
    src, out = tmp_path / "in", tmp_path / "out"
    _copy(_photo(src / "a.jpg"), src / "b.jpg")
    (src / "broken.jpg").write_bytes(b"not a photo")
    trash_files([_photo(tmp_path / "x.jpg", 9)], out / "trash")
    start_new_run(out)
    stub = _WorkerStub()
    _locked(monkeypatch, "read")
    monkeypatch.setattr(app_main, "is_confirmed_damaged", lambda _path: True)
    monkeypatch.setattr(app_main, "move_groups", lambda *a, **k: (0, 0))
    app_main.App._worker(stub, ScanRequest.single(
        src, out, _settings(src, out, dry_run=False)))
    assert stub.error_calls == [] and len(stub.scan_groups) == 1
    assert stub.done_calls[0][1] and (src / "broken.jpg").exists()
