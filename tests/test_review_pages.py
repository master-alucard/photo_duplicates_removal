"""Everything in the review can be reached, and it stays where it was (#4021)."""
from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import config
import main as app_main
import report_viewer
from config import Settings
from report_viewer import ReportViewer
from scanner import DuplicateGroup
from test_report_viewer import _get_root, _make_record, _wait_until
from test_revert_and_recycle_bin import app, window                     # noqa: F401


def _rec(name: str):
    return _make_record(f"/fake/{name}.jpg")


@pytest.fixture
def show(monkeypatch):
    """Builds a review *width* wide."""
    tops = []

    def _show(groups, solo=(), page_size=20, width=1000, **more):
        top = tk.Toplevel(_get_root())
        tops.append(top)
        # Tk lays out no hidden window: transparent, without a frame and off the
        # screen it is not seen either.
        top.attributes("-alpha", 0.0)
        top.overrideredirect(True)
        top.geometry(f"{width}x700+9000+9000")
        settings = Settings()
        settings.report_page_size = page_size
        view = ReportViewer(top, groups, settings=settings, solo_originals=list(solo), **more)
        view.pack(fill=tk.BOTH, expand=True)
        top.tk.call("wm", "deiconify", top)
        assert _wait_until(lambda: _settle(view) or view._canvas.winfo_width() > width - 40)
        return view
    monkeypatch.setattr(ReportViewer, "_load_thumbnail_async", lambda *_a, **_k: None)
    yield _show
    for top in tops:
        top.destroy()


def _tiles(widget) -> list:
    """The tiles with a picture, each with its right edge and its limit."""
    found = []
    for child in widget.winfo_children():
        if child.winfo_manager() == "grid" and child.master.winfo_manager() == "pack" \
                and any(isinstance(w, tk.Label) and w.cget("image")
                        for w in child.winfo_children()):
            found.append(child)
        found += _tiles(child)
    return found


@pytest.mark.parametrize("width, per_row", [(1000, 2), (1160, 3)])
def test_no_duplicate_is_cut_off(show, width, per_row):
    group = DuplicateGroup([_rec("a")], [_rec(f"d{n}") for n in range(5)])
    view = show([group], width=width)
    tiles = _tiles(view._inner_frame)
    assert len(tiles) == 6
    edge = view._canvas.winfo_rootx() + view._canvas.winfo_width()
    for tile in tiles:
        assert tile.winfo_rootx() + tile.winfo_width() <= edge
        assert tile.winfo_x() + tile.winfo_width() <= tile.master.winfo_width()
    copies = [t for t in tiles if t.master is not tiles[0].master]
    assert max(int(t.grid_info()["column"]) for t in copies) + 1 == per_row


def test_the_rows_follow_the_window(show):
    group = DuplicateGroup([_rec("a")], [_rec(f"d{n}") for n in range(5)])
    view = show([group], width=1160)
    view.winfo_toplevel().geometry("1000x700")
    assert _wait_until(lambda: view.update() or view._canvas.winfo_width() < 1000)
    _settle(view)
    for tile in _tiles(view._inner_frame):
        assert tile.winfo_x() + tile.winfo_width() <= tile.master.winfo_width()


def test_long_names_are_not_cut_off(show):
    group = DuplicateGroup([_rec("a")], [_rec("a very long name of a photo " * 3 + str(n))
                                         for n in range(4)])
    for tile in _tiles(show([group], width=1160)._inner_frame):
        assert tile.winfo_x() + tile.winfo_width() <= tile.master.winfo_width()


# ── unique files ─────────────────────────────────────────────────────────────

def _shown(view) -> "list[str]":
    return [p.stem for p in view._manual_tile_frames]


def test_unique_files_have_pages(show):
    view = show([DuplicateGroup([_rec("a")], [_rec("b")])],
                solo=[_rec(f"u{n:02}") for n in range(45)])
    assert view._total_pages() == 1 + 3
    assert view._page_info_var.get().endswith("unique files on pages 2–4")
    seen = []
    view._toggle_unique_page()
    for _ in range(3):
        assert view._is_unique_page(view._current_page)
        assert "Groups" in view._unique_btn["text"]
        seen += _shown(view)
        view._next_page()
    assert seen == [f"u{n:02}" for n in range(45)]
    assert view._current_page == 3
    view._toggle_unique_page()
    assert view._current_page == 0


def test_ticks_belong_to_the_same_file_on_every_page(show):
    view = show([], solo=[_rec(f"u{n:02}") for n in range(45)])
    view._manual_used_paths.add(_rec("u03").path)
    view._render_page(view._unique_page_index() + 1)
    assert _shown(view) == [f"u{n:02}" for n in range(21, 41)]
    box = next(w for w in _all(view._manual_tile_frames[_rec("u21").path])
               if isinstance(w, tk.Checkbutton))
    before = view._solo_vars[21].get()
    box.invoke()
    assert view._solo_vars[21].get() != before


def _all(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _all(child)


def test_a_range_can_cross_pages(show):
    view = show([], solo=[_rec(f"u{n:02}") for n in range(45)])
    first = view._unique_page_index()
    view._render_page(first)
    view._manual_trash_toggle_shift(SimpleNamespace(state=0), _rec("u18").path)
    view._render_page(first + 1)
    view._manual_trash_toggle_shift(SimpleNamespace(state=1), _rec("u22").path)
    assert sorted(p.stem for p in view._manual_trash_selected) == [
        "u18", "u19", "u20", "u21", "u22"]
    view._render_page(first)
    assert int(view._manual_tile_frames[_rec("u19").path]["highlightthickness"]) == 3


def test_the_page_size_keeps_the_place(show, monkeypatch):
    monkeypatch.setattr(config, "save_settings", lambda *_a: None)
    view = show([DuplicateGroup([_rec("a")], [_rec("b")])],
                solo=[_rec(f"u{n:03}") for n in range(120)])
    view._render_page(view._unique_page_index() + 3)            # from u060
    view._page_size_var.set("50")
    assert "u060" in _shown(view)


def test_the_last_unique_page_can_disappear(show):
    view = show([], solo=[_rec(f"u{n:02}") for n in range(21)])
    view._last_page()
    assert _shown(view) == ["u20"]
    view._manual_used_paths.add(_rec("u20").path)
    view._render_page(view._current_page)
    assert len(_shown(view)) == 20 and view._on_unique_page


# ── the place on the page ────────────────────────────────────────────────────

def _settle(view) -> None:
    for _ in range(5):
        view.update()


def test_drawing_a_page_again_keeps_the_place(show):
    view = show([DuplicateGroup([_rec(f"a{n}")], [_rec(f"b{n}")]) for n in range(12)])
    view._canvas.yview_moveto(0.5)
    before = view._canvas.canvasy(0)
    assert before > 300
    view._restore_review()                                      # "Back to Review"
    _settle(view)
    assert abs(view._canvas.canvasy(0) - before) < 5
    view._on_revert_done("Reverted.", [])
    _settle(view)
    assert abs(view._canvas.canvasy(0) - before) < 5


def test_another_page_starts_at_the_top_and_groups_where_they_were(show):
    view = show([DuplicateGroup([_rec(f"a{n}")], [_rec(f"b{n}")]) for n in range(12)],
                solo=[_rec("u")], page_size=10)
    view._canvas.yview_moveto(0.5)
    before = view._canvas.canvasy(0)
    view._toggle_unique_page()
    _settle(view)
    assert view._canvas.canvasy(0) == 0
    view._toggle_unique_page()
    _settle(view)
    assert abs(view._canvas.canvasy(0) - before) < 5
    view._next_page()
    _settle(view)
    assert view._canvas.canvasy(0) == 0


# ── folder and report ────────────────────────────────────────────────────────

def test_the_changed_folder_is_saved(show, monkeypatch, tmp_path):
    saved, told = [], []
    monkeypatch.setattr(config, "save_settings", lambda s, _path: saved.append(s.out_folder))
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **_k: str(tmp_path))
    view = show([], folder_cb=told.append)
    view._on_change_folder()
    assert saved == told == [str(tmp_path)]


def test_the_window_knows_the_changed_folder(app, monkeypatch, tmp_path):
    """It saves its own fields, so the old folder came back."""
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **_k: str(tmp_path / "new"))
    monkeypatch.setattr(config, "save_settings", lambda *_a: None)
    app._embed_report_viewer([], [], [], str(tmp_path / "out"), lambda _p: None)
    viewer, = (w for w in app._results_viewer_host.winfo_children()
               if isinstance(w, ReportViewer))
    old = app.out_var.get()
    viewer._on_change_folder()
    assert app.out_var.get() == str(tmp_path / "new")
    app.out_var.set(old)
    viewer.destroy()


@pytest.mark.parametrize("tab", ["scan", "compare"])
def test_a_deleted_report_gives_an_answer(app, tmp_path, tab):
    gone = tmp_path / "report.html"
    app.report_path = app._custom_report_path = gone
    (app._open_browser_report if tab == "scan" else app._custom_open_browser_report)()
    assert app.notes == [("HTML Report",
                          "The report file is no longer there. Use View Report.")]
