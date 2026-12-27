"""
dialogs.py -- the questions and notes of tkinter.messagebox in the app's look.

Windows draws its own message boxes white, also in dark mode.  Import this
module under the same name; functions, arguments and results are the same:

    import dialogs as messagebox
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox as _native
from typing import Optional

import error_handler


def _ask(native: str, title: str, message: str, parent: "Optional[tk.Misc]",
         kind: str, yes: str, no: str) -> bool:
    """Two buttons.  Enter takes the focused one, *yes* to begin with, as in
    Windows; Escape and the close button mean *no*."""
    try:
        return bool(error_handler.show_note(
            parent, title, message, kind=kind, buttons=((yes, True), (no, False))))
    except tk.TclError:
        return bool(getattr(_native, native)(title, message, parent=parent))


def askyesno(title: str, message: str, parent: "Optional[tk.Misc]" = None) -> bool:
    return _ask("askyesno", title, message, parent, "question", "Yes", "No")


def askokcancel(title: str, message: str, parent: "Optional[tk.Misc]" = None) -> bool:
    return _ask("askokcancel", title, message, parent, "question", "OK", "Cancel")


def _tell(native: str, title: str, message: str, parent: "Optional[tk.Misc]",
          kind: str) -> None:
    try:
        error_handler.show_note(parent, title, message, kind=kind)
    except tk.TclError:
        getattr(_native, native)(title, message, parent=parent)


def showinfo(title: str, message: str, parent: "Optional[tk.Misc]" = None) -> None:
    _tell("showinfo", title, message, parent, "info")


def showwarning(title: str, message: str, parent: "Optional[tk.Misc]" = None) -> None:
    _tell("showwarning", title, message, parent, "warning")


def showerror(title: str, message: str, parent: "Optional[tk.Misc]" = None) -> None:
    _tell("showerror", title, message, parent, "error")
