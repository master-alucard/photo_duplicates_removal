"""Press keys in tests without the keyboard focus of the desktop.

Tk drops generated key events while no window of the program has the focus, so
on a PC in use, or a build server, they never arrive.  This runs the functions
bound to the key the way Tk would.
"""
from __future__ import annotations

import re
import tkinter as tk


def fire(bound_to: tk.Misc, key: str, widget: "tk.Misc | None" = None) -> str:
    """Run what *bound_to* has bound to *key*; *widget* has the focus."""
    script = bound_to.bind(f"<{key}>")
    assert script, f"nothing is bound to {key}"
    # The order of tkinter's own substitutions: # b f h k s t w x y A E K N W T X Y D
    args = ["0"] * 19
    args[10], args[12], args[14], args[15] = "", key, str(widget or bound_to), "2"
    answer = ""
    for name in re.findall(r"\[(\S+) %#", script):
        answer = str(bound_to.tk.call(name, *args)) or answer
        if answer == "break":
            break
    return answer
