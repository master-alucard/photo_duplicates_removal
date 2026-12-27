"""tests/test_review_unsure_groups.py -- groups the scan was not sure about.

They start un-ticked: Move Duplicates may only touch what was confirmed by the
scan or ticked by the user.
"""
import sys
import tkinter as tk
from tkinter import ttk
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from test_report_viewer import _get_root, _make_group, _make_viewer


@pytest.fixture(scope="module")
def root():
    return _get_root()


@pytest.fixture
def move(monkeypatch):
    """Runs Move Duplicates without touching files; returns the chosen names."""
    import report_viewer
    chosen: list = []

    def _run(viewer) -> "list[str]":
        chosen.clear()

        def _confirm(*_a, **_k):
            return True
        for name in ("askyesno", "askokcancel"):
            monkeypatch.setattr(report_viewer.messagebox, name, _confirm, raising=False)
        for name in ("showinfo", "showwarning"):
            monkeypatch.setattr(report_viewer.messagebox, name, _confirm, raising=False)
        spare = report_viewer._spare_last_copies

        def _capture(groups, paths):
            chosen.extend(spare(groups, paths))
            return []
        monkeypatch.setattr(report_viewer, "_spare_last_copies", _capture)
        try:
            viewer._on_apply()
        finally:
            monkeypatch.setattr(report_viewer, "_spare_last_copies", spare)
        return sorted(p.name for p in chosen)
    return _run


def _groups(n_sure=1, n_unsure=1):
    groups = [_make_group(1, 1, i) for i in range(n_sure + n_unsure)]
    for g in groups[n_sure:]:
        g.is_ambiguous, g.ambiguous_reason = True, "One copy has no sound."
    return groups


def test_unsure_groups_start_unticked(root, move):
    v = _make_viewer(root, groups=_groups())
    assert v._group_vars[0].get() and not v._group_vars[1].get()
    assert move(v) == ["g0_prev_0.jpg"]


def test_also_on_pages_nobody_opened(root, move):
    v = _make_viewer(root, groups=_groups(2, 2), page_size=1)
    assert 3 not in v._group_vars
    assert move(v) == ["g0_prev_0.jpg", "g1_prev_0.jpg"]


def test_ticking_one_file_is_enough(root, move):
    v = _make_viewer(root, groups=_groups())
    boxes = [w for w in _walk(v) if isinstance(w, (tk.Checkbutton, ttk.Checkbutton))
             and str(w.cget("variable")) == str(v._image_vars[(1, "prev", 0)])]
    assert boxes, "the file has a check box"
    boxes[0].invoke()
    assert v._group_vars[1].get()
    assert move(v) == ["g0_prev_0.jpg", "g1_prev_0.jpg"]


def _walk(w):
    for c in w.winfo_children():
        yield c
        yield from _walk(c)


def test_untouched_unsure_groups_say_nothing_to_calibration(root):
    v = _make_viewer(root, groups=_groups())
    assert v._is_undecided(1) and not v._is_undecided(0)
    v._group_vars[1].set(True)
    assert not v._is_undecided(1)


class TestSpareLastCopies:
    @staticmethod
    def _run(groups, names):
        from report_viewer import _spare_last_copies
        return [p.name for p in _spare_last_copies(groups, [Path(n) for n in names])]

    @staticmethod
    def _g(kept, offered):
        from types import SimpleNamespace as NS
        return NS(originals=[NS(path=Path(n)) for n in kept],
                  previews=[NS(path=Path(n)) for n in offered])

    def test_repeats_are_listed_once(self):
        assert self._run([self._g("a", "b")], ["b", "b"]) == ["b"]

    def test_two_groups_cannot_remove_every_copy(self):
        # "b" is offered in one group and the file kept in the next.
        groups = [self._g("a", "b"), self._g("b", "c")]
        assert self._run(groups, ["b", "c"]) == ["c"]
        assert self._run(groups, ["c"]) == ["c"]
        assert self._run(groups, ["b"]) == ["b"]

    def test_keep_and_trash_swapped_in_one_group(self):
        assert self._run([self._g("a", "b")], ["a"]) == ["a"]
        assert self._run([self._g("a", "b")], ["a", "b"]) == ["b"]
