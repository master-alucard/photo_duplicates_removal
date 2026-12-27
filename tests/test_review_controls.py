"""The review by wheel and keyboard, and its result panel (#3993)."""
from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import theme
from test_report_viewer import _get_root, _make_viewer
from tk_keys import fire


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


@pytest.fixture
def viewer():
    """A review of 30 groups.  conftest.py keeps all windows hidden, so the
    review is told that it is on screen."""
    root = _get_root()
    root.geometry("1000x700")
    v = _make_viewer(root, n_groups=30, page_size=5)
    v.pack(fill=tk.BOTH, expand=True)
    v.winfo_ismapped = lambda: True
    root.update()
    yield v
    v.destroy()
    root.update()


def _press(viewer, key: str, on=None) -> None:
    fire(viewer.winfo_toplevel(), key, on or viewer._canvas)
    viewer.update()


def test_every_button_of_the_bar_is_whole_in_the_smallest_window(viewer):
    bar = viewer._nav_bar_frame.pack_slaves()
    needed = 0
    for w in bar[:-1]:
        pad = w.pack_info()["padx"]
        needed += w.winfo_reqwidth() + (sum(pad) if isinstance(pad, tuple) else 2 * pad)
    assert needed < 1000
    # Packed last, so the text gives way and not a button.
    assert bar[-1] is viewer._page_info_lbl
    assert viewer._page_info_var.get().startswith("Page 1 of 6")


def test_keys_scroll_and_turn_pages(viewer):
    top = lambda: viewer._canvas.canvasy(0)
    _press(viewer, "Down")
    assert top() == 60
    _press(viewer, "Next")
    assert top() > 60
    _press(viewer, "Home")
    assert top() == 0
    _press(viewer, "End")
    assert top() > 60
    _press(viewer, "Right")
    assert viewer._current_page == 1
    _press(viewer, "Left")
    assert viewer._current_page == 0


def test_text_fields_keep_their_keys(viewer):
    entry = tk.Entry(viewer._nav_bar_frame)
    entry.pack(side=tk.LEFT)
    viewer.update()
    _press(viewer, "Right", on=entry)
    _press(viewer, "Down", on=entry)
    assert viewer._current_page == 0 and viewer._canvas.canvasy(0) == 0


def test_a_closed_review_takes_no_keys(viewer):
    second = _make_viewer(_get_root(), n_groups=30, page_size=5)
    second.destroy()
    _press(viewer, "Right")
    assert viewer._current_page == 1


def test_a_long_result_can_be_read_to_the_end(viewer):
    errors = [f"photo {n}.jpg: in use" for n in range(300)]
    viewer._show_results_panel(3, 0, errors, trash_dir=Path("x/trash"),
                               trashed_paths=[Path(f"p{n}.jpg") for n in range(5000)])
    viewer.update()
    boxes = [w for w in _walk(viewer._results_frame) if isinstance(w, tk.Text)]
    assert boxes[0].get("1.0", "end-1c").splitlines()[-1] == "•  photo 299.jpg: in use"
    toggle = next(w for w in _walk(viewer._results_frame)
                  if isinstance(w, tk.Button) and "Show 5,000 files" in w.cget("text"))
    toggle.invoke()
    viewer.update()
    canvas = viewer._results_canvas
    canvas.configure(scrollregion=(0, 0, 900, 3000))    # longer than the window
    viewer._on_mousewheel(SimpleNamespace(delta=-120))
    assert canvas.canvasy(0) == 100
    _press(viewer, "End", on=canvas)
    assert canvas.yview()[1] == 1.0
    assert viewer._canvas.canvasy(0) == 0       # the page below stays
    lines = [w for w in _walk(viewer._results_frame) if isinstance(w, tk.Text)][-1]
    assert lines.get("1.0", "end-1c").splitlines()[-1] == "•  p4999.jpg"


def test_a_short_result_stays_where_it_is(viewer):
    viewer._show_results_panel(1, 0, [], trash_dir=Path("x/trash"))
    viewer.update()
    viewer._on_mousewheel(SimpleNamespace(delta=120))
    assert viewer._results_canvas.canvasy(0) == 0


def test_the_focus_ring_can_be_seen(viewer):
    def light(colour):
        r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
        return (r + g + b) / 3
    for btn in (viewer._apply_btn, viewer._bulk_btn, viewer._next_btn):
        around = str(btn.master.cget("bg"))
        assert btn.cget("highlightthickness") >= 2
        assert str(btn.cget("highlightcolor")) == theme.on_colour(around)
        assert abs(light(str(btn.cget("highlightcolor"))) - light(around)) > 100


@pytest.mark.parametrize("videos, label", [(True, "Phase 3/7: Videos…"),
                                           (False, "Phase 3/6: Comparing…")])
def test_every_phase_has_its_number(videos, label):
    names = [n for n in app_main.PHASE_NAMES if n != "Videos" or videos]
    shown = []
    tab = SimpleNamespace(
        _phase_names=names, _tracker=app_main.PhaseTracker(names),
        _pending_progress=("x", 0, 5, "Videos" if videos else "Comparing"),
        _check_sleep_gap=lambda _t: None, _phase_label_var=SimpleNamespace(set=shown.append),
        _progress_bar=type("Bar", (dict,), {"stop": lambda self: None})(),
        _scan_phase_flash=SimpleNamespace(trigger=lambda: None),
        _eta_var=SimpleNamespace(set=lambda _t: None), _update_detail_log=lambda: None)
    app_main.App._flush_progress_cb(tab)
    assert shown == [label]
