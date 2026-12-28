"""Questions and notes follow the theme and answer like Windows' own (#3997)."""
from __future__ import annotations

import ast
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

import dialogs
import error_handler
import theme
from test_report_viewer import _get_root
from tk_keys import fire


@pytest.fixture
def root():
    return _get_root()


def _answer(root, ask, act):
    """Open a dialog with *ask*, run *act* on it, return (answer, what act saw)."""
    seen = []

    def _when_open():
        win = next((w for w in root.winfo_children()
                    if isinstance(w, tk.Toplevel) and hasattr(w, "_buttons")), None)
        if win is None:
            root.after(20, _when_open)
            return
        win.update()
        seen.append(act(win))
        if win.winfo_exists():
            win.destroy()
    root.after(20, _when_open)
    return ask(), seen[0]


def _key(key):
    def _do(win):
        # Enter belongs to the button with the focus, Escape to the window.
        fire(win if key == "Escape" else win._buttons[0], key)
    return _do


@pytest.mark.parametrize("ask", [dialogs.askyesno, dialogs.askokcancel])
def test_answers(root, ask):
    call = lambda: ask("T", "Move 3 files?", parent=root)
    assert _answer(root, call, lambda w: w._buttons[0].invoke())[0] is True
    assert _answer(root, call, lambda w: w._buttons[1].invoke())[0] is False
    assert _answer(root, call, _key("Return"))[0] is True
    assert _answer(root, call, _key("Escape"))[0] is False
    assert _answer(root, call, lambda w: w.destroy())[0] is False


def test_the_keyboard_reaches_no(root):
    def act(win):
        moved = []
        win._buttons[1].focus_set = lambda: moved.append(1)
        fire(win._buttons[0], "Right")
        fire(win._buttons[1], "Return")
        return moved == [1]
    assert _answer(root, lambda: dialogs.askyesno("T", "?", parent=root), act) == (False, True)


@pytest.mark.parametrize("dark", [False, True])
def test_the_colours_follow_the_theme(root, monkeypatch, dark):
    monkeypatch.setattr(error_handler, "_settings",
                        SimpleNamespace(dark_mode=dark, developer_mode=False))
    _, bg = _answer(root, lambda: dialogs.askyesno("T", "?", parent=root),
                    lambda w: str(w.cget("bg")))
    assert bg == theme.get_palette(dark)["CARD_BG"]


@pytest.mark.parametrize("tell", [dialogs.showinfo, dialogs.showwarning, dialogs.showerror])
def test_notes_have_one_button(root, tell):
    _, texts = _answer(root, lambda: tell("T", "text", parent=root),
                       lambda w: [b.cget("text") for b in w._buttons])
    assert texts == ["OK"]


def test_no_window_uses_the_white_boxes():
    for path in ROOT.glob("*.py"):
        if path.name in ("dialogs.py", "error_handler.py"):     # their fallback
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "tkinter":
                # _native_box: the message at the start that a component is
                # missing, which the app's own window may need as well
                assert not [a for a in node.names if a.name == "messagebox"
                            and a.asname != "_native_box"], path.name


@pytest.mark.parametrize("key, answer", [("y", True), ("Y", True), ("n", False), ("N", False)])
def test_letters_answer_yes_and_no(root, key, answer):
    """The boxes of Windows did this."""
    assert _answer(root, lambda: dialogs.askyesno("T", "Move 3 files?", parent=root),
                   lambda win: fire(win, f"KeyPress-{key}"))[0] is answer
