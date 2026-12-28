"""Buttons that can be reached, and values that change only when the user
changes them (#4022)."""
from __future__ import annotations

import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import calibration_window
import config
import library
import library_tab
import main as app_main
import scan_state
from config import Settings
from test_photo_safety import _photo
from test_report_viewer import _get_root, _wait_until
from test_revert_and_recycle_bin import app, window                     # noqa: F401
from test_scan_characterization import _isolated_library               # noqa: F401
from test_undo_and_result_state import _real_thread


@pytest.fixture
def shown():
    """A laid-out window that nobody sees (Tk lays out no hidden window)."""
    tops = []

    def _show(top, size: str):
        tops.append(top)
        top.attributes("-alpha", 0.0)
        top.overrideredirect(True)
        top.geometry(f"{size}+9000+9000")
        top.tk.call("wm", "deiconify", top)
        width = int(size.split("x")[0])
        assert _wait_until(lambda: top.update() or top.winfo_width() == width)
        for _ in range(5):
            top.update()
        return top
    yield _show
    for top in tops:
        if top.winfo_exists():
            top.destroy()


def _all(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _all(child)


def _button(widget, text: str):
    return next(w for w in _all(widget)
                if isinstance(w, tk.Button) and text in str(w["text"]))


def _inside(widget, top) -> bool:
    return (widget.winfo_ismapped() and widget.winfo_height() > 10
            and widget.winfo_rooty() + widget.winfo_height()
            <= top.winfo_rooty() + top.winfo_height())


# ── calibration ──────────────────────────────────────────────────────────────

def _found(score: float, threshold: int):
    return SimpleNamespace(
        round_number=1, threshold=threshold, preview_ratio=0.9, score=score,
        groups_found=1, groups_total=1, originals_correct=1, originals_total=1,
        previews_correct=1, previews_total=1, false_positives=0, variant_label="")


@pytest.fixture
def calibration():
    applied = []
    top = calibration_window.CalibrationWindow(
        _get_root(), Settings(), apply_cb=lambda *a: applied.append(a))
    top.applied = applied
    yield top
    if top.winfo_exists():
        top.destroy()


@pytest.mark.parametrize("size", ["760x600", "640x480"])
@pytest.mark.parametrize("tab, text", [
    (0, "Next: Select folder"), (1, "Start Calibration"), (2, "Apply Selected"),
    (2, "Apply Best"), (3, "Copy Log")])
def test_calibration_buttons_are_visible(calibration, shown, size, tab, text):
    shown(calibration, size)
    calibration._panel._nb.select(tab)
    for _ in range(3):
        calibration.update()
    assert _inside(_button(calibration, text), calibration)


@pytest.mark.parametrize("clicks", [["score"], ["score", "threshold"], []])
def test_apply_best_takes_the_best(calibration, clicks):
    panel = calibration._panel
    panel._on_done([_found(0.99, 7), _found(0.5, 3), _found(0.10, 12)])
    for column in clicks:
        panel._sort_by(column)
    panel._apply_best()
    assert calibration.applied == [(7, 0.9)]
    marked = [panel._tree.item(i, "values") for i in panel._tree.get_children()
              if "best" in panel._tree.item(i, "tags")]
    assert len(marked) == 1 and str(marked[0][1]) == "7"


def test_the_copied_note_is_on_the_log_tab(calibration, shown):
    shown(calibration, "760x600")
    calibration._panel._nb.select(3)
    calibration._panel.clipboard_clear = lambda: None       # not the user's clipboard
    calibration._panel.clipboard_append = lambda _text: None
    _button(calibration, "Copy Log").invoke()
    calibration.update()
    notes = [w for w in _all(calibration._panel._tab_log)
             if isinstance(w, tk.Label) and w["text"] == "Log copied to clipboard."]
    assert notes and notes[0].winfo_ismapped()


def test_tuned_values_are_not_overwritten(app, monkeypatch):
    """The window saves what its own fields show."""
    monkeypatch.setattr(app_main, "save_settings", lambda *_a: None)
    made = {}
    monkeypatch.setattr(calibration_window, "CalibrationWindow",
                        lambda _root, settings, **cb: made.update(cb, settings=settings))
    app._reset_defaults()
    app._open_calibration()
    app.settings.series_threshold_factor = 0.5
    app.settings.hist_min_similarity = 0.6
    made["calibration_applied_cb"](3, 0.9)
    app._save_settings_now()
    assert app.settings.series_threshold_factor == 0.5
    assert app.settings.hist_min_similarity == 0.6
    app._reset_defaults()


# ── drop-downs, Tab key, places ──────────────────────────────────────────────

def test_the_wheel_does_not_change_a_drop_down(app, shown):
    top = shown(tk.Toplevel(_get_root()), "300x200")
    value = tk.StringVar(value="b")
    box = ttk.Combobox(top, textvariable=value, values=["a", "b", "c"], state="readonly")
    box.pack()
    top.update()
    box.event_generate("<MouseWheel>", delta=-120)
    box.event_generate("<MouseWheel>", delta=240)
    assert value.get() == "b"


@pytest.mark.parametrize("backwards", [False, True])
def test_the_page_follows_the_tab_key(app, shown, backwards):
    top = shown(tk.Toplevel(_get_root()), "400x300")
    _outer, body = app_main._scrollable_frame(top)
    buttons = [ttk.Button(body, text=str(n)) for n in range(40)]
    for button in buttons:
        button.pack(pady=5)
    for _ in range(5):
        top.update()
    canvas = body.master
    for button in reversed(buttons) if backwards else buttons:
        button.event_generate("<<TraverseIn>>")
        top.update()
        y = button.winfo_rooty() - canvas.winfo_rooty()
        assert 0 <= y and y + button.winfo_height() <= canvas.winfo_height()


def test_advanced_settings_open_in_place(app):
    toggle, button, frames = app._toggle_show_all, app._show_all_btn, app._advanced_frames
    before = button.master.pack_slaves()
    toggle()
    slaves = button.master.pack_slaves()
    assert slaves[slaves.index(button) - len(frames):slaves.index(button)] == frames
    assert [w for w in slaves if w not in frames] == before
    toggle()
    assert button.master.pack_slaves() == before


def test_the_default_of_the_leniency(app):
    from info_texts import INFO_TEXTS
    default = Settings().series_threshold_factor
    assert default == 1.0
    label = next(w for w in _all(app._tab_settings)
                 if isinstance(w, ttk.Label) and w["text"] == "Series Grouping Leniency")
    reset = next(w for w in _all(label.master)
                 if isinstance(w, (tk.Button, ttk.Button)) and "ⓘ" not in str(w["text"]))
    app.series_thresh_var.set(3.0)
    reset.invoke()
    assert app.series_thresh_var.get() == default
    assert "Default: 1.0" in INFO_TEXTS["series_threshold_factor"][1]


# ── settings that belong to the user ─────────────────────────────────────────

def test_quick_mode_keeps_the_guards_of_advanced_mode(app, monkeypatch, tmp_path):
    monkeypatch.setattr(app_main, "save_settings", lambda *_a: None)
    app._mode_var.set("advanced")
    for var in (app.dark_var, app.dual_hash_var, app.hist_var):
        var.set(True)
    app._mode_var.set("quick")
    app.quick_scan_speed_var.set(9)
    app._save_settings_now()
    assert not app.settings.dark_protection and not app.settings.use_histogram
    config.save_settings(app.settings, tmp_path / "s.json")
    monkeypatch.setattr(app, "settings", config.load_settings(tmp_path / "s.json"))
    app._init_setting_vars()                            # the next start
    assert app.dark_var.get() and app.dual_hash_var.get() and app.hist_var.get()
    app.dark_var.set(False)                             # and his own choice stays his
    app._collect_settings()
    config.save_settings(app.settings, tmp_path / "s.json")
    app.settings = config.load_settings(tmp_path / "s.json")
    app._init_setting_vars()
    assert not app.dark_var.get() and app.dual_hash_var.get()


@pytest.mark.parametrize("mode, expected", [("quick", True), ("advanced", False)])
def test_guards_from_an_older_version(app, monkeypatch, mode, expected):
    old = Settings(mode=mode, dark_protection=False)
    monkeypatch.setattr(app, "settings", old)
    app._init_setting_vars()
    assert app.dark_var.get() is expected


def test_read_only_fields_stay_read_only_after_a_scan(app):
    fields = [w for w in _all(app._scan_folders_section)
              if isinstance(w, ttk.Entry) and str(w["state"]) == "readonly"]
    assert fields
    before = {w: str(w["state"]) for w in _all(app._custom_folders_section)
              if isinstance(w, (ttk.Entry, ttk.Button, tk.Button))}
    app._lock_settings()
    app._lock_settings()
    assert all(str(w["state"]) == "disabled" for w in fields)
    app._unlock_settings()
    assert all(str(w["state"]) == "readonly" for w in fields)
    assert {w: str(w["state"]) for w in before} == before


def test_a_discarded_scan_is_not_offered_again(app, tmp_path):
    state = scan_state.ScanState(source_folder="x", output_folder=str(tmp_path),
                                 phase="hashing")
    scan_state.save_state(state, scan_state.state_path(tmp_path))
    assert scan_state.load_state(scan_state.state_path(tmp_path))
    app._paused_state, app._is_paused = state, True
    app._stop_scan()
    assert scan_state.load_state(scan_state.state_path(tmp_path)) is None
    assert not app._is_paused


# ── the message at the start ─────────────────────────────────────────────────

@pytest.mark.parametrize("missing", ["imagehash", "PIL", "ttkbootstrap"])
def test_a_missing_component_is_named(missing, tmp_path):
    code = (
        "import sys, tkinter, tkinter.messagebox as box\n"
        f"sys.modules[{missing!r}] = None\n"
        "tkinter.Tk = lambda: type('T', (), {'withdraw': lambda self: None})()\n"
        "box.showerror = lambda title, text, **k: print(title, '|', text)\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import main\n")
    done = subprocess.run([sys.executable, "-c", code, str(Path(app_main.__file__).parent)],
                          capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert done.stdout.startswith("Startup Error |") and missing in done.stdout, done.stderr
    assert done.returncode == 1


# ── library ──────────────────────────────────────────────────────────────────

def test_the_folder_picker_has_its_buttons(app, shown, monkeypatch):
    seen = {}

    def look(top):
        top.tk.call("wm", "transient", top, "")         # its main window is hidden here
        shown(top, "660x500")
        seen.update({text: _inside(_button(top, text), top) for text in ("Select", "Cancel")})
        top.destroy()
    monkeypatch.setattr(tk.Toplevel, "wait_window", look)
    library_tab.LibFolderPickerDialog(_get_root())
    assert seen == {"Select": True, "Cancel": True}


@pytest.mark.parametrize("size", ["1000x700", "800x560"])
def test_library_progress_and_stop_are_visible(app, shown, size):
    top = shown(tk.Toplevel(_get_root()), size)
    frame = ttk.Frame(top)
    frame.pack(fill=tk.BOTH, expand=True)
    owner = SimpleNamespace(settings=Settings())
    library_tab.build_library_tab(frame, owner)
    tab = owner._library_ctrl
    tab._set_busy(True)
    tab._show_stop()
    for _ in range(5):
        top.update()
    assert _inside(tab._btn_stop, top) and tab._status_lbl.winfo_ismapped()
    assert tab._tree.winfo_height() > 80


@pytest.fixture
def lib(app, _isolated_library, monkeypatch, tmp_path):       # noqa: F811
    """The Library tab with one folder of three photos, not read yet."""
    monkeypatch.setattr(threading, "Thread", _real_thread)
    asked = []
    monkeypatch.setattr(library_tab.messagebox, "askyesno",
                        lambda _t, text, **_k: asked.append(text) or True)
    tab = app._library_ctrl
    monkeypatch.setattr(tab, "_lib", library.Library.load(library.get_library_dir()))
    calls = []
    monkeypatch.setattr(tab._frame, "after", lambda _ms, call: calls.append(call))
    for n in range(3):
        _photo(tmp_path / "pics" / f"{n}.jpg", n)
    tab.folder, tab.asked, tab.calls = (tmp_path / "pics").resolve(), asked, calls

    def run() -> None:
        """What the thread hands to the window, until the tab is free again."""
        assert _wait_until(lambda: [calls.pop(0)() for _ in calls[:]] and False
                           or not tab._busy, timeout=20)
    tab.run = run
    yield tab
    tab._update_queue = []
    for name in ("folder", "asked", "calls", "run"):
        delattr(tab, name)


def test_update_counts_in_a_thread(lib, monkeypatch):
    lib._selected = str(lib.folder)
    names = []
    real = lib._estimate_update
    monkeypatch.setattr(lib, "_estimate_update", lambda *a: names.append(
        threading.current_thread() is threading.main_thread()) or real(*a))
    lib._on_update()
    assert lib._busy and not lib.asked
    assert lib._btn_stop.winfo_manager()
    lib.run()                                           # counting, question, hashing
    lib.run()
    assert names == [False]
    assert "3 images found" in lib.asked[0]
    assert len(lib._lib.load_cache(str(lib.folder))) == 3
    assert not lib._btn_stop.winfo_manager()


def test_stop_while_counting(lib, monkeypatch):
    lib._selected = str(lib.folder)
    go = threading.Event()
    real = lib._estimate_update
    monkeypatch.setattr(lib, "_estimate_update", lambda *a: go.wait(10) and real(*a))
    lib._on_update()
    lib._on_stop()
    go.set()
    lib.run()
    assert not lib.asked and lib._status_lbl["text"] == "Stopped."
    assert not lib._active_stop_flags


def test_stop_keeps_what_is_known_and_drops_the_queue(lib, monkeypatch):
    lib._run_update(lib.folder)
    lib.run()
    for n in range(3):                                  # all three have to be read again
        _photo(lib.folder / f"{n}.jpg", 10 + n)
    known = set(lib._lib.load_cache(str(lib.folder)))
    import scanner
    real = scanner._hash_image

    def hash_image(*args, **kwargs):
        lib._on_stop()
        return real(*args, **kwargs)
    monkeypatch.setattr(scanner, "_hash_image", hash_image)
    monkeypatch.setattr(scanner, "_resolve_thread_count", lambda *_a: 1)
    monkeypatch.setattr(lib, "_on_stop", lambda: (lib.request_stop(),
                                                 setattr(lib, "_update_queue", [])))
    lib._update_queue = [lib.folder]
    lib._run_update(lib.folder)
    lib.run()
    assert set(lib._lib.load_cache(str(lib.folder))) == known
    assert lib._status_lbl["text"].startswith("Stopped. 3 files cached")
    assert not lib._update_queue and not lib._busy


def test_update_all_asks_once_with_every_folder(lib, tmp_path):
    other = _photo(tmp_path / "more" / "x.jpg", 40).parent.resolve()
    for folder in (lib.folder, other):
        library.update_folder(lib._lib, folder, Settings())
    lib._on_update_all()
    lib.run()
    text, = lib.asked
    assert "2 folders" in text and "4 images" in text
    assert "pics" in text and "more" in text


def test_a_short_help_line_does_not_end_in_a_number():
    from info_texts import INFO_TEXTS
    for key, (_title, text) in INFO_TEXTS.items():
        line = app_main._first_sentence(text)
        assert not line[:-1].endswith(("(0", "(1")), key


def test_a_switch_works_while_a_drop_down_is_open():
    """The open list has the focus then, and tkinter does not know that window."""
    top = tk.Toplevel(_get_root())
    choice = tk.StringVar(top, "a")
    top.tk.eval("rename ::focus ::focus_real; proc ::focus args {return .box.popdown.f.l}")
    try:
        ring = app_main._segment_btn(top, "A", choice, "a", None, 8)
        choice.set("b")
        assert str(ring["bg"]) == app_main._M_HINT5
    finally:
        top.tk.eval("rename ::focus {}; rename ::focus_real ::focus")
        top.destroy()
