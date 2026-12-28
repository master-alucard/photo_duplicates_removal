"""
theme.py — Material Design 3 light and dark colour palettes.

Each palette is a plain dict keyed by semantic token names.
Modules import this and use ``apply_theme()`` to overwrite their
module-level colour constants before the UI is built.
"""

from __future__ import annotations

LIGHT = {
    "ACCENT":        "#1565C0",
    "ACCENT_DARK":   "#0D47A1",
    "ACCENT_TINT":   "#E8EFF9",
    "BG":            "#F4F4F5",
    "CARD_BG":       "#FFFFFF",
    "SUCCESS":       "#2E7D32",
    "ERROR":         "#C62828",
    "WARNING":       "#BF360C",
    "AMBER":         "#F57F17",
    "DIVIDER":       "#DDE1E6",
    "TEXT1":         "#1B1B1F",
    "TEXT2":         "#49454F",
    "TEXT3":         "#666666",
    "DISABLED":      "#C4C7C5",
    "SURFACE1":      "#F5F5F5",
    "SURFACE2":      "#EEEEEE",
    "SURFACE3":      "#E0E0E0",
    "ON_PRIMARY":    "#FFFFFF",
    # button backgrounds (saturated, always works with white text)
    "BTN_PRIMARY":   "#1565C0",
    "BTN_SUCCESS":   "#2E7D32",
    "BTN_ERROR":     "#C62828",
    "BTN_WARNING":   "#BF360C",
    "BTN_SECONDARY": "#546E7A",
    # semantic aliases used by sub-modules
    "PRIMARY_TINT":  "#E8EFF9",
    "SUCCESS_TINT":  "#E8F5E9",
    "ERROR_TINT":    "#FFE4E6",
    "WARNING_TINT":  "#FFE6C2",
    "UNSURE_TINT":   "#FFF3E0",   # groups the scan leaves to the user
    "UNSURE_FG":     "#BF360C",
    # caption / hint text
    "HINT":          "#666666",
    "HINT2":         "#555555",
    "HINT3":         "#6E6E73",
    "HINT4":         "#737378",
    "HINT5":         "#737378",
    # header
    "HEADER_BG":       "#1565C0",
    "HEADER_SUBTITLE": "#D6E9FB",
    # banner colours
    "INFO_BG":       "#E8F5E9",
    "INFO_FG":       "#1B5E20",
    "INFO_BORDER":   "#2E7D32",
    # developer card
    "DEV_BG":        "#FFF8E1",
    "DEV_BORDER":    "#FFD54F",
    "DEV_TITLE_FG":  "#BF360C",
    "DEV_BODY_FG":   "#795548",
    # misc
    "DETAIL_BG":     "#F5F5F5",
    "PURPLE":        "#7c3aed",
    "NOT_INSTALLED": "#e03030",
    # disabled button text
    "DISABLED_FG":   "#4F4F53",
    "OPTION_OFF":    "#76767A",   # switched-off check boxes and radio buttons
    # slider canvas
    "SLIDER_REC_BAND": "#c8e6c9",   # green recommended zone
    "SLIDER_TRACK":    "#8A9099",   # track line
    "SLIDER_THUMB":    "#1565C0",   # thumb knob fill
    "SLIDER_THUMB_OL": "#FFFFFF",   # thumb outline
    # about hero card
    "HERO_BG":         "#1565C0",   # identity card background
    "HERO_NAME_FG":    "#FFFFFF",   # app name
    "HERO_VERSION_FG": "#D6E9FB",   # version text
    "HERO_SUBTLE_FG":  "#D6E9FB",   # copyright / email
    "HERO_BTN_BG":     "#0D47A1",   # hero action buttons
    "PRIVACY_BG":      "#F4F4F5",   # privacy policy text widget
    # report viewer
    "RV_REVERT_BG":    "#455A64",   # revert buttons
    "RV_CALIB_BG":     "#5C6BC0",   # calibrate button
    "RV_SELECT_BG":    "#FFFFFF",   # select all/none bg
    "RV_SELECT_FG":    "#1565C0",   # select all/none fg
    "RV_HEADER_STATS": "#D6E9FB",   # header stats text
}

DARK = {
    "ACCENT":        "#90CAF9",
    "ACCENT_DARK":   "#64B5F6",
    "ACCENT_TINT":   "#1A2733",
    "BG":            "#121214",
    "CARD_BG":       "#161618",
    "SUCCESS":       "#66BB6A",
    "ERROR":         "#EF5350",
    "WARNING":       "#FFA726",
    "AMBER":         "#FFCA28",
    "DIVIDER":       "#3A3A40",
    "TEXT1":         "#E6E1E5",
    "TEXT2":         "#CAC4D0",
    "TEXT3":         "#938F99",
    "DISABLED":      "#49454F",
    "SURFACE1":      "#161618",
    "SURFACE2":      "#1C1C20",
    "SURFACE3":      "#222226",
    "ON_PRIMARY":    "#FFFFFF",
    # button backgrounds (saturated, always works with white text)
    "BTN_PRIMARY":   "#1976D2",
    "BTN_SUCCESS":   "#2E7D32",
    "BTN_ERROR":     "#D32F2F",
    "BTN_WARNING":   "#BF360C",
    "BTN_SECONDARY": "#546E7A",
    # semantic aliases
    "PRIMARY_TINT":  "#1A2733",
    "SUCCESS_TINT":  "#1B2E1B",
    "ERROR_TINT":    "#2E1515",
    "WARNING_TINT":  "#2E2210",
    "UNSURE_TINT":   "#2E2210",
    "UNSURE_FG":     "#FFA726",
    # caption / hint text
    "HINT":          "#938F99",
    "HINT2":         "#A09CA6",
    "HINT3":         "#8F8B96",
    "HINT4":         "#89858F",
    "HINT5":         "#89858F",
    # header
    "HEADER_BG":       "#1A1A2E",
    "HEADER_SUBTITLE": "#7BAAD4",
    # banner colours
    "INFO_BG":       "#1B2E1B",
    "INFO_FG":       "#81C784",
    "INFO_BORDER":   "#66BB6A",
    # developer card
    "DEV_BG":        "#2E2A1A",
    "DEV_BORDER":    "#A08030",
    "DEV_TITLE_FG":  "#FFA726",
    "DEV_BODY_FG":   "#BCAAA4",
    # misc
    "DETAIL_BG":     "#1C1C20",
    "PURPLE":        "#B388FF",
    "NOT_INSTALLED": "#EF5350",
    # disabled button text
    "DISABLED_FG":   "#B9B4BF",
    "OPTION_OFF":    "#7E7A84",
    # slider canvas
    "SLIDER_REC_BAND": "#1B3A1B",   # dark green recommended zone
    "SLIDER_TRACK":    "#6A6A72",   # track line
    "SLIDER_THUMB":    "#90CAF9",   # thumb knob fill (light blue)
    "SLIDER_THUMB_OL": "#161618",   # thumb outline (card surface)
    # about hero card
    "HERO_BG":         "#1A1A2E",   # dark navy card
    "HERO_NAME_FG":    "#E6E1E5",   # app name
    "HERO_VERSION_FG": "#90CAF9",   # version text
    "HERO_SUBTLE_FG":  "#7BAAD4",   # copyright / email
    "HERO_BTN_BG":     "#1976D2",   # hero action buttons
    "PRIVACY_BG":      "#161618",   # privacy policy text widget
    # report viewer
    "RV_REVERT_BG":    "#546E7A",   # revert buttons
    "RV_CALIB_BG":     "#5C6BC0",   # calibrate button
    "RV_SELECT_BG":    "#222226",   # select all/none bg
    "RV_SELECT_FG":    "#90CAF9",   # select all/none fg
    "RV_HEADER_STATS": "#7BAAD4",   # header stats text
}


def bg_of(widget) -> str:
    """Background colour of a tk or ttk widget."""
    import tkinter as tk
    from tkinter import ttk
    try:
        return str(widget.cget("bg"))
    except tk.TclError:                     # ttk widgets keep it in their style
        style = str(widget.cget("style")) or widget.winfo_class()
        return str(ttk.Style().lookup(style, "background")) or "#FFFFFF"


def on_colour(bg: str) -> str:
    """Black or white, whichever is easier to read on *bg*."""
    r, g, b = (int(bg[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lum = sum(w * (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
              for w, c in ((0.2126, r), (0.7152, g), (0.0722, b)))
    return "#FFFFFF" if 1.05 / (lum + 0.05) >= 3.0 else "#1B1B1F"


def get_palette(dark: bool = False) -> dict[str, str]:
    """Return the active palette dict."""
    return DARK if dark else LIGHT


# ── ttkbootstrap ──────────────────────────────────────────────────────────────

THEME_NAMES = {False: "litera", True: "darkly"}

_LOOK_OPTIONS = frozenset({
    "bg", "background", "fg", "foreground", "bd", "borderwidth", "relief",
    "highlightthickness", "highlightbackground", "highlightcolor",
    "activebackground", "activeforeground", "disabledforeground",
    "disabledbackground", "readonlybackground", "selectcolor", "selectbackground",
    "selectforeground", "insertbackground", "insertwidth", "troughcolor",
    "activestyle", "padx", "pady",
})


def register_ttk_styles(*names: str) -> None:
    """Tell ttkbootstrap that the app's own ttk styles exist.

    It replaces a ``style=`` it does not know by the plain default, so
    "Page.TFrame" (the off-white page behind the cards) came out white.
    """
    from ttkbootstrap import Style
    style = Style.get_instance()
    if style is not None and style.theme is not None:
        register = getattr(style, "_register_ttkstyle", None)   # private there
        for name in names if register else ():
            register(name)


def adapt_ttkbootstrap() -> None:
    """Make ttkbootstrap respect this app's look.  Call before the first Style().

    * It restyles every plain Tk widget right after creation, which threw away
      the colours passed to the constructor: the header bar, the selected scan
      mode, all tinted cards and the tab underline were simply not drawn.  They
      are applied again here, once, instead of in every place that needs them.
    * Its accent colour becomes ours, so check boxes, radio buttons and
      "Browse" are the same blue as everything else.
    * Unticked boxes and radio buttons get an outline one can see.
    """
    import tkinter as tk
    from ttkbootstrap.style import Colors
    from ttkbootstrap.themes.standard import STANDARD_THEMES

    for dark, name in THEME_NAMES.items():
        p = get_palette(dark)
        STANDARD_THEMES[name]["colors"].update(
            primary=p["BTN_PRIMARY"], secondary=p["BTN_SECONDARY"],
            bg=p["CARD_BG"], fg=p["TEXT1"])
        if dark:
            STANDARD_THEMES[name]["colors"]["border"] = "#6A6A72"
        else:       # scroll handles, field borders, slider tracks: were near white
            STANDARD_THEMES[name]["colors"].update(border="#8A9099", light=p["SURFACE3"])

    blend = Colors.make_transparent
    if not getattr(blend, "_strong_outlines", False):
        def make_transparent(alpha, *args, **kwargs):
            # 0.4 is used for the outline of what is switched off, and only there.
            return blend(0.8 if alpha == 0.4 else alpha, *args, **kwargs)
        make_transparent._strong_outlines = True
        Colors.make_transparent = staticmethod(make_transparent)

    def keep_look(init):
        def __init__(self, *args, **kwargs):
            init(self, *args, **kwargs)
            options = dict(args[1]) if len(args) > 1 and args[1] else {}
            look = {k: v for k, v in {**options, **kwargs}.items() if k in _LOOK_OPTIONS}
            if look:
                self.configure(**look)
        __init__._keeps_look = True
        return __init__

    for name in ("Button", "Canvas", "Checkbutton", "Entry", "Frame", "Label",
                 "LabelFrame", "Listbox", "Menu", "Menubutton", "Radiobutton",
                 "Scale", "Spinbox", "Text", "Toplevel"):
        cls = getattr(tk, name)
        if not getattr(cls.__init__, "_keeps_look", False):
            cls.__init__ = keep_look(cls.__init__)
