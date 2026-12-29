"""tests/test_ui_look.py -- colours, icons and the review cards.

The look is set in three layers (theme.py, ttkbootstrap, the widgets).  These
tests cover the places where one layer used to overwrite another, and the texts
that help to decide about a group.
"""
import ast
import importlib
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(Path(__file__).parent))

import theme
import ui_icons
from test_report_viewer import _get_root, _make_group, _make_viewer, _wait_until
from test_scan_options import _texts
from tk_keys import fire


@pytest.fixture(scope="module")
def app():
    import main
    app = main.App(_get_root())
    app.root.update_idletasks()
    return app


@pytest.fixture
def root(app):
    return app.root


# ── theme and ttkbootstrap ────────────────────────────────────────────────────

@pytest.mark.parametrize("cls", [tk.Frame, tk.Label, tk.Button, tk.Radiobutton,
                                 tk.Checkbutton, tk.Canvas, tk.Text, tk.Entry])
def test_colours_given_to_a_widget_are_kept(root, cls):
    widget = cls(root, bg="#123456")
    assert str(widget.cget("bg")) == "#123456"
    widget.destroy()


def test_the_apps_own_ttk_styles_are_used(app):
    for name in ("Page.TFrame", "Page.TLabel"):
        cls = ttk.Frame if name.endswith("Frame") else ttk.Label
        assert str(cls(app.root, style=name).cget("style")) == name
    page = ttk.Style().lookup("Page.TFrame", "background")
    assert page == theme.get_palette(False)["BG"] != ttk.Style().lookup("TFrame", "background")


def test_table_rows_and_tabs_keep_their_size_after_the_build(app):
    app.root.update()
    style = ttk.Style()
    assert int(str(style.lookup("Treeview", "rowheight"))) == 42
    assert "14" in str(style.lookup("App.TNotebook.Tab", "font"))


def test_both_palettes_have_the_same_tokens():
    assert set(theme.get_palette(True)) == set(theme.get_palette(False))


def ratio(a, b):
    """WCAG contrast of two colours."""
    def lum(c):
        ch = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("dark", [False, True])
def test_captions_are_readable_on_a_card(dark):
    p = theme.get_palette(dark)
    for token in ("TEXT1", "TEXT2", "HINT", "HINT2", "HINT3", "HINT4", "HINT5"):
        assert ratio(p[token], p["CARD_BG"]) >= 4.5, token
    assert ratio(p["UNSURE_FG"], p["UNSURE_TINT"]) >= 4.5
    for token in ("WARNING", "SUCCESS", "ERROR"):
        assert ratio(theme.on_colour(p[token]), p[token]) >= 3.0, token


@pytest.mark.parametrize("dark", [False, True])
def test_buttons_headers_and_panes_are_readable(dark):
    p = theme.get_palette(dark)
    for bg in ("BTN_PRIMARY", "BTN_SUCCESS", "BTN_ERROR", "BTN_WARNING",
               "RV_REVERT_BG", "RV_CALIB_BG"):
        assert ratio("#FFFFFF", p[bg]) >= 4.5, bg
    for fg, bg in (("ERROR", "ERROR_TINT"), ("SUCCESS", "SUCCESS_TINT"),
                   ("TEXT3", "ERROR_TINT"), ("DEV_TITLE_FG", "DEV_BG"),
                   ("HEADER_SUBTITLE", "HEADER_BG"), ("RV_HEADER_STATS", "HEADER_BG"),
                   ("HERO_VERSION_FG", "HERO_BG"), ("HERO_SUBTLE_FG", "HERO_BG")):
        assert ratio(p[fg], p[bg]) >= 4.5, (fg, bg)
    assert ratio(theme.on_colour(p["AMBER"]), p["AMBER"]) >= 4.5
    assert ratio(p["DISABLED_FG"], p["DISABLED"]) >= 3.4        # switched off
    assert ratio(p["OPTION_OFF"], p["CARD_BG"]) >= 4.3


BUTTON_MODULES = ["main", "library_tab", "calibration_window", "report_viewer"]


@pytest.mark.parametrize("name", BUTTON_MODULES)
def test_buttons_with_white_text_do_not_use_the_pale_text_colours(name):
    """In dark mode ACCENT, SUCCESS, ERROR and WARNING are pale: they are for
    text.  A button that keeps the default white text needs a BTN_ colour."""
    pale = {"_ACCENT", "_ERROR", "_WARNING", "_SUCCESS", "_M_PRIMARY", "_M_ERROR",
            "_M_WARNING", "_M_SUCCESS", "_M_AMBER"}
    bad = []
    for node in ast.walk(ast.parse((ROOT_DIR / f"{name}.py").read_text("utf-8"))):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_mat_btn"):
            continue
        named = {k.arg: k.value for k in node.keywords}
        colour = named.get("bg") or (node.args[3] if len(node.args) > 3 else None)
        if "fg" not in named and len(node.args) < 5 and getattr(colour, "id", "") in pale:
            bad.append(f"{name}.py:{node.lineno} {colour.id}")
    assert not bad, bad


@pytest.mark.parametrize("name", BUTTON_MODULES)
def test_a_switched_off_button_shows_its_own_text_colour(root, name):
    module = importlib.import_module(name)
    btn = module._mat_btn(root, "Prev", lambda: None, "#1565C0")
    module._mat_disable(btn)
    assert str(btn.cget("disabledforeground")) == str(btn.cget("fg"))
    btn.destroy()


def test_counts_read_naturally():
    from info_texts import count_of
    assert [count_of(n, "file") for n in (0, 1, 2, 1200)] == [
        "0 files", "1 file", "2 files", "1,200 files"]


def test_the_review_screen_follows_the_theme():
    import report_viewer as rv
    try:
        for dark in (True, False):
            rv._apply_theme(dark)
            p = theme.get_palette(dark)
            assert (rv._M_UNSURE_TINT, rv._M_UNSURE_FG, rv._M_WARNING_TINT) == (
                p["UNSURE_TINT"], p["UNSURE_FG"], p["WARNING_TINT"])
    finally:
        rv._apply_theme(False)


def test_the_chosen_half_of_a_switch_has_white_text(root):
    import main
    var = tk.StringVar(root, value="a")
    a, b = (main._segment_btn(root, t, var, t, lambda: None, 8).winfo_children()[0]
            for t in "ab")
    assert str(a.cget("fg")) == "#FFFFFF" != str(b.cget("fg"))
    var.set("b")
    assert str(b.cget("fg")) == "#FFFFFF" != str(a.cget("fg"))
    a.destroy()
    b.configure(state="disabled")               # while a scan runs
    assert str(b.cget("disabledforeground")) == "#FFFFFF"
    b.destroy()
    var.set("a")                                # traces are gone with the widgets


# ── icons ─────────────────────────────────────────────────────────────────────

def test_split_symbol():
    assert ui_icons.split_symbol("\U0001f5d1  Delete") == ("\U0001f5d1", "Delete")
    assert ui_icons.split_symbol("\u2699\ufe0f  Settings") == ("\u2699", "Settings")
    assert ui_icons.split_symbol("Start") == ("", "Start")
    assert ui_icons.split_symbol("") == ("", "")


needs_font = pytest.mark.skipif(ui_icons._font(12) is None, reason="no Windows icon font")


@needs_font
def test_icon_follows_state_and_text(root):
    btn = ui_icons.decorate(tk.Button(root, text="\U0001f5d1  Delete", fg="#ffffff"))
    assert str(btn.cget("text")).strip() == "Delete" and str(btn.cget("image"))
    btn.configure(state=tk.DISABLED)            # Tk would dot-pattern the picture
    assert btn.cget("text") == "Delete" and not str(btn.cget("image"))
    btn.config(state=tk.NORMAL)
    assert str(btn.cget("image"))
    btn.configure(text="Deleting\u2026")
    assert btn.cget("text") == "Deleting\u2026" and not str(btn.cget("image"))
    btn["text"] = "\U0001f5d1  Delete"
    assert str(btn.cget("text")).strip() == "Delete" and str(btn.cget("image"))
    btn.destroy()


@needs_font
def test_icon_does_not_make_the_button_lopsided(root):
    plain = tk.Button(root, text="Delete", padx=16)
    icon = ui_icons.decorate(tk.Button(root, text="\U0001f5d1  Delete", padx=16))
    assert 12 <= icon.winfo_reqwidth() - plain.winfo_reqwidth() <= 36


def test_without_the_font_the_emoji_stays(root, monkeypatch):
    monkeypatch.setattr(ui_icons, "_font", lambda px: None)
    btn = ui_icons.decorate(tk.Button(root, text="\U0001f5d1  Delete"))
    assert btn.cget("text") == "\U0001f5d1  Delete"


# ── review cards ──────────────────────────────────────────────────────────────

def _video_group(ambiguous: bool):
    group = _make_group(1, 2, 0)
    for rec in group.originals + group.previews:
        rec.is_video, rec.duration, rec.width, rec.height = True, 7.2, 1920, 1080
    group.is_ambiguous = ambiguous
    group.ambiguous_reason = "The sound is different." if ambiguous else ""
    return group


def test_an_unsure_group_says_why_and_does_not_promise_the_trash(root):
    viewer = _make_viewer(root, groups=[_video_group(True)])
    texts = " | ".join(_texts(viewer))
    assert "The sound is different." in texts
    assert "2 possible copies" in texts and "tick the ones to move" in texts
    assert "Videos to trash" not in texts
    viewer.destroy()


def test_a_sure_group_still_says_what_goes_to_the_trash(root):
    viewer = _make_viewer(root, groups=[_video_group(False)])
    texts = " | ".join(_texts(viewer))
    assert "2 duplicates" in texts and "Videos to trash" in texts
    assert "possible" not in texts
    viewer.destroy()


def test_video_tiles_show_resolution_length_and_size(root):
    viewer = _make_viewer(root, groups=[_video_group(False)])
    lines = [t for t in _texts(viewer) if "1920×1080" in t]
    assert len(lines) == 3 and all("0:07" in t for t in lines)
    viewer.destroy()


def test_original_and_copy_are_shown_at_the_same_size(root, monkeypatch):
    import report_viewer
    sizes = []
    monkeypatch.setattr(report_viewer.ReportViewer, "_load_thumbnail_async",
                        lambda self, path, label, max_px, **kw: sizes.append(max_px))
    _make_viewer(root, groups=[_make_group(1, 1, 0)]).destroy()
    assert len(sizes) >= 2 and len(set(sizes)) == 1


def test_length_label_works_without_a_known_length(root, monkeypatch):
    """The length on the picture was lost once, when its helper moved."""
    from PIL import Image

    import report_viewer
    import video_match
    import video_scan
    drawn = []
    monkeypatch.setattr(video_scan, "probe", lambda p: video_match.VideoInfo(duration=65.0))
    monkeypatch.setattr(video_scan, "video_thumbnail",
                        lambda *a, **k: Image.new("RGB", (64, 36)), raising=False)
    monkeypatch.setattr(report_viewer, "_composite_duration_label",
                        lambda img, s: drawn.append(s) or img)
    group = _video_group(False)
    for rec in group.originals + group.previews:
        rec.duration = None
    viewer = _make_viewer(root, groups=[group])
    label = tk.Label(viewer)
    viewer._spawn_thumb_thread(group.originals[0].path, label, 64, False,
                               viewer._thumb_batch_id, True)
    assert _wait_until(lambda: 65.0 in drawn)
    viewer.destroy()


def test_long_folder_names_are_shortened_in_the_middle(root):
    from tkinter import font as tkfont

    from report_viewer import _fit_text
    label = tk.Label(root, font=("Segoe UI", 8))
    path = r"Trash folder: D:\Pictures\A very long folder name\Holiday 2026\trash"
    measure = tkfont.Font(font=label.cget("font")).measure
    assert _fit_text(label, path, 2000) == path
    short = _fit_text(label, path, 200)
    assert measure(short) <= 200 and "…" in short
    assert short.startswith("Trash") and short.endswith("trash")


def test_videos_do_not_change_the_photo_threshold(root):
    viewer = _make_viewer(root, groups=[_video_group(False), _make_group(1, 1, 1)])
    assert viewer._is_video_group(0) and not viewer._is_video_group(1)
    viewer._fp_calib_groups = {0}
    viewer._image_vars[(0, "prev", 0)].set(False)
    before = set(viewer.winfo_children())
    viewer._run_fp_calibration()
    popup = next(w for w in viewer.winfo_children() if w not in before)
    texts = " | ".join(_texts(popup))
    assert "0 false-positive images" in texts and "Video groups are left out" in texts
    popup.destroy()
    viewer.destroy()


# ── imports inside functions ──────────────────────────────────────────────────

def test_names_imported_from_our_own_modules_exist():
    """An import inside a function fails only when it runs, and often inside a
    ``try`` that hides it; a moved helper then silently disables a feature."""
    own = {p.stem for p in ROOT_DIR.glob("*.py")}
    missing = []
    for path in ROOT_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module in own:
                module = importlib.import_module(node.module)
                missing += [f"{path.name}:{node.lineno} {node.module}.{a.name}"
                            for a in node.names if not hasattr(module, a.name)]
    assert not missing, missing


def test_nothing_waits_for_the_wmi_service():
    """platform asks it on Python 3.12+; it can hang, and then the window
    never opens and no video is read."""
    code = ("import config, platform, _wmi\n"
            "def never(*a): raise SystemExit('asked the WMI service')\n"
            "_wmi.exec_query = never\n"
            "print(platform.system(), platform.release(), platform.machine())")
    if sys.platform != "win32" or sys.version_info < (3, 12):
        pytest.skip("no WMI in this Python")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=Path(__file__).parent.parent, timeout=60)
    assert done.returncode == 0, done.stderr
    name, release, machine = done.stdout.split()
    assert (name, machine) == ("Windows", os.environ["PROCESSOR_ARCHITECTURE"])
    assert release[0].isdigit(), release        # "11", "2025Server", ...


@pytest.mark.parametrize("dark", [False, True])
def test_locked_text_fields_stay_readable(app, dark):
    """During a scan the folder fields are locked; their paths were very faint."""
    from tkinter import ttk
    import main
    field = "#FFFFFF" if not dark else theme.DARK["CARD_BG"]
    assert ratio(theme.get_palette(dark)["OPTION_OFF"], field) >= 4.0
    for style in ("TEntry", "TCombobox"):
        assert ("disabled", main._M_OPTION_OFF) in [
            tuple(map(str, row)) for row in ttk.Style().map(style, "foreground")]


def test_the_estimate_leaves_out_the_output_folder(app, tmp_path):
    app.out_var.set(str(tmp_path / "out"))
    walk = app._walk_options(app.out_var.get())
    assert (tmp_path / "out").resolve() in walk["skip_paths"]
    assert app._walk_options("  ")["skip_paths"] == ()


def test_pause_and_resume_buttons(app, monkeypatch):
    """Pause asks once, and a resumed scan can be paused again."""
    started = []
    monkeypatch.setattr(app, "_start_scan", lambda resume_state=None: started.append(resume_state))
    app._pause_flag[0] = False
    app._pause_scan()
    assert app._pause_flag[0] and str(app.pause_btn["state"]) == "disabled"
    assert app._phase_label_var.get() == "Pausing…"
    app._is_paused, app._paused_state = True, "state"
    app._resume_in_place()
    assert started == ["state"] and not app._is_paused
    assert "Pause" in app.pause_btn.cget("text")
    app._pause_flag[0] = False
    app.pause_btn.configure(state="normal")
    app.pause_btn.invoke()
    assert app._pause_flag[0]
    app._pause_flag[0] = False
    app.pause_btn.configure(state="normal")


@pytest.mark.parametrize("dark", [True, False])
def test_the_calibration_window_follows_the_theme(root, dark):
    import calibration_window as cw
    from config import Settings
    palette = theme.get_palette(dark)
    cw._apply_theme(dark)
    try:
        panel = cw.CalibrationPanel(root, Settings(), apply_cb=lambda *_a: None)
        assert str(panel.cget("bg")) == palette["BG"]
        assert str(panel._start_btn.cget("bg")) == palette["BTN_SUCCESS"]
        assert str(panel._stop_btn.cget("disabledforeground")) == palette["DISABLED_FG"]
        panel.destroy()
    finally:
        cw._apply_theme(False)


# ── keyboard, status line, wording ────────────────────────────────────────────

def _all(widget, kind):
    for child in widget.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from _all(child, kind)


def test_sliders_work_with_the_keyboard(app):
    slider = next(c for c in _all(app.root, tk.Canvas) if c.bind("<Home>"))
    assert str(slider.cget("takefocus")) == "1"
    drawn = lambda: [slider.coords(i) for i in slider.find_all()]    # noqa: E731
    slider.configure(width=200)
    app.root.update_idletasks()
    states = []
    for key in ("Home", "Right", "End", "Left"):
        assert fire(slider, key) == "break", "the page must not scroll as well"
        app.root.update_idletasks()
        states.append(drawn())
    assert states[0] != states[1] and states[2] != states[3]


def test_the_focus_frame_does_not_move_the_button(app):
    import main
    for make in (tk.Frame, ttk.Frame):
        btn = main._mat_btn(make(app.root), "View Report", lambda: None, "#1565C0")
        assert int(btn.cget("highlightthickness")) == 2
        assert ratio(str(btn.cget("highlightcolor")),
                     str(btn.cget("highlightbackground"))) >= 3.0


def test_results_screens_say_what_a_move_did(app):
    app._say_on_results("Reverting…")
    app._say_on_custom_results("Moving files…")
    assert app._results_status_lbl.cget("text") == "Reverting…"
    assert app._custom_results_status_lbl.cget("text") == "Moving files…"
    app._say_on_results("")
    app._say_on_custom_results("")


def test_remaining_time_reads_naturally():
    from main import _eta_text
    assert _eta_text("~2m 10s") == "~2m 10s remaining"
    assert _eta_text("calculating…") == "calculating…"


def test_nothing_found_does_not_claim_an_empty_folder():
    from main import _nothing_found_text
    assert "minimum size" in _nothing_found_text(0, [])
    assert _nothing_found_text(0, ["2 photos"]) == "None of the files could be read"
    assert "that could be read" in _nothing_found_text(5, ["2 photos"])


# ── About tab ────────────────────────────────────────────────────────────────

def test_the_about_tab_names_the_real_licence_and_one_address():
    import about_tab
    root = Path(__file__).parent.parent
    assert (root / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert "MIT License" in about_tab.APP_COPYRIGHT
    assert "All rights reserved" not in about_tab.APP_COPYRIGHT
    assert about_tab.PRIVACY_URL == "https://katador.net/imagededuper/privacy/"
    assert about_tab.APP_EMAIL in about_tab._PRIVACY_POLICY
    assert f'"{about_tab.APP_EMAIL}"' in (
        root / "installer" / "installer.iss").read_text(encoding="utf-8-sig")
