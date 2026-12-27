"""
ui_icons.py -- crisp symbols for buttons and labels.

Colour emoji in a small bold button text are drawn by Tk as one-colour shapes,
and at 9 pt a globe, a clipboard or a cat is just a blob.  Windows ships an
icon font made for this size, so :func:`decorate` swaps a leading emoji for
the matching icon.  The words of the button are never touched, and when the
font is missing (other systems) the emoji simply stays.
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import font as tkfont
from functools import lru_cache
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except ImportError:                                      # pragma: no cover
    Image = None  # type: ignore[assignment]

# leading symbol -> code point in Segoe Fluent Icons / Segoe MDL2 Assets
GLYPHS = {
    "\U0001f4cb": "\uf0e3",   # clipboard
    "\U0001f310": "\ue774",   # globe
    "\U0001f5d1": "\ue74d",   # bin
    "\U0001f4cc": "\ue718",   # pin
    "\U0001f4e6": "\ue74d",   # box: moves files to the trash folder
    "\U0001f4c1": "\ue8b7",   # folder
    "\U0001f6ab": "\ue733",   # no entry
    "\U0001f419": "\ue943",   # octopus: source code on GitHub
    "\U0001f527": "\ue90f",   # wrench
    "\U0001f3ac": "\ue714",   # clapper: video
    "\u2699": "\ue713",       # gear
    "\u2709": "\ue715",       # envelope
    "\u27f3": "\ue72c",       # refresh
    "\u21ba": "\ue895",       # update
    "\u27f2": "\ue7a7",       # undo
    "\u21a9": "\ue7a7",       # undo
}
_FONTS = ("SegoeIcons.ttf", "segmdl2.ttf")


@lru_cache(maxsize=16)
def _font(px: int):
    folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in _FONTS:
        try:
            return ImageFont.truetype(str(folder / name), px)
        except Exception:
            continue
    return None


def split_symbol(text: str) -> "tuple[str, str]":
    """``"<emoji>  Delete"`` -> ``(<emoji>, "Delete")``; ("", text) if none."""
    bare = text.lstrip()
    if bare[:1] in GLYPHS:
        return bare[0], bare[1:].lstrip("\ufe0f ")
    return "", text


def render(symbol: str, colour: str, px: int, left: int = 0) -> "Image.Image | None":
    """The icon for *symbol* on a transparent ground, *left* px of it empty."""
    font = _font(px) if Image is not None else None
    if font is None or symbol not in GLYPHS:
        return None
    icon = Image.new("RGBA", (left + px, px), (0, 0, 0, 0))
    ImageDraw.Draw(icon).text((left + px / 2, px / 2), GLYPHS[symbol], font=font,
                              fill=colour, anchor="mm")
    return icon


def decorate(widget: tk.Widget, font_size: int = 9) -> tk.Widget:
    """Replace the leading emoji of a tk.Button or tk.Label by a drawn icon.

    The icon follows later ``configure`` calls: a new text colour redraws it,
    a new text replaces it, and a disabled button shows its words only (Tk
    covers the picture of a disabled button with a dot pattern).
    """
    symbol, words = split_symbol(str(widget.cget("text")))
    if not symbol or _font(12) is None:
        return widget
    configure = widget.configure
    px = max(10, round(font_size * 1.35 * widget.winfo_fpixels("1p")))
    # Tk puts padx on both sides of the picture as well.  Half of it, with the
    # other half drawn into the picture and added after the words, keeps the
    # button's outer space and brings icon and words together.
    pad = widget.winfo_pixels(widget.cget("padx"))
    half = pad // 2 if pad >= 8 else 0
    space = max(1, tkfont.Font(font=widget.cget("font")).measure(" "))
    state = {"symbol": symbol, "words": words}
    # A picture makes the button a little lower or higher than its words alone;
    # the inner space evens that out, or a row of buttons looks crooked.
    pady = widget.winfo_pixels(widget.cget("pady"))
    even: "list[int]" = []

    def draw() -> None:
        plain = str(widget.cget("state")) == "disabled"
        symbol, words = state["symbol"], state["words"]
        if plain or not symbol:
            configure(image="", compound=tk.NONE, text=words, padx=pad, pady=pady)
            return
        rgb = widget.winfo_rgb(str(widget.cget("fg")))
        icon = render(symbol, "#%02x%02x%02x" % tuple(c >> 8 for c in rgb), px, half)
        widget._icon_image = ImageTk.PhotoImage(icon, master=widget)  # keep a reference
        configure(image=widget._icon_image, compound=tk.LEFT, padx=pad - half,
                  text=words + " " * round(half / space))
        if not even:
            with_icon = widget.winfo_reqheight()
            configure(image="", compound=tk.NONE)
            even.append(max(0, pady + (widget.winfo_reqheight() - with_icon) // 2))
            configure(image=widget._icon_image, compound=tk.LEFT)
        configure(pady=even[0])

    def configure_and_draw(cnf=None, **kw):
        result = configure(cnf, **kw)
        changed = {**(cnf if isinstance(cnf, dict) else {}), **kw}
        if "text" in changed:
            state["symbol"], state["words"] = split_symbol(str(changed["text"]))
        if changed.keys() & {"text", "state", "fg", "foreground"}:
            draw()
        return result

    draw()
    widget.configure = widget.config = configure_and_draw  # type: ignore[method-assign]
    return widget
