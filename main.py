"""
main.py — Image Deduper GUI
Tab-based UI: Scan, Results (dynamic), History, Settings.
"""
from __future__ import annotations

import ctypes
import datetime
import json
import os
import sys
import threading
import time
import webbrowser
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable

import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk

# ── dependency check ─────────────────────────────────────────────────────────
try:
    from PIL import Image, ImageDraw, ImageTk
    import imagehash
    from ttkbootstrap import Style as _TtkbStyle        # needs Pillow itself
except ImportError as _e:
    from tkinter import messagebox as _native_box       # ours needs what is missing
    _root = tk.Tk()
    _root.withdraw()
    _frozen = getattr(sys, "frozen", False)
    if _frozen:
        _msg = (
            "A required component could not be loaded.\n\n"
            f"Error: {_e}\n\n"
            "This is usually caused by Windows security blocking an app file.\n\n"
            "Try these steps:\n"
            "  1. Right-click ImageDeduper.exe → Properties → click Unblock → OK\n"
            "  2. Re-run the installer as Administrator\n"
            "  3. Temporarily disable Windows Defender / App Control and retry\n\n"
            "If the problem persists, please report it at:\n"
            "  https://github.com/master-alucard/photo_duplicates_removal/issues"
        )
    else:
        _msg = (
            "Please install requirements first:\n\n"
            "  pip install -r requirements.txt\n\n"
            f"Error: {_e}"
        )
    _native_box.showerror("Startup Error", _msg)
    sys.exit(1)

try:
    import rawpy  # type: ignore
    _RAWPY_AVAILABLE = True
except ImportError:
    _RAWPY_AVAILABLE = False

from config import Settings, DEFAULTS, load_settings, save_settings, user_data_path
from info_texts import HEIC_HINT, INFO_TEXTS, count_of, unread_notes
import theme as _theme_mod
from theme import bg_of, on_colour
import ui_icons
import ui_animations as _anim
from progress_tracker import PhaseTracker
from media_decode import is_confirmed_damaged
from media_formats import count_media, describe_counts, is_heif, is_raw
from scanner import collect_images, find_groups, scan_skip_paths
from scan_request import ScanRequest
from scan_pipeline import (collect_folder_records, compute_solo_originals,
                          folders_are_nested, inner_folder_of,
                          compare_roles, find_video_groups, one_record_per_file, path_through, same_files,
                          reclassify_compare_groups)
from mover import (
    MovedFiles, UndoLogBusy, merge_moves, move_groups, ops_log_path, organize_moves,
    renamed_choices, replaced_since, revert_operations,
    start_new_run, trash_files, undo_log_in_use, uses_recycle_bin,
)
from reporter import generate_report
from report_viewer import (
    ReportViewer, anything_ticked, follow_restored, rejected_files, restore_splits,
    ticked_groups)
from about_tab import build_about_tab
import dialogs as messagebox
import false_positives
from library_tab import build_library_tab
import error_handler


# ── constants ────────────────────────────────────────────────────────────────

SETTINGS_PATH = user_data_path("settings.json")
HISTORY_PATH  = user_data_path("scan_history.json")
PHASE_NAMES   = ["Discovery", "Hashing", "Videos", "Comparing", "Metadata", "Moving", "Report"]
_CUSTOM_PHASES = ["Main folder", "Check folder", "Comparing", "Report"]

# ── Material Design 3 colour tokens (light defaults, overwritten by _apply_theme) ──
_ACCENT         = "#1565C0"
_ACCENT_DARK    = "#0D47A1"
_ACCENT_TINT    = "#E8EFF9"
_BG             = "#F4F4F5"
_CARD_BG        = "#FFFFFF"
_M_SUCCESS      = "#2E7D32"
_M_ERROR        = "#C62828"
_M_WARNING      = "#E65100"
_M_AMBER        = "#F57F17"
_M_DIVIDER      = "#DDE1E6"
_M_TEXT1        = "#1B1B1F"
_M_TEXT2        = "#49454F"
_MAT_DISABLED   = "#C4C7C5"
_M3_SURFACE1    = "#F5F5F5"
_M3_SURFACE2    = "#EEEEEE"
_M3_SURFACE3    = "#E0E0E0"
_M3_ON_PRIMARY  = "#FFFFFF"
# Extended tokens resolved from theme palette
_M_HINT         = "#666666"
_M_HINT2        = "#555555"
_M_HINT3        = "#888888"
_M_HINT4        = "#999999"
_M_HINT5        = "#9E9E9E"
_M_HEADER_BG    = "#1565C0"
_M_HEADER_SUB   = "#B3D4F0"
_M_INFO_BG      = "#E8F5E9"
_M_INFO_FG      = "#1B5E20"
_M_INFO_BORDER  = "#2E7D32"
_M_DEV_BG       = "#FFF8E1"
_M_DEV_BORDER   = "#FFD54F"
_M_DEV_TITLE_FG = "#E65100"
_M_DEV_BODY_FG  = "#795548"
_M_DETAIL_BG    = "#F5F5F5"
_M_PURPLE       = "#7c3aed"
_M_NOT_INST     = "#e03030"
_M_DISABLED_FG  = "#5A5A5E"
_M_OPTION_OFF   = "#76767A"
# Tint backgrounds for stat cells
_M_ERROR_TINT   = "#FFCDD2"
_M_SUCCESS_TINT = "#DCEDC8"
_M_WARNING_TINT = "#FFE0B2"
# Button backgrounds — always saturated for white text
_BTN_PRIMARY    = "#1565C0"
_BTN_SUCCESS    = "#2E7D32"
_BTN_ERROR      = "#C62828"
_BTN_WARNING    = "#E65100"
_BTN_SECONDARY  = "#546E7A"
# Slider canvas colours
_SL_REC_BAND    = "#c8e6c9"
_SL_TRACK       = "#bdbdbd"
_SL_THUMB       = "#1565C0"
_SL_THUMB_OL    = "#FFFFFF"
_IS_DARK        = False


def _apply_theme(dark: bool = False) -> None:
    """Overwrite module-level colour constants from the theme palette."""
    global _IS_DARK
    _IS_DARK = dark
    global _ACCENT, _ACCENT_DARK, _ACCENT_TINT, _BG, _CARD_BG
    global _M_SUCCESS, _M_ERROR, _M_WARNING, _M_AMBER
    global _M_DIVIDER, _M_TEXT1, _M_TEXT2, _MAT_DISABLED
    global _M3_SURFACE1, _M3_SURFACE2, _M3_SURFACE3, _M3_ON_PRIMARY
    global _M_HINT, _M_HINT2, _M_HINT3, _M_HINT4, _M_HINT5
    global _M_HEADER_BG, _M_HEADER_SUB, _M_INFO_BG, _M_INFO_FG, _M_INFO_BORDER
    global _M_DEV_BG, _M_DEV_BORDER, _M_DEV_TITLE_FG, _M_DEV_BODY_FG
    global _M_DETAIL_BG, _M_PURPLE, _M_NOT_INST, _M_DISABLED_FG, _M_OPTION_OFF
    global _BTN_PRIMARY, _BTN_SUCCESS, _BTN_ERROR, _BTN_WARNING, _BTN_SECONDARY
    global _SL_REC_BAND, _SL_TRACK, _SL_THUMB, _SL_THUMB_OL
    global _M_ERROR_TINT, _M_SUCCESS_TINT, _M_WARNING_TINT

    p = _theme_mod.get_palette(dark)
    _ACCENT        = p["ACCENT"]
    _ACCENT_DARK   = p["ACCENT_DARK"]
    _ACCENT_TINT   = p["ACCENT_TINT"]
    _BG            = p["BG"]
    _CARD_BG       = p["CARD_BG"]
    _M_SUCCESS     = p["SUCCESS"]
    _M_ERROR       = p["ERROR"]
    _M_WARNING     = p["WARNING"]
    _M_AMBER       = p["AMBER"]
    _M_DIVIDER     = p["DIVIDER"]
    _M_TEXT1       = p["TEXT1"]
    _M_TEXT2       = p["TEXT2"]
    _MAT_DISABLED  = p["DISABLED"]
    _M3_SURFACE1   = p["SURFACE1"]
    _M3_SURFACE2   = p["SURFACE2"]
    _M3_SURFACE3   = p["SURFACE3"]
    _M3_ON_PRIMARY = p["ON_PRIMARY"]
    _M_HINT        = p["HINT"]
    _M_HINT2       = p["HINT2"]
    _M_HINT3       = p["HINT3"]
    _M_HINT4       = p["HINT4"]
    _M_HINT5       = p["HINT5"]
    _M_HEADER_BG   = p["HEADER_BG"]
    _M_HEADER_SUB  = p["HEADER_SUBTITLE"]
    _M_INFO_BG     = p["INFO_BG"]
    _M_INFO_FG     = p["INFO_FG"]
    _M_INFO_BORDER = p["INFO_BORDER"]
    _M_DEV_BG      = p["DEV_BG"]
    _M_DEV_BORDER  = p["DEV_BORDER"]
    _M_DEV_TITLE_FG = p["DEV_TITLE_FG"]
    _M_DEV_BODY_FG = p["DEV_BODY_FG"]
    _M_DETAIL_BG   = p["DETAIL_BG"]
    _M_PURPLE      = p["PURPLE"]
    _M_NOT_INST    = p["NOT_INSTALLED"]
    _M_DISABLED_FG = p["DISABLED_FG"]
    _M_OPTION_OFF  = p["OPTION_OFF"]
    _BTN_PRIMARY   = p["BTN_PRIMARY"]
    _BTN_SUCCESS   = p["BTN_SUCCESS"]
    _BTN_ERROR     = p["BTN_ERROR"]
    _BTN_WARNING   = p["BTN_WARNING"]
    _BTN_SECONDARY = p["BTN_SECONDARY"]
    _SL_REC_BAND    = p["SLIDER_REC_BAND"]
    _SL_TRACK       = p["SLIDER_TRACK"]
    _SL_THUMB       = p["SLIDER_THUMB"]
    _SL_THUMB_OL    = p["SLIDER_THUMB_OL"]
    _M_ERROR_TINT   = p["ERROR_TINT"]
    _M_SUCCESS_TINT = p["SUCCESS_TINT"]
    _M_WARNING_TINT = p["WARNING_TINT"]


# Dark protection: maps strength 1-10 → (dark_threshold, dark_tighten_factor)
_DARK_STRENGTH_MAP: list[tuple[float, float]] = [
    (10,  0.85),   # 1 — very mild
    (20,  0.75),   # 2
    (30,  0.65),   # 3
    (35,  0.57),   # 4
    (40,  0.50),   # 5 — default
    (50,  0.42),   # 6
    (60,  0.35),   # 7
    (70,  0.27),   # 8
    (85,  0.20),   # 9
    (100, 0.15),   # 10 — maximum
]

def _dark_strength_to_params(strength: float) -> tuple[float, float]:
    i = max(0, min(len(_DARK_STRENGTH_MAP) - 1, int(round(strength)) - 1))
    return _DARK_STRENGTH_MAP[i]

def _dark_params_to_strength(threshold: float, factor: float) -> float:
    best = min(range(len(_DARK_STRENGTH_MAP)),
               key=lambda i: abs(_DARK_STRENGTH_MAP[i][0] - threshold)
                             + abs(_DARK_STRENGTH_MAP[i][1] - factor) * 100)
    return float(best + 1)


# ── Quality tiers for Quick mode slider ───────────────────────────────────────
# (use_dual_hash, use_histogram, dark_protection, guard_speedup_factor, accuracy_label)
# guard_speedup_factor: speed multiplier from skipping guards only (relative to all-guards-on)
# total estimated speedup = n_threads × guard_speedup_factor
# 4 distinct guard states distributed evenly across 10 positions:
#   1–3  → all guards on  (quality zone)
#   4–6  → dark off       (balanced zone, default=5)
#   7–8  → dark+dHash off (fast zone)
#   9–10 → all off        (fastest, minor accuracy cost)
_QUALITY_TIERS: list[tuple[bool, bool, bool, float, str]] = [
    (True,  True,  True,  1.00, "100%"),   # 1 — Max quality
    (True,  True,  True,  1.00, "100%"),   # 2
    (True,  True,  True,  1.00, "100%"),   # 3
    (True,  True,  False, 1.35, "100%"),   # 4 — dark protection off
    (True,  True,  False, 1.35, "100%"),   # 5 — default
    (True,  True,  False, 1.35, "100%"),   # 6
    (False, True,  False, 1.38, "100%"),   # 7 — dHash guard also off
    (False, True,  False, 1.38, "100%"),   # 8
    (False, False, False, 1.50, "~99%"),   # 9 — all guards off
    (False, False, False, 1.50, "~98%"),   # 10 — Max speed
]

def _eta_text(eta: str) -> str:
    """"~2m 10s remaining", but not "calculating… remaining"."""
    return f"{eta} remaining" if eta.startswith("~") else eta


def _trash_name(to_bin: bool) -> str:
    return "the Recycle Bin" if to_bin else "trash"


_REPORT_NOTE = "  Updating the report…"


def _moved_note(moves: MovedFiles) -> str:
    """For the question before a new scan, which ends Revert All."""
    return ("\n\nThe files you have moved stay in the trash. Revert All will not "
            "be available for them any more." if moves.in_trash() else "")


def _previews(groups: list) -> "list[Path]":
    return [r.path for g in groups for r in g.previews]


def _move_text(moved: int, to_bin: bool, went: "Iterable[tuple]" = (), source: str = "") -> str:
    """"Moved 3 duplicates to trash."  *went* says which of them really went to
    the Recycle Bin: not every drive has one."""
    in_folder = sum(1 for _src, dest in went if dest is not None) if to_bin else 0
    text = f"Moved {count_of(moved, 'duplicate')} {source}to {_trash_name(to_bin and in_folder < moved)}."
    if in_folder:
        text += (f"  {count_of(in_folder, 'file')} went to the trash folder, because "
                 "Windows would have deleted " + ("it" if in_folder == 1 else "them") + " for good.")
    return text


def _first_lines(problems: "list[str]", count: int, most: int = 8) -> str:
    """What to show of a list that can have thousands of lines."""
    lines = [f"•  {p}" for p in problems[:most]]
    if len(problems) > most:
        lines.append(f"… and {len(problems) - most:,} more")
    verb = "was" if count == 1 else "were"
    return f"{count_of(count, 'file')} {verb} not moved.\n\n" + "\n".join(lines)


def _nothing_found_text(files: int, unread: "list[str]") -> str:
    """The line for a scan without duplicates.  "Clean" only when it is true."""
    if unread:
        return ("No duplicates among the files that could be read" if files
                else "None of the files could be read")
    if not files:
        return ("No photos or videos to compare in this folder. File types that are "
                "switched off and photos below the minimum size do not count.")
    return "No duplicates found — your collection looks clean!"


# How many problems a message names before "…and N more".
_MAX_LISTED_PROBLEMS = 12


def _quality_to_params(level: int) -> tuple[bool, bool, bool]:
    """Return (use_dual_hash, use_histogram, dark_protection) for quality level 1-10."""
    t = _QUALITY_TIERS[max(0, min(9, level - 1))]
    return t[0], t[1], t[2]


def _set_interactive_state(widget: tk.Widget, state: str) -> None:
    """Recursively disable the interactive children of a widget, or give them
    the state back that they had before (a read-only field stays read-only)."""
    _interactive = (
        ttk.Entry, ttk.Button, ttk.Combobox, ttk.Scale,
        ttk.Checkbutton, ttk.Radiobutton, tk.Radiobutton, tk.Button, tk.Entry,
    )
    if isinstance(widget, _interactive):
        try:
            if state == tk.DISABLED:
                if not hasattr(widget, "_state_before"):
                    widget._state_before = str(widget["state"])
            else:
                state = widget.__dict__.pop("_state_before", state)
            widget.configure(state=state)
        except tk.TclError:
            pass
        return
    for child in widget.winfo_children():
        _set_interactive_state(child, state)


def _fmt_duration(seconds: float) -> str:
    """Format a number of seconds as a human-readable duration string."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def _ellipsize_middle(text: str, limit: int) -> str:
    """Shorten *text* to *limit* chars with a middle ellipsis.

    Status-line messages end with a filename; a plain head-cut drops the
    most identifying part (name tail + extension). Keeping head and tail
    preserves both the phase prefix and the end of the filename.
    """
    if len(text) <= limit:
        return text
    head = max(1, (limit - 1) * 3 // 5)
    tail = max(1, limit - 1 - head)
    return f"{text[:head]}…{text[-tail:]}"


def _set_sleep_prevention(enable: bool) -> None:
    """Ask Windows to keep the system awake while scanning (no-op on non-Windows)."""
    try:
        ES_CONTINUOUS      = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        if enable:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        else:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
    except Exception:
        pass


def _darken_color(hex_color: str, factor: float = 0.88) -> str:
    try:
        r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
        return f"#{int(r*factor):02x}{int(g*factor):02x}{int(b*factor):02x}"
    except Exception:
        return hex_color


def _mat_btn(parent, text, command, bg, fg="#FFFFFF", font_size=9, **kw) -> tk.Button:
    """Material Design 3 filled button."""
    btn = tk.Button(
        parent, text=text, command=command,
        relief=tk.FLAT, bd=0,
        font=("Segoe UI", font_size, "bold"), cursor="hand2", **kw,
    )
    # Apply colors after creation (ttkbootstrap patches tk.Button constructor)
    btn.configure(bg=bg, fg=fg, activebackground=_darken_color(bg),
                  activeforeground=fg, padx=15, pady=5)
    # Always there, so that nothing moves when the keyboard gets to the button.
    around = bg_of(parent)
    btn.configure(highlightthickness=2, highlightbackground=around,
                  highlightcolor=on_colour(around))
    btn._mat_bg = bg
    btn._mat_fg = fg

    def _enter(_):
        if str(btn["state"]) != "disabled":
            btn.configure(bg=_darken_color(btn._mat_bg))

    def _leave(_):
        if str(btn["state"]) != "disabled":
            btn.configure(bg=btn._mat_bg)

    btn.bind("<Enter>", _enter)
    btn.bind("<Leave>", _leave)
    # Brief pressed-state feedback (100 ms darker bg on click)
    _anim.bind_press_feedback(btn)
    ui_icons.decorate(btn, font_size)
    return btn


def _segment_btn(parent, text: str, variable: tk.Variable, value: str,
                 command, width: int) -> tk.Frame:
    """One half of a two-way switch; the chosen half is blue with white text.

    The outline is a frame around it: Windows does not draw the border colour
    of the button itself unless it has the keyboard.
    """
    ring = tk.Frame(parent, highlightthickness=1, highlightbackground=_CARD_BG)
    btn = tk.Radiobutton(
        ring, text=text, variable=variable, value=value, command=command,
        bg=_M3_SURFACE2, selectcolor=_BTN_PRIMARY, font=("Segoe UI", 9, "bold"),
        indicatoron=False, width=width, relief=tk.FLAT, bd=0, pady=5,
        highlightthickness=0, cursor="hand2",
    )
    btn.pack(padx=1, pady=1)

    def _focus(has: bool) -> None:
        colour = on_colour(_CARD_BG)
        ring.configure(highlightbackground=colour if has else _CARD_BG)
        ring.configure(bg=colour if has else
                       _BTN_PRIMARY if variable.get() == value else _M_HINT5)

    btn.bind("<FocusIn>", lambda _e: _focus(True))
    btn.bind("<FocusOut>", lambda _e: _focus(False))

    def _sync(*_) -> None:
        on = variable.get() == value
        fg = "#FFFFFF" if on else _M_TEXT1
        btn.configure(
            fg=fg, activeforeground=fg,
            disabledforeground="#FFFFFF" if on else _M_HINT,
            activebackground=_darken_color(_BTN_PRIMARY) if on else _M3_SURFACE3)
        # Not focus_get(): it raises while the list of a drop-down is open.
        _focus(str(btn.tk.call("focus")) == str(btn))

    trace = variable.trace_add("write", _sync)
    btn.bind("<Destroy>", lambda _e: variable.trace_remove("write", trace))
    _sync()
    return ring


def _mat_enable(btn: tk.Button) -> None:
    btn.configure(state=tk.NORMAL, bg=btn._mat_bg, fg=btn._mat_fg,
                  activebackground=_darken_color(btn._mat_bg),
                  activeforeground=btn._mat_fg, cursor="hand2")


def _mat_disable(btn: tk.Button) -> None:
    btn.configure(state=tk.DISABLED, bg=_MAT_DISABLED, fg=_M_DISABLED_FG,
                  disabledforeground=_M_DISABLED_FG, cursor="")


# ── Custom ttk checkbox images ───────────────────────────────────────────────

# Module-level references to keep checkbox images alive (prevent GC)
_ttk_cb_refs: list = []


def _create_ttk_checkbox_images():
    """Create checkbox images for ttk.Checkbutton indicator.

    Returns (unchecked_PhotoImage, checked_PhotoImage) or None on failure.
    Images are rendered at 4× resolution and downscaled with LANCZOS.
    The images include 6 px of transparent right-padding so that the
    label text has visible spacing from the indicator.
    """
    try:
        from PIL import ImageDraw
        size = 16
        pad_right = 6         # extra transparent space → label gap
        S = size * 4          # supersample at 4×
        r = int(S * 0.16)     # corner radius

        # Unchecked — grey outline, white fill
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [3, 3, S - 4, S - 4], radius=r,
            outline="#757575", width=max(3, S // 12), fill="#FFFFFF",
        )
        box = img.resize((size, size), Image.LANCZOS)
        wide = Image.new("RGBA", (size + pad_right, size), (0, 0, 0, 0))
        wide.paste(box, (0, 0))
        unchecked = ImageTk.PhotoImage(wide)

        # Checked — green fill, white ✓
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [3, 3, S - 4, S - 4], radius=r,
            fill=_M_SUCCESS, outline="#1B5E20", width=max(2, S // 16),
        )
        lw = max(4, S // 8)
        pts = [
            (int(S * 0.22), int(S * 0.52)),
            (int(S * 0.40), int(S * 0.72)),
            (int(S * 0.78), int(S * 0.24)),
        ]
        d.line(pts, fill="white", width=lw, joint="curve")
        hr = lw // 2
        for px, py in (pts[0], pts[-1]):
            d.ellipse([px - hr, py - hr, px + hr, py + hr], fill="white")
        box = img.resize((size, size), Image.LANCZOS)
        wide = Image.new("RGBA", (size + pad_right, size), (0, 0, 0, 0))
        wide.paste(box, (0, 0))
        checked = ImageTk.PhotoImage(wide)

        # Keep references alive
        _ttk_cb_refs.extend([unchecked, checked])
        return unchecked, checked
    except Exception:
        return None


# ── Material Design 3 ttk style configuration ─────────────────────────────────

def _configure_material_style(style: ttk.Style) -> None:
    """Layer app-specific style overrides on top of sv_ttk theme."""
    _font      = ("Segoe UI", 9)
    _font_bold = ("Segoe UI", 9, "bold")

    # ── Notebook (top-level tabs — large) ──────────────────────────────
    _tab_font = ("Segoe UI", 14, "bold")
    # Configure both default TNotebook and App.TNotebook so ttkbootstrap
    # cannot override with smaller defaults
    for prefix in ("", "App."):
        style.configure(f"{prefix}TNotebook", background=_BG, borderwidth=0,
                        tabmargins=[0, 0, 0, 0])
        style.configure(f"{prefix}TNotebook.Tab", font=_tab_font,
                        padding=[27, 12], background=_M3_SURFACE2,
                        foreground=_M_TEXT2, borderwidth=0)
        style.map(f"{prefix}TNotebook.Tab",
                  background=[("selected", _CARD_BG), ("!selected", _M3_SURFACE2)],
                  foreground=[("selected", _ACCENT), ("!selected", _M_TEXT2)])

    # ── Frames ──��────────────────────────────────────────────────────────
    # ── Frames ───────────────────────────────────────────────────────────
    style.configure("Card.TFrame", background=_CARD_BG)
    style.configure("Page.TFrame", background=_BG)

    # ── Labels ───────────────────────────────────────────────────────────
    style.configure("Page.TLabel", background=_BG, foreground=_M_TEXT1,
                    font=_font)

    # ── LabelFrame (card container) ──────────────────────────────────────
    style.configure("TLabelframe", background=_CARD_BG,
                    borderwidth=1, relief="groove",
                    lightcolor=_M3_SURFACE3, darkcolor=_M3_SURFACE3)
    style.configure("TLabelframe.Label", font=_font_bold,
                    foreground=_ACCENT, background=_CARD_BG)

    style.configure("TRadiobutton", padding=[0, 0, 10, 0])
    # Switched-off options stay readable; during a scan that is all of them.
    for name in ("TCheckbutton", "TRadiobutton", "TButton", "TEntry", "TCombobox"):
        style.map(name, foreground=[("disabled", _M_OPTION_OFF)])
    _theme_mod.register_ttk_styles("Page.TFrame", "Page.TLabel", "Card.TFrame")

    # ── Bars: visible without shouting ───────────────────────────────────
    for side in ("Horizontal", "Vertical"):
        style.configure(f"{side}.TScrollbar", troughcolor=_M3_SURFACE2)
        style.configure(f"{side}.TProgressbar", troughcolor=_M3_SURFACE3)
    style.map("TCombobox", fieldbackground=[("readonly", _CARD_BG)])

    style.configure("secondary.Outline.TButton", foreground=_M_TEXT2)
    style.configure("Treeview.Heading", font=_font_bold, background=_M3_SURFACE2)
    style.configure("Dev.TCheckbutton", background=_M_DEV_BG)
    _theme_mod.register_ttk_styles("Dev.TCheckbutton")

    # ── Treeview (accent selection) ──────────────────────────────────────
    style.configure("Treeview", rowheight=42)
    if _IS_DARK:
        _sel_bg = "#D1D1D6"   # light grey selection in dark mode
        _sel_fg = "#1B1B1F"   # dark text on light bg
    else:
        _sel_bg = "#3A3A3C"   # dark deep grey in light mode
        _sel_fg = "#FFFFFF"   # white text on dark bg
    style.map("Treeview",
              background=[("selected", _sel_bg)],
              foreground=[("selected", _sel_fg)])


# ── app icon ─────────────────────────────────────────────────────────────────

_NOTHING_TICKED = (
    "There is nothing to move.\n\n"
    "Either no group is ticked, or the ticked files were moved already. "
    "Groups the scan was not sure about have to be ticked in the review first.")


def _count_duplicates(groups: list) -> int:
    """Files that go to the trash on Move Duplicates; unsure groups never do."""
    return sum(len(g.previews) for g in groups if not g.is_ambiguous)


def _forget_destroyed_widgets(root: tk.Misc) -> None:
    """Drop closed widgets from ttkbootstrap's list.

    It tells every widget it ever saw about a theme change.  A drop-down of a
    review that was closed raised an error there, and Night Mode was applied
    to half of the window.
    """
    try:
        from ttkbootstrap.publisher import Channel, Publisher
        for channel in Channel:
            for sub in Publisher.get_subscribers(channel):
                if not root.tk.getboolean(root.tk.call("winfo", "exists", str(sub.name))):
                    Publisher.unsubscribe(sub.name)
    except Exception as exc:
        print(f"[theme] {exc}", file=sys.stderr)


def _kept_formats_text(n: int) -> str:
    """Why files like a RAW and its JPEG are not listed as duplicates."""
    if n == 1:
        return "1 photo in several formats (like RAW + JPEG or JPG + PNG), all kept"
    return f"{n:,} photos in several formats (like RAW + JPEG or JPG + PNG), all kept"


def _cover_label_strip(event: tk.Event) -> None:
    """Let the page show above a card.

    ttk paints a LabelFrame's colour from the top of its title, half a line
    above the border, which leaves a white strip on the off-white page.
    """
    card = event.widget
    if not isinstance(card, ttk.LabelFrame) or hasattr(card, "_label_strip"):
        return
    font = tkfont.Font(font=("Segoe UI", 9, "bold"))
    height = font.metrics("linespace") // 2 - 1
    title_end = 12 + font.measure(str(card.cget("text")))
    card._label_strip = [tk.Frame(card, bg=_BG) for _ in range(2)]
    card._label_strip[0].place(x=0, y=0, width=6, height=height, bordermode="outside")
    card._label_strip[1].place(x=title_end, y=0, relwidth=1, height=height,
                               bordermode="outside")


def _find_ico() -> "Path | None":
    """Return the path to assets/app.ico, handling both source and PyInstaller bundle."""
    # PyInstaller frozen: assets live next to the EXE
    if getattr(sys, "frozen", False):
        p = Path(sys.executable).parent / "assets" / "app.ico"
        if p.exists():
            return p
    # Running from source
    for candidate in [
        Path(__file__).parent / "assets" / "app.ico",
        Path(__file__).with_name("assets") / "app.ico",
    ]:
        if candidate.exists():
            return candidate
    return None


def _make_icon(size: int = 64) -> ImageTk.PhotoImage:
    _ico = _find_ico()
    if _ico:
        try:
            img = Image.open(_ico).convert("RGBA").resize((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except Exception:
            pass
    # Fallback: generate icon programmatically
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([0, 0, size - 1, size - 1], fill=(26, 115, 232, 255))
    m = size // 6
    draw.rounded_rectangle(
        [m, m + 2, size - m - 1, size - m - 2],
        radius=max(2, size // 12),
        outline=(255, 255, 255, 230), width=max(1, size // 20)
    )
    pts = [m + 3, size - m - 3, size // 2 - 2, m + 10, size - m - 3, size - m - 3]
    draw.polygon(pts, fill=(255, 255, 255, 190))
    r = size // 9
    cx, cy = size - m - r - 2, m + r + 2
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 215, 0, 255))
    return ImageTk.PhotoImage(img)


# ── info popup ───────────────────────────────────────────────────────────────

def show_info(parent: tk.Widget, key: str) -> None:
    title, text = INFO_TEXTS.get(key, ("Help", "No help available."))
    win = tk.Toplevel(parent)
    win.title(title)
    win.geometry("480x420")
    win.transient(parent.winfo_toplevel())
    win.grab_set()
    win.resizable(False, False)
    win.configure(bg=_CARD_BG)
    # Title
    tk.Label(win, text=title, font=("Segoe UI", 12, "bold"),
             bg=_CARD_BG, fg=_ACCENT).pack(anchor=tk.W, padx=20, pady=(16, 6))
    tk.Frame(win, height=1, bg=_M_DIVIDER).pack(fill=tk.X, padx=20, pady=(0, 10))
    # Body
    txt = tk.Text(win, wrap=tk.WORD, padx=16, pady=10, relief=tk.FLAT,
                  bg=_CARD_BG, fg=_M_TEXT2, font=("Segoe UI", 9),
                  highlightthickness=0)
    txt.insert("1.0", text)
    txt.config(state=tk.DISABLED)
    txt.pack(fill=tk.BOTH, expand=True, padx=4)
    _mat_btn(win, "Close", win.destroy, _BTN_PRIMARY).pack(pady=12)
    win.bind("<Escape>", lambda _e: win.destroy())


# ── UI helpers ────────────────────────────────────────────────────────────────

def _section(parent: tk.Widget, title: str) -> ttk.LabelFrame:
    """Material card section with title."""
    f = ttk.LabelFrame(parent, text=title, padding=(16, 10, 16, 14))
    f.pack(fill=tk.X, pady=(0, 10))
    return f


def _info_btn(parent: tk.Widget, key: str) -> tk.Button:
    """Round info button: white bg with accent stroke, bold ⓘ icon."""
    btn = tk.Button(
        parent, text="ⓘ", font=("Segoe UI", 10, "bold"),
        width=2, height=1, bd=0,
        relief=tk.FLAT, cursor="hand2",
        command=lambda k=key: show_info(parent.winfo_toplevel(), k),
    )
    # Apply colors after creation (ttkbootstrap patches tk.Button constructor)
    btn.configure(
        fg=_ACCENT, bg=_CARD_BG,
        activebackground=_ACCENT_TINT, activeforeground=_ACCENT,
        highlightthickness=1, highlightbackground=_ACCENT,
        highlightcolor=_ACCENT, padx=0, pady=0,
    )
    return btn


def _row(parent: tk.Widget) -> tk.Frame:
    r = ttk.Frame(parent)
    r.pack(fill=tk.X, pady=4)
    return r


def _label(parent: tk.Widget, text: str, width: int = 26) -> ttk.Label:
    lbl = ttk.Label(parent, text=text, width=width, anchor=tk.W)
    lbl.pack(side=tk.LEFT, padx=(0, 6))
    return lbl


_RAW_OPTION_TEXT = "Scan RAW photos (CR2, CR3, NEF, ARW, DNG…)"


def _first_sentence(text: str) -> str:
    line = text.split("\n")[0].strip()
    end = (line + " ").find(". ")           # not the point in "0.7"
    return line[:end + 1] if end >= 0 else line[:100]


def _scrollable_frame(parent: tk.Widget):
    """Return (outer_frame, body_frame) where body is inside a scrollable canvas."""
    outer = tk.Frame(parent, bg=_BG)
    outer.pack(fill=tk.BOTH, expand=True)

    canvas = tk.Canvas(outer, bg=_BG, highlightthickness=0, bd=0)
    sb = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=canvas.yview)
    canvas.configure(yscrollcommand=sb.set)
    sb.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    body = ttk.Frame(canvas, padding=(20, 14, 20, 14), style="Page.TFrame")
    bw = canvas.create_window((0, 0), window=body, anchor=tk.NW)
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfig(bw, width=e.width))

    def _on_mw(event):
        canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
    canvas.bind("<Enter>", lambda _: canvas.bind_all("<MouseWheel>", _on_mw))
    canvas.bind("<Leave>", lambda _: canvas.unbind_all("<MouseWheel>"))

    return outer, body


def _show_focused(event: tk.Event) -> None:
    """Scroll to the control that the Tab key went to."""
    widget = child = event.widget
    if not isinstance(widget, tk.Misc):
        return
    while child.master is not None:
        canvas = child.master
        if isinstance(canvas, tk.Canvas) and canvas.bbox("all"):
            _left, _top, _right, bottom = canvas.bbox("all")
            top = canvas.canvasy(widget.winfo_rooty() - canvas.winfo_rooty())
            end = top + widget.winfo_height()
            view, height = canvas.canvasy(0), canvas.winfo_height()
            space = 24                              # so that the label shows too
            if top < view or widget.winfo_height() + space > height:
                canvas.yview_moveto(max(0, top - space) / max(1, bottom))
            elif end > view + height:
                canvas.yview_moveto((end + space - height) / max(1, bottom))
        child = canvas


def _scroll_to(section: tk.Widget) -> None:
    """Bring *section* of a scrollable frame to the top of what is visible."""
    section.update_idletasks()
    body = section.master
    while body is not None and not isinstance(body.master, tk.Canvas):
        section, body = body, body.master
    if body is not None:
        body.master.yview_moveto(max(0, section.winfo_y() - 8) / max(1, body.winfo_height()))


# ── main application ──────────────────────────────────────────────────────────

class App:
    # Date format helpers
    _DATE_ORDER_TEMPLATES = [
        "%Y{s}%m{s}%d",
        "%d{s}%m{s}%Y",
        "%m{s}%d{s}%Y",
        "%Y{s}%m",
        "%Y",
    ]
    _DATE_SEPARATORS = ["-", "/", ".", "_", " "]

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Image Deduper")
        self.root.geometry("1160x800")
        self.root.configure(bg=_BG)
        self.root.resizable(True, True)
        # Narrower than this, tab names and button rows are cut off.
        self.root.minsize(min(self.root.winfo_screenwidth(), round(
            1000 * max(1.0, self.root.winfo_fpixels("1i") / 96))), 520)

        # Refresh UI after the PC wakes from sleep (canvas can go blank)
        self.root.bind("<FocusIn>", self._on_focus_in)
        self.root.bind_all("<<TraverseIn>>", _show_focused)
        # The wheel scrolls the page.  Over a drop-down it changed the value.
        for wheel in ("<MouseWheel>", "<Shift-MouseWheel>"):
            self.root.unbind_class("TCombobox", wheel)

        try:
            _ico = _find_ico()
            if _ico:
                root.iconbitmap(str(_ico))   # Windows: sets taskbar + title bar icon
            self._icon = _make_icon(64)
            root.wm_iconphoto(True, self._icon)  # fallback / Linux / macOS
        except Exception:
            pass

        self.settings = load_settings(SETTINGS_PATH)
        error_handler.set_settings(self.settings)

        # Apply ttkbootstrap theme + colour tokens before any widget is created
        dark = self.settings.dark_mode
        _theme_mod.adapt_ttkbootstrap()
        self._ttkb_style = _TtkbStyle(theme=_theme_mod.THEME_NAMES[dark])
        _apply_theme(dark)
        import about_tab as _about_mod, library_tab as _lib_mod, report_viewer as _rv_mod
        _about_mod._apply_theme(dark)
        _lib_mod._apply_theme(dark)
        _rv_mod._apply_theme(dark)
        try:
            import calibration_window as _cal_mod
            _cal_mod._apply_theme(dark)
        except Exception:
            pass

        self._scan_history: list[dict] = self._load_scan_history()

        # Scan state
        self.report_path: Path | None = None
        self.scan_groups: list = []
        self.scan_records: list = []
        self._broken_files: list = []
        self._solo_originals: list = []
        self._stop_flag: list[bool] = [False]
        self._pause_flag: list[bool] = [False]
        self._paused_state = None
        self._is_paused: bool = False
        self._save_after_id = None
        self._tracker: PhaseTracker | None = None
        self._last_scan_info: dict = {}
        self._last_heartbeat: float = time.monotonic()
        self._heartbeat_after_id = None
        self._estimate_after_id = None
        self._custom_estimate_after_id = None

        # Selection caches (persisted across viewer open/close within a scan)
        self._scan_selection_cache: dict | None = None
        self._custom_selection_cache: dict | None = None

        # Progress data written by the worker thread (pure Python attr store,
        # no Tcl lock needed).  The main-thread _progress_tick / _custom_progress_tick
        # polls these every 50 ms and flushes to the UI — eliminates the Tcl-lock
        # contention that caused UI freezes when root.after(0,…) was called from
        # a worker thread while the main thread held the interpreter lock.
        self._pending_progress:           "tuple | None" = None
        self._custom_pending_progress:    "tuple | None" = None
        self._progress_tick_after_id:     "int | None"   = None
        self._custom_progress_tick_after_id: "int | None" = None

        # Custom scan state
        self._custom_stop_flag:  list[bool] = [False]
        self._custom_pause_flag: list[bool] = [False]
        self._custom_paused_state = None
        self._custom_is_paused: bool = False
        self._custom_groups:     list = []
        # What "Revert All" brings back, for the scan and the Compare Scan on
        # screen.  The entry in the history that each of them has.
        self._moves:             MovedFiles = MovedFiles()
        self._custom_moves:      MovedFiles = MovedFiles()
        self._custom_history_entry: "dict | None" = None
        self._phase_names:       list = list(PHASE_NAMES)
        self._custom_lost:       list = []
        self._custom_video_note = ""
        self._video_note        = ""
        self._custom_unread_videos: list = []
        self._unread_videos:        list = []
        self._custom_total:      int = 0
        self._lost_folders:      list = []
        self._custom_broken:     list = []
        self._custom_report_path: Path | None = None
        self._scanning = False   # prevents concurrent scans

        self._build_ui()
        self._check_resume_state()
        self._check_custom_resume_state()
        self._check_last_results()
        self._check_custom_last_results()
        self._schedule_estimate_update()
        self._heartbeat_tick()

        # Background check for newer GitHub release; pops a modal dialog only if
        # a newer version exists and the user hasn't already clicked "Skip".
        # Honours Settings.auto_update (toggle on the About tab).
        self._check_for_updates_on_startup()

        # Clean shutdown when the user clicks the window's X button.
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)

    # ── UI construction ───────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._settings_locked = False
        self._closing = False       # the window waits for a move to end
        self._raw_option_cbs: list = []
        self._video_option_rows: "list[tuple[list, list]]" = []
        # ── App-specific style overrides on top of ttkbootstrap ───────────
        style = ttk.Style()
        _configure_material_style(style)

        self.root.bind_class("TLabelframe", "<Map>", _cover_label_strip)

        # Header — M3 top app bar
        hdr = tk.Frame(self.root, bg=_M_HEADER_BG)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="Image Deduper",
                 font=("Segoe UI", 14, "bold"), bg=_M_HEADER_BG, fg="white").pack(
            side=tk.LEFT, padx=20, pady=10)
        tk.Label(hdr, text="Find and move duplicate photos and videos",
                 font=("Segoe UI", 9), bg=_M_HEADER_BG, fg=_M_HEADER_SUB).pack(
            side=tk.LEFT, padx=(0, 8))

        self._nb = ttk.Notebook(self.root, style="App.TNotebook")
        self._nb.pack(fill=tk.BOTH, expand=True)
        # Animated tab indicator — slides to selected tab on switch
        self._tab_indicator = _anim.TabIndicator(self._nb, accent_color=_ACCENT)

        self._tab_scan     = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_custom   = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_merge    = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_organize = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_history  = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_library  = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_settings = ttk.Frame(self._nb, style="Page.TFrame")
        self._tab_about    = ttk.Frame(self._nb, style="Page.TFrame")

        self._nb.add(self._tab_scan,     text="  Scan  ")
        self._nb.add(self._tab_custom,   text="  Compare Scan  ")
        self._nb.add(self._tab_merge,    text="  Merge  ")
        self._nb.add(self._tab_organize, text="  Organize by Date  ")
        self._nb.add(self._tab_history,  text="  History  ")
        self._nb.add(self._tab_library,  text="  Library  ")
        self._nb.add(self._tab_settings, text="  Settings  ")
        self._nb.add(self._tab_about,    text="  About  ")

        # Init all shared vars before building tabs
        self._init_setting_vars()

        self._build_scan_tab()
        self._build_results_tab_content()
        self._build_custom_scan_tab()
        self._build_merge_tab()
        self._build_organize_tab()
        self._build_history_tab()
        self._build_library_tab()
        self._build_settings_tab()
        self._build_about_tab()

        # ttkbootstrap writes its own defaults for a widget class when the first
        # widget of that class is created, over the styles set above.
        _configure_material_style(style)
        self.root.after_idle(lambda: _configure_material_style(style))

        # Bind tab indicator after all tabs are added so bbox() works correctly
        try:
            self._tab_indicator.bind()
        except Exception:
            pass

    def _init_setting_vars(self) -> None:
        """Create all tkinter data vars from current settings. Called once before building tabs."""
        s = self.settings
        self._mode_var          = tk.StringVar(value=s.mode)
        self.thresh_var         = tk.DoubleVar(value=s.threshold)
        self.ratio_var          = tk.DoubleVar(value=s.preview_ratio)
        self.series_tol_var     = tk.DoubleVar(value=s.series_tolerance_pct)
        self.series_thresh_var  = tk.DoubleVar(value=s.series_threshold_factor)
        self.ar_tol_var         = tk.DoubleVar(value=s.ar_tolerance_pct)
        def _guard(name: str) -> bool:
            own = getattr(s, f"advanced_{name}")
            if own is None:         # what Quick mode wrote was not his choice
                own = getattr(DEFAULTS if s.mode == "quick" else s, name)
            return own
        self.dark_var           = tk.BooleanVar(value=_guard("dark_protection"))
        self.dark_strength_var  = tk.DoubleVar(value=_dark_params_to_strength(s.dark_threshold, s.dark_tighten_factor))
        self.dual_hash_var      = tk.BooleanVar(value=_guard("use_dual_hash"))
        self.hist_var           = tk.BooleanVar(value=_guard("use_histogram"))
        self.hist_sim_var       = tk.DoubleVar(value=s.hist_min_similarity)
        self.brightness_diff_var = tk.DoubleVar(value=s.brightness_max_diff)
        self.ambig_var          = tk.BooleanVar(value=s.ambiguous_detection)
        self.ambig_factor_var   = tk.DoubleVar(value=s.ambiguous_threshold_factor)
        self.disable_series_var = tk.BooleanVar(value=s.disable_series_detection)
        self.rawpy_var          = tk.BooleanVar(value=s.use_rawpy)
        self.strategy_var       = tk.StringVar(value=s.keep_strategy)
        self.all_formats_var    = tk.BooleanVar(value=s.keep_all_formats)
        self.prefer_meta_var    = tk.BooleanVar(value=s.prefer_rich_metadata)
        self.meta_csv_var       = tk.BooleanVar(value=s.collect_metadata and s.export_csv)
        self.ext_report_var     = tk.BooleanVar(value=s.extended_report)
        _dsort = "exif" if s.sort_by_exif_date else ("filename" if s.sort_by_filename_date else "mtime")
        self.date_sort_var      = tk.StringVar(value=_dsort)
        self.mindim_var         = tk.DoubleVar(value=s.min_dimension)
        self.recursive_var      = tk.BooleanVar(value=s.recursive)
        self.skip_names_var     = tk.StringVar(value=s.skip_names)
        self.quick_scan_speed_var = tk.IntVar(value=s.scan_speed)
        import os as _os
        _default_threads = max(1, _os.cpu_count() or 1) if s.scan_threads == 0 else max(1, s.scan_threads)
        self.scan_threads_var = tk.StringVar(value=str(_default_threads))
        self.scan_threads_var.trace_add("write", self._on_setting_change)
        self.dry_var            = tk.BooleanVar(value=s.dry_run)
        self.os_trash_var       = tk.BooleanVar(value=getattr(s, "use_os_trash", False))
        self.remember_nondup_var = tk.BooleanVar(
            value=getattr(s, "apply_remembered_nonduplicates", True))
        self.exact_prepass_var  = tk.BooleanVar(
            value=getattr(s, "exact_duplicate_prepass", True))

        # ── Organize by Date (standalone tab) — own state, decoupled from scan tabs ──
        self.date_org_src_var          = tk.StringVar(value=s.date_org_src)
        self.date_org_out_var          = tk.StringVar(value=s.date_org_out)
        self.date_org_in_place_var     = tk.BooleanVar(value=s.date_org_in_place)
        self.date_org_op_var           = tk.StringVar(value=s.date_org_op)              # "move" | "copy"
        self.date_org_use_exif_var     = tk.BooleanVar(value=s.date_org_use_exif)
        self.date_org_use_filename_var = tk.BooleanVar(value=s.date_org_use_filename)
        self.date_org_use_mtime_var    = tk.BooleanVar(value=s.date_org_use_mtime)
        self.date_org_unknown_var      = tk.StringVar(value=s.date_org_unknown_folder)
        self.date_org_conflict_var     = tk.StringVar(value=s.date_org_conflict)        # "rename" | "skip" | "overwrite"
        self.date_org_recursive_var    = tk.BooleanVar(value=s.date_org_recursive)
        self.date_org_include_raw_var  = tk.BooleanVar(value=s.date_org_include_raw)
        self.date_org_sidecars_var     = tk.BooleanVar(value=s.date_org_move_sidecars)
        self.date_org_dry_var          = tk.BooleanVar(value=s.date_org_dry_run)

        self._details_var       = tk.BooleanVar(value=s.details_visible)
        self._phase_label_var   = tk.StringVar(value="Ready.")
        self._eta_var           = tk.StringVar(value="")
        self._estimate_var      = tk.StringVar(value="Select a source folder to see estimate.")
        self._resume_var        = tk.StringVar(value="")
        self._results_info_var  = tk.StringVar(value="")

        # Date format vars
        init_order_idx, init_sep = self._guess_order_sep(s.date_folder_format)
        self._date_fmt_var_hidden = tk.StringVar(value=s.date_folder_format)
        self.date_fmt_var         = self._date_fmt_var_hidden
        self._date_order_var      = tk.StringVar()
        self._date_order_idx_val  = init_order_idx
        self._date_sep_var        = tk.StringVar(value=init_sep)
        self._date_fmt_example    = tk.StringVar()

        # Video duplicate detection
        self.include_videos_var   = tk.BooleanVar(value=s.include_videos)
        self.video_use_thumb_var  = tk.BooleanVar(value=s.video_use_thumb)
        # Compare Conditions for videos (issue #300)
        self.video_match_content_var = tk.BooleanVar(value=getattr(s, "video_match_content", True))
        self.video_match_format_var = tk.BooleanVar(value=getattr(s, "video_match_format", True))
        self.video_match_size_var   = tk.BooleanVar(value=getattr(s, "video_match_size", True))

        # Auto-update
        self.auto_update_var = tk.BooleanVar(value=s.auto_update)
        self.auto_update_var.trace_add("write", self._on_setting_change)

        self._calib_info_var = tk.StringVar(value=self._calib_info_text())
        self.developer_mode_var = tk.BooleanVar(value=s.developer_mode)
        self.developer_mode_var.trace_add("write", self._on_setting_change)
        self.dark_mode_var = tk.BooleanVar(value=s.dark_mode)
        self.dark_mode_var.trace_add("write", self._on_dark_mode_toggle)

        # Library source mode — "browse" or "library" per folder picker
        self.src_mode_var        = tk.StringVar(value="browse")
        self.trust_lib_src_var   = tk.BooleanVar(value=False)
        self.main_mode_var       = tk.StringVar(value="browse")
        self.trust_lib_main_var  = tk.BooleanVar(value=False)
        self.check_mode_var      = tk.StringVar(value="browse")
        self.trust_lib_check_var = tk.BooleanVar(value=False)

        # Custom scan folder vars
        s2 = self.settings
        self._custom_main_var    = tk.StringVar(value=s2.custom_main_folder)
        self._custom_check_var   = tk.StringVar(value=s2.custom_check_folder)
        self._custom_out_var     = tk.StringVar(value=s2.custom_out_folder or s2.out_folder)
        self._custom_phase_label = tk.StringVar(value="Ready.")
        self._custom_eta_var     = tk.StringVar(value="")
        self._custom_details_var = tk.BooleanVar(value=s2.details_visible)
        self._custom_tracker: PhaseTracker | None = None
        self._custom_estimate_var = tk.StringVar(value="Select folders to see estimate.")
        self._custom_dry_var     = tk.BooleanVar(value=s2.dry_run)
        self._custom_dry_var.trace_add("write", self._on_setting_change)

        # ── Merge tab state ───────────────────────────────────────────────────
        self._merge_main_var       = tk.StringVar(value=getattr(s2, "merge_main_folder", ""))
        self._merge_mode_var       = tk.StringVar(value=getattr(s2, "merge_mode", "destructive"))
        self._merge_subfolder_var  = tk.BooleanVar(value=getattr(s2, "merge_keep_subfolder", False))
        self._merge_recursive_var  = tk.BooleanVar(value=getattr(s2, "merge_recursive", True))
        self._merge_sidecars_var   = tk.BooleanVar(value=getattr(s2, "merge_move_sidecars", True))
        self._merge_phase_label    = tk.StringVar(value="Ready.")
        self._merge_tracker: "PhaseTracker | None" = None
        self._merge_source_folders: list = list(getattr(s2, "merge_source_folders", []))
        # Merge runtime state — completely independent from scan pipeline
        self._merging: bool = False
        self._merge_stop_flag:   list = [False]
        self._merge_pause_flag:  list = [False]
        # MergeExecutor appends here when a drive vanishes mid-merge; the
        # progress poll consumes it to surface the reconnect modal.
        self._merge_drive_disconnect_paths: list = []
        self._merge_drive_modal_open: bool = False
        self._merge_plan = None          # set after scan phase
        self._merge_moves = MovedFiles()    # duplicates of this merge that were moved
        self._merge_selection_cache: "dict | None" = None   # ticks of its review
        self._revert_failed: "set[Path]" = set()            # see _note_revert()
        self._merge_left: dict = {}         # files it does not touch, by kind
        self._merge_applied = False         # Apply was pressed for this plan
        self._merge_card_title: "tk.Label | None" = None
        self._merge_moving = False          # a step that moves files is running
        self._merge_groups: list = []    # groups from last scan
        self._merge_all_records: list = []  # all records from last scan
        self._merge_report_path: "Path | None" = None  # last generated HTML report
        self._merge_pending_progress: "tuple | None" = None
        self._merge_progress_tick_after_id: "int | None" = None
        for _mv in (self._merge_main_var, self._merge_mode_var,
                    self._merge_subfolder_var, self._merge_recursive_var,
                    self._merge_sidecars_var):
            _mv.trace_add("write", self._on_setting_change)

        # Add traces
        for var in (
            self.thresh_var, self.ratio_var, self.series_tol_var, self.series_thresh_var,
            self.ar_tol_var, self.dark_strength_var, self.hist_sim_var,
            self.brightness_diff_var, self.ambig_factor_var, self.mindim_var,
        ):
            var.trace_add("write", lambda *_: self._on_setting_change())

        for var in (
            self.dark_var, self.dual_hash_var, self.hist_var, self.ambig_var,
            self.disable_series_var, self.rawpy_var, self.all_formats_var,
            self.prefer_meta_var, self.meta_csv_var,
            self.ext_report_var,
            self.recursive_var, self.dry_var, self.os_trash_var,
            self.remember_nondup_var, self.exact_prepass_var,
            self.include_videos_var, self.video_use_thumb_var,
            self.video_match_content_var,
            self.video_match_format_var, self.video_match_size_var,
        ):
            var.trace_add("write", self._on_setting_change)
        self.date_sort_var.trace_add("write", self._on_setting_change)
        for var in (self.recursive_var, self.rawpy_var, self.include_videos_var):
            var.trace_add("write", self._on_counted_kinds_change)
        for var in (self.include_videos_var, self.video_match_content_var):
            var.trace_add("write", self._refresh_video_options)

        # Organize-by-Date tab — persist any change immediately
        for _v in (
            self.date_org_src_var, self.date_org_out_var,
            self.date_org_in_place_var, self.date_org_op_var,
            self.date_org_use_exif_var, self.date_org_use_filename_var,
            self.date_org_use_mtime_var, self.date_org_unknown_var,
            self.date_org_conflict_var, self.date_org_recursive_var,
            self.date_org_include_raw_var, self.date_org_sidecars_var,
            self.date_org_dry_var,
        ):
            _v.trace_add("write", self._on_setting_change)

        self.strategy_var.trace_add("write", self._on_setting_change)
        self.skip_names_var.trace_add("write", self._on_setting_change)
        self._date_sep_var.trace_add("write", self._on_date_sep_change)
        self._date_order_var.trace_add("write", self._on_date_fmt_change)

    # ── Scan tab ──────────────────────────────────────────────────────────

    # ── options shared by several screens ─────────────────────────────────

    def _build_raw_option(self, parent: tk.Widget, inline: bool = False) -> None:
        """RAW checkbox.  *inline* adds it to an existing row of options."""
        row = parent
        if not inline:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=(4, 0))
        cb = ttk.Checkbutton(
            row, text=_RAW_OPTION_TEXT, variable=self.rawpy_var,
            state=tk.NORMAL if _RAWPY_AVAILABLE else tk.DISABLED)
        cb.pack(side=tk.LEFT)
        self._raw_option_cbs.append(cb)
        _info_btn(row, "use_rawpy").pack(side=tk.LEFT, padx=2)
        if not _RAWPY_AVAILABLE:
            ttk.Label(row, text="(not installed)", foreground=_M_NOT_INST,
                      font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=2)

    def _build_video_options(self, parent: tk.Widget) -> None:
        """The video settings, identical on every screen that shows them.

        Scan (Quick and Advanced), Compare Scan and Settings used to hold four
        hand-made copies of these rows (Mantis #2751).
        """
        def option(row, text, var, info, first=False):
            cb = ttk.Checkbutton(row, text=text, variable=var)
            cb.pack(side=tk.LEFT, padx=(0 if first else 12, 0))
            _info_btn(row, info).pack(side=tk.LEFT, padx=2)
            return cb

        row = ttk.Frame(parent)
        row.pack(fill=tk.X, pady=(4, 0))
        option(row, "Also find video duplicates", self.include_videos_var,
               "include_videos", first=True)
        thumb = option(row, "Show video thumbnails", self.video_use_thumb_var,
                       "video_use_thumb")

        row = ttk.Frame(parent)
        row.pack(fill=tk.X, padx=(24, 0), pady=(2, 0))
        content = option(row, "Compare picture and sound (finds converted and resized copies)",
                         self.video_match_content_var, "video_match_content", first=True)

        # Conditions of issue #300: they pick the pairs when the content
        # comparison above is off, and have no effect while it is on.
        row = ttk.Frame(parent)
        row.pack(fill=tk.X, padx=(24, 0), pady=(2, 0))
        label = ttk.Label(row, text="Or only compare videos with:")
        label.pack(side=tk.LEFT, padx=(0, 8))
        conditions = [
            option(row, "Same format", self.video_match_format_var,
                   "video_match_format", first=True),
            option(row, "Same file size", self.video_match_size_var, "video_match_size")]
        self._video_option_rows.append(([thumb, content], [label] + conditions))
        self._refresh_video_options()

    def _refresh_video_options(self, *_) -> None:
        """Grey out the video settings that have no effect right now."""
        if self._settings_locked:
            return      # a scan runs or is paused; unlocking calls this again
        videos = self.include_videos_var.get()
        conditions_on = videos and not self.video_match_content_var.get()
        for basic, conditions in self._video_option_rows:
            for widget in basic:
                widget.configure(state=tk.NORMAL if videos else tk.DISABLED)
            for widget in conditions:
                widget.configure(state=tk.NORMAL if conditions_on else tk.DISABLED)

    def _on_counted_kinds_change(self, *_) -> None:
        """What is counted changed: refresh both "Estimated time" lines."""
        self._schedule_estimate_update(delay_ms=400)
        self._on_custom_folder_change()

    def _build_scan_tab(self) -> None:
        tab = self._tab_scan

        # Scrollable body (outer reference saved so we can hide it when showing results)
        self._scan_form_outer, body = _scrollable_frame(tab)

        # Folders
        self._scan_folders_section = _section(body, "Folders")
        self.src_var = self._lib_folder_row(
            self._scan_folders_section, "Source folder:", "src_folder",
            self.src_mode_var, self.trust_lib_src_var,
            browse_cmd=lambda v: self._browse(v, "src_folder"),
            change_cb=self._on_folder_change,
        )
        self.out_var = self._folder_row(self._scan_folders_section, "Output folder:", "out_folder")

        # Mode toggle — M3 segmented button
        self._scan_mode_card = ttk.LabelFrame(body, text="Mode", padding=(16, 8, 16, 10))
        self._scan_mode_card.pack(fill=tk.X, pady=(0, 8))
        mode_row = ttk.Frame(self._scan_mode_card)
        mode_row.pack(fill=tk.X)
        for val, lbl in (("quick", "Quick"), ("advanced", "Advanced")):
            _segment_btn(mode_row, lbl, self._mode_var, val,
                         self._on_mode_change, 12).pack(side=tk.LEFT)

        # Quick Speed card (quick mode only)
        self._quick_speed_frame = ttk.LabelFrame(body, text="Scan Speed", padding=(16, 8, 16, 10))
        _qs_row = ttk.Frame(self._quick_speed_frame)
        _qs_row.pack(fill=tk.X)
        ttk.Label(_qs_row, text="Quality", foreground=_M_HINT,
                  font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 6))
        self._quick_spd_slider = ttk.Scale(
            _qs_row, from_=1, to=10, orient=tk.HORIZONTAL, length=220,
            variable=self.quick_scan_speed_var,
        )
        self._quick_spd_slider.pack(side=tk.LEFT)
        ttk.Label(_qs_row, text="Speed", foreground=_M_HINT,
                  font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(6, 16))
        self._quick_spd_info = ttk.Label(_qs_row, text="", foreground=_ACCENT,
                                         font=("Segoe UI", 9, "bold"))
        self._quick_spd_info.pack(side=tk.LEFT)

        # Dev-mode parameter detail row (shown below slider)
        self._quick_spd_dev_lbl = ttk.Label(
            self._quick_speed_frame, text="", foreground=_M_HINT3,
            font=("Segoe UI", 7), justify=tk.LEFT,
        )

        def _quick_speed_param_text(level: int) -> str:
            udh, uhi, udp = _quality_to_params(level)
            try:
                n_thr = int(self.scan_threads_var.get())
            except Exception:
                n_thr = 1
            parts = [f"threads: {n_thr}"]
            if not udp:
                parts.append("dark protection: off")
            if not udh:
                parts.append("dHash guard: off")
            if not uhi:
                parts.append("histogram guard: off")
            return "  ·  ".join(parts)

        def _update_quick_speed(*_):
            level = max(1, min(10, int(round(self.quick_scan_speed_var.get()))))
            tier = _QUALITY_TIERS[level - 1]
            guard_x = tier[3]
            acc = tier[4]
            if guard_x == 1.0:
                spd_text = "1×  —  100% accuracy"
                fg = _ACCENT
            elif acc == "100%":
                spd_text = f"~{guard_x:.2g}×  —  100% accuracy"
                fg = _ACCENT
            else:
                spd_text = f"~{guard_x:.2g}×  —  accuracy {acc}"
                fg = _M_WARNING
            self._quick_spd_info.configure(text=spd_text, foreground=fg)
            # Dev-mode detail label (immediate, lightweight)
            if self.developer_mode_var.get():
                self._quick_spd_dev_lbl.configure(text=_quick_speed_param_text(level))
                self._quick_spd_dev_lbl.pack(anchor=tk.W, padx=4, pady=(2, 0))
            else:
                self._quick_spd_dev_lbl.pack_forget()
            # Debounced estimate update — only fires after sliding stops
            self._schedule_estimate_update(delay_ms=400)

        # Refresh when dev mode or thread count changes
        self.developer_mode_var.trace_add("write", lambda *_: _update_quick_speed())
        self.quick_scan_speed_var.trace_add("write", _update_quick_speed)
        self.scan_threads_var.trace_add("write", _update_quick_speed)
        _update_quick_speed()

        _qs_fmt_row = ttk.Frame(self._quick_speed_frame)
        _qs_fmt_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(_qs_fmt_row, text="Keep all formats (keep best copy per file extension)",
                        variable=self.all_formats_var).pack(side=tk.LEFT)
        _info_btn(_qs_fmt_row, "keep_all_formats").pack(side=tk.LEFT, padx=2)

        self._build_raw_option(self._quick_speed_frame)
        self._build_video_options(self._quick_speed_frame)

        # Compact key settings (advanced mode only)
        self._compact_adv_frame = ttk.LabelFrame(body, text="Key Settings", padding=(16, 6, 16, 8))
        _crows = [ttk.Frame(self._compact_adv_frame) for _ in range(4)]
        for cr in _crows:
            cr.pack(fill=tk.X, pady=2)

        ttk.Checkbutton(_crows[0], text="Ambiguous Match Detection",
                        variable=self.ambig_var).pack(side=tk.LEFT)
        _info_btn(_crows[0], "ambiguous_detection").pack(side=tk.LEFT, padx=2)
        ttk.Label(_crows[0], text="  ", width=3).pack(side=tk.LEFT)
        ttk.Checkbutton(_crows[0], text="Disable Series Detection",
                        variable=self.disable_series_var).pack(side=tk.LEFT)
        _info_btn(_crows[0], "disable_series").pack(side=tk.LEFT, padx=2)

        ttk.Checkbutton(_crows[1], text="Scan subfolders recursively",
                        variable=self.recursive_var).pack(side=tk.LEFT)
        _info_btn(_crows[1], "recursive").pack(side=tk.LEFT, padx=2)
        ttk.Label(_crows[1], text="  ", width=3).pack(side=tk.LEFT)
        self._build_raw_option(_crows[1], inline=True)

        ttk.Label(_crows[2], text="Prefer to keep:", width=14, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Radiobutton(_crows[2], text="Largest resolution",
                        variable=self.strategy_var, value="pixels").pack(side=tk.LEFT)
        ttk.Radiobutton(_crows[2], text="Oldest file date",
                        variable=self.strategy_var, value="oldest").pack(side=tk.LEFT, padx=6)
        _info_btn(_crows[2], "keep_strategy").pack(side=tk.LEFT, padx=2)

        ttk.Checkbutton(_crows[3], text="Keep all formats (keep best copy per file extension)",
                        variable=self.all_formats_var).pack(side=tk.LEFT)
        _info_btn(_crows[3], "keep_all_formats").pack(side=tk.LEFT, padx=2)

        self._build_video_options(self._compact_adv_frame)

        # Estimate
        self._estimate_frame = ttk.Frame(body, style="Page.TFrame")
        self._estimate_frame.pack(fill=tk.X, pady=(2, 4))
        ttk.Label(self._estimate_frame, textvariable=self._estimate_var,
                  foreground=_M_HINT2, font=("Segoe UI", 8, "italic"),
                  style="Page.TLabel").pack(anchor=tk.W)

        # Resume notice
        self._resume_frame = ttk.Frame(body, style="Page.TFrame")
        self._resume_frame.pack(fill=tk.X, pady=(2, 2))
        self._resume_lbl = ttk.Label(
            self._resume_frame, textvariable=self._resume_var,
            foreground=_M_PURPLE, font=("Segoe UI", 8, "bold"),
            style="Page.TLabel")
        self._resume_lbl.pack(side=tk.LEFT)
        self._resume_btn  = ttk.Button(self._resume_frame, text="Resume",  command=self._resume_scan)
        self._discard_btn = ttk.Button(self._resume_frame, text="Discard", command=self._discard_resume)

        # Progress panel (fixed, bottom of tab)
        self._prog_frame = ttk.LabelFrame(tab, text="Progress", padding=(16, 6, 16, 8))
        self._prog_frame.pack(fill=tk.X, side=tk.BOTTOM, padx=20, pady=(0, 2))

        # Phase label row: pulsing dot + label side by side
        # Use ttk.Frame so it inherits the LabelFrame background in both themes
        _phase_row = ttk.Frame(self._prog_frame)
        _phase_row.pack(anchor=tk.W, fill=tk.X)
        self._scan_pulse_dot = _anim.PulsingDot(
            _phase_row, fg_color=_M_SUCCESS, bg_color=_CARD_BG)
        # dot starts hidden; shown when scanning begins
        self._scan_phase_lbl = ttk.Label(
            _phase_row, textvariable=self._phase_label_var,
            font=("Segoe UI", 9, "bold"))
        self._scan_phase_lbl.pack(side=tk.LEFT, anchor=tk.W)
        # Phase transition flash (triggers on phase change)
        self._scan_phase_flash = _anim.PhaseFlash(
            self._scan_phase_lbl, accent_color=_ACCENT, normal_color=_M_TEXT1)
        self._progress_bar = ttk.Progressbar(self._prog_frame, mode="determinate", maximum=100)
        self._progress_bar.pack(fill=tk.X, pady=(6, 3))
        ttk.Label(self._prog_frame, textvariable=self._eta_var,
                  foreground=_M_TEXT2, font=("Segoe UI", 8)).pack(anchor=tk.W)
        ttk.Checkbutton(
            self._prog_frame, text="Show phase details",
            variable=self._details_var, command=self._toggle_details,
        ).pack(anchor=tk.W, pady=(4, 0))
        self._detail_text = tk.Text(
            self._prog_frame, height=7, state=tk.DISABLED,
            font=("Consolas", 8), bg=_M3_SURFACE1, fg=_M_TEXT2,
            relief=tk.FLAT, highlightthickness=0,
        )
        # Show details panel if setting is already on
        if self._details_var.get():
            self._detail_text.pack(fill=tk.X, pady=(4, 0))

        # Button bar (fixed, very bottom of tab)
        self._scan_btn_bar = tk.Frame(tab, bg=_M3_SURFACE2, pady=8)
        btn_bar = self._scan_btn_bar
        btn_bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(btn_bar, height=1, bg=_M_DIVIDER).place(relx=0, rely=0, relwidth=1)

        _GR = "#616161"

        # Idle frame: shown when not scanning
        self._scan_idle_frame = tk.Frame(btn_bar, bg=_M3_SURFACE2)
        self._scan_idle_frame.pack(fill=tk.X, padx=4)

        _mat_btn(self._scan_idle_frame, "Reset Defaults",
                 self._reset_defaults, _GR).pack(side=tk.LEFT, padx=(4, 4))

        self._scan_last_calib_btn = _mat_btn(
            self._scan_idle_frame, "↩ Last Calibration",
            self._apply_last_calibration, _BTN_PRIMARY)
        self._scan_last_calib_btn.pack(side=tk.LEFT, padx=4)
        if self.settings.calibrated_threshold == 0:
            _mat_disable(self._scan_last_calib_btn)

        self.scan_btn = _mat_btn(self._scan_idle_frame, "▶  Start Scan",
                                 self._start_scan, _BTN_SUCCESS)
        self.scan_btn.pack(side=tk.RIGHT, padx=(4, 8))

        # Active frame: shown while scanning
        self._scan_active_frame = tk.Frame(btn_bar, bg=_M3_SURFACE2)
        # Not packed initially

        self.stop_btn = _mat_btn(self._scan_active_frame, "■  Stop",
                                 self._stop_scan, _BTN_ERROR)
        self.stop_btn.pack(side=tk.LEFT, padx=(4, 4))

        self.pause_btn = _mat_btn(self._scan_active_frame, "⏸  Pause",
                                  self._pause_scan, _M_AMBER, fg=on_colour(_M_AMBER))
        self.pause_btn.pack(side=tk.LEFT, padx=4)

        self._apply_mode()

        # Inline results frame — shown after scan completes, replaces the form
        self._scan_inline_result_frame = tk.Frame(tab, bg=_BG)
        # (not packed until scan done)

    # ── Scan inline results ───────────────────────────────────────────────

    def _build_results_tab_content(self) -> None:
        tab = self._scan_inline_result_frame

        # Container shown when viewer is NOT active (summary + buttons)
        self._results_summary_frame = tk.Frame(tab, bg=_BG)
        self._results_summary_frame.pack(fill=tk.BOTH, expand=True)
        sf = self._results_summary_frame

        # Polished empty state shown before first scan
        self._results_placeholder = tk.Frame(sf, bg=_BG)
        self._results_placeholder.pack(expand=True)
        tk.Label(self._results_placeholder,
                 text="\U0001f5bc",   # framed-picture emoji as icon
                 font=("Segoe UI", 40), bg=_BG, fg=_M_HINT4).pack(pady=(0, 8))
        tk.Label(self._results_placeholder,
                 text="No scan results yet",
                 font=("Segoe UI", 14, "bold"), bg=_BG, fg=_M_TEXT2).pack()
        tk.Label(self._results_placeholder,
                 text="Select a source folder on the Scan tab and click  Start Scan\n"
                      "to find duplicate images in your collection.",
                 font=("Segoe UI", 9), bg=_BG, fg=_M_HINT3,
                 justify=tk.CENTER).pack(pady=(4, 16))
        _mat_btn(self._results_placeholder,
                 "Go to Scan tab",
                 lambda: self._nb.select(self._tab_scan),
                 _BTN_PRIMARY, font_size=10).pack()

        # Success card (hidden until scan completes; contents rebuilt dynamically)
        self._results_info_card = tk.Frame(sf, bg=_CARD_BG, bd=0, relief=tk.FLAT,
                                           highlightthickness=0)

        # Action buttons row (separate so _on_done can enable/disable each independently)
        self._results_btn_row = tk.Frame(sf, bg=_BG)
        btn_row = self._results_btn_row

        self.inapp_report_btn = _mat_btn(btn_row, "📋  View Report",
                                         self._open_inapp_report, _BTN_PRIMARY)
        self.inapp_report_btn.pack(side=tk.LEFT, padx=(0, 6))
        _mat_disable(self.inapp_report_btn)

        self.browser_report_btn = _mat_btn(btn_row, "🌐  HTML Report",
                                           self._open_browser_report, _BTN_SECONDARY)
        self.browser_report_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self.browser_report_btn)

        self.accept_btn = _mat_btn(btn_row, "📦  Move Duplicates",
                                   self._accept_and_move, _BTN_SUCCESS)
        self.accept_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self.accept_btn)

        self.revert_all_btn = _mat_btn(btn_row, "↩  Revert All", self._revert_all, _BTN_SECONDARY)
        self.revert_all_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self.revert_all_btn)

        # What a move or Revert All does and did; the Progress card with the
        # same line is not on this screen.
        self._results_status_var = tk.StringVar()
        self._results_status_lbl = tk.Label(
            sf, textvariable=self._results_status_var, font=("Segoe UI", 9),
            bg=_BG, fg=_M_TEXT2, anchor=tk.W, justify=tk.LEFT, wraplength=900)

        # Divider
        self._results_divider = tk.Frame(sf, height=1, bg=_M_DIVIDER)

        # Start New Scan
        self._results_new_frame = tk.Frame(sf, bg=_BG)
        _mat_btn(self._results_new_frame, "   +  Start New Scan   ",
                 self._new_scan_prompt, _BTN_PRIMARY, font_size=11).pack()
        ttk.Label(self._results_new_frame,
                  text="Clears current results and starts a new scan.", style="Page.TLabel",
                  foreground=_M_HINT3, font=("Segoe UI", 8)).pack(pady=(6, 0))

        # Container for the embedded ReportViewer (packed on demand)
        self._results_viewer_host = tk.Frame(tab, bg=_BG)

    def _embed_report_viewer(
        self,
        groups: list,
        solo_originals: list,
        broken_files: list,
        out: str,
        apply_cb=None,
    ) -> None:
        """Embed ReportViewer as a Frame inside the Results tab."""
        # Clear any existing viewer
        for w in self._results_viewer_host.winfo_children():
            w.destroy()

        # Hide summary, show viewer host
        self._results_summary_frame.pack_forget()
        self._results_viewer_host.pack(fill=tk.BOTH, expand=True)

        log_path = ops_log_path(Path(out)) if out else None

        def _on_close():
            # Save selection state before destroying the viewer
            for w in self._results_viewer_host.winfo_children():
                if isinstance(w, ReportViewer):
                    self._scan_selection_cache = w.keep_choices()
                    break
            if self._moves.everything():
                _mat_enable(self.revert_all_btn)
            elif self._last_scan_info.get("applied"):
                self._mark_applied(self._last_scan_info, applied=False)
                self._update_results_tab_ui()
            self._results_viewer_host.pack_forget()
            for w in self._results_viewer_host.winfo_children():
                w.destroy()
            self._results_summary_frame.pack(fill=tk.BOTH, expand=True)
            # The review screen's Keep… menu can remember/forget "not a
            # duplicate" pairs; keep the Settings tab's count in sync.
            self._refresh_forget_nondup_btn()

        viewer = ReportViewer(
            self._results_viewer_host,
            groups,
            ops_log_path=log_path,
            on_apply_cb=apply_cb,
            solo_originals=solo_originals,
            broken_files=broken_files,
            settings=self.settings,
            on_close_cb=_on_close,
            selection_cache=self._scan_selection_cache,
            out_folder=out,
            folder_cb=self.out_var.set,
            threshold_cb=self.thresh_var.set,
            moves=self._moves,
        )
        viewer.pack(fill=tk.BOTH, expand=True)

    def _show_results_tab(self) -> None:
        """Show inline scan results within the Scan tab (replaces old separate Results tab)."""
        self._scan_form_outer.pack_forget()
        self._prog_frame.pack_forget()
        self._scan_btn_bar.pack_forget()
        self._scan_inline_result_frame.pack(fill=tk.BOTH, expand=True)

    def _say_on_results(self, text: str) -> None:
        """Show *text* on the results screen and in the Progress card."""
        self._phase_label_var.set(text)
        self._results_status_var.set(text)

    def _say_on_custom_results(self, text: str) -> None:
        """The same for Compare Scan."""
        self._custom_phase_label.set(text)
        self._custom_results_status_var.set(text)

    def _hide_results_tab(self) -> None:
        """Restore the scan form by hiding the inline results view."""
        self._scan_inline_result_frame.pack_forget()
        # Clear any embedded viewer so it's fresh next time
        for w in self._results_viewer_host.winfo_children():
            w.destroy()
        self._results_viewer_host.pack_forget()
        self._results_summary_frame.pack(fill=tk.BOTH, expand=True)
        # Restore scan form panels in original pack order
        self._scan_form_outer.pack(fill=tk.BOTH, expand=True)
        self._prog_frame.pack(fill=tk.X, side=tk.BOTTOM, padx=20, pady=(0, 2))
        self._scan_btn_bar.pack(fill=tk.X, side=tk.BOTTOM)

    def _update_results_tab_ui(self, extra: "dict | None" = None) -> None:
        """Rebuild the success card and show/enable action buttons on the Results tab."""
        if extra:
            self._last_scan_info.update(extra)
        i = self._last_scan_info
        if not i:
            return

        ts         = i.get("date", "")
        src        = i.get("src_folder", "–")
        files      = i.get("total_files", 0)
        n_groups   = i.get("groups", 0)
        n_dupes    = i.get("duplicates", 0)
        n_solo     = i.get("n_solo", 0)
        n_ambig    = i.get("n_ambiguous", 0)
        space_b    = i.get("space_saved", 0)
        applied    = i.get("applied", False)
        dur_s      = i.get("duration_s", 0.0)

        # Space label
        space_mb = space_b / (1024 * 1024) if space_b else 0.0
        if space_mb >= 1024:
            space_lbl = f"{space_mb / 1024:.1f} GB"
        elif space_mb >= 1:
            space_lbl = f"{space_mb:.1f} MB"
        elif space_b > 0:
            space_lbl = f"{space_b // 1024} KB"
        else:
            space_lbl = "–"

        # ── Rebuild card contents ─────────────────────────────────────────
        for w in self._results_info_card.winfo_children():
            w.destroy()

        # Green top bar
        bar_col = _M_SUCCESS if n_dupes > 0 else _ACCENT
        tk.Frame(self._results_info_card, height=4, bg=bar_col).pack(fill=tk.X)

        # Header row
        hdr = tk.Frame(self._results_info_card, bg=_CARD_BG)
        hdr.pack(fill=tk.X, padx=16, pady=(12, 4))
        title = "✅  Scan Complete" + ("  ·  ✓ Applied" if applied else "")
        tk.Label(hdr, text=title,
                 font=("Segoe UI", 12, "bold"), bg=_CARD_BG, fg=bar_col).pack(side=tk.LEFT)
        if ts:
            tk.Label(hdr, text=ts, font=("Segoe UI", 8),
                     bg=_CARD_BG, fg=_M_HINT5).pack(side=tk.RIGHT, pady=(2, 0))

        # Source path
        tk.Label(self._results_info_card,
                 text=f"📁  {src}", font=("Segoe UI", 9),
                 bg=_CARD_BG, fg=_M_TEXT2, anchor=tk.W,
                 wraplength=900).pack(fill=tk.X, padx=16, pady=(0, 10))

        tk.Frame(self._results_info_card, height=1, bg=_M_DIVIDER).pack(
            fill=tk.X, padx=16, pady=(0, 10))

        # Stat cells row
        stats_row = tk.Frame(self._results_info_card, bg=_CARD_BG)
        stats_row.pack(fill=tk.X, padx=16, pady=(0, 10))

        def _stat_cell(parent, value, label, fg=_M_TEXT1, tint=None):
            """Render a stat cell; tint adds a soft background behind the number."""
            cell_bg = tint if tint else _CARD_BG
            cell = tk.Frame(parent, bg=cell_bg, padx=8 if tint else 0, pady=4 if tint else 0)
            cell.pack(side=tk.LEFT, padx=(0, 16))
            vstr = f"{value:,}" if isinstance(value, int) else str(value)
            tk.Label(cell, text=vstr, font=("Segoe UI", 20, "bold"),
                     bg=cell_bg, fg=fg).pack(anchor=tk.W)
            tk.Label(cell, text=label, font=("Segoe UI", 8),
                     bg=cell_bg, fg=_M_TEXT2).pack(anchor=tk.W)

        _stat_cell(stats_row, files, "files scanned")
        _dup_tint = _M_ERROR_TINT if n_groups > 0 else None
        _stat_cell(stats_row, n_groups, "dup groups",
                   _M_ERROR if n_groups > 0 else _M_TEXT1,
                   tint=_dup_tint)
        _stat_cell(stats_row, n_dupes, "duplicates",
                   _M_ERROR if n_dupes > 0 else _M_TEXT1,
                   tint=_dup_tint)
        _stat_cell(stats_row, space_lbl, "space to free",
                   _M_SUCCESS if space_b > 0 else _M_TEXT1,
                   tint=_M_SUCCESS_TINT if space_b > 0 else None)
        if dur_s:
            _stat_cell(stats_row, _fmt_duration(dur_s), "scan time")

        # Summary line
        parts: list[str] = []
        if n_solo:
            parts.append(f"✓  {count_of(n_solo, 'safe original')}")
        if n_ambig:
            parts.append(f"⚠  {count_of(n_ambig, 'group')} to review")
        if i.get("n_formats"):
            parts.append(_kept_formats_text(i["n_formats"]))
        unread = i.get("unread") or []
        if n_groups == 0:
            parts.append(_nothing_found_text(files, unread))
        if parts:
            tk.Label(self._results_info_card,
                     text="   ·   ".join(parts),
                     font=("Segoe UI", 9), bg=_CARD_BG,
                     fg=_M_TEXT2, anchor=tk.W, justify=tk.LEFT, wraplength=900).pack(
                         fill=tk.X, padx=16, pady=(0, 14))
        self._add_unread_notes(self._results_info_card, unread, i.get("unread_heic"))

        # Show card and buttons (hide placeholder)
        self._results_placeholder.pack_forget()
        self._results_info_card.pack(fill=tk.X, padx=16, pady=(16, 8))
        self._results_btn_row.pack(fill=tk.X, padx=16, pady=6)
        self._results_status_lbl.pack(fill=tk.X, padx=20)
        self._results_divider.pack(fill=tk.X, padx=16, pady=(4, 14))
        self._results_new_frame.pack(pady=10)
        # Slide-down reveal animation on the results card
        try:
            _anim.SlideDownReveal(self._results_info_card, duration_ms=350).play()
        except Exception:
            pass

    @staticmethod
    def _add_unread_notes(card: tk.Frame, unread: "list[str]", heic: bool) -> None:
        """Lines at the end of a result card: what the scan could not look at."""
        lines = [f"⚠  {note}." for note in unread]
        if heic:
            lines.append(HEIC_HINT)
        for n, line in enumerate(lines):
            tk.Label(card, text=line, font=("Segoe UI", 9), bg=_CARD_BG,
                     fg=_M_HINT5, anchor=tk.W, justify=tk.LEFT, wraplength=900).pack(
                         fill=tk.X, padx=16, pady=(0, 14 if n == len(lines) - 1 else 4))

    # ── Organize by Date tab ──────────────────────────────────────────────

    def _build_organize_tab(self) -> None:
        """Standalone tab for organizing photos into date-named subfolders.

        Independent of the duplicate-removal pipeline — no scanning, no
        deduplication, no comparing.  Just date detection (EXIF / filename /
        mtime) → subfolder routing → move or copy.
        """
        tab = self._tab_organize

        # Scrollable body
        outer, body = _scrollable_frame(tab)

        # ── Intro card ────────────────────────────────────────────────────
        intro = tk.Frame(body, bg=_M_INFO_BG, highlightthickness=1,
                          highlightbackground=_M_INFO_BORDER)
        intro.pack(fill=tk.X, pady=(0, 10))
        tk.Label(intro,
                 text="Organize photos into date-named subfolders",
                 font=("Segoe UI", 11, "bold"),
                 bg=_M_INFO_BG, fg=_M_INFO_FG,
                 anchor=tk.W).pack(fill=tk.X, padx=14, pady=(10, 0))
        tk.Label(intro,
                 text=("Detects each image's date from EXIF, then filename, then file-modified time, "
                       "and moves or copies it into a date-named subfolder. Duplicates are NOT touched — "
                       "for that, use the Scan or Compare Scan tabs."),
                 font=("Segoe UI", 9), bg=_M_INFO_BG, fg=_M_INFO_FG,
                 anchor=tk.W, justify=tk.LEFT, wraplength=720).pack(fill=tk.X, padx=14, pady=(2, 10))

        # ── Folders ───────────────────────────────────────────────────────
        folders = _section(body, "Folders")

        # Source row
        src_row = ttk.Frame(folders); src_row.pack(fill=tk.X, pady=3)
        ttk.Label(src_row, text="Source folder:", width=16, anchor=tk.W).pack(side=tk.LEFT)
        src_ent = ttk.Entry(src_row, textvariable=self.date_org_src_var)
        src_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._bind_paste_normalize(src_ent, self.date_org_src_var)
        ttk.Button(src_row, text="Browse…",
                   command=lambda: self._browse(self.date_org_src_var, "date_org_src")).pack(side=tk.RIGHT)

        # Destination row + in-place toggle
        dest_row = ttk.Frame(folders); dest_row.pack(fill=tk.X, pady=3)
        ttk.Label(dest_row, text="Destination:", width=16, anchor=tk.W).pack(side=tk.LEFT)
        self._date_org_out_ent = ttk.Entry(dest_row, textvariable=self.date_org_out_var)
        self._date_org_out_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._bind_paste_normalize(self._date_org_out_ent, self.date_org_out_var)
        self._date_org_out_btn = ttk.Button(dest_row, text="Browse…",
                   command=lambda: self._browse(self.date_org_out_var, "date_org_out"))
        self._date_org_out_btn.pack(side=tk.RIGHT)

        ip_row = ttk.Frame(folders); ip_row.pack(fill=tk.X, pady=(2, 0))
        ttk.Checkbutton(ip_row,
                        text="Organize files inside the source folder (no separate destination)",
                        variable=self.date_org_in_place_var,
                        command=self._on_date_org_in_place_toggle).pack(side=tk.LEFT)
        _info_btn(ip_row, "date_org_in_place").pack(side=tk.LEFT, padx=4)

        # ── Operation ─────────────────────────────────────────────────────
        op_section = _section(body, "Operation")
        op_row = _row(op_section)
        ttk.Label(op_row, text="Action:", width=16, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Radiobutton(op_row, text="Move", variable=self.date_org_op_var, value="move").pack(side=tk.LEFT)
        ttk.Radiobutton(op_row, text="Copy (originals stay)",
                        variable=self.date_org_op_var, value="copy").pack(side=tk.LEFT, padx=(12, 0))
        _info_btn(op_row, "date_org_op").pack(side=tk.LEFT, padx=4)

        sc_row = _row(op_section)
        ttk.Checkbutton(sc_row, text="Move/copy sidecars (.xmp, .aae)",
                        variable=self.date_org_sidecars_var).pack(side=tk.LEFT)
        _info_btn(sc_row, "date_org_move_sidecars").pack(side=tk.LEFT, padx=4)

        raw_row = _row(op_section)
        ttk.Checkbutton(raw_row, text="Include RAW files (CR2 / NEF / ARW / DNG / …)",
                        variable=self.date_org_include_raw_var).pack(side=tk.LEFT)
        _info_btn(raw_row, "date_org_include_raw").pack(side=tk.LEFT, padx=4)

        rec_row = _row(op_section)
        ttk.Checkbutton(rec_row, text="Recursive — include subfolders",
                        variable=self.date_org_recursive_var).pack(side=tk.LEFT)
        _info_btn(rec_row, "date_org_recursive").pack(side=tk.LEFT, padx=4)

        # ── Date detection ────────────────────────────────────────────────
        dd = _section(body, "Date Detection (priority order)")

        ttk.Label(dd, text="Each file's date is taken from the first source below that returns a value.",
                 foreground=_M_HINT, font=("Segoe UI", 8), wraplength=720).pack(anchor=tk.W, pady=(0, 4))

        for label, var, key in (
            ("1.  EXIF DateTimeOriginal (camera capture time)", self.date_org_use_exif_var,     "date_org_use_exif"),
            ("2.  Date in filename (e.g. IMG_20240315_…)",       self.date_org_use_filename_var, "date_org_use_filename"),
            ("3.  File modified time (filesystem fallback)",     self.date_org_use_mtime_var,    "date_org_use_mtime"),
        ):
            r = _row(dd)
            ttk.Checkbutton(r, text=label, variable=var).pack(side=tk.LEFT)
            _info_btn(r, key).pack(side=tk.LEFT, padx=4)

        ud_row = _row(dd)
        ttk.Label(ud_row, text="Unknown date folder:", width=22, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Entry(ud_row, textvariable=self.date_org_unknown_var, width=24).pack(side=tk.LEFT)
        _info_btn(ud_row, "date_org_unknown_folder").pack(side=tk.LEFT, padx=4)
        ttk.Label(ud_row, text="(used when no date can be detected)",
                 foreground=_M_HINT, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=8)

        # ── Folder format ─────────────────────────────────────────────────
        ff = _section(body, "Folder Format")

        fmt_row = _row(ff)
        ttk.Label(fmt_row, text="Date order:", width=16, anchor=tk.W).pack(side=tk.LEFT)
        init_idx, init_sep = self._guess_order_sep(self.settings.date_folder_format)
        # Reuse the shared format vars (now this tab is the only consumer)
        self._date_order_cb = ttk.Combobox(fmt_row, textvariable=self._date_order_var,
                                            width=18, state="readonly")
        self._date_order_cb.pack(side=tk.LEFT)
        ttk.Label(fmt_row, text="  Separator:").pack(side=tk.LEFT, padx=(8, 0))
        self._date_sep_cb = ttk.Combobox(fmt_row, textvariable=self._date_sep_var,
                                          values=self._DATE_SEPARATORS, width=4, state="readonly")
        self._date_sep_cb.pack(side=tk.LEFT, padx=(2, 0))
        _info_btn(fmt_row, "date_folder_format").pack(side=tk.LEFT, padx=4)
        ttk.Label(fmt_row, textvariable=self._date_fmt_example,
                 foreground=_M_HINT2, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=8)
        self._refresh_date_order_choices(init_sep, init_idx)

        # ── Conflicts ─────────────────────────────────────────────────────
        co = _section(body, "Conflict Policy")
        co_row = _row(co)
        ttk.Label(co_row, text="If file already exists:", width=22, anchor=tk.W).pack(side=tk.LEFT)
        for val, lbl in (("rename", "Rename (append _1, _2, …)"),
                         ("skip", "Skip"),
                         ("overwrite", "Overwrite")):
            ttk.Radiobutton(co_row, text=lbl, variable=self.date_org_conflict_var,
                            value=val).pack(side=tk.LEFT, padx=(0, 8))
        _info_btn(co_row, "date_org_conflict").pack(side=tk.LEFT, padx=4)

        # ── Dry-run + start ───────────────────────────────────────────────
        run_section = _section(body, "Run")
        dr_row = _row(run_section)
        ttk.Checkbutton(dr_row, text="Dry run — preview only, no files moved or copied",
                        variable=self.date_org_dry_var).pack(side=tk.LEFT)
        _info_btn(dr_row, "date_org_dry_run").pack(side=tk.LEFT, padx=4)

        # ── Progress (above buttons; wired by worker) ─────────────────────
        self._date_org_phase_var = tk.StringVar(value="Ready.")
        self._date_org_msg_var   = tk.StringVar(value="")
        prog_section = self._date_org_prog_section = _section(body, "Progress")
        _do_phase_row = ttk.Frame(prog_section)
        _do_phase_row.pack(anchor=tk.W, fill=tk.X)
        self._date_org_pulse_dot = _anim.PulsingDot(
            _do_phase_row, fg_color=_M_SUCCESS, bg_color=_CARD_BG)
        ttk.Label(_do_phase_row, textvariable=self._date_org_phase_var,
                 font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, anchor=tk.W)
        self._date_org_pbar = ttk.Progressbar(prog_section, mode="determinate", maximum=100)
        self._date_org_pbar.pack(fill=tk.X, pady=(6, 3))
        ttk.Label(prog_section, textvariable=self._date_org_msg_var,
                 foreground=_M_TEXT2, font=("Segoe UI", 8)).pack(anchor=tk.W)

        # ── Results panel ─────────────────────────────────────────────────
        self._date_org_result_section = _section(body, "Last Run Summary")
        self._date_org_result_text = tk.Text(
            self._date_org_result_section, height=8, state=tk.DISABLED,
            font=("Consolas", 9), bg=_M3_SURFACE1, fg=_M_TEXT2,
            relief=tk.FLAT, highlightthickness=0, wrap=tk.NONE,
        )
        self._date_org_result_text.pack(fill=tk.BOTH, expand=True, pady=(2, 0))
        self._set_date_org_result(
            "No run yet. Pick a source folder, choose Move or Copy, and click Start.\n"
            "Tip: leave 'Dry run' ON the first time to preview the result without moving anything."
        )

        # ── Button bar (sticky bottom) ────────────────────────────────────
        btn_bar = tk.Frame(tab, bg=_M3_SURFACE2, pady=8)
        btn_bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(btn_bar, height=1, bg=_M_DIVIDER).place(relx=0, rely=0, relwidth=1)

        _GR = "#616161"
        self._date_org_idle_frame = tk.Frame(btn_bar, bg=_M3_SURFACE2)
        self._date_org_idle_frame.pack(fill=tk.X, padx=4)
        _mat_btn(self._date_org_idle_frame, "Reset Defaults",
                 self._reset_date_org_defaults, _GR).pack(side=tk.LEFT, padx=4)
        _mat_btn(self._date_org_idle_frame, "↩  Revert Last Run",
                 self._revert_date_org_run, _BTN_SECONDARY).pack(side=tk.LEFT, padx=4)
        _mat_btn(self._date_org_idle_frame, "▶  Start",
                 self._start_date_org, _BTN_SUCCESS).pack(side=tk.RIGHT, padx=(4, 8))

        self._date_org_active_frame = tk.Frame(btn_bar, bg=_M3_SURFACE2)
        self._date_org_stop_btn = _mat_btn(self._date_org_active_frame, "■  Stop",
                                           self._stop_date_org, _BTN_ERROR)
        self._date_org_stop_btn.pack(side=tk.LEFT, padx=4)

        # Internal state
        self._date_org_running   = False
        self._date_org_dry       = False
        self._date_org_stop_flag: list[bool] = [False]
        self._date_org_thread = None
        # Progress callback coalescing — same pattern as scan tabs
        self._date_org_cb_pending: bool = False
        self._date_org_pending: "tuple | None" = None

        # Apply initial visibility for in-place toggle
        self._on_date_org_in_place_toggle()

    # ── Organize-by-Date helpers / controls ───────────────────────────────

    def _on_date_org_in_place_toggle(self) -> None:
        """Disable the destination entry/browse button when 'in-place' is on."""
        in_place = bool(self.date_org_in_place_var.get())
        try:
            state = "disabled" if in_place else "normal"
            self._date_org_out_ent.configure(state=state)
            self._date_org_out_btn.configure(state=state)
        except Exception:
            pass
        self._on_setting_change()

    def _set_date_org_result(self, text: str) -> None:
        try:
            w = self._date_org_result_text
            w.configure(state=tk.NORMAL)
            w.delete("1.0", tk.END)
            w.insert("1.0", text)
            w.configure(state=tk.DISABLED)
        except Exception:
            pass

    def _reset_date_org_defaults(self) -> None:
        """Reset only the Organize-by-Date toggles (folders are kept)."""
        d = DEFAULTS
        self.date_org_in_place_var.set(d.date_org_in_place)
        self.date_org_op_var.set(d.date_org_op)
        self.date_org_use_exif_var.set(d.date_org_use_exif)
        self.date_org_use_filename_var.set(d.date_org_use_filename)
        self.date_org_use_mtime_var.set(d.date_org_use_mtime)
        self.date_org_unknown_var.set(d.date_org_unknown_folder)
        self.date_org_conflict_var.set(d.date_org_conflict)
        self.date_org_recursive_var.set(d.date_org_recursive)
        self.date_org_include_raw_var.set(d.date_org_include_raw)
        self.date_org_sidecars_var.set(d.date_org_move_sidecars)
        self.date_org_dry_var.set(d.date_org_dry_run)
        self._on_date_org_in_place_toggle()
        self._schedule_settings_save()

    def _date_org_validate(self) -> "tuple[Path, Path | None] | None":
        """Validate the form and return (src, dest_or_None). Show messagebox on failure."""
        src_str = self.date_org_src_var.get().strip()
        if not src_str:
            messagebox.showerror("Source folder required",
                                 "Please choose a source folder before starting.",
                                 parent=self.root)
            return None
        src = Path(self._normalize_folder_path(src_str))
        if not src.exists() or not src.is_dir():
            messagebox.showerror("Source folder not found",
                                 f"The source folder does not exist or is not a folder:\n\n{src}",
                                 parent=self.root)
            return None

        if not (self.date_org_use_exif_var.get()
                or self.date_org_use_filename_var.get()
                or self.date_org_use_mtime_var.get()):
            messagebox.showerror("No date source enabled",
                                 "Enable at least one date detection source "
                                 "(EXIF, filename, or file modified time) before starting.",
                                 parent=self.root)
            return None

        if self.date_org_in_place_var.get():
            return src, None

        out_str = self.date_org_out_var.get().strip()
        if not out_str:
            messagebox.showerror("Destination required",
                                 "Please choose a destination folder, or enable "
                                 "'Organize files inside the source folder'.",
                                 parent=self.root)
            return None
        dest = Path(self._normalize_folder_path(out_str))
        try:
            if dest.resolve() == src.resolve():
                messagebox.showerror("Source and destination are the same",
                                     "The destination folder must be different from the source. "
                                     "If you want to organize files in place, enable the in-place option.",
                                     parent=self.root)
                return None
        except Exception:
            pass

        return src, dest

    def _start_date_org(self) -> None:
        if self._date_org_running:
            return

        # Block if a duplicate scan is in progress (shared error_handler / progress UI)
        if self._scanning:
            messagebox.showinfo("Scan in progress",
                                "A duplicate scan is currently running.  Wait for it to finish "
                                "before starting an Organize-by-Date run.",
                                parent=self.root)
            return

        validated = self._date_org_validate()
        if validated is None:
            return
        src, dest = validated

        # Persist current settings before running
        self._collect_settings()
        save_settings(self.settings, SETTINGS_PATH)

        # Snapshot every option onto local plain values so the worker thread
        # never reads Tk vars (those are main-thread-only).
        op_settings = {
            "src": src,
            "dest": dest,
            "in_place": self.date_org_in_place_var.get(),
            "operation": self.date_org_op_var.get() or "move",
            "date_format": self.settings.date_folder_format or "%Y-%m",
            "use_exif": self.date_org_use_exif_var.get(),
            "use_filename": self.date_org_use_filename_var.get(),
            "use_mtime": self.date_org_use_mtime_var.get(),
            "unknown_folder": (self.date_org_unknown_var.get() or "unknown_date").strip() or "unknown_date",
            "conflict_policy": self.date_org_conflict_var.get() or "rename",
            "recursive": self.date_org_recursive_var.get(),
            "include_raw": self.date_org_include_raw_var.get(),
            "move_sidecars": self.date_org_sidecars_var.get(),
            "dry_run": self.date_org_dry_var.get(),
        }

        # Switch button bar to "running"
        self._date_org_idle_frame.pack_forget()
        self._date_org_active_frame.pack(fill=tk.X, padx=4)
        self._date_org_running = True
        self._revert_failed = set()
        self._date_org_dry = op_settings["dry_run"]
        self._date_org_stop_flag = [False]
        _mat_enable(self._date_org_stop_btn)
        self._refresh_settings_tab()
        self._date_org_pbar["value"] = 0
        self._date_org_phase_var.set("Starting…")
        # Show pulsing dot
        try:
            self._date_org_pulse_dot.show(side=tk.LEFT, padx=(0, 6))
        except Exception:
            pass
        self._date_org_msg_var.set("")
        _scroll_to(self._date_org_prog_section)
        self._set_date_org_result("Running…  See the Progress section above for live status.")

        self._date_org_thread = threading.Thread(
            target=self._date_org_worker,
            args=(op_settings,),
            daemon=True,
        )
        self._date_org_thread.start()

    def _stop_date_org(self) -> None:
        self._date_org_stop_flag[0] = True
        self._date_org_phase_var.set("Stopping…")

    def _date_org_progress_cb(self, msg: str, done: int, total: int, phase: str) -> None:
        # Coalesce — same pattern as the scan callbacks.
        self._date_org_pending = (msg, done, total, phase)
        if not self._date_org_cb_pending:
            self._date_org_cb_pending = True
            self.root.after(0, self._flush_date_org_cb)

    def _flush_date_org_cb(self) -> None:
        self._date_org_cb_pending = False
        data = self._date_org_pending
        if data is None:
            return
        msg, done, total, phase = data
        self._date_org_phase_var.set(phase)
        if total > 0:
            pct = (done / total) * 100
        else:
            pct = 0
        self._date_org_pbar["value"] = pct
        # Truncate long messages to keep the label short
        self._date_org_msg_var.set(f"{pct:.0f}%  ·  {_ellipsize_middle(msg, 120)}")

    def _date_org_worker(self, op: dict) -> None:
        try:
            from mover import organize_by_date_standalone
            result = organize_by_date_standalone(
                src_folder=op["src"],
                out_folder=op["dest"],
                in_place=op["in_place"],
                operation=op["operation"],
                date_format=op["date_format"],
                use_exif=op["use_exif"],
                use_filename=op["use_filename"],
                use_mtime=op["use_mtime"],
                unknown_folder=op["unknown_folder"],
                conflict_policy=op["conflict_policy"],
                recursive=op["recursive"],
                include_raw=op["include_raw"],
                move_sidecars=op["move_sidecars"],
                dry_run=op["dry_run"],
                progress_cb=self._date_org_progress_cb,
                stop_flag=self._date_org_stop_flag,
            )
            self.root.after(0, lambda: self._date_org_done(result, None))
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            self.root.after(0, lambda: self._date_org_done(None, err))

    def _date_org_end(self, status: str) -> None:
        """Back to the buttons, with *status* as the result."""
        self._date_org_active_frame.pack_forget()
        self._date_org_idle_frame.pack(fill=tk.X, padx=4)
        self._date_org_running = False
        self._date_org_pending = None
        self._refresh_settings_tab()
        try:
            self._date_org_pulse_dot.hide()
        except Exception:
            pass
        self._date_org_phase_var.set(status)

    def _date_org_done(self, result: "dict | None", error: "str | None") -> None:
        if error:
            self._date_org_end("Error.")
            self._set_date_org_result(f"Run failed:\n  {error}")
            if not self._closing:
                messagebox.showerror("Organize by Date — error", error, parent=self.root)
            return

        if result is None:
            self._date_org_end("Cancelled.")
            self._set_date_org_result("Run cancelled by user.")
            return

        op_word = result["operation"]       # the switch can be another by now
        done = "copied" if op_word == "copy" else "moved"
        action_count = result.get(done, 0)
        entries = [e for e in result.get("operations", []) if e.get("type") == "organize"]
        stopped = self._date_org_stop_flag[0] and len(entries) < result.get("scanned", 0)
        if stopped:
            self._date_org_end(f"Stopped. {count_of(action_count, 'file')} "
                               f"{'would be ' if result.get('dry_run') else ''}{done}.")
            percent = len(entries) / result["scanned"] * 100
        else:
            self._date_org_end("Done.")
            percent = 100
        self._date_org_pbar["value"] = percent
        self._date_org_msg_var.set(f"{percent:.0f}%  ·  {'Stopped' if stopped else 'Done.'}")

        # Aggregate per-folder counts for a nice summary
        per_folder: dict[str, int] = {}
        failed: list[str] = []
        for entry in entries:
            status = str(entry.get("status", ""))
            if status.startswith("error"):
                failed.append(f"{Path(entry['from']).name}: {status.partition(': ')[2]}")
            elif status in ("moved", "copied", "dry_run"):
                target = Path(entry["to"]).parent
                try:        # with "/" in the format one date is several folders
                    target = target.relative_to(result.get("dest_root", ""))
                except ValueError:
                    pass
                per_folder[str(target)] = per_folder.get(str(target), 0) + 1

        # Build summary text
        verb = "Would " if result.get("dry_run") else ""
        lines = []
        lines.append(f"{'(DRY RUN) ' if result.get('dry_run') else ''}"
                     f"Scanned: {result.get('scanned', 0):,} files")
        lines.append(f"{'Would be ' + done if verb else done.capitalize()}: {action_count:,}")
        lines.append(f"Skipped:  {result.get('skipped', 0):,}")
        lines.append(f"Errors:   {result.get('errors', 0):,}")
        if stopped:
            lines.append("Stopped, the other files are where they were.")
        lines += [f"  {line}" for line in failed[:_MAX_LISTED_PROBLEMS]]
        if result.get("problem"):
            lines.append(f"Ended early, the other files are where they were: "
                         f"{' '.join(result['problem'].split())}")
        for path in result.get("lost_folders", []):
            lines.append(f"Folder could not be opened: {path}")
        for path in result.get("sidecar_errors", []):
            lines.append(f"Edit file not moved or copied: {path}")
        for path in result.get("left_overs", []):
            lines.append(f"Replaced file could not be deleted: {path}")
        if result.get("no_date"):
            lines.append(f"No date detected → '{self.date_org_unknown_var.get() or 'unknown_date'}': "
                         f"{result['no_date']:,}")
        if result.get("sidecars"):
            lines.append(f"Sidecars relocated: {result['sidecars']:,}")
        lines.append(f"Destination: {result.get('dest_root', '')}")

        if per_folder:
            lines.append("")
            lines.append("Per-folder breakdown (top 30):")
            for folder, count in sorted(per_folder.items(), key=lambda x: -x[1])[:30]:
                lines.append(f"  {folder:<24}  {count:,}")
            if len(per_folder) > 30:
                lines.append(f"  … and {len(per_folder) - 30:,} more")

        self._set_date_org_result("\n".join(lines))

        if self._closing:
            return
        if result.get("problem"):
            messagebox.showwarning("Organize by Date", result["problem"], parent=self.root)
            return
        if result.get("dry_run"):
            return
        self._show_merge_problems(
            "Not every file was organized",
            f"{count_of(action_count, 'file')} {done}. These did not work and are where they were:",
            failed)
        if action_count and not stopped and not failed:
            messagebox.showinfo(
                "Organize by Date",
                f"{count_of(action_count, 'file')} {done} into date subfolders.\n\n"
                f"Destination: {result.get('dest_root', '')}",
                parent=self.root,
            )

    def _revert_date_org_run(self) -> None:
        """Revert the last organize run by reading operations_log.json from the destination."""
        if self._date_org_running:
            messagebox.showinfo("Run in progress",
                                "Wait for the current run to finish before reverting.",
                                parent=self.root)
            return

        # Choose where the ops log lives (same logic as _start_date_org)
        if self.date_org_in_place_var.get():
            base_str = self.date_org_src_var.get().strip()
        else:
            base_str = self.date_org_out_var.get().strip()
        if not base_str:
            messagebox.showerror("No destination",
                                 "Set the source or destination folder first. "
                                 "The undo log is stored there.", parent=self.root)
            return
        base = Path(self._normalize_folder_path(base_str))
        if self._folder_is_busy(base):
            return
        try:
            left = organize_moves(base, self._revert_failed)
            log, places, n_copies = left.log, left.places, left.copied
            others = self._replaced_note(replaced_since(log, places)) if places else ""
        except OSError as exc:
            messagebox.showerror("Revert failed", str(exc), parent=self.root)
            return
        copies = (f"{count_of(n_copies, 'copied file')} will stay in\n{base}\n"
                  "The originals were never moved.") if n_copies else ""
        if not log.exists():
            messagebox.showinfo("No log found",
                                f"No operations_log.json was found in:\n\n{base}\n\n"
                                "Either no run has been performed, the destination has changed, "
                                "or the run was a dry-run (no log written).",
                                parent=self.root)
            return
        moved_on = self._moved_on_note(left.elsewhere)
        if not places:
            messagebox.showinfo("Nothing to move back",
                                (copies or f"The last run in\n{base}\nhas nothing left to move "
                                           "back.") + moved_on,
                                parent=self.root)
            return
        if not messagebox.askyesno(
            "Revert last run?",
            f"This will move {count_of(len(places), 'file')} "
            f"{'of an earlier run ' if left.earlier else ''}back to the original location."
            f"{others}{moved_on}" + (f"\n\n{copies}" if copies else "") + f"\n\nLog: {log}\n\nProceed?",
            parent=self.root,
        ):
            return

        self._date_org_idle_frame.pack_forget()
        self._date_org_active_frame.pack(fill=tk.X, padx=4)
        _mat_disable(self._date_org_stop_btn)       # a revert always runs to its end
        self._date_org_running, self._date_org_dry = True, False
        self._refresh_settings_tab()
        self._date_org_pbar["value"] = 0
        self._date_org_phase_var.set("Reverting…")
        _scroll_to(self._date_org_prog_section)

        def _do() -> None:
            restored: list = []
            reverted = errors = 0
            problem = ""
            try:
                reverted, errors = revert_operations(
                    log, paths=places, restored_out=restored,
                    progress_cb=lambda done, total: self._date_org_progress_cb(
                        f"{done:,} of {total:,}", done, total, "Reverting…"))
            except Exception as exc:
                problem = str(exc)
            self._note_revert(places, restored)
            self.root.after(0, lambda: self._on_date_org_reverted(
                log, reverted, errors, problem, restored))

        threading.Thread(target=_do, daemon=True).start()

    def _on_date_org_reverted(self, log: Path, reverted: int, errors: int,
                              problem: str, restored: list) -> None:
        msg = self._reverted_text(reverted, errors, 0)
        self._date_org_end(problem.splitlines()[0] if problem else msg)
        self._date_org_pbar["value"] = 0 if problem else 100
        self._date_org_msg_var.set("")
        self._follow_other_revert(restored)
        self._set_date_org_result(f"{problem or msg}\nLog: {log}")
        if self._closing:
            return
        if problem:
            messagebox.showerror("Revert failed", problem, parent=self.root)
        else:
            messagebox.showinfo("Revert complete", msg, parent=self.root)

    def _note_revert(self, places: "list[Path]", restored: list) -> None:
        """Remember what a revert could not bring back.  The next click offers
        the run before instead, or a file that is stuck would block them all."""
        stuck = set(places) - {place for _old, place, _now in restored}
        self._revert_failed = self._revert_failed | stuck if stuck else set()

    @staticmethod
    def _moved_on_note(n: int) -> str:
        """For the question before a revert."""
        if not n:
            return ""
        return (f"\n\n{count_of(n, 'file')} {'stays' if n == 1 else 'stay'}, because a later "
                f"run has moved or replaced {'it' if n == 1 else 'them'} or needs the place. "
                "Revert that run first: with Revert Last Run in Organize by Date, with Revert "
                "Merge, or with Revert All for a scan.")

    @staticmethod
    def _replaced_note(n: int) -> str:
        """For the question before a revert."""
        if not n:
            return ""
        return (f"\n\n{count_of(n, 'file')} {'was' if n == 1 else 'were'} edited or replaced "
                f"since. {'It is' if n == 1 else 'They are'} moved as well.")

    def _follow_other_revert(self, restored: list) -> None:
        """Organize by Date has brought back files that a scan had moved: the
        results on screen still said that they are in the trash."""
        for moves, groups, solo, entry, cache, accept, revert in (
            (self._moves, self.scan_groups, self._solo_originals, self._last_scan_info,
             self._scan_selection_cache, self.accept_btn, self.revert_all_btn),
            (self._custom_moves, self._custom_groups, [], self._custom_history_entry,
             self._custom_selection_cache, self._cr_accept_btn, self._cr_revert_btn),
        ):
            went = moves.in_trash()
            mine = [r for r in restored if went.get(r[0]) == r[1]]
            if not mine:
                continue
            moves.came_back(mine)
            follow_restored(groups, solo, mine)
            left = moves.everything()
            if entry:
                self._mark_applied(entry, applied=bool(left))
            if not left:
                _mat_disable(revert)
            if anything_ticked(groups, cache, moves.gone()):
                _mat_enable(accept)
            say = self._say_on_results if moves is self._moves else self._say_on_custom_results
            say(self._reverted_text(len(mine), 0, moves.in_bin()))

    # ── History tab ───────────────────────────────────────────────────────

    def _build_history_tab(self) -> None:
        tab = self._tab_history

        header = tk.Frame(tab, bg=_BG)
        header.pack(fill=tk.X, padx=20, pady=(10, 4))
        tk.Label(header, text="Scan History", font=("Segoe UI", 10, "bold"),
                 bg=_BG, fg=_M_TEXT1).pack(side=tk.LEFT)

        # Before the table: that takes all the room there is, and the button
        # was only visible in a high window.
        btn_bar = tk.Frame(tab, bg=_BG)
        btn_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=20, pady=(0, 8))
        _mat_btn(btn_bar, "Clear History", self._clear_history, _BTN_SECONDARY).pack(side=tk.LEFT)

        cols = ("date", "duration", "src", "files", "groups", "dups", "dup_pct", "dry_run", "applied")
        self._hist_tree = ttk.Treeview(tab, columns=cols, show="headings",
                                       selectmode="browse", height=16)

        col_cfg = [
            ("date",     "Date",      130, "w"),
            ("duration", "Duration",   70, "w"),
            ("src",      "Source",    210, "w"),
            ("files",    "Files",      60, "e"),
            ("groups",   "Groups",     60, "e"),
            ("dups",     "Dups",       60, "e"),
            ("dup_pct",  "Dup %",      60, "e"),
            ("dry_run",  "Dry Run",    65, "center"),
            ("applied",  "Applied",    65, "center"),
        ]
        for cid, head, w, anch in col_cfg:
            self._hist_tree.heading(cid, text=head, anchor=anch)
            self._hist_tree.column(cid, width=w, anchor=anch)

        vsb = ttk.Scrollbar(tab, orient="vertical", command=self._hist_tree.yview)
        self._hist_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 20), pady=(0, 6))
        self._hist_tree.pack(fill=tk.BOTH, expand=True, padx=(20, 0), pady=(0, 6))

        # Empty state: shown when the history list is empty
        self._hist_empty_frame = tk.Frame(tab, bg=_BG)
        tk.Label(self._hist_empty_frame,
                 text="\U0001f4cb",   # clipboard
                 font=("Segoe UI", 36), bg=_BG, fg=_M_HINT4).pack(pady=(0, 6))
        tk.Label(self._hist_empty_frame,
                 text="No scan history yet",
                 font=("Segoe UI", 12, "bold"), bg=_BG, fg=_M_TEXT2).pack()
        tk.Label(self._hist_empty_frame,
                 text="Run your first scan and it will appear here.",
                 font=("Segoe UI", 9), bg=_BG, fg=_M_HINT3).pack(pady=(4, 0))

        self._refresh_history_view()

    def _refresh_history_view(self) -> None:
        if not hasattr(self, "_hist_tree"):
            return
        for item in self._hist_tree.get_children():
            self._hist_tree.delete(item)
        for entry in reversed(self._scan_history):
            _dur = entry.get("duration_s", 0.0)
            self._hist_tree.insert("", "end", values=(
                entry.get("date", ""),
                _fmt_duration(_dur) if _dur else "–",
                entry.get("src_folder", "").replace("[Custom] ", "Compare: ", 1),
                entry.get("total_files", ""),
                entry.get("groups", ""),
                entry.get("duplicates", ""),
                f"{entry.get('dup_pct', 0):.1f}%",
                "Yes" if entry.get("dry_run") else "No",
                "Yes" if entry.get("applied") else "No",
            ))
        # Show/hide empty state placeholder
        try:
            if self._scan_history:
                self._hist_empty_frame.place_forget()
            else:
                # Overlay the empty state centred over the treeview
                self._hist_empty_frame.place(
                    in_=self._hist_tree,
                    relx=0.5, rely=0.4,
                    anchor="center",
                )
        except Exception:
            pass

    def _load_scan_history(self) -> list[dict]:
        try:
            if HISTORY_PATH.exists():
                return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return []

    def _save_scan_history(self) -> None:
        try:
            HISTORY_PATH.write_text(
                json.dumps(self._scan_history, indent=2, ensure_ascii=False),
                encoding="utf-8", errors="backslashreplace",
            )
        except Exception:
            pass

    def _log_scan_history(
        self, total_files: int, groups: int, duplicates: int,
        dry_run: bool, src_folder: str, applied: bool = False,
        duration_s: float = 0.0,
    ) -> None:
        dup_pct = duplicates / total_files * 100 if total_files > 0 else 0.0
        entry = {
            "date":        datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "duration_s":  round(duration_s, 1),
            "src_folder":  src_folder,
            "total_files": total_files,
            "groups":      groups,
            "duplicates":  duplicates,
            "dup_pct":     round(dup_pct, 2),
            "dry_run":     dry_run,
            "applied":     applied,
        }
        self._scan_history.append(entry)
        self._save_scan_history()
        self._refresh_history_view()
        self._last_scan_info = entry

    def _clear_history(self) -> None:
        if not messagebox.askyesno("Clear History",
                                   "Remove all history entries?", parent=self.root):
            return
        self._scan_history.clear()
        self._save_scan_history()
        self._refresh_history_view()

    # ── Settings tab ──────────────────────────────────────────────────────

    def _build_settings_tab(self) -> None:
        tab = self._tab_settings
        _, body = _scrollable_frame(tab)

        # ── Detection ────────────────────────────────────────────────────
        det = _section(body, "Detection")

        self._slider_row(det, "Similarity Threshold", self.thresh_var,
                         1, 30, 2, 12, 2, "threshold", 1,
                         lambda v: str(int(round(v))))

        self._slider_row(det, "Preview Size Ratio (per-dimension)", self.ratio_var,
                         0.50, 0.99, 0.85, 0.95, 0.90, "preview_ratio", 0.01,
                         lambda v: f"{v:.2f}")

        r = _row(det)
        ttk.Checkbutton(r, text="Skip re-hashing exact copies",
                        variable=self.exact_prepass_var).pack(side=tk.LEFT)
        _info_btn(r, "exact_duplicate_prepass").pack(side=tk.LEFT, padx=2)

        r = _row(det)
        ttk.Checkbutton(r, text="Ambiguous Match Detection",
                        variable=self.ambig_var).pack(side=tk.LEFT)
        _info_btn(r, "ambiguous_detection").pack(side=tk.LEFT, padx=2)
        self._slider_row(det, "Ambiguous Threshold Factor", self.ambig_factor_var,
                         1.0, 3.0, 1.3, 2.0, 1.5, "ambiguous_threshold_factor", 0.1,
                         lambda v: f"{v:.1f}\u00d7")

        r = _row(det)
        self.disable_series_cb = ttk.Checkbutton(
            r, text="Disable Series Detection", variable=self.disable_series_var)
        self.disable_series_cb.pack(side=tk.LEFT)
        _info_btn(r, "disable_series").pack(side=tk.LEFT, padx=2)
        ttk.Label(r, text="Treat all same-size duplicates normally instead of keeping burst shots",
                  foreground=_M_HINT, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=8)

        # ── Videos ──────────────────────────────────────────────────────
        self._build_video_options(det)

        # ── Parallel threads ──────────────────────────────────────────────
        import os as _os
        _max_thr = max(1, _os.cpu_count() or 1)
        _thr_opts: list[str] = []
        _n = 1
        while _n < _max_thr:
            _thr_opts.append(str(_n))
            _n *= 2
        _thr_opts.append(str(_max_thr))

        thr_r = _row(det)
        _label(thr_r, "Parallel threads:")
        self._threads_combo = ttk.Combobox(
            thr_r, values=_thr_opts, textvariable=self.scan_threads_var,
            width=6, state="readonly",
        )
        self._threads_combo.pack(side=tk.LEFT)
        ttk.Label(thr_r, text=f"(max: {_max_thr} on this machine)",
                  foreground=_M_HINT, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=8)

        # Calibration
        calib_sec = _section(body, "Calibration")
        calib_btn_row = ttk.Frame(calib_sec)
        calib_btn_row.pack(fill=tk.X, pady=(2, 4))

        _mat_btn(calib_btn_row, "⚙  Calibrate Detection Settings…",
                 self._open_calibration, _BTN_PRIMARY, font_size=10).pack(side=tk.LEFT)

        self._calib_apply_btn = _mat_btn(
            calib_btn_row, "↩  Apply Last Calibration",
            self._apply_last_calibration, _BTN_PRIMARY)
        self._calib_apply_btn.pack(side=tk.LEFT, padx=10)
        if self.settings.calibrated_threshold == 0:
            _mat_disable(self._calib_apply_btn)

        self._calib_info_lbl = ttk.Label(calib_sec, textvariable=self._calib_info_var,
                                         foreground=_M_SUCCESS if self.settings.calibrated_threshold > 0 else _M_HINT5,
                                         font=("Segoe UI", 8, "bold"))
        self._calib_info_lbl.pack(anchor=tk.W, pady=(2, 2))

        ttk.Label(calib_sec,
                  text="Calibration finds the best threshold and ratio for your specific photo library.",
                  foreground=_M_HINT, font=("Segoe UI", 8)).pack(anchor=tk.W, pady=(0, 2))

        # ── Keep Strategy ────────────────────────────────────────────────
        keep = _section(body, "Keep Strategy")

        r = _row(keep)
        _label(r, "Prefer to keep:")
        ttk.Radiobutton(r, text="Largest resolution",
                        variable=self.strategy_var, value="pixels").pack(side=tk.LEFT)
        ttk.Radiobutton(r, text="Oldest file date",
                        variable=self.strategy_var, value="oldest").pack(side=tk.LEFT, padx=6)
        _info_btn(r, "keep_strategy").pack(side=tk.LEFT, padx=2)

        r = _row(keep)
        ttk.Checkbutton(r, text="Keep all formats (best per extension)",
                        variable=self.all_formats_var).pack(side=tk.LEFT)
        _info_btn(r, "keep_all_formats").pack(side=tk.LEFT, padx=2)

        r = _row(keep)
        ttk.Checkbutton(r, text="Prefer image with richer EXIF metadata",
                        variable=self.prefer_meta_var).pack(side=tk.LEFT)
        _info_btn(r, "prefer_rich_metadata").pack(side=tk.LEFT, padx=2)

        # ── Trash & Memory ───────────────────────────────────────────────
        # Mantis #2661 / #2750: these two rows used to live under "Keep
        # Strategy" alongside which-copy-survives settings, but neither is
        # about that -- one is about where a removed file goes, the other
        # about cross-scan match memory. Split out once the section reached
        # 40% off-topic rows across two rounds of additions.
        trash_memory = _section(body, "Trash & Memory")

        r = _row(trash_memory)
        ttk.Checkbutton(
            r, text="Send removed files to the Recycle Bin instead of the trash folder",
            variable=self.os_trash_var).pack(side=tk.LEFT)
        _info_btn(r, "use_os_trash").pack(side=tk.LEFT, padx=2)

        r = _row(trash_memory)
        ttk.Checkbutton(
            r, text="Remember \"Not a duplicate\" decisions between scans",
            variable=self.remember_nondup_var).pack(side=tk.LEFT)
        _info_btn(r, "apply_remembered_nonduplicates").pack(side=tk.LEFT, padx=2)
        self._forget_nondup_btn = ttk.Button(
            r, text="Forget all", width=12,
            command=self._forget_remembered_nonduplicates)
        self._forget_nondup_btn.pack(side=tk.LEFT, padx=8)
        self._refresh_forget_nondup_btn()

        # ── Filters ──────────────────────────────────────────────────────
        filt = _section(body, "Filters")

        r = _row(filt)
        ttk.Checkbutton(r, text="Scan subfolders recursively",
                        variable=self.recursive_var).pack(side=tk.LEFT)
        _info_btn(r, "recursive").pack(side=tk.LEFT, padx=2)

        r = _row(filt)
        _label(r, "Skip folder names:")
        ttk.Entry(r, textvariable=self.skip_names_var, width=36).pack(side=tk.LEFT)
        _info_btn(r, "skip_names").pack(side=tk.LEFT, padx=2)

        self._slider_row(filt, "Minimum Dimension Filter (px)", self.mindim_var,
                         0, 2000, 100, 300, 0, "min_dimension", 50,
                         lambda v: f"{int(round(v))} px" if v > 0 else "off")

        # ── Show Advanced toggle ──────────────────────────────────────────
        self._advanced_frames: list[tk.Widget] = []
        self._all_settings_visible = False

        self._show_all_btn = ttk.Button(
            body, text="▼  Show Advanced Settings",
            command=self._toggle_show_all,
        )
        self._show_all_btn.pack(anchor=tk.W, padx=2, pady=(4, 14))

        def _adv(title: str) -> ttk.LabelFrame:
            f = ttk.LabelFrame(body, text=title, padding=(16, 6, 16, 8))
            self._advanced_frames.append(f)
            return f

        # Advanced: Series detection
        series_sec = _adv("Series Detection")

        self._slider_row(series_sec, "Series Dimension Tolerance %", self.series_tol_var,
                         0.0, 10.0, 0.0, 2.0, 0.0, "series_tolerance_pct", 0.1,
                         lambda v: f"{v:.1f}%")
        self._slider_row(series_sec, "Series Grouping Leniency", self.series_thresh_var,
                         0.5, 5.0, 1.0, 2.5, 1.0, "series_threshold_factor", 0.1,
                         lambda v: f"{v:.1f}\u00d7")

        # Advanced: Hash options
        hash_sec = _adv("Hash & Match Options")

        self._slider_row(hash_sec, "Aspect Ratio Tolerance %", self.ar_tol_var,
                         0.0, 20.0, 3.0, 8.0, 5.0, "ar_tolerance_pct", 0.5,
                         lambda v: f"{v:.1f}%")

        r = _row(hash_sec)
        ttk.Checkbutton(r, text="Dark Image Protection",
                        variable=self.dark_var).pack(side=tk.LEFT)
        _info_btn(r, "dark_protection").pack(side=tk.LEFT, padx=2)
        self._slider_row(hash_sec, "  Protection Strength  (1 = mild → 10 = max)",
                         self.dark_strength_var,
                         1.0, 10.0, 4.0, 6.0, 5.0, "dark_protection_strength", 1.0,
                         lambda v: str(int(round(v))))

        r = _row(hash_sec)
        _label(r, "Verification guards:")
        ttk.Checkbutton(r, text="dHash", variable=self.dual_hash_var).pack(side=tk.LEFT, padx=(4, 0))
        _info_btn(r, "use_dual_hash").pack(side=tk.LEFT, padx=(2, 8))
        ttk.Checkbutton(r, text="Histogram", variable=self.hist_var).pack(side=tk.LEFT)
        _info_btn(r, "use_histogram").pack(side=tk.LEFT, padx=2)
        self._slider_row(hash_sec, "  Minimum Histogram Similarity", self.hist_sim_var,
                         0.0, 1.0, 0.65, 0.80, 0.70, "hist_min_similarity", 0.05,
                         lambda v: f"{v:.2f}")
        self._slider_row(hash_sec, "Max Brightness Difference (0–255)",
                         self.brightness_diff_var,
                         0.0, 200.0, 40.0, 80.0, 60.0, "brightness_max_diff", 5.0,
                         lambda v: f"{int(round(v))}")

        # Advanced: Metadata
        meta_sec = _adv("Metadata")

        r = _row(meta_sec)
        ttk.Checkbutton(r, text="Export metadata CSV  (collects & saves EXIF on each scan)",
                        variable=self.meta_csv_var).pack(side=tk.LEFT)
        _info_btn(r, "export_csv").pack(side=tk.LEFT, padx=2)

        r = _row(meta_sec)
        ttk.Checkbutton(r, text="Extended report (EXIF per image)",
                        variable=self.ext_report_var).pack(side=tk.LEFT)
        _info_btn(r, "extended_report").pack(side=tk.LEFT, padx=2)

        r = _row(meta_sec)
        _label(r, "Date source (oldest strategy):")
        ttk.Radiobutton(r, text="File date", variable=self.date_sort_var,
                        value="mtime").pack(side=tk.LEFT, padx=(4, 0))
        ttk.Radiobutton(r, text="Filename", variable=self.date_sort_var,
                        value="filename").pack(side=tk.LEFT, padx=(6, 0))
        ttk.Radiobutton(r, text="EXIF", variable=self.date_sort_var,
                        value="exif").pack(side=tk.LEFT, padx=(6, 0))
        _info_btn(r, "sort_by_exif_date").pack(side=tk.LEFT, padx=2)

        # Advanced: RAW Files
        raw_sec = _adv("RAW Files")

        r = _row(raw_sec)
        rawpy_cb = ttk.Checkbutton(
            r, text=_RAW_OPTION_TEXT,
            variable=self.rawpy_var,
            state=tk.NORMAL if _RAWPY_AVAILABLE else tk.DISABLED,
        )
        rawpy_cb.pack(side=tk.LEFT)
        _info_btn(r, "use_rawpy").pack(side=tk.LEFT, padx=2)
        if not _RAWPY_AVAILABLE:
            ttk.Label(r, text="not installed", foreground=_M_NOT_INST).pack(side=tk.LEFT, padx=4)
            ttk.Button(r, text="Install rawpy",
                       command=self._install_rawpy).pack(side=tk.LEFT, padx=2)

        # ── Appearance ────────────────────────────────────────────────────
        appear_sec = _section(body, "Appearance")
        r = _row(appear_sec)
        ttk.Checkbutton(r, text="Night Mode  (dark background)",
                        variable=self.dark_mode_var).pack(side=tk.LEFT)

        # ── Developer ─────────────────────────────────────────────────────
        dev_sec = _section(body, "Developer")
        dev_card = tk.Frame(dev_sec, bg=_M_DEV_BG, padx=12, pady=10,
                            highlightthickness=0)
        dev_card.pack(fill=tk.X)
        tk.Label(dev_card, text="🛠  Developer Mode",
                 font=("Segoe UI", 9, "bold"),
                 bg=_M_DEV_BG, fg=_M_DEV_TITLE_FG).pack(anchor=tk.W)
        tk.Label(
            dev_card,
            text=(
                "When ON — all errors show the full technical details and traceback.\n"
                "When OFF (default) — errors show a simple, plain-language message."
            ),
            font=("Segoe UI", 8), bg=_M_DEV_BG, fg=_M_DEV_BODY_FG,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(2, 8))
        ttk.Checkbutton(
            dev_card,
            text="Enable Developer Mode  (show full error details)",
            variable=self.developer_mode_var, style="Dev.TCheckbutton",
        ).pack(anchor=tk.W)

    # ── Compare Scan tab ──────────────────────────────────────────────────

    def _build_custom_scan_tab(self) -> None:
        """Cross-folder duplicate finder: main folder (read-only) vs check folder."""
        tab = self._tab_custom
        self._custom_form_outer, body = _scrollable_frame(tab)

        # ── Info banner ───────────────────────────────────────────────────
        banner = tk.Frame(body, bg=_M_INFO_BG, bd=0)
        banner.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(banner, height=3, bg=_M_SUCCESS).pack(fill=tk.X)
        tk.Label(
            banner,
            text=(
                "Compare Scan compares a reference folder against a second folder.\n"
                "Files in the Main folder are never moved or deleted.\n"
                "Only duplicates found in the Check folder are moved to trash."
            ),
            bg=_M_INFO_BG, fg=_M_INFO_FG,
            font=("Segoe UI", 8), justify=tk.LEFT, padx=12, pady=8,
        ).pack(anchor=tk.W)

        # ── Folders ───────────────────────────────────────────────────────
        self._custom_folders_section = _section(body, "Folders")

        def _cust_folder_row(parent, label, var, key):
            f = ttk.Frame(parent)
            f.pack(fill=tk.X, pady=3)
            ttk.Label(f, text=label, width=23, anchor=tk.W).pack(side=tk.LEFT)
            ent = ttk.Entry(f, textvariable=var)
            ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
            self._bind_paste_normalize(ent, var)
            ttk.Button(f, text="Browse…",
                       command=lambda v=var: self._browse_custom(v)).pack(side=tk.RIGHT)
            var.trace_add("write", self._on_custom_folder_change)

        self._lib_folder_row(
            self._custom_folders_section, "Main folder (reference):", "custom_main_folder",
            self.main_mode_var, self.trust_lib_main_var,
            browse_cmd=lambda v: self._browse_custom(v),
            change_cb=self._on_custom_folder_change,
            label_width=23, path_var=self._custom_main_var,
        )
        self._lib_folder_row(
            self._custom_folders_section, "Check folder (find dups):", "custom_check_folder",
            self.check_mode_var, self.trust_lib_check_var,
            browse_cmd=lambda v: self._browse_custom(v),
            change_cb=self._on_custom_folder_change,
            label_width=23, path_var=self._custom_check_var,
        )
        _cust_folder_row(self._custom_folders_section, "Output / trash folder:", self._custom_out_var, "custom_out_folder")

        # ── Key Settings (identical to Scan → Advanced "Key Settings") ──
        self._custom_ks_frame = ttk.LabelFrame(body, text="Key Settings", padding=(16, 6, 16, 8))
        ks = self._custom_ks_frame
        ks.pack(fill=tk.X, pady=(0, 6))
        _ksrows = [ttk.Frame(ks) for _ in range(4)]
        for kr in _ksrows:
            kr.pack(fill=tk.X, pady=2)

        # Row 0: Ambiguous + Disable Series (side by side)
        ttk.Checkbutton(_ksrows[0], text="Ambiguous Match Detection",
                        variable=self.ambig_var).pack(side=tk.LEFT)
        _info_btn(_ksrows[0], "ambiguous_detection").pack(side=tk.LEFT, padx=2)
        ttk.Label(_ksrows[0], text="  ", width=3).pack(side=tk.LEFT)
        ttk.Checkbutton(_ksrows[0], text="Disable Series Detection",
                        variable=self.disable_series_var).pack(side=tk.LEFT)
        _info_btn(_ksrows[0], "disable_series").pack(side=tk.LEFT, padx=2)

        # Row 1: Recursive + Rawpy (side by side)
        ttk.Checkbutton(_ksrows[1], text="Scan subfolders recursively",
                        variable=self.recursive_var).pack(side=tk.LEFT)
        _info_btn(_ksrows[1], "recursive").pack(side=tk.LEFT, padx=2)
        ttk.Label(_ksrows[1], text="  ", width=3).pack(side=tk.LEFT)
        self._build_raw_option(_ksrows[1], inline=True)

        # Row 2: Keep strategy
        ttk.Label(_ksrows[2], text="Prefer to keep:", width=14, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Radiobutton(_ksrows[2], text="Largest resolution",
                        variable=self.strategy_var, value="pixels").pack(side=tk.LEFT)
        ttk.Radiobutton(_ksrows[2], text="Oldest file date",
                        variable=self.strategy_var, value="oldest").pack(side=tk.LEFT, padx=6)
        _info_btn(_ksrows[2], "keep_strategy").pack(side=tk.LEFT, padx=2)

        # Row 3: Keep all formats
        ttk.Checkbutton(_ksrows[3], text="Keep all formats (keep best copy per file extension)",
                        variable=self.all_formats_var).pack(side=tk.LEFT)
        _info_btn(_ksrows[3], "keep_all_formats").pack(side=tk.LEFT, padx=2)

        self._build_video_options(ks)

        # Estimate
        self._custom_estimate_frame = ttk.Frame(body, style="Page.TFrame")
        self._custom_estimate_frame.pack(fill=tk.X, pady=(2, 4))
        ttk.Label(self._custom_estimate_frame, textvariable=self._custom_estimate_var,
                  foreground=_M_HINT2, font=("Segoe UI", 8, "italic"),
                  style="Page.TLabel").pack(anchor=tk.W)
        self._custom_estimate_after_id = self.root.after(700, self._update_custom_estimate)

        # Resume notice (Compare Scan)
        self._custom_resume_frame = ttk.Frame(body, style="Page.TFrame")
        self._custom_resume_frame.pack(fill=tk.X, pady=(2, 2))
        self._custom_resume_var = tk.StringVar()
        self._custom_resume_lbl = ttk.Label(
            self._custom_resume_frame, textvariable=self._custom_resume_var,
            foreground=_M_PURPLE, font=("Segoe UI", 8, "bold"),
            style="Page.TLabel")
        self._custom_resume_btn = ttk.Button(
            self._custom_resume_frame, text="Resume",
            command=self._resume_custom_scan)
        self._custom_discard_btn = ttk.Button(
            self._custom_resume_frame, text="Discard",
            command=self._discard_custom_resume)

        # ── Progress panel (fixed bottom of tab) ──────────────────────────
        self._custom_prog_frame = ttk.LabelFrame(tab, text="Progress", padding=(16, 6, 16, 8))
        self._custom_prog_frame.pack(fill=tk.X, side=tk.BOTTOM, padx=20, pady=(0, 2))

        # Phase label row: pulsing dot + label
        _cphase_row = ttk.Frame(self._custom_prog_frame)
        _cphase_row.pack(anchor=tk.W, fill=tk.X)
        self._custom_pulse_dot = _anim.PulsingDot(
            _cphase_row, fg_color=_M_SUCCESS, bg_color=_CARD_BG)
        self._custom_phase_lbl_widget = ttk.Label(
            _cphase_row, textvariable=self._custom_phase_label,
            font=("Segoe UI", 9, "bold"))
        self._custom_phase_lbl_widget.pack(side=tk.LEFT, anchor=tk.W)
        self._custom_phase_flash = _anim.PhaseFlash(
            self._custom_phase_lbl_widget, accent_color=_ACCENT, normal_color=_M_TEXT1)
        self._custom_progress_bar = ttk.Progressbar(
            self._custom_prog_frame, mode="determinate", maximum=100)
        self._custom_progress_bar.pack(fill=tk.X, pady=(6, 3))
        ttk.Label(self._custom_prog_frame, textvariable=self._custom_eta_var,
                  foreground=_M_TEXT2, font=("Segoe UI", 8)).pack(anchor=tk.W)
        ttk.Checkbutton(
            self._custom_prog_frame, text="Show phase details",
            variable=self._custom_details_var, command=self._toggle_custom_details,
        ).pack(anchor=tk.W, pady=(4, 0))
        self._custom_detail_text = tk.Text(
            self._custom_prog_frame, height=5, state=tk.DISABLED,
            font=("Consolas", 8), bg=_M3_SURFACE1, fg=_M_TEXT2,
            relief=tk.FLAT, highlightthickness=0,
        )
        if self._custom_details_var.get():
            self._custom_detail_text.pack(fill=tk.X, pady=(4, 0))

        # ── Button bar (fixed very bottom) ───────────────────────────────���
        self._custom_btn_bar = tk.Frame(tab, bg=_M3_SURFACE2, pady=8)
        c_btn_bar = self._custom_btn_bar
        c_btn_bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(c_btn_bar, height=1, bg=_M_DIVIDER).place(relx=0, rely=0, relwidth=1)

        _GR = "#616161"

        self._custom_idle_frame = tk.Frame(c_btn_bar, bg=_M3_SURFACE2)
        self._custom_idle_frame.pack(fill=tk.X, padx=4)

        # Left side: Reset Defaults + Last Calibration
        _mat_btn(self._custom_idle_frame, "Reset Defaults",
                 self._reset_defaults, _GR).pack(side=tk.LEFT, padx=(4, 4))

        self._custom_last_calib_btn = _mat_btn(
            self._custom_idle_frame, "↩ Last Calibration",
            self._apply_last_calibration, _BTN_PRIMARY)
        self._custom_last_calib_btn.pack(side=tk.LEFT, padx=4)
        if self.settings.calibrated_threshold == 0:
            _mat_disable(self._custom_last_calib_btn)

        # Right side: Start + Accept + Review + Browser
        self._custom_scan_btn = _mat_btn(
            self._custom_idle_frame, "▶  Start Compare Scan",
            self._start_custom_scan, _BTN_SUCCESS)
        self._custom_scan_btn.pack(side=tk.RIGHT, padx=(4, 8))

        self._custom_accept_btn = _mat_btn(
            self._custom_idle_frame, "📦  Move Duplicates",
            self._custom_accept_and_move, _BTN_SUCCESS)
        self._custom_accept_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._custom_accept_btn)

        self._custom_inapp_btn = _mat_btn(
            self._custom_idle_frame, "📋  View Report",
            self._custom_open_inapp_report, _BTN_PRIMARY)
        self._custom_inapp_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._custom_inapp_btn)

        self._custom_browser_btn = _mat_btn(
            self._custom_idle_frame, "🌐  HTML Report",
            self._custom_open_browser_report, _BTN_SECONDARY)
        self._custom_browser_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._custom_browser_btn)

        self._custom_active_frame = tk.Frame(c_btn_bar, bg=_M3_SURFACE2)
        # Not packed initially

        self._custom_stop_btn = _mat_btn(
            self._custom_active_frame, "■  Stop",
            self._stop_custom_scan, _BTN_ERROR)
        self._custom_stop_btn.pack(side=tk.LEFT, padx=(4, 4))

        self._custom_pause_btn = _mat_btn(
            self._custom_active_frame, "⏸  Pause",
            self._pause_custom_scan, _M_AMBER, fg=on_colour(_M_AMBER))
        self._custom_pause_btn.pack(side=tk.LEFT, padx=4)

        # Inline results frame — shown after compare scan completes, replaces the form
        self._custom_inline_result_frame = tk.Frame(tab, bg=_BG)
        self._build_custom_inline_results()

    # ── Compare Scan inline results ─────────────────���─────────────────────

    def _build_custom_inline_results(self) -> None:
        """Build the inline results view for the Compare Scan tab."""
        tab = self._custom_inline_result_frame

        # Summary container (visible when viewer is NOT active)
        self._custom_results_summary_frame = tk.Frame(tab, bg=_BG)
        self._custom_results_summary_frame.pack(fill=tk.BOTH, expand=True)
        sf = self._custom_results_summary_frame

        # Polished empty state shown before first compare scan
        self._custom_results_placeholder = tk.Frame(sf, bg=_BG)
        self._custom_results_placeholder.pack(expand=True)
        tk.Label(self._custom_results_placeholder,
                 text="\U0001f4c2",   # open file folder
                 font=("Segoe UI", 40), bg=_BG, fg=_M_HINT4).pack(pady=(0, 8))
        tk.Label(self._custom_results_placeholder,
                 text="No compare-scan results yet",
                 font=("Segoe UI", 14, "bold"), bg=_BG, fg=_M_TEXT2).pack()
        tk.Label(self._custom_results_placeholder,
                 text="Select a Main folder and a Check folder on the Compare Scan tab,\n"
                      "then click  Start Compare Scan  to find cross-folder duplicates.",
                 font=("Segoe UI", 9), bg=_BG, fg=_M_HINT3,
                 justify=tk.CENTER).pack(pady=(4, 16))
        _mat_btn(self._custom_results_placeholder,
                 "Go to Compare Scan tab",
                 lambda: self._nb.select(self._tab_custom),
                 _BTN_PRIMARY, font_size=10).pack()

        # Stats card (rebuilt dynamically after each scan)
        self._custom_results_info_card = tk.Frame(
            sf, bg=_CARD_BG, bd=0, relief=tk.FLAT,
            highlightthickness=0,
        )

        # Action buttons row
        self._custom_results_btn_row = tk.Frame(sf, bg=_BG)
        cbr = self._custom_results_btn_row

        self._cr_inapp_btn = _mat_btn(cbr, "📋  View Report",
                                      self._custom_open_inapp_report, _BTN_PRIMARY)
        self._cr_inapp_btn.pack(side=tk.LEFT, padx=(0, 6))
        _mat_disable(self._cr_inapp_btn)

        self._cr_browser_btn = _mat_btn(cbr, "🌐  HTML Report",
                                        self._custom_open_browser_report, _BTN_SECONDARY)
        self._cr_browser_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self._cr_browser_btn)

        self._cr_accept_btn = _mat_btn(cbr, "📦  Move Duplicates",
                                       self._custom_accept_and_move, _BTN_SUCCESS)
        self._cr_accept_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self._cr_accept_btn)

        self._cr_revert_btn = _mat_btn(cbr, "↩  Revert All",
                                       self._custom_revert_all, _BTN_SECONDARY)
        self._cr_revert_btn.pack(side=tk.LEFT, padx=4)
        _mat_disable(self._cr_revert_btn)

        # Divider
        self._custom_results_status_var = tk.StringVar()
        self._custom_results_status_lbl = tk.Label(
            sf, textvariable=self._custom_results_status_var, font=("Segoe UI", 9),
            bg=_BG, fg=_M_TEXT2, anchor=tk.W, justify=tk.LEFT, wraplength=900)

        self._custom_results_divider = tk.Frame(sf, height=1, bg=_M_DIVIDER)

        # Start New Compare Scan
        self._custom_results_new_frame = tk.Frame(sf, bg=_BG)
        _mat_btn(self._custom_results_new_frame, "   +  Start New Compare Scan   ",
                 self._new_custom_scan, _BTN_PRIMARY, font_size=11).pack()
        ttk.Label(self._custom_results_new_frame,
                  text="Clears current results and starts a new compare scan.", style="Page.TLabel",
                  foreground=_M_HINT3, font=("Segoe UI", 8)).pack(pady=(6, 0))

        # Container for embedded ReportViewer (shown on demand)
        self._custom_results_viewer_host = tk.Frame(tab, bg=_BG)

    def _update_custom_results_ui(
        self, n_main: int, n_check: int, n_cross: int,
        n_dups: int, dry_run: bool, src_folder: str,
        duration_s: float = 0.0, date: str = "",
    ) -> None:
        """Rebuild the compare-scan stats card and show action buttons."""
        for w in self._custom_results_info_card.winfo_children():
            w.destroy()

        bar_col = _M_SUCCESS if n_dups > 0 else _ACCENT
        tk.Frame(self._custom_results_info_card, height=4, bg=bar_col).pack(fill=tk.X)

        hdr = tk.Frame(self._custom_results_info_card, bg=_CARD_BG)
        hdr.pack(fill=tk.X, padx=16, pady=(12, 4))
        ts = date or datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        tk.Label(hdr, text="✅  Compare Scan Complete",
                 font=("Segoe UI", 12, "bold"), bg=_CARD_BG, fg=bar_col).pack(side=tk.LEFT)
        tk.Label(hdr, text=ts, font=("Segoe UI", 8),
                 bg=_CARD_BG, fg=_M_HINT5).pack(side=tk.RIGHT, pady=(2, 0))

        check = (getattr(self, "_custom_scan_folders", None) or ("", ""))[1]
        tk.Label(self._custom_results_info_card,
                 text=f"📁  Main folder: {src_folder}"
                      + (f"\n📁  Check folder: {check}" if check else ""),
                 font=("Segoe UI", 9), justify=tk.LEFT,
                 bg=_CARD_BG, fg=_M_TEXT2, anchor=tk.W,
                 wraplength=900).pack(fill=tk.X, padx=16, pady=(0, 10))

        tk.Frame(self._custom_results_info_card, height=1, bg=_M_DIVIDER).pack(
            fill=tk.X, padx=16, pady=(0, 10))

        stats_row = tk.Frame(self._custom_results_info_card, bg=_CARD_BG)
        stats_row.pack(fill=tk.X, padx=16, pady=(0, 10))

        def _stat_cell(parent, value, label, found=False):
            cell_bg = _M_ERROR_TINT if found else _CARD_BG
            cell = tk.Frame(parent, bg=cell_bg, padx=8 if found else 0, pady=4 if found else 0)
            cell.pack(side=tk.LEFT, padx=(0, 16))
            vstr = f"{value:,}" if isinstance(value, int) else str(value)
            tk.Label(cell, text=vstr, font=("Segoe UI", 20, "bold"),
                     bg=cell_bg, fg=_M_ERROR if found else _M_TEXT1).pack(anchor=tk.W)
            tk.Label(cell, text=label, font=("Segoe UI", 8),
                     bg=cell_bg, fg=_M_TEXT2).pack(anchor=tk.W)

        _stat_cell(stats_row, n_main,  "main files")
        _stat_cell(stats_row, n_check, "check files")
        _stat_cell(stats_row, n_cross, "matched groups", n_cross > 0)
        _stat_cell(stats_row, n_dups,  "duplicates", n_dups > 0)
        if duration_s:
            _stat_cell(stats_row, _fmt_duration(duration_s), "scan time")

        unread = unread_notes(self._custom_broken, self._custom_lost, self._custom_video_note)
        if n_cross == 0:
            inside = len(self._custom_groups)
            text = ("No matches between the two folders"
                    + (f"   ·   {count_of(inside, 'group')} of similar files inside "
                       "the check folder" if inside
                       else "" if unread or not (n_main + n_check)
                       else " — folders look clean!"))
            tk.Label(self._custom_results_info_card,
                     text=text,
                     font=("Segoe UI", 9), bg=_CARD_BG,
                     fg=_M_TEXT2, anchor=tk.W).pack(fill=tk.X, padx=16, pady=(0, 14))
        self._add_unread_notes(self._custom_results_info_card, unread,
                               any(is_heif(p) for p in self._custom_broken))

        # Show card, buttons, divider, new-scan button; hide empty-state
        try:
            self._custom_results_placeholder.pack_forget()
        except Exception:
            pass
        self._custom_results_info_card.pack(fill=tk.X, padx=16, pady=(16, 8))
        self._custom_results_btn_row.pack(fill=tk.X, padx=16, pady=6)
        self._custom_results_status_lbl.pack(fill=tk.X, padx=20)
        self._custom_results_divider.pack(fill=tk.X, padx=16, pady=(4, 14))
        self._custom_results_new_frame.pack(pady=10)
        # Slide-down reveal animation on the results card
        try:
            _anim.SlideDownReveal(self._custom_results_info_card, duration_ms=350).play()
        except Exception:
            pass

        # Enable appropriate buttons
        _mat_enable(self._cr_inapp_btn)
        _mat_enable(self._cr_browser_btn)
        if dry_run and self._custom_groups:
            _mat_enable(self._cr_accept_btn)
        (_mat_enable if self._custom_moves.everything() else _mat_disable)(self._cr_revert_btn)

    def _show_custom_results_in_tab(self) -> None:
        """Hide the compare-scan form and show inline results."""
        self._custom_form_outer.pack_forget()
        self._custom_prog_frame.pack_forget()
        self._custom_btn_bar.pack_forget()
        self._custom_inline_result_frame.pack(fill=tk.BOTH, expand=True)

    def _hide_custom_results_in_tab(self) -> None:
        """Restore the compare-scan form by hiding inline results."""
        self._custom_inline_result_frame.pack_forget()
        for w in self._custom_results_viewer_host.winfo_children():
            w.destroy()
        self._custom_results_viewer_host.pack_forget()
        self._custom_results_summary_frame.pack(fill=tk.BOTH, expand=True)
        # Restore form panels in original pack order
        self._custom_form_outer.pack(fill=tk.BOTH, expand=True)
        self._custom_prog_frame.pack(fill=tk.X, side=tk.BOTTOM, padx=20, pady=(0, 2))
        self._custom_btn_bar.pack(fill=tk.X, side=tk.BOTTOM)

    def _new_custom_scan(self) -> None:
        """Reset compare scan state and restore the form."""
        if not messagebox.askyesno(
            "Start New Compare Scan",
            "Clear the current results and start a new compare scan?" + _moved_note(self._custom_moves),
            parent=self.root,
        ):
            return
        self._custom_groups      = []
        self._custom_broken      = []
        self._custom_lost        = []
        self._custom_video_note  = ""
        self._custom_unread_videos = []
        self._custom_report_path = None
        self._custom_selection_cache = None   # clear selection cache on new scan
        self._custom_moves         = MovedFiles()
        self._custom_history_entry = None
        _mat_disable(self._cr_accept_btn)
        _mat_disable(self._cr_revert_btn)
        _mat_disable(self._cr_browser_btn)
        _mat_disable(self._cr_inapp_btn)
        self._custom_phase_label.set("Ready.")
        self._hide_custom_results_in_tab()

    # ── custom scan folder helpers ───────────────────────────��─────────────

    def _browse_custom(self, var: tk.StringVar) -> None:
        folder = filedialog.askdirectory(parent=self.root)
        if folder:
            var.set(folder)

    def _on_custom_folder_change(self, *_) -> None:
        self._on_setting_change()
        if hasattr(self, "_custom_estimate_after_id"):
            self.root.after_cancel(self._custom_estimate_after_id)
        self._custom_estimate_after_id = self.root.after(2000, self._update_custom_estimate)

    def _update_custom_estimate(self) -> None:
        main  = self._custom_main_var.get().strip()
        check = self._custom_check_var.get().strip()
        if not main and not check:
            self._custom_estimate_var.set("Select folders to see estimate.")
            return
        self._custom_estimate_var.set("Counting files…")

        walk = self._walk_options(self._custom_out_var.get())

        def _count() -> None:
            counts = {"photos": 0, "raw": 0, "videos": 0}
            for folder in (main, check):
                if folder and Path(folder).is_dir():
                    for kind, n in count_media(folder, **walk).items():
                        counts[kind] += n
            self.root.after(0, lambda: self._custom_estimate_var.set(
                self._estimate_text(counts) + " in both folders"))

        threading.Thread(target=_count, daemon=True).start()

    # ── custom scan control ────────────────────────────────────────────────

    def _folder_is_busy(self, folder: Path) -> bool:
        """Says so when a move, a revert or a merge uses this folder's undo log.
        A scan would wait for it without a word, for as long as a merge is paused."""
        if not undo_log_in_use(folder):
            return False
        messagebox.showinfo("Files Are Being Moved",
                            f"Files are being moved with this folder right now:\n{folder}\n\n"
                            "Try again when that is done. A paused merge has to be "
                            "resumed or stopped first.", parent=self.root)
        return True

    def _start_custom_scan(self, resume_state=None) -> None:
        if self._scanning:
            error_handler.show_warning(self.root, "Scan In Progress",
                "A scan is already running.\nPlease wait for it to finish.")
            return

        main  = self._custom_main_var.get().strip()
        check = self._custom_check_var.get().strip()
        out   = self._custom_out_var.get().strip()

        if not main:
            error_handler.show_warning(self.root, "Missing Folder",
                "Please select the Main (reference) folder before starting.")
            return
        if not check:
            error_handler.show_warning(self.root, "Missing Folder",
                "Please select the Check folder before starting.")
            return
        if not out:
            error_handler.show_warning(self.root, "Missing Folder",
                "Please select an Output folder before starting.")
            return

        main_path, check_path, out_path = Path(main), Path(check), Path(out)
        if not main_path.is_dir():
            error_handler.show_error(self.root, "Folder Not Found",
                "The Main folder could not be found.\nCheck that the path is correct and the drive is connected.",
                detail=f"Path: {main}")
            return
        if not check_path.is_dir():
            error_handler.show_error(self.root, "Folder Not Found",
                "The Check folder could not be found.\nCheck that the path is correct and the drive is connected.",
                detail=f"Path: {check}")
            return
        if self._folder_is_busy(out_path):
            return
        # One folder can have several names: \\nas, its address, a drive letter.
        check_path = path_through(check_path, main_path)
        main_path = path_through(main_path, check_path)
        if main_path.resolve() == check_path.resolve():
            error_handler.show_warning(self.root, "Same Folder",
                "The Main and Check folders must be different.\nPlease select two separate folders.")
            return
        # Overlapping folders (#2298): a file inside the inner folder belongs to
        # both roles. The scan handles it -- the deeper folder wins, so nothing
        # is ever both kept and trashed -- but the result is easy to
        # misread, so warn before spending the scan.
        if folders_are_nested(main_path, check_path):
            _inner_path = inner_folder_of(main_path, check_path)
            _inner, _outer = (
                ("Check", "Main") if _inner_path == check_path.resolve()
                else ("Main", "Check")
            )
            if not error_handler.confirm_with_delay(
                self.root, "Folders Overlap",
                f"The {_inner} folder is inside the {_outer} folder.\n\n"
                f"Because every file in {_inner} is also inside {_outer}, each "
                f"one could count as both a file to keep and a duplicate to "
                f"remove.\n\n"
                f"If you continue, files inside the {_inner} folder are treated "
                f"as {_inner} files only, so nothing is ever kept and deleted "
                f"at the same time. Results may still be confusing to read.\n\n"
                f"Recommended: cancel and pick two separate folders that do not "
                f"contain each other.",
                confirm_text="Scan anyway",
                cancel_text="Choose other folders",
            ):
                return

        self._collect_settings()
        self._scanning = True
        # Freeze this scan's output folder so later edits to the field can't
        # redirect the accept/manual-trash moves (#159 class, compare scan).
        self._custom_last_scan_out = out
        self._custom_scan_folders = (str(main_path), str(check_path))
        self._custom_stop_flag[0]  = False
        self._custom_pause_flag[0] = False
        self._custom_is_paused     = False
        self._custom_groups        = []
        self._custom_broken        = []
        self._custom_lost          = []
        self._custom_video_note    = ""
        self._custom_unread_videos = []
        self._custom_report_path   = None
        self._custom_selection_cache = None
        self._custom_moves         = MovedFiles()
        self._custom_history_entry = None
        self._custom_results_status_var.set("")
        self._lock_settings()

        # Swap button frames
        self._custom_idle_frame.pack_forget()
        self._custom_active_frame.pack(fill=tk.X, padx=4)
        # Ensure pause button is in correct state
        self._custom_pause_btn.configure(
            text="⏸  Pause", command=self._pause_custom_scan)
        _mat_enable(self._custom_pause_btn)
        _mat_enable(self._custom_stop_btn)
        _mat_disable(self._custom_accept_btn)
        _mat_disable(self._custom_inapp_btn)
        _mat_disable(self._custom_browser_btn)

        self._custom_phase_label.set("Initialising…")
        self._custom_progress_bar["value"] = 0
        self._custom_progress_bar["mode"]  = "indeterminate"
        self._custom_progress_bar.start(12)
        self._custom_tracker = PhaseTracker(_CUSTOM_PHASES)
        self._custom_tracker.start_phase(_CUSTOM_PHASES[0], 1)

        # Show pulsing dot during custom scan
        try:
            self._custom_pulse_dot.show(side=tk.LEFT, padx=(0, 6))
        except Exception:
            pass

        _set_sleep_prevention(True)
        self._custom_scan_start_time = time.perf_counter()

        # Start custom-scan progress ticker (same non-blocking poll pattern).
        if not self._custom_progress_tick_after_id:
            self._custom_progress_tick_after_id = self.root.after(50, self._custom_progress_tick)

        _use_lib_main  = self.main_mode_var.get() == "library"
        _trust_main    = self.trust_lib_main_var.get() if _use_lib_main else False
        _use_lib_check = self.check_mode_var.get() == "library"
        _trust_check   = self.trust_lib_check_var.get() if _use_lib_check else False
        request = ScanRequest.compare(
            main_path, check_path, out_path, self.settings,
            use_lib_main=_use_lib_main,   trust_main=_trust_main,
            use_lib_check=_use_lib_check, trust_check=_trust_check,
            resume_state=resume_state,
        )
        threading.Thread(
            target=self._custom_worker, args=(request,), daemon=True,
        ).start()

    def _pause_custom_scan(self) -> None:
        self._custom_pause_flag[0] = True
        _mat_disable(self._custom_pause_btn)
        self._custom_phase_label.set("Pausing…")

    def _resume_custom_in_place(self) -> None:
        """Resume a paused Compare Scan without going back to the idle state."""
        self._custom_is_paused = False
        self._custom_pause_btn.configure(
            text="⏸  Pause", command=self._pause_custom_scan)
        _mat_enable(self._custom_stop_btn)
        self._start_custom_scan(resume_state=self._custom_paused_state)

    def _stop_custom_scan(self) -> None:
        if self._custom_is_paused:
            # Scan already paused; stopping discards the paused state
            if not messagebox.askyesno("Discard Paused Scan",
                                       "Discard the paused compare scan?",
                                       parent=self.root):
                return
            self._custom_is_paused = False
            self._custom_paused_state = None
            self._unlock_settings()
            self._custom_active_frame.pack_forget()
            self._custom_idle_frame.pack(fill=tk.X, padx=4)
            self._custom_phase_label.set("Paused scan discarded.")
            self._custom_pause_btn.configure(
                text="⏸  Pause", command=self._pause_custom_scan)
            # Delete on-disk state
            out = self._custom_out_var.get().strip()
            if out:
                from scan_state import delete_custom_state
                delete_custom_state(Path(out))
            return
        if not messagebox.askyesno("Stop Scan", "Stop the Compare Scan?", parent=self.root):
            return
        self._custom_stop_flag[0] = True
        _mat_disable(self._custom_stop_btn)
        _mat_disable(self._custom_pause_btn)
        self._custom_phase_label.set("Stopping…")

    # ── custom worker ─────────────────────────────────────────────────────

    def _custom_worker(self, request: "ScanRequest") -> None:
        # Unpacked into the original local names so the body below is unchanged
        # from the pre-ScanRequest version (Stage 3 is a parameter-object swap,
        # not a restructure).
        main_path     = request.main_folder
        check_path    = request.check_folder
        out_path      = request.out_folder
        settings      = request.settings
        resume_state  = request.resume_state
        use_lib_main  = request.primary_library.use
        trust_main    = request.primary_library.trust
        use_lib_check = request.check_library.use
        trust_check   = request.check_library.trust

        _PHASES = ["Main folder", "Check folder", "Comparing", "Report"]

        def cb(msg, done, total, phase):
            self._custom_progress_cb(msg, done, total, phase)

        def _save_custom_pause(phase, main_records, check_records,
                               compare_i=0, union_parent=None):
            """Persist the custom scan state so it can be resumed."""
            from scan_state import (CustomScanState, save_custom_state,
                                    custom_state_path, serialize_record)
            from dataclasses import asdict
            st = CustomScanState(
                main_folder=str(main_path),
                check_folder=str(check_path),
                output_folder=str(out_path),
                settings_snapshot=asdict(settings),
                phase=phase,
                main_records=[serialize_record(r) for r in main_records],
                check_records=[serialize_record(r) for r in check_records],
                compare_i=compare_i,
                union_parent=list(union_parent) if union_parent else [],
            )
            save_custom_state(st, custom_state_path(out_path))
            self._custom_paused_state = st

        try:
            out_path.mkdir(parents=True, exist_ok=True)
            start_new_run(out_path)
            skip_paths = scan_skip_paths(out_path)

            main_records = []
            check_records = []
            main_failed: list = []
            lost: list = []
            check_failed: list = []
            _compare_resume = None     # ScanState for resuming mid-compare

            # ── Determine starting point from resume_state ────────────────
            _skip_main  = False
            _skip_check = False
            if resume_state is not None:
                from scan_state import deserialize_record
                rp = resume_state.phase
                # Files are looked at again: a pause can last for days.  This
                # also finds those that cannot be read once more.
                _again = dict(progress_cb=cb, stop_flag=self._custom_stop_flag,
                              pause_flag=self._custom_pause_flag, lost_folders=lost)
                _same = True
                if rp in ("main_done", "check_hashing", "check_done", "comparing"):
                    before = [deserialize_record(r) for r in resume_state.main_records]
                    cb(f"Restored {len(before)} main records.", 0, 0, "Main folder")
                    main_records = collect_folder_records(
                        main_path, skip_paths, settings, failed_paths=main_failed,
                        resume_records=before, writeback=False, **_again)
                    _same = same_files(before, main_records)
                    _skip_main = True
                if rp in ("check_done", "comparing"):
                    before = [deserialize_record(r) for r in resume_state.check_records]
                    cb(f"Restored {len(before)} check records.", 0, 0, "Check folder")
                    check_records = collect_folder_records(
                        check_path, skip_paths, settings, failed_paths=check_failed,
                        resume_records=before, writeback=False, **_again)
                    _same = _same and same_files(before, check_records)
                    _skip_check = True
                if self._custom_pause_flag[0] and not self._custom_stop_flag[0] \
                        and rp != "main_hashing":
                    # Not all were looked at: the state from before still holds.
                    self.root.after(0, lambda: self._on_custom_done(
                        "Compare Scan paused.", success=False, paused=True))
                    return
                if rp == "comparing" and resume_state.compare_i > 0 and _same:
                    # Build a ScanState for find_groups resume
                    from scan_state import ScanState
                    _compare_resume = ScanState(
                        phase="comparing",
                        compare_i=resume_state.compare_i,
                        union_parent=resume_state.union_parent,
                    )
                if rp == "main_hashing":
                    # Partially hashed main folder — inject into cache
                    _partial_main = [deserialize_record(r) for r in resume_state.main_records]
                    cb(f"Resuming main folder — {len(_partial_main)} already hashed.", 0, 0, "Main folder")
                    main_records = collect_folder_records(
                        main_path, skip_paths, settings,
                        progress_cb=cb,
                        stop_flag=self._custom_stop_flag,
                        pause_flag=self._custom_pause_flag,
                        failed_paths=main_failed, lost_folders=lost,
                        resume_records=_partial_main,
                    )
                    _skip_main = True   # already done
                if rp == "check_hashing":
                    # Partially hashed check folder — inject into cache
                    _partial_check = [deserialize_record(r) for r in resume_state.check_records]
                    cb(f"Resuming check folder — {len(_partial_check)} already hashed.", 0, 0, "Check folder")
                    check_records = collect_folder_records(
                        check_path, skip_paths, settings,
                        progress_cb=cb,
                        stop_flag=self._custom_stop_flag,
                        pause_flag=self._custom_pause_flag,
                        failed_paths=check_failed, lost_folders=lost,
                        resume_records=_partial_check,
                    )
                    _skip_check = True

            # ── Phase 1 — hash main folder ────────────────────────────────
            if not _skip_main:
                cb("Scanning main folder…", 0, 1, "Main folder")
                main_records = collect_folder_records(
                    main_path, skip_paths, settings,
                    progress_cb=cb,
                    stop_flag=self._custom_stop_flag,
                    pause_flag=self._custom_pause_flag,
                    failed_paths=main_failed, lost_folders=lost,
                    trust=request.primary_library.effective_trust,
                )

            if self._custom_stop_flag[0]:
                self.root.after(0, lambda: self._on_custom_done("Stopped.", success=False))
                return
            if self._custom_pause_flag[0]:
                _save_custom_pause("main_hashing", main_records, [])
                self.root.after(0, lambda: self._on_custom_done(
                    "Compare Scan paused (main folder).", success=False, paused=True))
                return

            # ── Phase 2 — hash check folder ───────────────────────────────
            if not _skip_check:
                cb("Scanning check folder…", 0, 1, "Check folder")
                check_records = collect_folder_records(
                    check_path, skip_paths, settings,
                    progress_cb=cb,
                    stop_flag=self._custom_stop_flag,
                    pause_flag=self._custom_pause_flag,
                    failed_paths=check_failed, lost_folders=lost,
                    trust=request.check_library.effective_trust,
                )

            if self._custom_stop_flag[0]:
                self.root.after(0, lambda: self._on_custom_done("Stopped.", success=False))
                return
            if self._custom_pause_flag[0]:
                _save_custom_pause("check_hashing", main_records, check_records)
                self.root.after(0, lambda: self._on_custom_done(
                    "Compare Scan paused (check folder).", success=False, paused=True))
                return

            all_records = one_record_per_file(main_records + check_records)
            self._custom_broken = main_failed + check_failed
            self._custom_lost = lost

            # ── Phase 3 — find groups across both folders ─────────────────
            cb("Comparing images…", 0, 1, "Comparing")
            all_groups, partial_state = find_groups(
                all_records, settings,
                progress_cb=cb,
                stop_flag=self._custom_stop_flag,
                pause_flag=self._custom_pause_flag,
                resume_state=_compare_resume,
                kept_formats_out=(kept_formats := []),
            )

            if self._custom_stop_flag[0]:
                self.root.after(0, lambda: self._on_custom_done("Stopped.", success=False))
                return
            if self._custom_pause_flag[0] and partial_state is not None:
                _save_custom_pause(
                    "comparing", main_records, check_records,
                    compare_i=partial_state.compare_i,
                    union_parent=partial_state.union_parent,
                )
                self.root.after(0, lambda: self._on_custom_done(
                    "Compare Scan paused (comparing).", success=False, paused=True))
                return

            # Honour "Not a duplicate" decisions from earlier reviews.
            all_groups = self._apply_remembered_nonduplicates(all_groups, settings)

            # Reclassify: main = originals (never moved), check = duplicates (candidates for trash)
            cross_groups, within_check_groups = reclassify_compare_groups(
                all_groups, main_path, check_path, settings.keep_all_formats)

            combined_groups = cross_groups + within_check_groups
            n_cross = _count_duplicates(cross_groups)
            n_inner = _count_duplicates(within_check_groups)
            n_total = n_cross + n_inner

            # ── Video duplicate detection (Compare Scan) ─────────────────
            # Same options and code as the regular scan (issue #300).
            n_photos = len(main_records) + len(check_records)
            video_note, n_videos = "", 0
            if settings.include_videos and not self._custom_stop_flag[0]:
                videos = find_video_groups(
                    [main_path, check_path], scan_skip_paths(out_path), settings,
                    progress_cb=cb, stop_flag=self._custom_stop_flag,
                    pause_flag=self._custom_pause_flag)
                video_note = self._custom_video_note = videos.note
                self._custom_unread_videos = videos.unread
                if self._custom_pause_flag[0] and not self._custom_stop_flag[0]:
                    _save_custom_pause("check_hashing", main_records, check_records)
                    self.root.after(0, lambda: self._on_custom_done(
                        "Compare Scan paused (videos).", success=False, paused=True))
                    return
                if not self._custom_stop_flag[0]:
                    _video_groups_raw = self._apply_remembered_nonduplicates(
                        videos.groups, settings)
                    _video_cross, _video_within_check = reclassify_compare_groups(
                        _video_groups_raw, main_path, check_path)
                    combined_groups = combined_groups + _video_cross + _video_within_check
                    _vn_cross = _count_duplicates(_video_cross)
                    _vn_inner = _count_duplicates(_video_within_check)
                    n_cross += _vn_cross
                    n_inner += _vn_inner
                    n_total += _vn_cross + _vn_inner
                    cross_groups = cross_groups + _video_cross
                    within_check_groups = within_check_groups + _video_within_check
                    # Include video records in main/check counts so the
                    # final summary reflects what was actually scanned.
                    main_records = main_records + videos.records[0]
                    check_records = check_records + videos.records[1]
                    n_videos = sum(map(len, videos.records))

            if self._custom_stop_flag[0]:
                self.root.after(0, lambda: self._on_custom_done("Stopped.", success=False))
                return

            # Phase 4 — report
            cb("Generating report…", 0, 1, "Report")
            report = generate_report(
                combined_groups, out_path, main_path, len(all_records) + n_videos, settings,
                progress_cb=cb)
            self._custom_groups      = combined_groups
            self._custom_total       = len(all_records) + n_videos
            self._custom_report_path = report

            # Clean up any paused state file on successful completion
            from scan_state import (
                custom_results_path, delete_custom_state, moved_path, save_custom_results)
            delete_custom_state(out_path)

            # Persist results for restore on next launch / back-to-results
            saved = save_custom_results(
                groups=combined_groups,
                broken_files=main_failed + check_failed,
                lost_folders=lost,
                video_note=video_note,
                unread_videos=self._custom_unread_videos,
                total_main=len(main_records),
                total_check=len(check_records),
                output_folder=out_path,
                main_folder=str(main_path),
                check_folder=str(check_path),
                dry_run=settings.dry_run,
                report_html=str(report) if report else "",
                n_cross=len(cross_groups),
            )
            if saved:
                self._custom_moves.keep_in(moved_path(custom_results_path(out_path)), saved)
                self.settings.custom_last_results_folder = str(out_path)
                self.root.after(0, self._schedule_settings_save)

            dry = settings.dry_run
            n_unsure = sum(1 for g in combined_groups if g.is_ambiguous)
            msg = (
                f"Done. {len(main_records)} main + {len(check_records)} check files scanned "
                f"({n_photos:,} photos, {n_videos:,} videos).  "
                f"{len(cross_groups)} cross-folder matches ({n_cross} dups from check folder)"
                + (f",  {len(within_check_groups)} within-check groups ({n_inner} dups)" if n_inner else "")
                + (f", {n_unsure} to check by hand" if n_unsure else "")
                + "."
                + (f"  {_kept_formats_text(len(kept_formats))}." if kept_formats else "")
                + "".join(f"  {n}." for n in unread_notes(self._custom_broken, lost, video_note))
            )
            self.root.after(0, lambda: self._on_custom_done(
                msg, success=True, dry_run=dry,
                n_main=len(main_records), n_check=len(check_records),
                n_cross=len(cross_groups), n_dups=n_total,
                src_folder=str(main_path),
            ))

        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.root.after(0, lambda e=exc, t=tb: self._on_custom_error(str(e), t))

    def _custom_progress_cb(
        self, msg: str, done: int, total: int, phase_name: str
    ) -> None:
        # Pure Python attribute write — same non-blocking pattern as _progress_cb.
        # _custom_progress_tick (main thread, 50 ms poll) drains this.
        self._custom_pending_progress = (msg, done, total, phase_name)

    def _custom_progress_tick(self) -> None:
        """Main-thread 50 ms poll for custom-scan progress updates."""
        if self._custom_pending_progress is not None:
            self._flush_custom_progress_cb()
        if self._scanning or self._custom_pending_progress is not None:
            self._custom_progress_tick_after_id = self.root.after(50, self._custom_progress_tick)
        else:
            self._custom_progress_tick_after_id = None

    def _flush_custom_progress_cb(self) -> None:
        """Drain one pending custom progress update on the main thread."""
        data = self._custom_pending_progress
        self._custom_pending_progress = None
        tracker = self._custom_tracker
        if data is None or tracker is None:
            return
        msg, done, total, phase_name = data
        self._check_sleep_gap(tracker)

        # Map scanner phase names to custom phases.
        # collect_images reports "Hashing"; find_groups reports "Comparing".
        # The worker sets the high-level phase via cb() before each call.
        mapped = phase_name
        if phase_name == "Hashing":
            # Keep the current custom phase ("Main folder" or "Check folder")
            mapped = tracker.current_phase_name or _CUSTOM_PHASES[0]
        elif phase_name not in _CUSTOM_PHASES:
            mapped = tracker.current_phase_name or _CUSTOM_PHASES[0]

        if tracker.current_phase_name != mapped:
            tracker.finish_phase()
            tracker.start_phase(mapped, max(total, 1))
            # Brief accent flash on phase change
            try:
                self._custom_phase_flash.trigger()
            except Exception:
                pass

        if total > 0:
            tracker.revise_total(total)
            tracker.update(done)

        pct = tracker.total_pct
        eta = tracker.format_eta()
        phase_num = _CUSTOM_PHASES.index(mapped) + 1 if mapped in _CUSTOM_PHASES else "?"

        self._custom_progress_bar.stop()
        self._custom_progress_bar["mode"]  = "determinate"
        self._custom_progress_bar["value"] = pct

        self._custom_phase_label.set(
            f"Phase {phase_num}/{len(_CUSTOM_PHASES)}: {mapped}…"
        )
        self._custom_eta_var.set(
            f"{pct:.0f}%  ·  {_eta_text(eta)}  ·  {_ellipsize_middle(msg, 80)}"
        )
        self._update_custom_detail_log()

    def _update_custom_detail_log(self) -> None:
        if not self._custom_details_var.get() or self._custom_tracker is None:
            return
        summaries = self._custom_tracker.phase_summaries
        lines = []
        for s in summaries:
            if s["status"] == "done":
                icon = "\u2713"
                info = f"{s['total_units']} units  {s['duration_s']:.1f}s"
            elif s["status"] == "active":
                icon = "\u2192"
                info = f"{s['done_units']}/{s['total_units']}  ongoing"
            else:
                icon = "\u25cb"
                info = "waiting"
            lines.append(f"{icon} {s['name']:<14} {info}")
        text = "\n".join(lines)
        self._custom_detail_text.config(state=tk.NORMAL)
        self._custom_detail_text.delete("1.0", tk.END)
        self._custom_detail_text.insert("1.0", text)
        self._custom_detail_text.config(state=tk.DISABLED)

    def _toggle_custom_details(self) -> None:
        if self._custom_details_var.get():
            self._custom_detail_text.pack(fill=tk.X, pady=(4, 0))
        else:
            self._custom_detail_text.pack_forget()
        self._save_settings_now()

    def _on_custom_done(
        self, msg: str, success: bool = True,
        dry_run: bool = True, paused: bool = False,
        n_main: int = 0, n_check: int = 0,
        n_cross: int = 0, n_dups: int = 0, src_folder: str = "",
    ) -> None:
        _set_sleep_prevention(False)
        self._custom_progress_bar.stop()
        self._custom_progress_bar["mode"]  = "determinate"
        self._custom_progress_bar["value"] = 100 if (success and not paused) else self._custom_progress_bar["value"]
        self._scanning = False
        # Drop any in-flight progress update and cancel the 50 ms poll so a
        # late "Generating report…" tick can't overwrite the final done state.
        # On large scans the report-phase progress callback could drain AFTER
        # this handler ran, leaving the bar at 96% and the label stuck on
        # "Generating report…" even though buttons were already unlocked.
        self._custom_pending_progress = None
        if self._custom_progress_tick_after_id is not None:
            try:
                self.root.after_cancel(self._custom_progress_tick_after_id)
            except Exception:
                pass
            self._custom_progress_tick_after_id = None
        # Stop pulsing dot
        try:
            self._custom_pulse_dot.hide()
        except Exception:
            pass

        if paused:
            # Keep the active frame visible; flip Pause → Resume
            self._custom_is_paused = True
            self._custom_pause_btn.configure(
                text="▶  Resume", command=self._resume_custom_in_place,
            )
            _mat_enable(self._custom_pause_btn)
            _mat_enable(self._custom_stop_btn)   # Stop = Discard while paused
        else:
            self._unlock_settings()
            # Restore idle frame
            self._custom_active_frame.pack_forget()
            self._custom_idle_frame.pack(fill=tk.X, padx=4)
            # Reset pause button for next scan
            self._custom_pause_btn.configure(
                text="⏸  Pause", command=self._pause_custom_scan)

        self._custom_phase_label.set(msg)
        self._custom_eta_var.set("")

        if success:
            # Refresh the Library tab so newly-cached hashes appear there.
            if hasattr(self, "_library_ctrl"):
                self._library_ctrl.reload()

        if success:
            _elapsed_s = time.perf_counter() - getattr(self, "_custom_scan_start_time",
                                                        time.perf_counter())
            # Log to scan history (with note that it's a custom scan)
            dup_pct = n_dups / max(n_main + n_check, 1) * 100
            entry = {
                "date":        datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                "duration_s":  round(_elapsed_s, 1),
                "src_folder":  f"[Custom] {src_folder}",
                "total_files": n_main + n_check,
                "groups":      n_cross,
                "duplicates":  n_dups,
                "dup_pct":     round(dup_pct, 2),
                "dry_run":     dry_run,
                "applied":     not dry_run,
            }
            self._scan_history.append(entry)
            self._custom_history_entry = entry
            self._save_scan_history()
            self._refresh_history_view()

            # Show inline results inside the Compare Scan tab
            self._update_custom_results_ui(n_main, n_check, n_cross, n_dups, dry_run,
                                           src_folder, duration_s=_elapsed_s)
            self._show_custom_results_in_tab()
            self._nb.select(self._tab_custom)

    def _on_custom_error(self, msg: str, tb: str = "") -> None:
        _set_sleep_prevention(False)
        self._custom_progress_bar.stop()
        self._custom_phase_label.set("Scan failed — see error message.")
        self._scanning = False
        self._custom_pending_progress = None
        if self._custom_progress_tick_after_id is not None:
            try:
                self.root.after_cancel(self._custom_progress_tick_after_id)
            except Exception:
                pass
            self._custom_progress_tick_after_id = None
        self._unlock_settings()
        self._custom_active_frame.pack_forget()
        self._custom_idle_frame.pack(fill=tk.X, padx=4)
        self._custom_pause_btn.configure(
            text="⏸  Pause", command=self._pause_custom_scan)
        user_msg, detail = error_handler.format_scan_error(Exception(msg), tb)
        error_handler.show_error(self.root, "Scan Failed", user_msg, detail=detail)

    # ── custom scan post-scan actions ──────────────────────────────────────

    def _custom_open_inapp_report(self) -> None:
        if not (self._custom_groups or self._custom_broken or self._custom_unread_videos):
            messagebox.showinfo("Review", "No duplicates to review.", parent=self.root)
            return
        out = (getattr(self, "_custom_last_scan_out", None)
               or self._custom_out_var.get().strip())

        entry, moves, groups = self._custom_history_entry, self._custom_moves, self._custom_groups

        def _apply_cb(_paths_trashed: list) -> None:
            # File moving is handled inside ReportViewer, in a thread.
            self._after_custom_move(out, entry, moves, groups)

        # Ensure inline results frame is visible in the Compare Scan tab
        if not self._custom_inline_result_frame.winfo_ismapped():
            self._show_custom_results_in_tab()
        self._nb.select(self._tab_custom)

        # Embed viewer inside the compare-scan inline results area
        for w in self._custom_results_viewer_host.winfo_children():
            w.destroy()
        self._custom_results_summary_frame.pack_forget()
        self._custom_results_viewer_host.pack(fill=tk.BOTH, expand=True)

        log_path = ops_log_path(Path(out)) if out else None

        def _on_close():
            # Save selection state before destroying the viewer
            for w in self._custom_results_viewer_host.winfo_children():
                if isinstance(w, ReportViewer):
                    self._custom_selection_cache = w.keep_choices()
                    break
            if self._custom_moves.everything():
                _mat_enable(self._cr_revert_btn)
            else:                           # perhaps reverted there
                _mat_disable(self._cr_revert_btn)
                if (self._custom_history_entry or {}).get("applied"):
                    self._mark_applied(self._custom_history_entry, applied=False)
            self._custom_results_viewer_host.pack_forget()
            for w in self._custom_results_viewer_host.winfo_children():
                w.destroy()
            self._custom_results_summary_frame.pack(fill=tk.BOTH, expand=True)
            # The review screen's Keep… menu can remember/forget "not a
            # duplicate" pairs; keep the Settings tab's count in sync.
            self._refresh_forget_nondup_btn()

        viewer = ReportViewer(
            self._custom_results_viewer_host,
            self._custom_groups,
            ops_log_path=log_path,
            on_apply_cb=_apply_cb,
            solo_originals=[],
            broken_files=self._custom_broken + self._custom_unread_videos,
            settings=self.settings,
            on_close_cb=_on_close,
            selection_cache=self._custom_selection_cache,
            protected=self._is_main_folder_file(),
            out_folder=out,
            folder_setting="custom_out_folder",
            folder_cb=self._custom_out_var.set,
            threshold_cb=self.thresh_var.set,
            moves=self._custom_moves,
        )
        viewer.pack(fill=tk.BOTH, expand=True)

    def _after_custom_move(self, out: str, entry: "dict | None",
                           moves: MovedFiles, groups: list) -> "Path | None":
        """Bring report and history up to date.  Runs in a thread, and the
        window can have started another scan by now."""
        self._mark_applied(entry)
        if self._custom_moves is not moves:
            return None
        # The folder that was scanned; the field may show another one by now.
        main_folder = (self._custom_scan_folders or (self._custom_main_var.get(), ""))[0]
        went = moves.everything()
        self._custom_report_path = generate_report(
            groups, Path(out), Path(main_folder), self._custom_total,
            replace(self.settings, dry_run=not went), moved=went)
        return self._custom_report_path

    def _mark_applied(self, entry: "dict | None", applied: bool = True) -> None:
        """Say in the history that files of this very scan were moved."""
        if entry is None:
            return
        entry["applied"] = applied
        self._save_scan_history()
        self.root.after(0, self._refresh_history_view)

    def _find_history_entry(self, src: str, files: int, groups: "int | None" = None,
                            duplicates: "int | None" = None) -> "dict | None":
        """The entry of a scan whose result was loaded from the disk."""
        for e in reversed(self._scan_history):
            if (e.get("src_folder") == src and e.get("total_files") == files
                    and groups in (None, e.get("groups"))
                    and duplicates in (None, e.get("duplicates"))):
                return e
        return None

    def _custom_open_browser_report(self) -> None:
        self._open_report_file(self._custom_report_path)

    def _is_main_folder_file(self) -> "Callable[[Path], bool]":
        """Test for files of the main folder of the Compare Scan on screen."""
        main, check = getattr(self, "_custom_scan_folders", None) or (
            self._custom_main_var.get().strip(), self._custom_check_var.get().strip())
        if not main or not check:
            return lambda _path: False
        roles = compare_roles(Path(main), Path(check))
        return lambda path: roles(path)[0]

    def _custom_accept_and_move(self) -> None:
        if not self._custom_groups:
            messagebox.showwarning("Move Duplicates", "No groups to move.", parent=self.root)
            return
        # The ticks and keep rules of the review count here too.
        chosen = ticked_groups(self._custom_groups, self._custom_selection_cache,
                               self._is_main_folder_file(),
                               self._custom_moves.gone())
        n_files = sum(len(g.previews) for g in chosen)
        if not n_files:
            messagebox.showinfo("Move Duplicates", _NOTHING_TICKED, parent=self.root)
            return
        to_bin = uses_recycle_bin(self.settings)
        if not messagebox.askyesno(
            "Move Duplicates",
            f"Move {count_of(n_files, 'duplicate')} from the "
            f"Check folder to {_trash_name(to_bin)}?\n"
            "Main folder files will NOT be touched.",
            parent=self.root,
        ):
            return
        out = (getattr(self, "_custom_last_scan_out", None)
               or self._custom_out_var.get().strip())
        if not out:
            return
        _mat_disable(self._cr_accept_btn)
        self._say_on_custom_results("Moving files…")
        entry = self._custom_history_entry
        moves, groups = self._custom_moves, self._custom_groups

        def _do() -> None:
            went: list = []
            problems: list = []
            try:
                with moves.moving(_previews(chosen), Path(out)) as went:
                    moved_prev, err_count = move_groups(
                        chosen, Path(out), dry_run=False, use_os_trash=to_bin,
                        moved_out=went, problems=problems)
                err_note = f"  ({count_of(err_count, 'error')})" if err_count else ""
                msg = (_move_text(moved_prev, to_bin, went, "from check folder ")
                       + err_note)
                if moved_prev:
                    self.root.after(0, lambda: self._say_on_custom_results(msg + _REPORT_NOTE))
                report = (self._after_custom_move(out, entry, moves, groups)
                          if moved_prev else None)
                self.root.after(0, lambda: self._say_on_custom_results(msg))
                if err_count:
                    self.root.after(0, lambda: (
                        _mat_enable(self._cr_accept_btn),
                        messagebox.showwarning(
                            "Not Everything Was Moved",
                            _first_lines(problems, err_count), parent=self.root)))
                if report:
                    self.root.after(0, lambda: webbrowser.open(report.as_uri()))
            except Exception as exc:
                import traceback as _tb; _detail = _tb.format_exc()
                def _failed(e=exc, d=_detail) -> None:
                    self._say_on_custom_results(_move_text(len(went), to_bin) if went else "Nothing was moved.")
                    _mat_enable(self._cr_accept_btn)     # to try again
                    error_handler.show_error(
                        self.root, "Move Failed",
                        str(e) if isinstance(e, UndoLogBusy) else
                        "Could not move the files.\nCheck folder permissions and available disk space.",
                        detail=d)
                self.root.after(0, _failed)
            finally:
                if went:                # only now: the report was still being made
                    self.root.after(0, lambda: self._custom_moves is moves
                                    and moves.everything() and _mat_enable(self._cr_revert_btn))

        threading.Thread(target=_do, daemon=True).start()

    # ── mode management ───────────────────────────────────────────────────

    def _apply_mode(self) -> None:
        if self._mode_var.get() == "advanced":
            self._quick_speed_frame.pack_forget()
            self._compact_adv_frame.pack(fill=tk.X, pady=(0, 4))
        else:
            self._compact_adv_frame.pack_forget()
            self._quick_speed_frame.pack(fill=tk.X, pady=(0, 6))

    def _toggle_show_all(self) -> None:
        self._all_settings_visible = not self._all_settings_visible
        if self._all_settings_visible:
            for f in self._advanced_frames:
                f.pack(fill=tk.X, pady=(0, 6), before=self._show_all_btn)
            self._show_all_btn.configure(text="▲  Hide Advanced Settings")
        else:
            for f in self._advanced_frames:
                f.pack_forget()
            self._show_all_btn.configure(text="▼  Show Advanced Settings")

    def _on_mode_change(self) -> None:
        self.settings.mode = self._mode_var.get()
        self._apply_mode()
        self._schedule_settings_save()

    # ── folder row helper ─────────────────────────────────────────────────

    def _lib_folder_row(
        self,
        parent: tk.Widget,
        label: str,
        setting_key: str,
        mode_var: tk.StringVar,
        trust_var: tk.BooleanVar,
        *,
        browse_cmd=None,
        change_cb=None,
        label_width: int = 16,
        path_var: "tk.StringVar | None" = None,
    ) -> tk.StringVar:
        """Folder picker row with Browse / Library mode toggle.

        In Browse mode: a text Entry + Browse button (identical to _folder_row).
        In Library mode: a Combobox listing all tracked Library folders, a drive
        status badge, and a "Skip file change check" checkbox.

        Always returns (or accepts) the StringVar that holds the active path — so
        existing code that reads the var is unchanged regardless of mode.
        """
        if path_var is None:
            path_var = tk.StringVar(value=getattr(self.settings, setting_key, ""))

        # ── Mode toggle row ───────────────────────────────────────────────
        hdr = ttk.Frame(parent)
        hdr.pack(fill=tk.X, pady=(3, 0))
        ttk.Label(hdr, text=label, width=label_width, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Radiobutton(hdr, text="Browse",  variable=mode_var, value="browse",
                        command=lambda: _on_mode()).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Radiobutton(hdr, text="Library", variable=mode_var, value="library",
                        command=lambda: _on_mode()).pack(side=tk.LEFT)

        # Container keeps the correct pack position in parent regardless of
        # which child rows are visible.  Without this, pack_forget + re-pack
        # would append lib_row/trust_row after the Output folder row.
        container = ttk.Frame(parent)
        container.pack(fill=tk.X)

        # ── Browse row ────────────────────────────────────────────────────
        browse_row = ttk.Frame(container)
        ttk.Label(browse_row, width=label_width).pack(side=tk.LEFT)
        browse_ent = ttk.Entry(browse_row, textvariable=path_var)
        browse_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._bind_paste_normalize(browse_ent, path_var)
        if browse_cmd is None:
            browse_cmd = lambda v=path_var: self._browse(v, setting_key)  # noqa: E731
        ttk.Button(browse_row, text="Browse…",
                   command=lambda: browse_cmd(path_var)).pack(side=tk.RIGHT)

        # ── Library row ───────────────────────────────────────────────────
        lib_row = ttk.Frame(container)
        ttk.Label(lib_row, width=label_width).pack(side=tk.LEFT)
        lib_path_entry = ttk.Entry(lib_row, textvariable=path_var, state="readonly")
        lib_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        badge_lbl = ttk.Label(lib_row, text="", width=10, anchor=tk.W)
        badge_lbl.pack(side=tk.LEFT, padx=(0, 4))

        def _open_lib_picker() -> None:
            from library_tab import LibFolderPickerDialog
            dlg = LibFolderPickerDialog(self.root)
            if dlg.result:
                path_var.set(dlg.result)
                _update_badge(dlg.result)

        ttk.Button(lib_row, text="Pick…", command=_open_lib_picker).pack(side=tk.RIGHT)

        # ── Trust row (shown only in Library mode) ────────────────────────
        trust_row = ttk.Frame(container)
        ttk.Label(trust_row, width=label_width).pack(side=tk.LEFT)
        ttk.Checkbutton(
            trust_row,
            text="Skip file change check  (trust cached hashes — fastest)",
            variable=trust_var,
        ).pack(side=tk.LEFT)

        # ── Helpers ───────────────────────────────────────────────────────

        def _update_badge(selected: str) -> None:
            if not selected:
                badge_lbl.configure(text="", foreground=_M_TEXT2)
            elif Path(selected).exists():
                badge_lbl.configure(text="✓  OK", foreground=_M_SUCCESS)
            else:
                badge_lbl.configure(text="✗  Missing", foreground=_M_ERROR)

        def _on_mode() -> None:
            # Hide all children first, then show only what's needed.
            # Operating within container keeps pack position stable in parent.
            for child in (browse_row, lib_row, trust_row):
                child.pack_forget()
            if mode_var.get() == "library":
                _update_badge(path_var.get())
                lib_row.pack(fill=tk.X, pady=2)
                trust_row.pack(fill=tk.X, pady=(0, 4))
            else:
                trust_var.set(False)
                browse_row.pack(fill=tk.X, pady=2)

        _on_mode()   # apply initial state

        if change_cb:
            path_var.trace_add("write", lambda *_: change_cb())
        return path_var

    def _folder_row(self, parent: tk.Widget, label: str, setting_key: str) -> tk.StringVar:
        frame = ttk.Frame(parent)
        frame.pack(fill=tk.X, pady=3)
        ttk.Label(frame, text=label, width=16, anchor=tk.W).pack(side=tk.LEFT)
        var = tk.StringVar(value=getattr(self.settings, setting_key, ""))
        ent = ttk.Entry(frame, textvariable=var)
        ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._bind_paste_normalize(ent, var)
        ttk.Button(frame, text="Browse…",
                   command=lambda v=var, k=setting_key: self._browse(v, k)).pack(side=tk.RIGHT)
        var.trace_add("write", self._on_folder_change)
        return var

    # ── slider row helper ─────────────────────────────────────────────────

    def _slider_row(
        self, parent, label, var, min_v, max_v,
        rec_lo, rec_hi, default, key, step, fmt,
    ) -> None:
        outer = ttk.Frame(parent)
        outer.pack(fill=tk.X, pady=(6, 2))

        ttk.Label(outer, text=label, font=("Segoe UI", 9, "bold")).pack(anchor=tk.W)

        ctrl = ttk.Frame(outer)
        ctrl.pack(fill=tk.X)

        # ── Canvas slider: green recommended band drawn behind track & thumb ──
        CANVAS_H = 22           # and 2 px of focus frame on each side
        PAD = 10
        try:
            _cbg = parent.cget("bg")
        except Exception:
            _cbg = _CARD_BG   # card interior default

        scale_c = tk.Canvas(ctrl, height=CANVAS_H, highlightthickness=2,
                            highlightbackground=_cbg, highlightcolor=_ACCENT,
                            takefocus=True, bg=_cbg, cursor="hand2")
        scale_c.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        def _eff_rec() -> tuple:
            """Return (rec_lo, rec_hi), updated from calibration when available."""
            if key == "threshold":
                cv = getattr(self.settings, "calibrated_threshold", 0)
                if cv > 0:
                    return (max(float(min_v), cv - 1.0), min(float(max_v), cv + 1.0))
            elif key == "preview_ratio":
                cv = getattr(self.settings, "calibrated_preview_ratio", 0.0)
                if cv > 0:
                    return (max(float(min_v), cv - 0.02), min(float(max_v), cv + 0.02))
            return (rec_lo, rec_hi)

        def _px(v: float, w: int) -> float:
            return PAD + (v - min_v) / max(float(max_v - min_v), 1e-9) * max(w - 2 * PAD, 1)

        def _blend(c1: str, c2: str, t: float) -> str:
            """Blend c1→c2 by fraction t (0=c1, 1=c2)."""
            r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
            r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
            r = int(r1 + (r2 - r1) * t)
            g = int(g1 + (g2 - g1) * t)
            b = int(b1 + (b2 - b1) * t)
            return f"#{r:02x}{g:02x}{b:02x}"

        def _draw(*_):
            scale_c.delete("all")
            w = scale_c.winfo_width()
            if w < 20:
                return
            cy = CANVAS_H // 2

            rl, rh = _eff_rec()

            # 1 — green recommended band with gradient edges (50% opacity centre,
            #     fading to 0% over 5% of band width on each side)
            bx1 = _px(rl, w)
            bx2 = _px(rh, w)
            band_w = max(bx2 - bx1, 1)
            fade = max(int(band_w * 0.05), 1)
            mid_alpha = 0.30  # centre opacity

            for i in range(int(band_w)):
                x = bx1 + i
                if i < fade:
                    alpha = mid_alpha * (i / fade)
                elif i > band_w - fade:
                    alpha = mid_alpha * ((band_w - i) / fade)
                else:
                    alpha = mid_alpha
                col = _blend(_cbg, _SL_REC_BAND, alpha / mid_alpha * 0.7 + 0.3)
                scale_c.create_line(x, 2, x, CANVAS_H - 2, fill=col)

            # 2 — track line (anti-aliased round caps)
            scale_c.create_line(
                PAD, cy, w - PAD, cy,
                fill=_SL_TRACK, width=3, capstyle=tk.ROUND, smooth=True,
            )
            # 3 — thumb knob: gradient-filled circle with 1px stroke
            tx = _px(var.get(), w)
            r = 8
            # Gradient fill — concentric circles from light centre to accent edge
            for i in range(r, 0, -1):
                t = 1.0 - (i / r)  # 0 at edge, 1 at centre
                col = _blend(_SL_THUMB, "#FFFFFF", t * 0.45)
                scale_c.create_oval(
                    tx - i, cy - i, tx + i, cy + i,
                    fill=col, outline="",
                )
            # 1px stroke ring
            scale_c.create_oval(
                tx - r, cy - r, tx + r, cy + r,
                fill="", outline=_SL_THUMB, width=1,
            )

        def _on_input(event):
            try:
                t_w = max(scale_c.winfo_width() - 2 * PAD, 1)
                frac = max(0.0, min(1.0, (event.x - PAD) / t_w))
                raw  = min_v + frac * (max_v - min_v)
                snap = round(round(raw / step) * step, 10)
                var.set(max(min_v, min(max_v, snap)))
            except Exception:
                pass

        def _on_key(target: "Callable[[float], float]"):
            def move(_event) -> str:
                try:
                    snap = round(round(target(var.get()) / step) * step, 10)
                    var.set(max(min_v, min(max_v, snap)))
                except Exception:
                    pass
                return "break"          # or the page would scroll as well
            return move

        def _snap(*_):
            try:
                v = var.get()
                r = round(round(v / step) * step, 10)
                if abs(r - v) > step * 0.001:
                    var.set(r)
            except Exception:
                pass

        scale_c.bind("<Button-1>",       _on_input)
        scale_c.bind("<Button-1>",       lambda _e: scale_c.focus_set(), add="+")
        for keys, target in ((("Left", "Down"), lambda v: v - step),
                             (("Right", "Up"),  lambda v: v + step),
                             (("Home",),        lambda _v: min_v),
                             (("End",),         lambda _v: max_v)):
            for name in keys:
                scale_c.bind(f"<{name}>", _on_key(target))
        scale_c.bind("<B1-Motion>",      _on_input)
        scale_c.bind("<ButtonRelease-1>", _snap)
        scale_c.bind("<Configure>",       _draw)
        var.trace_add("write", _draw)
        scale_c.after(50, _draw)

        # Save draw-fn reference for calibration-triggered redraws
        if key == "threshold":
            self._thresh_slider_draw = _draw
        elif key == "preview_ratio":
            self._ratio_slider_draw  = _draw
        # ─────────────────────────────────────────────────────────────────────

        disp_var = tk.StringVar()

        def _update_disp(*_):
            try:
                disp_var.set(fmt(var.get()))
            except Exception:
                disp_var.set("?")

        var.trace_add("write", _update_disp)
        _update_disp()

        ttk.Label(ctrl, textvariable=disp_var, width=8, anchor=tk.E,
                  font=("Consolas", 9)).pack(side=tk.LEFT)

        def _reset():
            var.set(default)
            self._on_setting_change()

        reset_btn = tk.Button(ctrl, text="\u21ba", font=("Segoe UI", 10, "bold"),
                              width=2, height=1, bd=0, relief=tk.FLAT,
                              cursor="hand2", command=_reset)
        reset_btn.configure(fg=_ACCENT, bg=_CARD_BG,
                            activebackground=_ACCENT_TINT, activeforeground=_ACCENT,
                            highlightthickness=1, highlightbackground=_ACCENT,
                            highlightcolor=_ACCENT, padx=0, pady=0)
        reset_btn.pack(side=tk.LEFT, padx=2)

        info_btn = tk.Button(ctrl, text="\u24d8", font=("Segoe UI", 10, "bold"),
                             width=2, height=1, bd=0, relief=tk.FLAT,
                             cursor="hand2",
                             command=lambda k=key: show_info(self.root, k))
        info_btn.configure(fg=_ACCENT, bg=_CARD_BG,
                           activebackground=_ACCENT_TINT, activeforeground=_ACCENT,
                           highlightthickness=1, highlightbackground=_ACCENT,
                           highlightcolor=_ACCENT, padx=0, pady=0)
        info_btn.pack(side=tk.LEFT, padx=2)

        _, detail = INFO_TEXTS.get(key, ("", ""))
        if detail:
            ttk.Label(outer, text=_first_sentence(detail), foreground=_M_HINT,
                      font=("Segoe UI", 8), wraplength=560,
                      justify=tk.LEFT).pack(anchor=tk.W, pady=(1, 0))

    # ── path helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _normalize_folder_path(raw: str) -> str:
        """Normalize a pasted/typed folder path.

        • Strips leading/trailing whitespace and quotes.
        • Strips ``file:///`` / ``file://`` URL prefixes added by browsers
          and some file managers when dragging a folder onto a text field.
        • Converts every ``/`` and ``\\`` to the OS-native separator so that
          paths copied from Windows Explorer (backslash) or macOS/Linux
          (forward slash) both work regardless of the platform.
        """
        p = raw.strip().strip('"').strip("'")
        for prefix in ("file:///", "file://"):
            if p.lower().startswith(prefix):
                p = p[len(prefix):]
                break
        # Normalize to the OS separator (handles mixed / and \ in one shot)
        return p.replace("/", os.sep).replace("\\", os.sep)

    def _bind_paste_normalize(self, entry: "ttk.Entry", var: tk.StringVar) -> None:
        """Bind <<Paste>> on *entry* so pasted paths are normalized immediately."""
        def _on_paste(_event=None):
            # Schedule the normalize for after tkinter has written the paste
            entry.after(1, lambda: var.set(self._normalize_folder_path(var.get())))
        entry.bind("<<Paste>>", _on_paste, add=True)

    def _browse(self, var: tk.StringVar, key: str) -> None:
        folder = filedialog.askdirectory(parent=self.root)
        if folder:
            var.set(folder)

    def _on_folder_change(self, *_) -> None:
        self._on_setting_change()
        self._schedule_estimate_update(delay_ms=2000)

    # ── date format helpers ───────────────────────────────────────────────

    def _date_labels(self, sep: str) -> list[str]:
        vis = sep if sep != " " else "·"
        result = []
        for tmpl in self._DATE_ORDER_TEMPLATES:
            lbl = (tmpl.replace("{s}", vis)
                       .replace("%Y", "YYYY").replace("%m", "MM").replace("%d", "DD"))
            result.append(lbl)
        return result

    def _fmt_from_order_sep(self, idx: int, sep: str) -> str:
        return self._DATE_ORDER_TEMPLATES[idx].replace("{s}", sep)

    def _guess_order_sep(self, fmt: str) -> tuple[int, str]:
        for sep in self._DATE_SEPARATORS:
            for i, tmpl in enumerate(self._DATE_ORDER_TEMPLATES):
                if tmpl.replace("{s}", sep) == fmt:
                    return i, sep
        return 0, "-"

    def _refresh_date_order_choices(self, sep: str, select_idx: int) -> None:
        labels = self._date_labels(sep)
        self._date_order_cb["values"] = labels
        if 0 <= select_idx < len(labels):
            self._date_order_var.set(labels[select_idx])
            self._date_order_idx_val = select_idx

    def _on_date_sep_change(self, *_) -> None:
        sep = self._date_sep_var.get()
        cur_label = self._date_order_var.get()
        old_labels = self._date_labels("-" if sep != "-" else "/")
        try:
            idx = old_labels.index(cur_label)
        except ValueError:
            idx = self._date_order_idx_val
        self._refresh_date_order_choices(sep, idx)
        self._recompute_date_fmt()

    def _on_date_fmt_change(self, *_) -> None:
        self._recompute_date_fmt()

    def _recompute_date_fmt(self, *_) -> None:
        sep = self._date_sep_var.get()
        labels = self._date_labels(sep)
        cur_label = self._date_order_var.get()
        try:
            idx = labels.index(cur_label)
        except ValueError:
            idx = 0
        self._date_order_idx_val = idx
        fmt = self._fmt_from_order_sep(idx, sep)
        self.date_fmt_var.set(fmt)
        try:
            example = datetime.datetime(2024, 3, 15).strftime(fmt)
            self._date_fmt_example.set(f"e.g. {example}/")
        except Exception:
            self._date_fmt_example.set("(invalid)")
        self._on_setting_change()

    # ── settings persistence ──────────────────────────────────────────────

    def _calib_info_text(self) -> str:
        t = self.settings.calibrated_threshold
        r = self.settings.calibrated_preview_ratio
        if t > 0:
            return f"Last calibration: threshold = {t}  ·  ratio = {r:.2f}"
        return "No calibration run yet."

    def _apply_last_calibration(self) -> None:
        if self.settings.calibrated_threshold > 0:
            self.thresh_var.set(self.settings.calibrated_threshold)
            self.ratio_var.set(self.settings.calibrated_preview_ratio)
            self._on_setting_change()

    def _keep_review_choices(self) -> None:
        """Remember the ticks of a review that is about to be destroyed."""
        for host, attr in (("_results_viewer_host", "_scan_selection_cache"),
                           ("_custom_results_viewer_host", "_custom_selection_cache"),
                           ("_merge_viewer_host", "_merge_selection_cache")):
            frame = getattr(self, host, None)
            for w in (frame.winfo_children() if frame is not None else ()):
                if isinstance(w, ReportViewer):
                    setattr(self, attr, w.keep_choices())

    def _on_dark_mode_toggle(self, *_) -> None:
        """Apply the new theme live by rebuilding the entire UI."""
        dark = self.dark_mode_var.get()
        self.settings.dark_mode = dark
        save_settings(self.settings, SETTINGS_PATH)

        # An open review is torn down below; its ticks have to survive that.
        self._keep_review_choices()
        _forget_destroyed_widgets(self.root)
        # ttkbootstrap makes the registered styles again in no fixed order.  When
        # ours comes before the one it is based on, the switch fails half way.
        self._ttkb_style._style_registry.discard("Dev.TCheckbutton")

        # Switch ttkbootstrap theme + re-apply colour constants in every module
        self._ttkb_style.theme_use(_theme_mod.THEME_NAMES[dark])
        _apply_theme(dark)
        import about_tab as _about_mod, library_tab as _lib_mod
        import report_viewer as _rv_mod
        _about_mod._apply_theme(dark)
        _lib_mod._apply_theme(dark)
        _rv_mod._apply_theme(dark)
        try:
            import calibration_window as _cal_mod
            _cal_mod._apply_theme(dark)
        except Exception:
            pass

        # Cancel pending timers before destroying widgets
        for attr in ("_save_after_id", "_estimate_after_id",
                     "_heartbeat_after_id", "_custom_estimate_after_id"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

        # Tear down & rebuild
        for child in self.root.winfo_children():
            child.destroy()
        self.root.configure(bg=_BG)
        self._build_ui()

        # Restore persistent state (resume notices, last results, etc.)
        self._check_resume_state()
        self._check_custom_resume_state()
        self._check_last_results()
        self._check_custom_last_results()
        self._schedule_estimate_update()
        self._heartbeat_tick()

        # Switch back to the Settings tab
        self._nb.select(self._tab_settings)

    def _on_setting_change(self, *_) -> None:
        self._schedule_settings_save()

    def _schedule_settings_save(self) -> None:
        if self._save_after_id is not None:
            self.root.after_cancel(self._save_after_id)
        self._save_after_id = self.root.after(500, self._save_settings_now)

    def _save_settings_now(self) -> None:
        self._save_after_id = None
        self._collect_settings()
        save_settings(self.settings, SETTINGS_PATH)

    def _collect_settings(self) -> None:
        s = self.settings
        s.mode                     = self._mode_var.get()
        s.src_folder               = self.src_var.get()
        s.out_folder               = self.out_var.get()
        s.threshold                = self._safe_int(self.thresh_var, 12)
        s.preview_ratio            = self._safe_float(self.ratio_var, 0.90)
        s.series_tolerance_pct     = self._safe_float(self.series_tol_var, 0.0)
        s.series_threshold_factor  = self._safe_float(self.series_thresh_var, 1.0)
        s.ar_tolerance_pct         = self._safe_float(self.ar_tol_var, 5.0)
        s.dark_protection          = self.dark_var.get()
        _dth, _dtf = _dark_strength_to_params(self._safe_float(self.dark_strength_var, 5.0))
        s.dark_threshold           = _dth
        s.dark_tighten_factor      = _dtf
        s.use_dual_hash            = self.dual_hash_var.get()
        s.use_histogram            = self.hist_var.get()
        s.hist_min_similarity      = self._safe_float(self.hist_sim_var, 0.70)
        s.brightness_max_diff      = self._safe_float(self.brightness_diff_var, 60.0)
        s.ambiguous_detection      = self.ambig_var.get()
        s.ambiguous_threshold_factor = self._safe_float(self.ambig_factor_var, 1.5)
        s.disable_series_detection = self.disable_series_var.get()
        s.use_rawpy                = self.rawpy_var.get()
        s.keep_strategy            = self.strategy_var.get()
        s.keep_all_formats         = self.all_formats_var.get()
        s.prefer_rich_metadata     = self.prefer_meta_var.get()
        s.collect_metadata         = self.meta_csv_var.get()
        s.export_csv               = self.meta_csv_var.get()
        s.extended_report          = self.ext_report_var.get()
        _ds = self.date_sort_var.get()
        s.sort_by_filename_date    = (_ds == "filename")
        s.sort_by_exif_date        = (_ds == "exif")
        s.min_dimension            = self._safe_int(self.mindim_var, 0)
        s.recursive                = self.recursive_var.get()
        s.skip_names               = self.skip_names_var.get()
        s.dry_run                  = self.dry_var.get()
        s.use_os_trash             = self.os_trash_var.get()
        s.apply_remembered_nonduplicates = self.remember_nondup_var.get()
        s.exact_duplicate_prepass  = self.exact_prepass_var.get()
        s.date_folder_format       = self.date_fmt_var.get() or "%Y-%m-%d"
        # Organize-by-Date tab — fully decoupled from the duplicate-removal pipeline
        s.date_org_src             = self.date_org_src_var.get()
        s.date_org_out             = self.date_org_out_var.get()
        s.date_org_in_place        = self.date_org_in_place_var.get()
        s.date_org_op              = self.date_org_op_var.get() or "move"
        s.date_org_use_exif        = self.date_org_use_exif_var.get()
        s.date_org_use_filename    = self.date_org_use_filename_var.get()
        s.date_org_use_mtime       = self.date_org_use_mtime_var.get()
        s.date_org_unknown_folder  = (self.date_org_unknown_var.get() or "unknown_date").strip() or "unknown_date"
        s.date_org_conflict        = self.date_org_conflict_var.get() or "rename"
        s.date_org_recursive       = self.date_org_recursive_var.get()
        s.date_org_include_raw     = self.date_org_include_raw_var.get()
        s.date_org_move_sidecars   = self.date_org_sidecars_var.get()
        s.date_org_dry_run         = self.date_org_dry_var.get()
        s.details_visible          = self._details_var.get()
        s.dry_run                  = self._custom_dry_var.get()  # shared dry-run flag
        s.custom_main_folder       = self._custom_main_var.get()
        s.custom_check_folder      = self._custom_check_var.get()
        s.custom_out_folder        = self._custom_out_var.get()
        s.auto_update              = self.auto_update_var.get()
        s.developer_mode           = self.developer_mode_var.get()
        s.dark_mode                = self.dark_mode_var.get()
        s.include_videos           = self.include_videos_var.get()
        s.video_use_thumb          = self.video_use_thumb_var.get()
        s.video_match_content      = self.video_match_content_var.get()
        s.video_match_format       = self.video_match_format_var.get()
        s.video_match_size         = self.video_match_size_var.get()
        # Without content matching, at least one of the two conditions has to be
        # on: they are then the only thing that picks pairs (issue #300).
        if not (s.video_match_content or s.video_match_format or s.video_match_size):
            s.video_match_size = True
            try:
                self.video_match_size_var.set(True)
            except Exception:
                pass
        # Threads: always from the Settings dropdown
        try:
            s.scan_threads = max(1, int(self.scan_threads_var.get()))
        except (ValueError, tk.TclError):
            import os as _os
            s.scan_threads = max(1, _os.cpu_count() or 1)
        s.advanced_dark_protection = self.dark_var.get()
        s.advanced_use_dual_hash   = self.dual_hash_var.get()
        s.advanced_use_histogram   = self.hist_var.get()
        if s.mode == "quick":
            # Quick mode: quality guards driven by the quality slider
            speed = int(self.quick_scan_speed_var.get())
            s.scan_speed = speed
            _udh, _uhi, _udp = _quality_to_params(speed)
            s.use_dual_hash   = _udh
            s.use_histogram   = _uhi
            s.dark_protection = _udp
        else:
            # Advanced mode: guards come from individual checkboxes in Settings
            s.use_dual_hash   = self.dual_hash_var.get()
            s.use_histogram   = self.hist_var.get()
            s.dark_protection = self.dark_var.get()
        # Merge tab settings
        s.merge_main_folder      = self._merge_main_var.get()
        s.merge_mode             = self._merge_mode_var.get()
        s.merge_keep_subfolder   = self._merge_subfolder_var.get()
        s.merge_recursive        = self._merge_recursive_var.get()
        s.merge_move_sidecars    = self._merge_sidecars_var.get()
        s.merge_source_folders   = list(self._merge_source_folders)

    # ── Merge tab ─────────────────────────────────────────────────────────────

    def _build_merge_tab(self) -> None:
        """Consolidate N source folders into one main folder, originals only."""
        tab = self._tab_merge
        self._merge_form_outer, body = _scrollable_frame(tab)

        # ── Info banner ───────────────────────────────────────────────────
        banner = tk.Frame(body, bg=_M_INFO_BG, bd=0)
        banner.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(banner, height=3, bg=_ACCENT).pack(fill=tk.X)
        tk.Label(
            banner,
            text=(
                "Merge consolidates files from multiple source folders into a single main folder.\n"
                "Only originals are moved or copied. Duplicates are not added to the main folder.\n"
                "Scan first (no photo is changed; a report.html is saved in the main folder), "
                "then click Apply Merge."
            ),
            bg=_M_INFO_BG, fg=_M_INFO_FG,
            font=("Segoe UI", 8), justify=tk.LEFT, padx=12, pady=8,
        ).pack(anchor=tk.W)

        # ── Main folder ───────────────────────────────────────────────────
        self._merge_folders_section = _section(body, "Folders")
        mf_row = ttk.Frame(self._merge_folders_section)
        mf_row.pack(fill=tk.X, pady=3)
        ttk.Label(mf_row, text="Main folder (target):", width=22, anchor=tk.W).pack(side=tk.LEFT)
        mf_ent = ttk.Entry(mf_row, textvariable=self._merge_main_var)
        mf_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._bind_paste_normalize(mf_ent, self._merge_main_var)
        ttk.Button(mf_row, text="Browse…",
                   command=lambda: self._browse(self._merge_main_var, "merge_main_folder")).pack(side=tk.RIGHT)

        # ── Source folders list ───────────────────────────────────────────
        sf_lbl_row = ttk.Frame(self._merge_folders_section)
        sf_lbl_row.pack(fill=tk.X, pady=(6, 2))
        ttk.Label(sf_lbl_row, text="Source folders:", anchor=tk.W).pack(side=tk.LEFT)
        ttk.Button(sf_lbl_row, text="Add…",
                   command=self._merge_add_source).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(sf_lbl_row, text="Remove selected", bootstyle="secondary-outline",
                   command=self._merge_remove_source).pack(side=tk.RIGHT, padx=4)

        self._merge_src_listbox = tk.Listbox(
            self._merge_folders_section, height=5,
            font=("Segoe UI", 9), selectmode=tk.SINGLE,
            relief=tk.FLAT, bd=1,
        )
        self._merge_src_listbox.pack(fill=tk.X, pady=(0, 4))
        for sf in self._merge_source_folders:
            self._merge_src_listbox.insert(tk.END, sf)
        # Inline empty-state hint shown only while the listbox is empty so
        # the user knows the next action is "Add…".
        self._merge_src_hint_lbl = tk.Label(
            self._merge_folders_section,
            text="No source folders yet. Click Add… to pick one.",
            bg=_CARD_BG, fg=_M_HINT2, font=("Segoe UI", 8, "italic"),
        )
        self._merge_refresh_src_hint()

        # ── Mode ─────────────────────────────────────────────────────────
        mode_card = ttk.LabelFrame(body, text="Merge Mode", padding=(16, 8, 16, 10))
        mode_card.pack(fill=tk.X, pady=(0, 8))
        mode_card.columnconfigure(1, weight=1)
        for row, (val, lbl, desc) in enumerate((
            ("destructive", "Move (default)",
             "Originals move to the main folder; duplicates stay in the source folders. "
             "\"Move Duplicates to Trash\" then takes those out."),
            ("nondestructive", "Copy",
             "Originals are copied to the main folder and also stay in the source folders. "
             "\"Move Duplicates to Trash\" then takes the duplicates out of there."),
        )):
            _segment_btn(mode_card, lbl, self._merge_mode_var, val,
                         self._on_setting_change, 22).grid(row=row, column=0, pady=1)
            tk.Label(mode_card, text=desc, bg=_CARD_BG, fg=_M_HINT2,
                     font=("Segoe UI", 8), wraplength=760, justify=tk.LEFT,
                     ).grid(row=row, column=1, sticky=tk.W, padx=(12, 0))

        # ── Key settings ──────────────────────────────────────────────────
        ks = ttk.LabelFrame(body, text="Settings", padding=(16, 6, 16, 8))
        ks.pack(fill=tk.X, pady=(0, 8))

        ks_r0 = ttk.Frame(ks)
        ks_r0.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(ks_r0, text="Keep subfolder structure (preserve relative paths)",
                        variable=self._merge_subfolder_var).pack(side=tk.LEFT)
        _info_btn(ks_r0, "merge_keep_subfolder").pack(side=tk.LEFT, padx=4)

        ks_r1 = ttk.Frame(ks)
        ks_r1.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(ks_r1, text="Scan source subfolders recursively",
                        variable=self._merge_recursive_var).pack(side=tk.LEFT)
        _info_btn(ks_r1, "recursive").pack(side=tk.LEFT, padx=4)

        ks_r2 = ttk.Frame(ks)
        ks_r2.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(ks_r2, text="Move sidecar files alongside primaries (.xmp / .aae)",
                        variable=self._merge_sidecars_var).pack(side=tk.LEFT)
        _info_btn(ks_r2, "date_org_move_sidecars").pack(side=tk.LEFT, padx=4)

        ks_r3 = ttk.Frame(ks)
        ks_r3.pack(fill=tk.X, pady=2)
        ttk.Label(ks_r3, text="Prefer to keep:", anchor=tk.W).pack(side=tk.LEFT)
        ttk.Radiobutton(ks_r3, text="Largest resolution",
                        variable=self.strategy_var, value="pixels").pack(side=tk.LEFT, padx=(8, 0))
        ttk.Radiobutton(ks_r3, text="Oldest file date",
                        variable=self.strategy_var, value="oldest").pack(side=tk.LEFT, padx=4)

        # ── Results info card (hidden until scan completes) ───────────────
        # Packed into the scrollable body by _merge_show_results_card().
        self._merge_results_card = tk.Frame(body, bg=_CARD_BG, bd=0, relief=tk.FLAT,
                                            highlightthickness=0)

        # ── Progress panel (fixed bottom of tab) ──────────────────────────
        self._merge_prog_frame = ttk.LabelFrame(tab, text="Progress", padding=(16, 6, 16, 8))
        self._merge_prog_frame.pack(fill=tk.X, side=tk.BOTTOM, padx=20, pady=(0, 2))

        _mphase_row = ttk.Frame(self._merge_prog_frame)
        _mphase_row.pack(anchor=tk.W, fill=tk.X)
        self._merge_pulse_dot = _anim.PulsingDot(
            _mphase_row, fg_color=_M_SUCCESS, bg_color=_CARD_BG)
        self._merge_phase_lbl_widget = ttk.Label(
            _mphase_row, textvariable=self._merge_phase_label,
            font=("Segoe UI", 9, "bold"))
        self._merge_phase_lbl_widget.pack(side=tk.LEFT, anchor=tk.W)
        # Phase transition flash — mirrors the Scan tab pattern so phase
        # changes are visible during long merge runs.
        self._merge_phase_flash = _anim.PhaseFlash(
            self._merge_phase_lbl_widget, accent_color=_ACCENT, normal_color=_M_TEXT1)
        self._merge_progress_bar = ttk.Progressbar(
            self._merge_prog_frame, mode="determinate", maximum=100)
        self._merge_progress_bar.pack(fill=tk.X, pady=(6, 3))

        # Host frame for the embedded ReportViewer (shown on "View Report")
        self._merge_viewer_host = tk.Frame(tab, bg=_BG)

        # ── Button bar (fixed very bottom) ────────────────────────────────
        self._merge_btn_bar = tk.Frame(tab, bg=_M3_SURFACE2, pady=8)
        m_btn_bar = self._merge_btn_bar
        m_btn_bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(m_btn_bar, height=1, bg=_M_DIVIDER).place(relx=0, rely=0, relwidth=1)

        # Match the Scan tab convention (#616161) — the merge tab is a
        # primary-action tab like Scan, not a secondary tab.
        _GR = "#616161"

        self._merge_idle_frame = tk.Frame(m_btn_bar, bg=_M3_SURFACE2)
        self._merge_idle_frame.pack(fill=tk.X, padx=4)

        # Button label says "Folders" because the action clears both main and
        # the source list (see _merge_reset_sources implementation).
        _mat_btn(self._merge_idle_frame, "Reset Folders",
                 self._merge_reset_sources, _GR).pack(side=tk.LEFT, padx=(4, 4))
        self._merge_revert_btn = _mat_btn(
            self._merge_idle_frame, "↩  Revert Merge", self._merge_revert, _BTN_SECONDARY)
        self._merge_revert_btn.pack(side=tk.LEFT, padx=4)

        self._merge_scan_btn = _mat_btn(
            self._merge_idle_frame, "▶  Start Merge Scan",
            self._start_merge_scan, _BTN_SUCCESS)
        self._merge_scan_btn.pack(side=tk.RIGHT, padx=(4, 8))

        self._merge_apply_btn = _mat_btn(
            self._merge_idle_frame, "✓  Apply Merge",
            self._merge_apply, _BTN_SUCCESS)
        self._merge_apply_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._merge_apply_btn)

        self._merge_trash_btn = _mat_btn(
            self._merge_idle_frame, "🗑  Move Duplicates to Trash",
            self._merge_trash, _BTN_SUCCESS)
        self._merge_trash_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._merge_trash_btn)

        self._merge_inapp_btn = _mat_btn(
            self._merge_idle_frame, "📋  View Report",
            self._merge_open_inapp_report, _BTN_PRIMARY)
        self._merge_inapp_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._merge_inapp_btn)

        self._merge_browser_btn = _mat_btn(
            self._merge_idle_frame, "🌐  HTML Report",
            self._merge_open_browser_report, _BTN_SECONDARY)
        self._merge_browser_btn.pack(side=tk.RIGHT, padx=4)
        _mat_disable(self._merge_browser_btn)

        # Active (scanning) button frame
        self._merge_active_frame = tk.Frame(m_btn_bar, bg=_M3_SURFACE2)

        self._merge_stop_btn = _mat_btn(
            self._merge_active_frame, "■  Stop",
            self._merge_stop, _BTN_ERROR)
        self._merge_stop_btn.pack(side=tk.LEFT, padx=(4, 4))

        self._merge_pause_btn = _mat_btn(
            self._merge_active_frame, "⏸  Pause",
            self._merge_pause, _M_AMBER, fg=on_colour(_M_AMBER))
        self._merge_pause_btn.pack(side=tk.LEFT, padx=4)

    # ── Merge source folder management ────────────────────────────────────────

    def _merge_refresh_src_hint(self) -> None:
        """Show the empty-state hint only while the source listbox is empty."""
        try:
            if not self._merge_source_folders:
                self._merge_src_hint_lbl.pack(anchor=tk.W, pady=(0, 4))
            else:
                self._merge_src_hint_lbl.pack_forget()
        except Exception:
            # The hint label is created during _build_merge_tab; tolerate
            # being called before that runs (e.g. early settings restore).
            pass

    def _merge_add_source(self) -> None:
        folder = filedialog.askdirectory(
            title="Add source folder",
            parent=self.root,
        )
        if not folder:
            return
        folder = str(Path(folder).resolve())
        if folder not in self._merge_source_folders:
            self._merge_source_folders.append(folder)
            self._merge_src_listbox.insert(tk.END, folder)
            self._merge_refresh_src_hint()
            self._on_setting_change()

    def _merge_remove_source(self) -> None:
        sel = self._merge_src_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        self._merge_src_listbox.delete(idx)
        if 0 <= idx < len(self._merge_source_folders):
            self._merge_source_folders.pop(idx)
        self._merge_refresh_src_hint()
        self._on_setting_change()

    def _merge_reset_sources(self) -> None:
        self._merge_source_folders.clear()
        self._merge_src_listbox.delete(0, tk.END)
        self._merge_main_var.set("")
        self._merge_refresh_src_hint()
        self._on_setting_change()

    # ── Merge scan ────────────────────────────────────────────────────────────

    def _start_merge_scan(self) -> None:
        if self._scanning or self._merging:
            messagebox.showwarning("Busy", "A scan is already running.", parent=self.root)
            return

        main_str = self._merge_main_var.get().strip()
        if not main_str:
            messagebox.showwarning("Missing folder", "Please select a main (target) folder.", parent=self.root)
            return
        if not self._merge_source_folders:
            messagebox.showwarning("Missing folders", "Please add at least one source folder.", parent=self.root)
            return

        main_folder = Path(main_str)
        source_folders = [Path(sf) for sf in self._merge_source_folders]

        for sf in source_folders:
            if not sf.exists():
                messagebox.showwarning("Folder not found", f"Source folder not found:\n{sf}", parent=self.root)
                return

        self._merge_plan = None
        self._merge_begin("Starting merge scan…", moving=False)

        settings = self.settings
        mode = self._merge_mode_var.get()
        keep_subfolder = self._merge_subfolder_var.get()
        move_sidecars = self._merge_sidecars_var.get()
        recursive = self._merge_recursive_var.get()

        def _worker():
            try:
                self._merge_scan_worker(
                    main_folder=main_folder,
                    source_folders=source_folders,
                    settings=settings,
                    mode=mode,
                    keep_subfolder=keep_subfolder,
                    move_sidecars=move_sidecars,
                    recursive=recursive,
                )
            except Exception as exc:
                import traceback
                tb = traceback.format_exc()
                self.root.after(0, lambda m=str(exc), t=tb: self._on_merge_error(m, t))

        threading.Thread(target=_worker, daemon=True).start()

    def _merge_scan_worker(
        self, main_folder: Path, source_folders: list,
        settings, mode: str, keep_subfolder: bool, move_sidecars: bool,
        recursive: bool = True,
    ) -> None:
        """Background worker: hashes files and builds the merge plan."""
        from merger import (
            build_merge_plan, groups_as_merged, left_in_sources, only_new_files, scan_folders)
        from scanner import find_groups

        def _progress(msg: str, done: int, total: int, phase: str = "") -> None:
            if self._merge_stop_flag[0]:
                return
            self._merge_pending_progress = (msg, done, total)
            if self._merge_progress_tick_after_id is None:
                self.root.after(0, self._merge_progress_tick)

        def _prog_cb(msg, done, total, phase=""):
            _progress(msg, done, total, phase)

        # ── Discovery: collect all folders ────────────────────────────────
        self.root.after(0, lambda: (
            self._merge_phase_label.set("Discovery: scanning folders…"),
            self._merge_phase_flash.trigger(),
        ))

        library_cache: dict = {}
        all_records, problems = scan_folders(
            main_folder, source_folders, settings, recursive=recursive,
            library_cache=library_cache,
            progress_cb=lambda n, i, t, phase="Hashing": _prog_cb(n, i, t, phase),
            stop_flag=self._merge_stop_flag,
            on_folder=lambda folder: _progress(f"Scanning {folder.name}…", 0, 1),
        )

        if self._merge_stop_flag[0]:
            self.root.after(0, self._on_merge_scan_stopped)
            return

        left = left_in_sources(
            main_folder, source_folders, all_records, settings, recursive)
        all_records = only_new_files(all_records, main_folder)
        _progress("Detecting duplicates…", 0, 1)
        self.root.after(0, lambda: (
            self._merge_phase_label.set("Comparing files…"),
            self._merge_phase_flash.trigger(),
        ))

        groups, _ = find_groups(
            all_records, settings,
            progress_cb=lambda m, d, t, p="Comparing": _prog_cb(m, d, t, p),
            stop_flag=self._merge_stop_flag,
        )

        # Honour "Not a duplicate" decisions here too: a pair the user has
        # already separated must not be quietly merged away instead.
        groups = self._apply_remembered_nonduplicates(groups, settings)

        if self._merge_stop_flag[0]:
            self.root.after(0, self._on_merge_scan_stopped)
            return

        self.root.after(0, lambda: (
            self._merge_phase_label.set("Building merge plan…"),
            self._merge_phase_flash.trigger(),
        ))

        plan = build_merge_plan(
            records=all_records,
            groups=groups,
            main_folder=main_folder,
            source_folders=source_folders,
            mode=mode,
            keep_subfolder=keep_subfolder,
            keep_strategy=settings.keep_strategy,
        )

        self.root.after(0, lambda: self._on_merge_scan_done(
            plan, all_records, groups_as_merged(plan, groups), library_cache, problems, left))

    def _merge_progress_tick(self) -> None:
        self._merge_progress_tick_after_id = None
        if self._merge_pending_progress is None:
            return
        msg, done, total = self._merge_pending_progress
        self._merge_pending_progress = None
        self._merge_phase_label.set(msg)
        if total > 0:
            self._merge_progress_bar.stop()
            self._merge_progress_bar["mode"] = "determinate"
            self._merge_progress_bar["value"] = min(100, done / total * 100)
        if self._merging:
            self._merge_progress_tick_after_id = self.root.after(50, self._merge_progress_tick)

    def _on_merge_scan_done(self, plan, all_records, groups, library_cache,
                            problems=(), left: "dict | None" = None) -> None:
        """Called on main thread when the merge scan worker finishes."""
        # The short status only: the results card above has the numbers.
        self._merge_end("Scan complete.")
        self._merge_plan = plan
        self._merge_moves = MovedFiles()
        self._merge_selection_cache = None
        self._merge_applied = False
        self._merge_left = left or {}
        self._merge_library_cache = library_cache
        self._merge_groups = groups
        self._merge_all_records = all_records

        # Populate and show the results info card
        self._merge_show_results_card(plan, all_records, groups)

        # Enable action buttons — only when there's actually something to do.
        # A scan that finds no files to move and no duplicate groups means the
        # sources are already a subset of main; surface that explicitly rather
        # than letting the user click Apply on an empty plan.
        if plan.n_to_main == 0 and plan.n_groups == 0:
            self._merge_phase_label.set(
                "Nothing to merge: no readable photo in the source folders is missing in "
                "the main folder. Videos are not merged."
                + self._left_text(" Left in the source folders: ")
            )
        else:
            _mat_enable(self._merge_apply_btn)
            _mat_enable(self._merge_browser_btn)
            _mat_enable(self._merge_inapp_btn)
            # Dynamic Apply label so the user knows whether this click moves
            # or copies (driven by the selected mode).
            verb = "move" if plan.mode == "destructive" else "copy"
            try:
                self._merge_apply_btn.configure(text=f"✓  Apply Merge ({verb})")
            except Exception:
                pass

        # Generate HTML report in background so HTML Report is ready quickly
        def _gen_report():
            try:
                rpt = generate_report(
                    groups,
                    plan.main_folder,
                    plan.main_folder,
                    len(all_records),
                    self.settings,
                )
                self._merge_report_path = rpt
            except Exception:
                self._merge_report_path = None
        threading.Thread(target=_gen_report, daemon=True).start()

        # Refresh Library tab
        if hasattr(self, "_library_ctrl"):
            try:
                self._library_ctrl.reload()
            except Exception:
                pass
        self._show_merge_problems(
            "Not everything could be read",
            "The merge plan leaves these out. Nothing was changed:", problems)

    def _show_merge_problems(self, title: str, intro: str, problems) -> None:
        """Name what a merge step could not do; the status line only counts it."""
        if not problems or self._closing:
            return
        shown = [f"•  {p}" for p in problems[:_MAX_LISTED_PROBLEMS]]
        if len(problems) > len(shown):
            shown.append(f"…and {len(problems) - len(shown):,} more")
        error_handler.show_warning(self.root, title, intro + "\n\n" + "\n".join(shown))

    # ── the parts all merge steps share ───────────────────────────────────────

    def _merge_begin(self, status: str, moving: bool) -> None:
        """Show that a merge step runs.  *moving*: it moves files, so Pause
        works and closing the window has to wait for the current file."""
        self._merging, self._merge_moving = True, moving
        self._merge_stop_flag[0] = self._merge_pause_flag[0] = False
        self._merge_drive_disconnect_paths.clear()
        _mat_disable(self._merge_apply_btn)
        _mat_disable(self._merge_trash_btn)
        self._merge_pause_btn.configure(text="⏸  Pause")
        (_mat_enable if moving else _mat_disable)(self._merge_pause_btn)
        self._merge_idle_frame.pack_forget()
        self._merge_active_frame.pack(fill=tk.X, padx=4)
        self._merge_phase_label.set(status)
        self._merge_phase_flash.trigger()
        self._merge_progress_bar["mode"] = "indeterminate"
        self._merge_progress_bar.start(12)
        self._merge_pulse_dot.show(side=tk.LEFT, padx=(0, 6))
        _set_sleep_prevention(True)
        self._refresh_settings_tab()

    def _merge_end(self, status: str, percent: float = 100) -> None:
        """Back to the buttons, with *status* as the result."""
        _set_sleep_prevention(False)
        self._merging = self._merge_moving = False
        self._merge_pending_progress = None     # or it would replace the status
        if self._merge_progress_tick_after_id is not None:
            try:
                self.root.after_cancel(self._merge_progress_tick_after_id)
            except Exception:
                pass
            self._merge_progress_tick_after_id = None
        self._merge_progress_bar.stop()
        self._merge_progress_bar["mode"] = "determinate"
        self._merge_progress_bar["value"] = percent
        self._merge_pulse_dot.hide()
        self._merge_active_frame.pack_forget()
        self._merge_idle_frame.pack(fill=tk.X, padx=4)
        self._merge_phase_label.set(status)
        self._refresh_settings_tab()

    def _on_merge_scan_stopped(self) -> None:
        self._merge_end("Merge scan stopped. Nothing was changed.", 0)

    def _merge_duplicates_left(self) -> "tuple[list[Path], int]":
        """What "Move Duplicates to Trash" would take, and how many others stay
        because the user has unticked them in the report."""
        if not self._merge_plan:
            return [], 0
        went = self._merge_moves.everything()
        left = [src for src, _folder in self._merge_plan.duplicates() if src not in went]
        no = rejected_files(self._merge_groups, self._merge_selection_cache)
        todo = [src for src in left if src not in no]
        return todo, len(left) - len(todo)

    def _refresh_merge_trash_btn(self) -> None:
        ready = self._merge_applied and self._merge_duplicates_left()[0]
        (_mat_enable if ready else _mat_disable)(self._merge_trash_btn)

    def _left_text(self, before: str = "") -> str:
        """Such as "12 videos, 3 RAW photos": what the merge does not touch."""
        parts = [count_of(len(files), kind) for kind, files in self._merge_left.items()]
        return f"{before}{', '.join(parts)}." if parts else ""

    def _on_merge_error(self, msg: str, tb: str = "",
                        status: str = "Merge scan failed.") -> None:
        self._merge_end(status, 0)
        user_msg, detail = error_handler.format_scan_error(Exception(msg), tb)
        error_handler.show_error(self.root, "Merge Failed", user_msg, detail=detail)

    # ── Merge apply ───────────────────────────────────────────────────────────

    def _merge_apply(self) -> None:
        if self._merge_plan is None:
            return
        # Re-entry guard: if another scan/merge is already running (e.g. a
        # double-click slipped through the button disable during a modal),
        # refuse to start a second worker that would race on shared state.
        if self._scanning or self._merging:
            return
        plan = self._merge_plan
        n = plan.n_to_main
        verb = "move" if plan.mode == "destructive" else "copy"
        mode_label = "Move" if plan.mode == "destructive" else "Copy (originals stay)"
        # Human-readable size delta (matches the results card formatting).
        space_b = getattr(plan, "space_delta", 0) or 0
        space_mb = space_b / (1024 * 1024)
        if space_mb >= 1024:
            size_str = f"{space_mb / 1024:.1f} GB"
        elif space_mb >= 1:
            size_str = f"{space_mb:.1f} MB"
        else:
            size_str = f"{space_b / 1024:.0f} KB"
        # Originals-strategy label (matches Scan tab wording).
        strat = getattr(self.settings, "keep_strategy", "pixels")
        strat_label = "Largest resolution" if strat == "pixels" else "Oldest file date"
        confirm = messagebox.askyesno(
            "Apply Merge",
            f"This will {verb} {count_of(n, 'file')} to:\n"
            f"  {plan.main_folder}\n\n"
            f"Mode: {mode_label}\n"
            f"Total size: {size_str}\n"
            f"Prefer to keep: {strat_label}\n"
            f"Duplicate groups detected: {plan.n_groups}\n"
            f"Name collisions (will be renamed): {plan.n_suffix_renames}\n\n"
            "Proceed?",
            parent=self.root,
        )
        if not confirm:
            return

        from merger import MergeExecutor
        from library import Library, get_library_dir

        try:
            lib = Library.load(get_library_dir())
        except Exception:
            lib = None

        self._merge_applied = False
        self._revert_failed = set()
        self._merge_begin("Applying merge…", moving=True)
        move_sidecars = self._merge_sidecars_var.get()

        def _worker():
            try:
                executor = MergeExecutor(
                    plan=plan, library=lib,
                    dry_run=False,
                    stop_flag=self._merge_stop_flag,
                    pause_flag=self._merge_pause_flag,
                    drive_disconnect_paths=self._merge_drive_disconnect_paths,
                    progress_cb=lambda m, d, t: self._on_merge_progress(m, d, t),
                    move_sidecars=move_sidecars,
                )
                result = executor.apply()
                self.root.after(0, lambda r=result: self._on_merge_apply_done(r))
            except Exception as exc:
                import traceback
                tb = traceback.format_exc()
                self.root.after(0, lambda m=str(exc), t=tb: self._on_merge_error(
                    m, t, "Merge did not finish."))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_merge_progress(self, msg: str, done: int, total: int) -> None:
        self._merge_pending_progress = (msg, done, total)
        if self._merge_progress_tick_after_id is None:
            self.root.after(0, self._merge_progress_tick)
        # Drive-disconnect modal trigger.  The executor appends to
        # _merge_drive_disconnect_paths from its worker thread; surface the
        # modal on the main thread the next time progress reports in.
        if self._merge_drive_disconnect_paths and not self._merge_drive_modal_open:
            self.root.after(0, self._show_merge_drive_disconnect_modal)

    def _show_merge_drive_disconnect_modal(self) -> None:
        """Modal shown when the executor reports a vanished drive.

        The merge worker auto-pauses and polls for the drive to come back —
        all this dialog does is inform the user and offer a Cancel path.
        On Cancel the merge stop flag is raised.  On OK the dialog closes
        and the worker resumes naturally as soon as the drive returns.
        """
        if self._merge_drive_modal_open or not self._merge_drive_disconnect_paths:
            return
        self._merge_drive_modal_open = True
        try:
            bad_path = str(self._merge_drive_disconnect_paths[0])
            cont = messagebox.askokcancel(
                "Drive Disconnected",
                f"Drive at:\n  {bad_path}\nis no longer available.\n\n"
                "Reconnect the drive and the merge will resume automatically.\n\n"
                "Click Cancel to stop the merge instead.",
                parent=self.root,
            )
            if not cont:
                self._merge_stop_flag[0] = True
        finally:
            self._merge_drive_modal_open = False

    def _on_merge_apply_done(self, result: dict) -> None:
        n, total = result["completed"], result["total"]
        errs = result["errors"]
        moved = self._merge_plan.mode == "destructive"
        word = "moved" if moved else "copied"
        problems = f"  ({count_of(len(errs), 'problem')})" if errs else ""
        self._merge_applied = True
        # The review and the report look for the photos where they are now.
        self._merge_follow([(src, src, dest) for src, dest in result["moved"]])
        self._merge_report_path = None
        if result["stopped"]:
            self._merge_end(f"Stopped: {n:,} of {count_of(total, 'file')} {word}. "
                            f"Start Merge Scan again for the rest.{problems}",
                            n / max(total, 1) * 100)
            self._merge_card_says("Merge stopped. Start Merge Scan again for the rest.")
        else:
            self._merge_card_says("Merge applied.")
            self._merge_end(f"Apply complete: {count_of(n, 'file')} {word}.{problems}"
                            + (self._left_text("  Left in the source folders: ") if moved else ""))
        self._refresh_merge_trash_btn()

        if hasattr(self, "_library_ctrl"):
            try:
                self._library_ctrl.reload()
            except Exception:
                pass
        self._show_merge_problems(
            "Merge finished with problems", "This did not work, the files are where they were:", errs)
        if moved and not result["stopped"]:
            self._show_merge_problems(
                "Files left in the source folders",
                f"The merge does not touch these, so do not delete the folders yet. "
                f"{self._left_text()}",
                [str(p) for files in self._merge_left.values() for p in files])

    def _merge_follow(self, went: "list[tuple[Path, Path, Path]]") -> None:
        """Files of the groups have another place now, see follow_restored()."""
        follow_restored(self._merge_groups, [], list(went))
        if self._merge_selection_cache:
            self._merge_selection_cache = renamed_choices(
                self._merge_selection_cache, {str(was): str(now) for _old, was, now in went})

    # ── Merge trash ───────────────────────────────────────────────────────────

    def _merge_trash(self) -> None:
        if self._merge_plan is None:
            return
        if self._scanning or self._merging:
            return
        plan = self._merge_plan
        todo, stay = self._merge_duplicates_left()
        if plan.mode == "destructive":
            mode_desc = "duplicates left in source folders"
            where = "next to each source file"
        else:
            mode_desc = "duplicates in the source folders"
            where = "inside each source folder"
        confirm = messagebox.askyesno(
            "Move Duplicates to Trash",
            f"This will move {count_of(len(todo), 'file')} — {mode_desc} — to a 'trash'\n"
            f"folder {where}.\n\n"
            + (f"{count_of(stay, 'file')} that you kept in the report "
               f"{'stays' if stay == 1 else 'stay'} in the source folders.\n\n" if stay else "")
            + "Proceed?",
            parent=self.root,
        )
        if not confirm:
            return

        from merger import MergeExecutor
        from library import Library, get_library_dir
        try:
            lib = Library.load(get_library_dir())
        except Exception:
            lib = None

        self._merge_begin("Moving duplicates to trash…", moving=True)
        moves, went = self._merge_moves, []

        def _worker():
            try:
                executor = MergeExecutor(
                    plan=plan, library=lib,
                    dry_run=False,
                    stop_flag=self._merge_stop_flag,
                    pause_flag=self._merge_pause_flag,
                    drive_disconnect_paths=self._merge_drive_disconnect_paths,
                    progress_cb=self._on_merge_progress,
                )
                try:
                    result = executor.trash_duplicates(only=todo, moved_out=went)
                finally:
                    moves.add(went, plan.main_folder)
                self.root.after(0, lambda r=result: self._on_merge_trash_done(r))
            except Exception as exc:
                import traceback
                tb = traceback.format_exc()
                self.root.after(0, lambda m=str(exc), t=tb: self._on_merge_error(
                    m, t, "Moving duplicates to trash did not finish."))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_merge_trash_done(self, result: dict) -> None:
        n, total = result["trashed"], result["total"]
        errs = result["errors"]
        problems = f"  ({count_of(len(errs), 'problem')})" if errs else ""
        if result["stopped"]:
            self._merge_end(f"Stopped: {n:,} of {count_of(total, 'duplicate')} moved to trash.{problems}",
                            n / max(total, 1) * 100)
        else:
            stay = self._merge_duplicates_left()[1]
            self._merge_end(
                f"Trash complete: {count_of(n, 'file')} moved to trash.{problems}"
                + (f" Left in the source folders: {count_of(stay, 'file')} that you kept "
                   "in the report." if stay else ""))
        self._refresh_merge_trash_btn()
        self._show_merge_problems(
            "Not everything was moved to trash", "This did not work, the files are where they were:", errs)

    # ── Merge revert ──────────────────────────────────────────────────────────

    def _merge_revert(self) -> None:
        """Bring back what the last merge into this main folder moved.

        From the undo list in that folder, so it also works after a restart.
        """
        if self._scanning or self._merging:
            return
        folder = (str(self._merge_plan.main_folder) if self._merge_plan and self._merge_plan.applied
                  else self._normalize_folder_path(self._merge_main_var.get().strip()))
        if not folder:
            messagebox.showinfo("Revert Merge", "Choose the main folder of the merge first.",
                                parent=self.root)
            return
        main = Path(folder)
        if self._folder_is_busy(main):
            return
        try:
            left = merge_moves(main, self._revert_failed)
            log, places, copied = left.log, left.places, left.copied
            others = self._replaced_note(replaced_since(log, places)) if places else ""
        except OSError as exc:
            error_handler.show_error(self.root, "Revert Failed", str(exc))
            return
        copies = (f"\n\n{count_of(copied, 'copied file')} will stay in the main folder. "
                  "The originals were never moved." if copied else "")
        moved_on = self._moved_on_note(left.elsewhere)
        if not places:
            messagebox.showinfo(
                "Nothing to Revert",
                (f"The files of {'an earlier' if left.earlier else 'the last'} merge are not "
                 f"where it has put them:\n{main}"
                 if left.elsewhere else
                 f"No files that a merge has moved were found for:\n{main}") + moved_on + copies,
                parent=self.root)
            return
        if not messagebox.askyesno(
            "Revert Merge",
            f"Move {count_of(len(places), 'file')} of "
            f"{'an earlier' if left.earlier else 'the last'} merge back to where "
            f"they came from?{others}{moved_on}\n\nMain folder:\n{main}{copies}",
            parent=self.root,
        ):
            return

        buttons = [b for b in self._merge_idle_frame.winfo_children() if hasattr(b, "_mat_bg")]
        enabled = [b for b in buttons if str(b["state"]) != "disabled"]
        for b in buttons:
            _mat_disable(b)
        self._merging = self._merge_moving = True
        self._merge_phase_label.set("Reverting the merge…")
        self._refresh_settings_tab()
        restored: list = []

        def _do() -> None:
            reverted = errors = 0
            problem = ""
            try:
                reverted, errors = revert_operations(
                    log, paths=places, restored_out=restored,
                    progress_cb=lambda done, total: self._on_merge_progress(
                        "Reverting the merge…", done, total))
            except Exception as exc:
                problem = str(exc)
            older: "list[Path]" = []
            try:
                self._note_revert(places, restored)
                then = merge_moves(main, self._revert_failed)
                if any(p not in self._revert_failed and p.exists() for p in then.places):
                    older = then.places
            except OSError:
                pass                    # the next click says why
            self.root.after(0, lambda: self._on_merge_reverted(
                reverted, errors, problem, enabled, restored, len(older)))

        threading.Thread(target=_do, daemon=True).start()

    def _on_merge_reverted(self, reverted: int, errors: int, problem: str,
                           enabled: list, restored: list = (), older: int = 0) -> None:
        for b in enabled:
            _mat_enable(b)
        msg = self._reverted_text(reverted, errors, 0)
        if older:
            msg += (f" Click Revert Merge again for the {count_of(older, 'file')} "
                    "of the merge before.")
        self._merge_moves.came_back(restored)
        self._merge_follow(restored)
        self._merge_report_path = None if reverted else self._merge_report_path
        if reverted:
            # The plan describes files that are somewhere else now.
            self._merge_plan = None
            self._merge_card_says("Merge reverted. Start Merge Scan again before the next merge.")
            _mat_disable(self._merge_apply_btn)
            _mat_disable(self._merge_trash_btn)
            msg += " Start a new Merge Scan before you merge again."
            if hasattr(self, "_library_ctrl"):
                self._library_ctrl.reload()
        self._merge_end(msg)
        if self._closing:
            return
        if problem:
            error_handler.show_error(self.root, "Revert Failed", problem)
        elif errors:
            error_handler.show_warning(
                self.root, "Not Everything Was Moved Back",
                f"{msg}\n\n{count_of(errors, 'file')} could not be moved back: not found in "
                "the main folder any more, or in use by another program.")

    # ── Merge results card ────────────────────────────────────────────────────

    def _merge_card_says(self, text: str) -> None:
        """The headline of the results card, once its plan is not next any more."""
        title = self._merge_card_title
        if title is not None and title.winfo_exists():
            title.configure(text=text)

    def _merge_show_results_card(self, plan, all_records, groups) -> None:
        """Populate and show the merge results info card (mirrors _update_results_tab_ui)."""
        card = self._merge_results_card

        # Rebuild card contents
        for w in card.winfo_children():
            w.destroy()

        mode = plan.mode
        n_to_main    = plan.n_to_main
        n_groups     = plan.n_groups
        n_renames    = plan.n_suffix_renames
        space_b      = plan.space_delta
        total_files  = len(all_records)
        action_word  = "move" if mode == "destructive" else "copy"

        # Colour bar: green if there are groups, accent otherwise
        bar_col = _M_SUCCESS if n_groups > 0 else _ACCENT
        tk.Frame(card, height=4, bg=bar_col).pack(fill=tk.X)

        # Header
        hdr = tk.Frame(card, bg=_CARD_BG)
        hdr.pack(fill=tk.X, padx=16, pady=(12, 4))
        title = ("Scan complete. Review the plan, then click Apply Merge." if n_to_main else
                 "Scan complete. There is nothing to merge.")
        self._merge_card_title = tk.Label(
            hdr, text=title, font=("Segoe UI", 12, "bold"), bg=_CARD_BG, fg=bar_col)
        self._merge_card_title.pack(side=tk.LEFT)

        # Main folder path
        tk.Label(card,
                 text=f"Target: {plan.main_folder}",
                 font=("Segoe UI", 9), bg=_CARD_BG, fg=_M_TEXT2,
                 anchor=tk.W, wraplength=900).pack(fill=tk.X, padx=16, pady=(0, 8))

        tk.Frame(card, height=1, bg=_M_DIVIDER).pack(fill=tk.X, padx=16, pady=(0, 10))

        # Stat cells
        stats_row = tk.Frame(card, bg=_CARD_BG)
        stats_row.pack(fill=tk.X, padx=16, pady=(0, 10))

        def _stat_cell(parent, value, label, fg=_M_TEXT1, tint=None):
            cell_bg = tint if tint else _CARD_BG
            cell = tk.Frame(parent, bg=cell_bg, padx=8 if tint else 0, pady=4 if tint else 0)
            cell.pack(side=tk.LEFT, padx=(0, 16))
            vstr = f"{value:,}" if isinstance(value, int) else str(value)
            tk.Label(cell, text=vstr, font=("Segoe UI", 20, "bold"),
                     bg=cell_bg, fg=fg).pack(anchor=tk.W)
            tk.Label(cell, text=label, font=("Segoe UI", 8),
                     bg=cell_bg, fg=_M_TEXT2).pack(anchor=tk.W)

        _stat_cell(stats_row, total_files, "files scanned")
        _to_main_lbl = f"files to {action_word} to main"
        _stat_cell(stats_row, n_to_main, _to_main_lbl,
                   _ACCENT if n_to_main > 0 else _M_TEXT1,
                   tint=_ACCENT_TINT if n_to_main > 0 else None)
        _stat_cell(stats_row, n_renames, "suffix renames",
                   _M_WARNING if n_renames > 0 else _M_TEXT1,
                   tint=_M_WARNING_TINT if n_renames > 0 else None)
        _stat_cell(stats_row, n_groups, "dup groups",
                   _M_ERROR if n_groups > 0 else _M_TEXT1,
                   tint=_M_ERROR_TINT if n_groups > 0 else None)

        # Space delta
        space_mb = space_b / (1024 * 1024) if space_b else 0.0
        if space_mb >= 1024:
            space_lbl = f"+{space_mb / 1024:.1f} GB"
        elif space_mb >= 1:
            space_lbl = f"+{space_mb:.1f} MB"
        elif space_b > 0:
            space_lbl = f"+{space_b // 1024} KB"
        else:
            space_lbl = "–"
        _stat_cell(stats_row, space_lbl, "space added to main",
                   _ACCENT if space_b > 0 else _M_TEXT1,
                   tint=_ACCENT_TINT if space_b > 0 else None)

        # Per-source-folder breakdown for Copy mode (spec calls for
        # per-folder report layout in Mode B; the full grid lives in Review
        # In-App, this is a counts-only preview inside the results card).
        if mode == "nondestructive" and getattr(plan, "source_trash", None):
            per_src = tk.Frame(card, bg=_CARD_BG)
            per_src.pack(fill=tk.X, padx=16, pady=(0, 8))
            tk.Label(per_src, text="Duplicates in each source folder:",
                     font=("Segoe UI", 9, "bold"), bg=_CARD_BG, fg=_M_TEXT2,
                     anchor=tk.W).pack(fill=tk.X)
            for sf_str, trash_paths in plan.source_trash.items():
                row = tk.Frame(per_src, bg=_CARD_BG)
                row.pack(fill=tk.X, pady=(2, 0))
                # Show just the folder leaf name + full count.
                leaf = Path(sf_str).name or sf_str
                tk.Label(row, text=f"  • {leaf}",
                         font=("Segoe UI", 9), bg=_CARD_BG, fg=_M_TEXT2,
                         anchor=tk.W).pack(side=tk.LEFT)
                tk.Label(row, text=count_of(len(trash_paths), "duplicate"),
                         font=("Segoe UI", 9), bg=_CARD_BG,
                         fg=(_M_ERROR if trash_paths else _M_HINT5),
                         anchor=tk.E).pack(side=tk.RIGHT, padx=(0, 4))

        if self._merge_left:
            tk.Label(card, text=self._left_text("Left in the source folders: "),
                     font=("Segoe UI", 9), bg=_CARD_BG, fg=_M_TEXT2, justify=tk.LEFT,
                     anchor=tk.W).pack(fill=tk.X, padx=16, pady=(0, 8))

        # Mode label
        mode_desc = "Move" if mode == "destructive" else "Copy (originals stay)"
        tk.Label(card,
                 text=f"Mode: {mode_desc}",
                 font=("Segoe UI", 8), bg=_CARD_BG,
                 fg=_M_HINT5, anchor=tk.W).pack(fill=tk.X, padx=16, pady=(0, 14))

        card.pack(fill=tk.X, pady=(6, 8))
        try:
            _anim.SlideDownReveal(card, duration_ms=350).play()
        except Exception:
            pass
        # Below the form, so out of sight in most windows.
        self.root.after(450, lambda: card.winfo_exists() and _scroll_to(card))

    # ── Merge report actions ──────────────────────────────────────────────────

    def _merge_open_browser_report(self) -> None:
        """Open the HTML merge report in the system browser."""
        if not self._merge_groups and not self._merge_plan:
            messagebox.showinfo("No Results", "No merge scan results yet.", parent=self.root)
            return

        # If report was pre-generated on scan-done, open it directly
        if self._merge_report_path and self._merge_report_path.exists():
            webbrowser.open(self._merge_report_path.as_uri())
            return

        # Generate on demand
        if not self._merge_plan:
            return
        try:
            rpt = generate_report(
                self._merge_groups,
                self._merge_plan.main_folder,
                self._merge_plan.main_folder,
                len(self._merge_all_records),
                self.settings,
            )
            self._merge_report_path = rpt
            webbrowser.open(rpt.as_uri())
        except Exception as exc:
            messagebox.showerror("Report Error",
                                 f"Could not generate HTML report:\n{exc}",
                                 parent=self.root)

    def _merge_open_inapp_report(self) -> None:
        """Open the embedded merge report viewer inside the Merge tab."""
        if not self._merge_groups and not self._merge_plan:
            messagebox.showinfo("No Results", "No merge scan results yet.", parent=self.root)
            return

        # Build folder_groups dict for Mode B per-folder pagination
        mode = self._merge_plan.mode if self._merge_plan else "destructive"
        pagination_mode = "groups"
        folder_groups = None

        if mode == "nondestructive" and self._merge_plan:
            # Map each source folder to its groups
            from merger import _is_in_folder
            source_folders = self._merge_plan.source_folders
            fg: dict = {}
            for sf in source_folders:
                sf_grps = []
                for grp in self._merge_groups:
                    all_paths = [r.path for r in (grp.originals or [])] + \
                                [r.path for r in (grp.previews or [])]
                    if any(_is_in_folder(p, sf) for p in all_paths):
                        sf_grps.append(grp)
                if sf_grps:
                    fg[str(sf)] = sf_grps
            if fg:
                pagination_mode = "per_folder"
                folder_groups = fg

        # Only what the plan calls a duplicate can go from here, to the same
        # place as with "Move Duplicates to Trash".
        plan, moves = self._merge_plan, self._merge_moves
        extra = {src for src, _folder in plan.duplicates()} if plan else set()

        def _trash(paths: list, went: list) -> "tuple[int, list]":
            from merger import MergeExecutor
            result = MergeExecutor(plan, None, wait_for_drives=False).trash_duplicates(
                only=paths, moved_out=went)
            return result["trashed"], result["errors"]

        # Show the merge form and switch tab
        if not self._merge_viewer_host.winfo_ismapped():
            self._merge_form_outer.pack_forget()
            self._merge_viewer_host.pack(fill=tk.BOTH, expand=True)

        # Clear any previous viewer
        for w in self._merge_viewer_host.winfo_children():
            w.destroy()

        self._nb.select(self._tab_merge)

        def _on_close():
            self._keep_review_choices()
            self._merge_viewer_host.pack_forget()
            for w in self._merge_viewer_host.winfo_children():
                w.destroy()
            self._merge_form_outer.pack(fill=tk.BOTH, expand=True)
            if not self._merging:
                self._refresh_merge_trash_btn()
            # The review screen's Keep… menu can remember/forget "not a
            # duplicate" pairs; keep the Settings tab's count in sync.
            self._refresh_forget_nondup_btn()

        viewer = ReportViewer(
            self._merge_viewer_host,
            self._merge_groups,
            settings=self.settings,
            on_close_cb=_on_close,
            pagination_mode=pagination_mode,
            folder_groups=folder_groups,
            selection_cache=self._merge_selection_cache,
            protected=lambda path: path not in extra,
            out_folder=str(plan.main_folder) if plan else None,
            moves=moves,
            trash_cb=_trash,
            threshold_cb=self.thresh_var.set,
            trash_text="Trash folder: \"trash\" " + (
                "next to each duplicate" if mode == "destructive" else "in each source folder")
            + ", or \"trash_1\" where you have your own",
        )
        viewer.pack(fill=tk.BOTH, expand=True)

    # ── Merge stop/pause ──────────────────────────────────────────────────────

    def _merge_stop(self) -> None:
        self._merge_stop_flag[0] = True
        self._merge_phase_label.set("Stopping…")
        _mat_disable(self._merge_pause_btn)

    def _merge_pause(self) -> None:
        if self._merge_pause_flag[0]:
            self._merge_pause_flag[0] = False
            self._merge_pause_btn.configure(text="⏸  Pause", command=self._merge_pause)
            self._merge_phase_label.set(
                "Waiting for the drive to be connected again…"
                if self._merge_drive_disconnect_paths else "Resuming…")
        else:
            self._merge_pause_flag[0] = True
            self._merge_pause_btn.configure(text="▶  Resume", command=self._merge_pause)
            self._merge_phase_label.set("Paused. Click Resume to go on.")

    def _build_library_tab(self) -> None:
        """Populate the Library tab using the library_tab module."""
        build_library_tab(self._tab_library, self)

    def _build_about_tab(self) -> None:
        """Populate the About tab using the about_tab module."""
        build_about_tab(self._tab_about, self)

    def _reset_defaults(self) -> None:
        d = DEFAULTS
        self.thresh_var.set(d.threshold)
        self.ratio_var.set(d.preview_ratio)
        self.series_tol_var.set(d.series_tolerance_pct)
        self.series_thresh_var.set(d.series_threshold_factor)
        self.ar_tol_var.set(d.ar_tolerance_pct)
        self.dark_var.set(d.dark_protection)
        self.dark_strength_var.set(_dark_params_to_strength(d.dark_threshold, d.dark_tighten_factor))
        self.dual_hash_var.set(d.use_dual_hash)
        self.hist_var.set(d.use_histogram)
        self.hist_sim_var.set(d.hist_min_similarity)
        self.brightness_diff_var.set(d.brightness_max_diff)
        self.ambig_var.set(d.ambiguous_detection)
        self.ambig_factor_var.set(d.ambiguous_threshold_factor)
        self.disable_series_var.set(d.disable_series_detection)
        self.rawpy_var.set(d.use_rawpy)
        self.strategy_var.set(d.keep_strategy)
        self.all_formats_var.set(d.keep_all_formats)
        self.prefer_meta_var.set(d.prefer_rich_metadata)
        self.meta_csv_var.set(d.collect_metadata and d.export_csv)
        self.ext_report_var.set(d.extended_report)
        _ds_default = "exif" if d.sort_by_exif_date else ("filename" if d.sort_by_filename_date else "mtime")
        self.date_sort_var.set(_ds_default)
        self.mindim_var.set(d.min_dimension)
        self.recursive_var.set(d.recursive)
        self.skip_names_var.set(d.skip_names)
        self.dry_var.set(d.dry_run)
        self._custom_dry_var.set(d.dry_run)     # the one that is saved
        self.os_trash_var.set(getattr(d, "use_os_trash", False))
        self.remember_nondup_var.set(
            getattr(d, "apply_remembered_nonduplicates", True))
        self.exact_prepass_var.set(getattr(d, "exact_duplicate_prepass", True))
        import os as _os
        self.scan_threads_var.set(str(max(1, _os.cpu_count() or 1)))
        new_fmt = d.date_folder_format
        idx, sep = self._guess_order_sep(new_fmt)
        self._date_sep_var.set(sep)
        self._refresh_date_order_choices(sep, idx)
        self.date_fmt_var.set(new_fmt)
        # Organize-by-Date tab — keep current source/output paths, reset only the toggles
        self.date_org_in_place_var.set(d.date_org_in_place)
        self.date_org_op_var.set(d.date_org_op)
        self.date_org_use_exif_var.set(d.date_org_use_exif)
        self.date_org_use_filename_var.set(d.date_org_use_filename)
        self.date_org_use_mtime_var.set(d.date_org_use_mtime)
        self.date_org_unknown_var.set(d.date_org_unknown_folder)
        self.date_org_conflict_var.set(d.date_org_conflict)
        self.date_org_recursive_var.set(d.date_org_recursive)
        self.date_org_include_raw_var.set(d.date_org_include_raw)
        self.date_org_sidecars_var.set(d.date_org_move_sidecars)
        self.date_org_dry_var.set(d.date_org_dry_run)
        self.include_videos_var.set(d.include_videos)
        self.video_use_thumb_var.set(d.video_use_thumb)
        self.video_match_content_var.set(getattr(d, "video_match_content", True))
        self.video_match_format_var.set(getattr(d, "video_match_format", True))
        self.video_match_size_var.set(getattr(d, "video_match_size", True))
        self._schedule_settings_save()

    def _open_calibration(self) -> None:
        self._collect_settings()
        from calibration_window import CalibrationWindow

        def _apply(threshold: int, preview_ratio: float) -> None:
            self.thresh_var.set(threshold)
            self.ratio_var.set(preview_ratio)
            self._on_setting_change()

        def _folder_saved(folder: str) -> None:
            self.settings.calib_folder = folder
            self._schedule_settings_save()

        def _calib_applied(threshold: int, preview_ratio: float) -> None:
            self.settings.calibrated_threshold = threshold
            self.settings.calibrated_preview_ratio = preview_ratio
            # "Apply Best" can also have tuned these.  The window saves what its
            # own fields show, so they have to show it.
            s = self.settings
            for var, value in (
                (self.series_thresh_var, s.series_threshold_factor),
                (self.hist_sim_var, s.hist_min_similarity),
                (self.brightness_diff_var, s.brightness_max_diff),
                (self.ar_tol_var, s.ar_tolerance_pct),
                (self.dark_strength_var,
                 _dark_params_to_strength(s.dark_threshold, s.dark_tighten_factor)),
            ):
                if var.get() != value:
                    var.set(value)
            _mat_enable(self._calib_apply_btn)
            _mat_enable(self._scan_last_calib_btn)
            if hasattr(self, "_custom_last_calib_btn"):
                _mat_enable(self._custom_last_calib_btn)
            self._calib_info_var.set(self._calib_info_text())
            try:
                fg = _M_SUCCESS if self.settings.calibrated_threshold > 0 else _M_HINT5
                self._calib_info_lbl.configure(foreground=fg)
            except Exception:
                pass
            # Redraw threshold and ratio slider canvases so their green
            # recommended bands immediately reflect the new calibrated values.
            for attr in ("_thresh_slider_draw", "_ratio_slider_draw"):
                fn = getattr(self, attr, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            self._schedule_settings_save()

        CalibrationWindow(
            self.root, self.settings,
            apply_cb=_apply,
            folder_cb=_folder_saved,
            calibration_applied_cb=_calib_applied,
        )

    @staticmethod
    def _safe_int(var: tk.Variable, default: int) -> int:
        try:
            return int(float(var.get()))
        except Exception:
            return default

    @staticmethod
    def _safe_float(var: tk.Variable, default: float) -> float:
        try:
            return float(var.get())
        except Exception:
            return default

    # ── pre-scan estimate ─────────────────────────────────────────────────

    def _walk_options(self, out: str) -> dict:
        """Which folders count_media() leaves out, the same as the scan."""
        return {
            "recursive": self.recursive_var.get(),
            "skip_names": {s.strip() for s in self.skip_names_var.get().split(",")
                           if s.strip()},
            "skip_paths": scan_skip_paths(Path(out.strip())) if out.strip() else ()}

    def _estimate_text(self, counts: "dict[str, int]") -> str:
        """"Estimated time: ~2m 10s  ·  1,204 photos, 56 RAW, 78 videos"."""
        raw_on, videos_on = self.rawpy_var.get(), self.include_videos_var.get()
        try:
            threads = max(1, int(self.scan_threads_var.get()))
        except Exception:
            threads = 1
        # Seconds per file and thread, measured on real folders.
        photo_s = 0.059
        try:
            if self._mode_var.get() == "quick":
                dual, _hist, dark = _quality_to_params(int(self.quick_scan_speed_var.get()))
            else:
                dual, dark = self.dual_hash_var.get(), self.dark_var.get()
            photo_s *= (1.0 if dark else 0.65) * (1.0 if dual else 0.97)
        except Exception:
            pass
        n = counts["photos"] + (counts["raw"] if raw_on else 0)
        total_s = (counts["photos"] * photo_s
                   + (counts["raw"] * 0.12 if raw_on else 0)) / threads
        if self.meta_csv_var.get():
            total_s *= 1.15
        total_s += n * (n - 1) / 2 * 0.0000005
        if videos_on:
            total_s += counts["videos"] * 0.15
        s = int(total_s)
        if s < 60:
            time_str = f"~{max(s, 1)}s"
        elif s < 3600:
            time_str = f"~{s // 60}m {s % 60}s"
        else:
            time_str = f"~{s // 3600}h {s % 3600 // 60}m"
        return (f"Estimated time: {time_str}  ·  "
                f"{describe_counts(counts, raw_on, videos_on)}")

    def _schedule_estimate_update(self, delay_ms: int = 600) -> None:
        if getattr(self, "_estimate_after_id", None) is not None:
            try:
                self.root.after_cancel(self._estimate_after_id)
            except Exception:
                pass
        self._estimate_after_id = self.root.after(delay_ms, self._update_estimate)

    def _update_estimate(self) -> None:
        src = self.src_var.get().strip()
        if not src or not Path(src).is_dir():
            self._estimate_var.set("Select a source folder to see estimate.")
            return
        self._estimate_var.set("Counting files…")

        walk = self._walk_options(self.out_var.get())

        def _show(counts: "dict[str, int]") -> None:
            if self.src_var.get().strip() == src:   # else a newer count is running
                self._estimate_var.set(self._estimate_text(counts) + " found")

        def _count() -> None:
            counts = count_media(src, **walk)
            self.root.after(0, lambda: _show(counts))

        threading.Thread(target=_count, daemon=True).start()

    # ── resume / discard paused state ─────────────────────────────────────

    def _check_resume_state(self) -> None:
        out = self.settings.out_folder
        if not out:
            return
        from scan_state import state_path, load_state
        sp = state_path(Path(out))
        st = load_state(sp)
        if st is None:
            return
        ts = ""
        try:
            ts = datetime.datetime.fromtimestamp(sp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
        self._paused_state = st
        self._resume_var.set(f"Paused scan found from {ts}.")
        self._resume_lbl.pack(side=tk.LEFT)
        self._resume_btn.pack(side=tk.LEFT, padx=4)
        self._discard_btn.pack(side=tk.LEFT, padx=4)

    def _resume_scan(self) -> None:
        self._resume_lbl.pack_forget()
        self._resume_btn.pack_forget()
        self._discard_btn.pack_forget()
        self._start_scan(resume_state=self._paused_state)

    def _discard_resume(self) -> None:
        self._resume_lbl.pack_forget()
        self._resume_btn.pack_forget()
        self._discard_btn.pack_forget()
        self._paused_state = None
        out = self.settings.out_folder
        if out:
            from scan_state import state_path
            sp = state_path(Path(out))
            if sp.exists():
                sp.unlink()

    # ── Compare Scan resume / discard ─────────────────────────────────────

    def _check_custom_resume_state(self) -> None:
        """Show resume notice on the Compare Scan tab if a paused state exists."""
        out = self._custom_out_var.get().strip()
        if not out:
            return
        from scan_state import custom_state_path, load_custom_state
        sp = custom_state_path(Path(out))
        st = load_custom_state(sp)
        if st is None:
            return
        ts = ""
        try:
            ts = datetime.datetime.fromtimestamp(
                sp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
        self._custom_paused_state = st
        phase_label = st.phase.replace("_", " ").title() if st.phase else "unknown"
        self._custom_resume_var.set(
            f"Paused compare scan found from {ts}  ·  Phase: {phase_label}")
        self._custom_resume_lbl.pack(side=tk.LEFT)
        self._custom_resume_btn.pack(side=tk.LEFT, padx=4)
        self._custom_discard_btn.pack(side=tk.LEFT, padx=4)
        # Pre-fill folder fields from the saved state
        if st.main_folder:
            self._custom_main_var.set(st.main_folder)
        if st.check_folder:
            self._custom_check_var.set(st.check_folder)

    def _resume_custom_scan(self) -> None:
        """Resume a saved Compare Scan from the resume notice."""
        self._custom_resume_lbl.pack_forget()
        self._custom_resume_btn.pack_forget()
        self._custom_discard_btn.pack_forget()
        self._start_custom_scan(resume_state=self._custom_paused_state)

    def _discard_custom_resume(self) -> None:
        self._custom_resume_lbl.pack_forget()
        self._custom_resume_btn.pack_forget()
        self._custom_discard_btn.pack_forget()
        self._custom_paused_state = None
        out = self._custom_out_var.get().strip()
        if out:
            from scan_state import delete_custom_state
            delete_custom_state(Path(out))

    # ── last-results restore ──────────────────────────────────────────────

    @staticmethod
    def _anything_left(groups: list, moves: MovedFiles) -> bool:
        """Whether there are duplicates that were not moved yet."""
        went = moves.everything()
        gone = set(went) | set(went.values())
        return any(r.path not in gone for g in groups for r in g.previews)

    def _result_folders(self, *settings: str) -> "list[str]":
        """Where to look for saved results.  The output folder can be another
        one by now, after "Change Folder" in the review for example."""
        folders = [getattr(self.settings, name).strip() for name in settings]
        return [f for f in dict.fromkeys(folders) if f]

    def _check_last_results(self) -> None:
        from scan_state import load_results, moved_path, results_path
        for out in self._result_folders("last_results_folder", "out_folder"):
            result = load_results(Path(out))
            if result is not None:
                break
        else:
            return
        rp = results_path(Path(out))

        self.scan_groups     = result["groups"]
        self._solo_originals = result["solo_originals"]
        self._broken_files   = result["broken_files"]
        self._unread_videos  = result["unread_videos"]
        self._moves = MovedFiles.kept_in(moved_path(rp), result["id"])
        follow_restored(self.scan_groups, self._solo_originals, self._moves.places())
        self._scan_selection_cache = self._moves.review or None
        restore_splits(self.scan_groups, self._scan_selection_cache)
        self.scan_records = (
            [r for g in self.scan_groups for r in g.originals + g.previews]
            + self._solo_originals
        )

        html = result.get("report_html", "")
        if html and Path(html).exists():
            self.report_path = Path(html)

        ts = ""
        try:
            ts = datetime.datetime.fromtimestamp(rp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass

        n_groups    = len(self.scan_groups)
        n_prev      = _count_duplicates(self.scan_groups)
        n_ambiguous = sum(1 for g in self.scan_groups if getattr(g, "is_ambiguous", False))
        n_solo      = len(self._solo_originals)
        space_saved = sum(r.file_size for g in self.scan_groups
                          if not g.is_ambiguous for r in g.previews)

        _mat_enable(self.browser_report_btn)
        _mat_enable(self.inapp_report_btn)
        if result.get("dry_run", True) and anything_ticked(
                self.scan_groups, self._scan_selection_cache, self._moves.gone()):
            _mat_enable(self.accept_btn)
        if self._moves.everything():
            _mat_enable(self.revert_all_btn)

        self._last_scan_info = {
            "date":        ts,
            "src_folder":  result.get("src_folder", ""),
            "total_files": result.get("total_scanned", 0),
            "groups":      n_groups,
            "duplicates":  n_prev,
            "dup_pct":     n_prev / max(result.get("total_scanned", 1), 1) * 100,
            "dry_run":     result.get("dry_run", True),
            "applied":     bool(self._moves.everything()),
            "n_solo":      n_solo,
            "n_ambiguous": n_ambiguous,
            "unread":      unread_notes(self._broken_files, result["lost_folders"], result["video_note"]),
            "unread_heic": any(is_heif(p) for p in self._broken_files),
            "space_saved": space_saved,
        }
        self._last_scan_out_folder = result["out_folder"]
        entry = self._find_history_entry(
            result.get("src_folder", ""), result.get("total_scanned", 0), n_groups, n_prev)
        if entry is not None:               # so that it can be marked "Applied"
            entry.update({k: v for k, v in self._last_scan_info.items() if k != "date"})
            self._last_scan_info = entry
        self._show_results_tab()
        self._update_results_tab_ui()
        self._phase_label_var.set(
            f"Previous scan ({ts})  ·  {count_of(n_groups, 'group')}, {count_of(n_prev, 'duplicate')}.  "
            "Press View Report to review."
        )

    def _check_custom_last_results(self) -> None:
        """Restore Compare Scan results from the previous session."""
        from scan_state import custom_results_path, load_custom_results, moved_path
        for out in self._result_folders("custom_last_results_folder", "custom_out_folder"):
            result = load_custom_results(Path(out))
            if result is not None:
                break
        else:
            return

        self._custom_groups = result["groups"]
        if result.get("main_folder") and result.get("check_folder"):
            self._custom_scan_folders = (result["main_folder"], result["check_folder"])
        self._custom_broken = result["broken_files"]
        self._custom_lost = result["lost_folders"]
        self._custom_video_note = result["video_note"]
        self._custom_unread_videos = result["unread_videos"]
        self._custom_moves = MovedFiles.kept_in(
            moved_path(custom_results_path(Path(out))), result["id"])
        follow_restored(self._custom_groups, [], self._custom_moves.places())
        self._custom_selection_cache = self._custom_moves.review or None
        restore_splits(self._custom_groups, self._custom_selection_cache)
        self._custom_total = result.get("total_main", 0) + result.get("total_check", 0)

        self._custom_last_scan_out = result["out_folder"]
        n_groups = len(self._custom_groups)
        n_dups   = _count_duplicates(self._custom_groups)
        n_main   = result.get("total_main", 0)
        n_check  = result.get("total_check", 0)
        dry_run  = (result.get("dry_run", True)
                    and anything_ticked(self._custom_groups, self._custom_selection_cache,
                                        self._custom_moves.gone()))
        src      = result.get("main_folder", "")

        html = result.get("report_html", "")
        if html and Path(html).exists():
            self._custom_report_path = Path(html)

        _mat_enable(self._cr_inapp_btn)
        _mat_enable(self._cr_browser_btn)
        if dry_run and self._custom_groups:
            _mat_enable(self._cr_accept_btn)

        # Older files do not say how many groups are matches between the folders.
        n_cross = result.get("n_cross")
        if n_cross is None:
            is_main = self._is_main_folder_file()
            n_cross = sum(1 for g in self._custom_groups
                          if any(is_main(r.path) for r in g.originals))
        self._custom_history_entry = self._find_history_entry(
            f"[Custom] {src}", n_main + n_check, n_cross, n_dups)
        self._update_custom_results_ui(
            n_main, n_check, n_cross, n_dups, dry_run, src, date=result["date"])
        self._show_custom_results_in_tab()
        self._custom_phase_label.set(
            f"Previous Compare Scan  ·  {count_of(n_groups, 'group')}, {count_of(n_dups, 'duplicate')}.  "
            "Switch to Compare Scan tab to review."
        )

    # ── scan control ──────────────────────────────────────────────────────

    def _start_scan(self, resume_state=None) -> None:
        if self._scanning:
            error_handler.show_warning(self.root, "Scan In Progress",
                "A scan is already running.\nPlease wait for it to finish.")
            return
        self._collect_settings()
        src = self.settings.src_folder.strip()
        out = self.settings.out_folder.strip()
        if not src:
            error_handler.show_warning(self.root, "Missing Folder",
                "Please select a source folder before starting the scan.")
            return
        if not out:
            error_handler.show_warning(self.root, "Missing Folder",
                "Please select an output folder before starting the scan.")
            return
        src_path, out_path = Path(src), Path(out)
        if not src_path.is_dir():
            error_handler.show_error(self.root, "Folder Not Found",
                "The source folder could not be found.\nCheck that the path is correct and the drive is connected.",
                detail=f"Path: {src}")
            return
        if self._folder_is_busy(out_path):
            return

        self._scanning      = True
        self._stop_flag[0]  = False
        self._pause_flag[0] = False
        self._is_paused     = False
        self._lock_settings()

        # Swap button frames (safe to call even if active frame is already visible)
        self._scan_idle_frame.pack_forget()
        self._scan_active_frame.pack(fill=tk.X, padx=4)
        # Ensure pause button is in correct state
        self.pause_btn.configure(text="⏸  Pause", command=self._pause_scan)
        _mat_enable(self.pause_btn)
        _mat_enable(self.stop_btn)

        self.report_path     = None
        self.scan_groups     = []
        self.scan_records    = []
        self._scan_selection_cache = None
        self._results_status_var.set("")
        self._moves          = MovedFiles()
        self._broken_files   = []
        self._lost_folders   = []
        self._video_note     = ""
        self._unread_videos  = []
        self._solo_originals = []

        # Switch to Scan tab so user sees progress
        self._nb.select(self._tab_scan)

        # Videos come between reading and comparing the photos.
        self._phase_names = [n for n in PHASE_NAMES
                             if n != "Videos" or self.settings.include_videos]
        self._tracker = PhaseTracker(self._phase_names)
        self._tracker.start_phase("Discovery", 1)
        self._phase_label_var.set(f"Phase 1/{len(self._phase_names)}: Discovering images…")
        self._progress_bar["value"] = 0
        self._progress_bar["mode"]  = "indeterminate"
        self._progress_bar.start(12)

        # Show pulsing dot during scan
        try:
            self._scan_pulse_dot.show(side=tk.LEFT, padx=(0, 6))
        except Exception:
            pass

        _set_sleep_prevention(True)
        self._scan_start_time = time.perf_counter()

        # Start the non-blocking progress polling ticker.
        # The worker thread writes _pending_progress without touching the Tcl
        # lock; _progress_tick reads it on the main thread every 50 ms.
        if not self._progress_tick_after_id:
            self._progress_tick_after_id = self.root.after(50, self._progress_tick)

        _use_lib  = self.src_mode_var.get() == "library"
        _trust    = self.trust_lib_src_var.get() if _use_lib else False
        request = ScanRequest.single(
            src_path, out_path, self.settings,
            use_library=_use_lib, trust_library=_trust,
            resume_state=resume_state,
        )
        threading.Thread(
            target=self._worker, args=(request,), daemon=True,
        ).start()

    def _pause_scan(self) -> None:
        self._pause_flag[0] = True
        self.pause_btn.configure(state=tk.DISABLED)
        self._phase_label_var.set("Pausing…")

    def _resume_in_place(self) -> None:
        """Resume a paused scan without going back to the idle state."""
        self._is_paused = False
        self.pause_btn.configure(text="⏸  Pause", command=self._pause_scan)
        _mat_enable(self.stop_btn)
        self._start_scan(resume_state=self._paused_state)

    def _stop_scan(self) -> None:
        if self._is_paused:
            # Scan already stopped; stopping just discards the paused state
            if not messagebox.askyesno("Discard Paused Scan",
                                       "Discard the paused scan?", parent=self.root):
                return
            self._is_paused = False
            out = (getattr(self._paused_state, "output_folder", "")
                   or self.settings.out_folder)
            self._paused_state = None
            if out:                 # or it is offered again at the next start
                from scan_state import delete_state
                delete_state(Path(out))
            self._unlock_settings()
            self._scan_active_frame.pack_forget()
            self._scan_idle_frame.pack(fill=tk.X, padx=4)
            self._phase_label_var.set("Paused scan discarded.")
            # Reset pause button for next scan
            self.pause_btn.configure(text="⏸  Pause", command=self._pause_scan)
            return
        if not messagebox.askyesno("Stop Scan", "Stop the current scan?", parent=self.root):
            return
        self._stop_flag[0] = True
        _mat_disable(self.stop_btn)
        _mat_disable(self.pause_btn)
        self._phase_label_var.set("Stopping…")

    # ── new scan prompt ───────────────────────────────────────────────────

    def _on_focus_in(self, event: tk.Event) -> None:
        """Force a UI refresh when the window regains focus (e.g. after sleep)."""
        if event.widget is self.root:
            self.root.after(150, self.root.update_idletasks)

    def _heartbeat_tick(self) -> None:
        """Periodic heartbeat (every 3 s) to detect sleep/hibernate gaps.

        If a gap > 10 s is detected, all active trackers are notified so
        ETA calculations exclude the sleep duration.
        """
        now = time.monotonic()
        gap = now - self._last_heartbeat
        if gap > 10.0:
            for tracker in (self._tracker, getattr(self, '_custom_tracker', None)):
                if tracker is not None:
                    tracker.notify_gap(gap - 1.0)
        self._last_heartbeat = now
        self._heartbeat_after_id = self.root.after(3000, self._heartbeat_tick)

    def bring_to_front(self) -> None:
        """Raise this window to the front and give it focus.

        Called by SingleInstance when a second launch is detected.
        """
        self.root.deiconify()   # restore if minimised
        self.root.lift()
        self.root.focus_force()

    def _new_scan_prompt(self) -> None:
        if not messagebox.askyesno(
            "Start New Scan",
            "Clear the current results and start a new scan?" + _moved_note(self._moves),
            parent=self.root,
        ):
            return
        self._hide_results_tab()
        self.scan_groups     = []
        self.scan_records    = []
        self._broken_files   = []
        self._lost_folders   = []
        self._video_note     = ""
        self._unread_videos  = []
        self._solo_originals = []
        self.report_path     = None
        self._last_scan_info = {}
        self._scan_selection_cache = None   # clear selection cache on new scan
        self._moves          = MovedFiles()
        _mat_disable(self.accept_btn)
        _mat_disable(self.browser_report_btn)
        _mat_disable(self.inapp_report_btn)
        _mat_disable(self.revert_all_btn)
        self._phase_label_var.set("Ready.")

    # ── progress callback ─────────────────────────────────────────────────

    def _check_sleep_gap(self, tracker) -> None:
        """Detect time gaps > 10 s (system sleep/hibernate) and compensate."""
        now = time.monotonic()
        gap = now - self._last_heartbeat
        if gap > 10.0 and tracker is not None:
            tracker.notify_gap(gap - 1.0)   # keep 1 s margin
        self._last_heartbeat = now

    def _progress_cb(self, msg: str, done: int, total: int, phase_name: str) -> None:
        # Pure Python attribute write — never calls root.after() or any Tcl API.
        # This means the worker thread never has to acquire the Tcl interpreter
        # lock for progress reporting, eliminating the UI-freeze deadlock that
        # occurred when a warm-cache hashing burst emitted thousands of
        # root.after(0,…) calls per second while the main thread was busy.
        # The main thread drains this via _progress_tick (50 ms poll).
        self._pending_progress = (msg, done, total, phase_name)

    def _progress_tick(self) -> None:
        """Main-thread 50 ms poll: drain pending scan progress, then reschedule.

        Replaces the worker-side root.after(0, …) pattern.  Because this method
        always runs on the main thread (scheduled via root.after from the main
        thread), there is no Tcl-lock contention regardless of how fast the
        worker produces updates.
        """
        if self._pending_progress is not None:
            self._flush_progress_cb()
        # Keep ticking while the scan is running OR while there is still data to
        # flush (the final batch of updates may arrive after _scanning goes False).
        if self._scanning or self._pending_progress is not None:
            self._progress_tick_after_id = self.root.after(50, self._progress_tick)
        else:
            self._progress_tick_after_id = None

    def _flush_progress_cb(self) -> None:
        """Drain one pending progress update on the main thread."""
        data = self._pending_progress
        self._pending_progress = None
        if data is None or self._tracker is None:
            return
        msg, done, total, phase_name = data
        self._check_sleep_gap(self._tracker)
        if self._tracker.current_phase_name != phase_name:
            self._tracker.finish_phase()
            self._tracker.start_phase(phase_name, max(total, 1))
            names = self._phase_names
            self._phase_label_var.set(
                (f"Phase {names.index(phase_name) + 1}/{len(names)}: "
                 if phase_name in names else "") + f"{phase_name}…")
            self._progress_bar.stop()
            self._progress_bar["mode"] = "determinate"
            # Brief accent flash on phase change
            try:
                self._scan_phase_flash.trigger()
            except Exception:
                pass

        if total > 0:
            self._tracker.revise_total(total)
            self._tracker.update(done)

        pct = self._tracker.total_pct
        self._progress_bar["value"] = pct
        eta = self._tracker.format_eta()

        # Rich status line: global %, ETA, phase files/total + rate
        phase_pct = self._tracker.current_phase_pct
        speed = self._tracker.current_speed
        if speed >= 1.0:
            rate_str = f"  ·  {speed:,.0f} files/s"
        else:
            rate_str = ""
        if total > 0:
            file_info = f"  ·  {done:,}/{total:,} ({phase_pct:.0f}%){rate_str}"
        else:
            file_info = rate_str
        self._eta_var.set(
            f"{pct:.0f}%  ·  {_eta_text(eta)}{file_info}  ·  {_ellipsize_middle(msg, 60)}"
        )
        self._update_detail_log()

    def _update_detail_log(self) -> None:
        if not self._details_var.get() or self._tracker is None:
            return
        summaries = self._tracker.phase_summaries
        speed = self._tracker.current_speed
        lines = []
        for s in summaries:
            if s["status"] == "done":
                icon = "✓"
                dur = s["duration_s"]
                n = s["total_units"]
                rate = f"  {n/dur:,.0f}/s" if dur > 0.1 and n > 0 else ""
                info = f"{s['total_units']:,} files  {dur:.1f}s{rate}"
            elif s["status"] == "active":
                icon = "→"
                done_u = s["done_units"]
                total_u = s["total_units"]
                pct_s = f"{done_u/total_u*100:.0f}%" if total_u > 0 else "?"
                rate_s = f"  {speed:,.0f}/s" if speed >= 1.0 else ""
                info = f"{done_u:,}/{total_u:,} ({pct_s}){rate_s}"
            else:
                icon = "○"
                info = "waiting"
            lines.append(f"{icon} {s['name']:<14} {info}")
        text = "\n".join(lines)
        self._detail_text.config(state=tk.NORMAL)
        self._detail_text.delete("1.0", tk.END)
        self._detail_text.insert("1.0", text)
        self._detail_text.config(state=tk.DISABLED)

    def _toggle_details(self) -> None:
        if self._details_var.get():
            self._detail_text.pack(fill=tk.X, pady=(4, 0))
        else:
            self._detail_text.pack_forget()
        self._save_settings_now()

    # ── worker thread ─────────────────────────────────────────────────────

    def _worker(self, request: "ScanRequest") -> None:
        # Unpacked into the original local names so the body below is unchanged
        # from the pre-ScanRequest version (Stage 3 is a parameter-object swap,
        # not a restructure).
        src           = request.src
        out           = request.out_folder
        settings      = request.settings
        resume_state  = request.resume_state
        use_library   = request.primary_library.use
        trust_library = request.primary_library.trust

        def cb(msg, done, total, phase):
            self._progress_cb(msg, done, total, phase)

        try:
            out.mkdir(parents=True, exist_ok=True)
            start_new_run(out)
            skip_paths = scan_skip_paths(out)

            if resume_state and resume_state.phase == "comparing":
                from scan_state import deserialize_record
                before = [deserialize_record(r) for r in resume_state.records]
                cb(f"Restored {len(before)} records from paused state.", 0, 0, "Hashing")
                # Look at the files again: a pause can last for days.  This
                # also finds those that cannot be read once more.
                failed, lost = [], []
                records = collect_folder_records(
                    src, skip_paths, settings,
                    progress_cb=cb,
                    stop_flag=self._stop_flag,
                    pause_flag=self._pause_flag,
                    failed_paths=failed,
                    lost_folders=lost,
                    resume_records=before,
                    writeback=False,
                )
                self._broken_files, self._lost_folders = failed, lost
                if self._pause_flag[0] and not self._stop_flag[0]:
                    # Not all were looked at: the state from before still holds.
                    self.root.after(0, lambda: self._on_done(
                        "Scan paused.", success=False, paused=True))
                    return
                if not same_files(before, records):
                    resume_state = None     # compare from the start
            elif resume_state and resume_state.phase == "hashing" and resume_state.records:
                # ── Resume hashing: inject saved records into cache ────────
                from scan_state import deserialize_record
                _already = [deserialize_record(r) for r in resume_state.records]
                cb(f"Resuming — {len(_already)} files already hashed.", 0, 0, "Hashing")
                failed: list = []
                lost: list = []

                # Build a merged cache: library + already-hashed records.
                # The saved records are injected so they are not re-hashed;
                # trust_library=True below honors them without a staleness check
                # because they were just computed in the interrupted run.
                cb("Loading cached hashes…", 0, 1, "Discovery")
                records = collect_folder_records(
                    src, skip_paths, settings,
                    progress_cb=cb,
                    stop_flag=self._stop_flag,
                    pause_flag=self._pause_flag,
                    failed_paths=failed,
                    lost_folders=lost,
                    resume_records=_already,
                    # NOTE: the compare-scan resume paths DO write back here.
                    # Preserved as-is rather than normalized so Stage 4a stays
                    # behavior-preserving; asymmetry recorded in the commit.
                    writeback=False,
                )
                self._broken_files, self._lost_folders = failed, lost
            else:
                cb("Discovering images…", 0, 1, "Discovery")
                lost: list = []
                failed: list = []

                # ── Library cache injection ───────────────────────────────
                # Always load cached hashes for this folder if available.
                # Staleness is verified per-file (mtime + size) unless the
                # user explicitly enabled "Trust library" in Library mode.
                cb("Loading cached hashes…", 0, 1, "Discovery")
                # trust_library (skip staleness check) only applies when the
                # user explicitly chose Library mode *and* enabled that option.
                _effective_trust = request.primary_library.effective_trust
                records = collect_folder_records(
                    src, skip_paths, settings,
                    progress_cb=cb,
                    stop_flag=self._stop_flag,
                    pause_flag=self._pause_flag,
                    failed_paths=failed,
                    lost_folders=lost,
                    trust=_effective_trust,
                )
                self._broken_files, self._lost_folders = failed, lost

            if self._stop_flag[0]:
                self.root.after(0, lambda: self._on_done("Stopped by user.", success=False))
                return

            if self._pause_flag[0]:
                self._save_pause_state(src, records, out, settings, compare_i=0, union_parent=[])
                self.root.after(0, lambda: self._on_done("Scan paused.", success=False, paused=True))
                return

            self.scan_records = records

            # ── Video duplicate detection (optional) ─────────────────────────
            _video_groups: list = []
            _video_recs: list = []
            video_note = ""
            if settings.include_videos:
                videos = find_video_groups(
                    [src], skip_paths, settings,
                    progress_cb=cb, stop_flag=self._stop_flag,
                    pause_flag=self._pause_flag)
                if self._pause_flag[0] and not self._stop_flag[0]:
                    self._save_pause_state(src, records, out, settings, compare_i=0,
                                           union_parent=[])
                    self.root.after(0, lambda: self._on_done(
                        "Scan paused.", success=False, paused=True))
                    return
                _video_groups, _video_recs = videos.groups, videos.records[0]
                video_note = self._video_note = videos.note
                self._unread_videos = videos.unread
                # Include video records in scan_records for stats
                self.scan_records = records + _video_recs

            if self._stop_flag[0]:
                self.root.after(0, lambda: self._on_done("Stopped by user.", success=False))
                return

            groups, partial_state = find_groups(
                records, settings,
                progress_cb=cb,
                stop_flag=self._stop_flag,
                pause_flag=self._pause_flag,
                resume_state=resume_state,
                kept_formats_out=(kept_formats := []),
            )

            # Merge video groups with image groups
            groups = groups + _video_groups

            # Honour "Not a duplicate" decisions from earlier reviews.
            groups = self._apply_remembered_nonduplicates(groups, settings)

            if self._stop_flag[0]:
                self.root.after(0, lambda: self._on_done("Stopped by user.", success=False))
                return

            if self._pause_flag[0] and partial_state is not None:
                from scan_state import save_state, state_path, serialize_record
                from dataclasses import asdict
                partial_state.source_folder      = str(src)
                partial_state.output_folder      = str(out)
                partial_state.settings_snapshot  = asdict(settings)
                if not partial_state.records:
                    partial_state.records = [serialize_record(r) for r in records]
                save_state(partial_state, state_path(out))
                self._paused_state = partial_state
                self.root.after(0, lambda: self._on_done("Scan paused.", success=False, paused=True))
                return

            if settings.collect_metadata and groups:
                cb("Saving metadata…", 0, 1, "Metadata")
                from metadata import save_metadata_json, export_metadata_csv
                save_metadata_json(groups, out)
                if settings.export_csv:
                    export_metadata_csv(groups, out)

            moved_note = ""
            went: list = []
            problems: list = []
            if not settings.dry_run and groups:
                cb("Moving files…", 0, len(groups), "Moving")
                try:
                    move_groups(groups, out, dry_run=False,
                                use_os_trash=settings.use_os_trash,
                                moved_out=went, problems=problems)
                    if problems:
                        moved_note = (f"{count_of(len(problems), 'problem')} while "
                                      f"moving, the first: {problems[0]}")
                except UndoLogBusy as exc:
                    # Keep the result; the files can be moved from it later.
                    settings = replace(settings, dry_run=True)
                    moved_note = " ".join(str(exc).split())

            # Move broken/unreadable files to trash/broken/
            broken = getattr(self, "_broken_files", [])
            if not settings.dry_run and broken:
                # "Could not be opened" is not proof of damage: a RAW of a new
                # camera, a HEIC without a codec, a locked file or a huge
                # panorama are fine and stay where they are.
                damaged = [p for p in map(Path, broken) if is_confirmed_damaged(p)]
                if damaged:
                    # Logged like every other move, so Revert All brings them back.
                    try:
                        trash_files(damaged, out / "trash" / "broken", log_folder=out,
                                    moved_out=went)
                    except OSError as exc:      # the result of the scan counts more
                        moved_note = " ".join(str(exc).split())
            self._moves.add(went, out)

            cb("Generating report…", 0, 1, "Report")
            report = generate_report(groups, out, src,
                                     len(records) + len(_video_recs), settings,
                                     progress_cb=cb, moved=dict(went))
            self.report_path = report
            self.scan_groups = groups
            # Freeze the output folder used by THIS scan so the viewer always
            # targets the correct trash/ folder even if the user changes the
            # out_folder widget before clicking "View Report" (bug #159).
            self._last_scan_out_folder = str(out)

            solo_originals = compute_solo_originals(records, groups)
            self._solo_originals = solo_originals

            from scan_state import moved_path, results_path, save_results, state_path as _sp
            saved = save_results(
                groups=groups,
                solo_originals=solo_originals,
                broken_files=getattr(self, "_broken_files", []),
                lost_folders=self._lost_folders,
                video_note=video_note,
                unread_videos=self._unread_videos,
                total_scanned=len(records) + len(_video_recs),
                output_folder=out,
                src_folder=str(src),
                dry_run=settings.dry_run,
                report_html=str(report) if report else "",
            )
            if saved:
                self._moves.keep_in(moved_path(results_path(out)), saved)
                self.settings.last_results_folder = str(out)
                self.root.after(0, self._schedule_settings_save)

            _sp_file = _sp(out)
            if _sp_file.exists():
                _sp_file.unlink()

            # Groups that need a decision are counted on their own: nothing in
            # them is a duplicate until the user says so.
            sure        = [g for g in groups if not g.is_ambiguous]
            n_orig      = sum(len(g.originals) for g in sure)
            n_prev      = sum(len(g.previews)  for g in sure)
            n_ambiguous = len(groups) - len(sure)
            n_solo      = len(solo_originals)
            space_saved = sum(r.file_size for g in sure for r in g.previews)
            n_raw       = sum(1 for r in records if is_raw(r.path))
            scanned = describe_counts({"photos": len(records) - n_raw, "raw": n_raw,
                                       "videos": len(_video_recs)})
            msg = (
                f"Done. {scanned} scanned — "
                f"{count_of(len(sure), 'group')}, {n_orig} kept, {count_of(n_prev, 'duplicate')}"
                + (f", {n_ambiguous} to check by hand." if n_ambiguous else ".")
                + (f"  {_kept_formats_text(len(kept_formats))}." if kept_formats else "")
                + "".join(f"  {n}." for n in unread_notes(
                    self._broken_files, self._lost_folders, video_note))
                + (f"  {moved_note}" if moved_note else "")
            )
            self.root.after(0, lambda: self._on_done(
                msg, success=True, dry_run=settings.dry_run,
                total_scanned=len(records) + len(_video_recs), n_groups=len(groups),
                n_prev=n_prev, src_folder=str(src),
                n_solo=n_solo, n_ambiguous=n_ambiguous, space_saved=space_saved,
                n_formats=len(kept_formats),
            ))

        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.root.after(0, lambda e=exc, t=tb: self._on_error(str(e), t))

    def _save_pause_state(self, src, records, out, settings, compare_i, union_parent) -> None:
        from scan_state import ScanState, save_state, state_path, serialize_record
        from dataclasses import asdict
        state = ScanState(
            source_folder=str(src),
            output_folder=str(out),
            settings_snapshot=asdict(settings),
            phase="hashing",
            records=[serialize_record(r) for r in records],
            compare_i=compare_i,
            union_parent=union_parent,
        )
        save_state(state, state_path(out))
        self._paused_state = state

    # ── settings lock during scan ─────────────────────────────────────────

    def _lock_settings(self) -> None:
        """Disable all settings controls while a scan is running."""
        self._settings_locked = True
        for frame in (
            self._scan_folders_section,
            self._scan_mode_card,
            self._quick_speed_frame,
            self._compact_adv_frame,
            self._custom_folders_section,
            self._custom_ks_frame,
        ):
            try:
                _set_interactive_state(frame, tk.DISABLED)
            except Exception:
                pass
        self._refresh_settings_tab()

    def _refresh_settings_tab(self) -> None:
        """Closed while a scan, a merge or an Organize run works.  Night Mode
        builds the window again, and Stop would not reach the work any more."""
        busy = self._settings_locked or self._merging or self._date_org_running
        try:
            self._nb.tab(self._tab_settings, state="disabled" if busy else "normal")
        except Exception:
            pass

    def _unlock_settings(self) -> None:
        """Re-enable all settings controls after scan completes or is cancelled."""
        self._settings_locked = False
        for frame in (
            self._scan_folders_section,
            self._scan_mode_card,
            self._quick_speed_frame,
            self._compact_adv_frame,
            self._custom_folders_section,
            self._custom_ks_frame,
        ):
            try:
                _set_interactive_state(frame, tk.NORMAL)
            except Exception:
                pass
        self._refresh_settings_tab()
        if not _RAWPY_AVAILABLE:
            for cb in self._raw_option_cbs:
                cb.configure(state=tk.DISABLED)
        self._refresh_video_options()

    # ── done / error callbacks ────────────────────────────────────────────

    def _refresh_forget_nondup_btn(self) -> None:
        """Label the Forget button with how many pairs are remembered."""
        btn = getattr(self, "_forget_nondup_btn", None)
        if btn is None:
            return
        try:
            n = len(false_positives.load_default())
        except Exception:
            n = 0
        try:
            btn.configure(text=f"Forget all ({n})" if n else "Forget all",
                          state=("normal" if n else "disabled"))
        except Exception:
            pass

    def _forget_remembered_nonduplicates(self) -> None:
        """Clear every remembered "not a duplicate" pair, after confirming.

        All-or-nothing on purpose: a per-pair editor needs a screen of its own,
        and the list is cheap to rebuild by unticking again.

        Mantis #2659: the review screen's Keep... menu has its own entry
        point to this same store-clearing action (report_viewer.py's
        _forget_remembered_nonduplicates). It used to skip confirmation;
        this button's own confirmation is the one that stayed, deliberately
        -- an irreversible, whole-list clear warrants the safer default.
        """
        store = false_positives.load_default()
        n = len(store)
        if not n:
            return
        if not messagebox.askyesno(
            "Forget remembered non-duplicates",
            f"Forget {count_of(n, 'remembered pair')} marked as \"not a duplicate\"?\n\n"
            "Those matches will be proposed again on the next scan. "
            "No file is changed.",
            parent=self.root,
        ):
            return
        store.clear()
        false_positives.save_default(store)
        self._refresh_forget_nondup_btn()

    def _apply_remembered_nonduplicates(self, groups, settings):
        """Drop matches the user already rejected in an earlier review.

        Returns *groups* untouched when the feature is off or nothing is
        remembered, and never raises: failing to read the ignore list must not
        cost the user a completed scan.
        """
        if not getattr(settings, "apply_remembered_nonduplicates", True):
            return groups
        try:
            store = false_positives.load_default()
            if not store:
                return groups
            return false_positives.filter_groups(groups, store)
        except Exception:
            return groups

    def _on_done(
        self, msg: str, success: bool = True,
        dry_run: bool = False, paused: bool = False,
        total_scanned: int = 0, n_groups: int = 0,
        n_prev: int = 0, src_folder: str = "",
        n_solo: int = 0, n_ambiguous: int = 0, space_saved: int = 0,
        n_formats: int = 0,
    ) -> None:
        _set_sleep_prevention(False)
        self._progress_bar.stop()
        self._progress_bar["mode"]  = "determinate"
        self._progress_bar["value"] = 100 if (success and not paused) else self._progress_bar["value"]
        self._scanning = False
        # Drop any in-flight progress update and cancel the 50 ms poll so a
        # late "Generating report…" tick can't overwrite the final done state
        # (stale 96% bar / "Generating report…" label after buttons unlock on
        # large scans).
        self._pending_progress = None
        if self._progress_tick_after_id is not None:
            try:
                self.root.after_cancel(self._progress_tick_after_id)
            except Exception:
                pass
            self._progress_tick_after_id = None
        # Stop pulsing dot
        try:
            self._scan_pulse_dot.hide()
        except Exception:
            pass

        if paused:
            # Keep the active frame visible; flip Pause → Resume
            self._is_paused = True
            self.pause_btn.configure(
                text="▶  Resume", command=self._resume_in_place,
                state=tk.NORMAL,
            )
            _mat_enable(self.pause_btn)
            _mat_enable(self.stop_btn)    # Stop = Discard while paused
        else:
            self._unlock_settings()
            # Restore idle button frame
            self._scan_active_frame.pack_forget()
            self._scan_idle_frame.pack(fill=tk.X, padx=4)
            # Reset pause button for next scan
            self.pause_btn.configure(text="⏸  Pause", command=self._pause_scan)

        self._phase_label_var.set(msg)
        self._eta_var.set("")

        if success:
            _mat_enable(self.browser_report_btn)
            _mat_enable(self.inapp_report_btn)
            if dry_run:
                _mat_enable(self.accept_btn)
            else:
                if self._moves.in_trash():
                    _mat_enable(self.revert_all_btn)

            # Refresh the Library tab so newly-cached hashes appear there.
            if hasattr(self, "_library_ctrl"):
                self._library_ctrl.reload()

            # Compute elapsed scan time.
            _elapsed_s = time.perf_counter() - getattr(self, "_scan_start_time",
                                                        time.perf_counter())

            # Log to history and show Results tab
            self._log_scan_history(
                total_files=total_scanned,
                groups=n_groups,
                duplicates=n_prev,
                dry_run=dry_run,
                src_folder=src_folder,
                applied=not dry_run,
                duration_s=_elapsed_s,
            )
            self._update_results_tab_ui({
                "n_solo":      n_solo,
                "n_ambiguous": n_ambiguous,
                "n_formats":   n_formats,
                "unread":      unread_notes(self._broken_files, self._lost_folders, self._video_note),
                "unread_heic": any(is_heif(p) for p in self._broken_files),
                "space_saved": space_saved,
                "duration_s":  _elapsed_s,
            })
            self._show_results_tab()
            self._nb.select(self._tab_scan)
            # Force UI refresh in case we were on another tab
            self.root.update_idletasks()

    def _on_error(self, msg: str, tb: str = "") -> None:
        _set_sleep_prevention(False)
        self._progress_bar.stop()
        self._phase_label_var.set("Scan failed — see error message.")
        self._scanning = False
        self._pending_progress = None
        if self._progress_tick_after_id is not None:
            try:
                self.root.after_cancel(self._progress_tick_after_id)
            except Exception:
                pass
            self._progress_tick_after_id = None
        self._unlock_settings()
        self._scan_active_frame.pack_forget()
        self._scan_idle_frame.pack(fill=tk.X, padx=4)
        user_msg, detail = error_handler.format_scan_error(Exception(msg), tb)
        error_handler.show_error(self.root, "Scan Failed", user_msg, detail=detail)

    # ── post-scan actions ─────────────────────────────────────────────────

    def _accept_and_move(self) -> None:
        if not self.scan_groups:
            error_handler.show_warning(self.root, "Nothing to Move",
                "No duplicate groups found. Run a scan first.")
            return
        # The ticks and keep rules of the review count here too.
        chosen = ticked_groups(self.scan_groups, self._scan_selection_cache,
                               in_trash=self._moves.gone())
        n_dups = sum(len(g.previews) for g in chosen)
        if n_dups == 0:
            error_handler.show_info(self.root, "Nothing to Move", _NOTHING_TICKED)
            return
        to_bin = uses_recycle_bin(self.settings)
        if not messagebox.askyesno(
            "Move Duplicates",
            f"Move {count_of(n_dups, 'duplicate')} to {_trash_name(to_bin)}?\n"
            "Originals stay in place. "
            + ("You can bring files back from the Windows Recycle Bin." if to_bin
               else "This action can be reverted via 'Revert All'."),
            parent=self.root,
        ):
            return
        # Use the output folder that was active when THIS scan ran, not the
        # current field value (which the user may have changed since scanning).
        out = getattr(self, "_last_scan_out_folder", None) or self.settings.out_folder.strip()
        if not out:
            error_handler.show_warning(self.root, "No Output Folder",
                "Output folder is not set.\n\n"
                "Go to the Scan tab, set an output folder, and re-run the scan.")
            return
        if not os.path.exists(out):
            error_handler.show_warning(self.root, "Output Folder Missing",
                f"The output folder no longer exists:\n{out}\n\n"
                "Re-run the scan with a valid output folder.")
            return
        _mat_disable(self.accept_btn)
        self._say_on_results("Moving files…")

        entry = self._last_scan_info
        moves, groups, n_files = self._moves, self.scan_groups, len(self.scan_records)

        def _do_move() -> None:
            went: list = []
            problems: list = []
            try:
                with moves.moving(_previews(chosen), Path(out)) as went:
                    moved_prev, err_count = move_groups(
                        chosen, Path(out), dry_run=False, use_os_trash=to_bin,
                        moved_out=went, problems=problems)
                err_note = f"  ({count_of(err_count, 'error')})" if err_count else ""
                msg = _move_text(moved_prev, to_bin, went) + err_note
                if moved_prev:          # with many photos the report takes a while
                    self.root.after(0, lambda: self._say_on_results(msg + _REPORT_NOTE))
                report = (self._after_move(out, entry, moves, groups, n_files)
                          if moved_prev else self.report_path)
                trash_dir = Path(out) / "trash"
                self.root.after(0, lambda: self._say_on_results(msg))
                if err_count:
                    self.root.after(0, lambda: _mat_enable(self.accept_btn))

                # Show success/failure feedback on the Results tab (visible to user)
                def _show_done(n=moved_prev, errs=err_count, td=trash_dir, rpt=report) -> None:
                    if n == 0:
                        messagebox.showwarning(
                            "Nothing Moved",
                            _first_lines(problems, errs) + f"\n\nTrash folder: {td}",
                            parent=self.root,
                        )
                    else:
                        body = f"✓  {_move_text(n, to_bin, went)}"
                        if errs:
                            body += "\n\n⚠  " + _first_lines(problems, errs)
                        body += ("" if to_bin else f"\n\nTrash folder:\n{td}") + "\n\nOpen updated HTML report?"
                        if messagebox.askyesno("Move Complete", body, parent=self.root):
                            if rpt:
                                webbrowser.open(rpt.as_uri())
                self.root.after(0, _show_done)
            except Exception as exc:
                import traceback as _tb; _detail = _tb.format_exc()
                def _failed(e=exc, d=_detail) -> None:
                    self._say_on_results(_move_text(len(went), to_bin) if went else "Nothing was moved.")
                    _mat_enable(self.accept_btn)     # to try again
                    error_handler.show_error(
                        self.root, "Move Failed",
                        str(e) if isinstance(e, UndoLogBusy) else
                        "Could not move the files.\nCheck folder permissions and available disk space.",
                        detail=d)
                self.root.after(0, _failed)
            finally:
                if went:                # only now: the report was still being made
                    self.root.after(0, lambda: self._moves is moves
                                    and moves.everything() and _mat_enable(self.revert_all_btn))

        threading.Thread(target=_do_move, daemon=True).start()

    def _after_move(self, out: str, entry: "dict | None", moves: MovedFiles,
                    groups: list, n_files: int) -> "Path | None":
        """Bring report and history up to date.  Runs in a thread, and the
        window can have started another scan by now."""
        self._mark_applied(entry or None)
        if self._moves is not moves:
            return None
        self.root.after(0, self._update_results_tab_ui)
        self.report_path = generate_report(
            groups, Path(out), Path(self.settings.src_folder),
            n_files, replace(self.settings, dry_run=False),
            moved=moves.everything())
        return self.report_path

    def _open_browser_report(self) -> None:
        self._open_report_file(self.report_path)

    def _open_report_file(self, path: "Path | None") -> None:
        if path and path.exists():
            webbrowser.open(path.as_uri())
        else:
            error_handler.show_info(self.root, "HTML Report",
                "The report file is no longer there. Use View Report.")

    def _open_inapp_report(self) -> None:
        if not self.scan_groups and not self.scan_records and not self._broken_files:
            error_handler.show_info(self.root, "No Results",
                "No scan results yet. Run a scan first, then come back to review.")
            return
        # Use the output folder that was active when THIS scan ran (#159).
        # Falls back to current settings value when loading a previous session
        # (no _last_scan_out_folder stored yet).
        out = getattr(self, "_last_scan_out_folder", None) or self.settings.out_folder.strip()

        entry, moves = self._last_scan_info, self._moves
        groups, n_files = self.scan_groups, len(self.scan_records)

        def _apply_cb(_paths_trashed: list) -> None:
            # In a thread, and perhaps after "Back": the results screen has the
            # button that brings these files back.
            self.root.after(0, lambda: self._moves is moves and moves.everything()
                            and _mat_enable(self.revert_all_btn))
            if out:
                try:
                    self._after_move(out, entry, moves, groups, n_files)
                except Exception as _e:
                    import traceback as _tb
                    self.root.after(0, lambda e=_e, d=_tb.format_exc(): error_handler.show_error(
                        self.root, "Report Update Failed",
                        "The HTML report could not be regenerated after moving files.\n"
                        "Your files were moved successfully — the report is just not updated.",
                        detail=d,
                    ))

        self._show_results_tab()
        self._nb.select(self._tab_scan)
        self._embed_report_viewer(
            self.scan_groups, self._solo_originals,
            self._broken_files + self._unread_videos, out, _apply_cb
        )

    def _revert_all(self) -> None:
        # The folder of the scan on screen; the field may show another by now.
        out = getattr(self, "_last_scan_out_folder", None) or self.settings.out_folder.strip()
        if not out:
            return
        moves, entry = self._moves, self._last_scan_info
        groups, solo, n_files = self.scan_groups, self._solo_originals, len(self.scan_records)
        if not moves.everything():
            error_handler.show_info(self.root, "Nothing to Revert",
                "No files have been moved yet — nothing to revert.")
            return
        if not messagebox.askyesno(
            "Revert All",
            "Move all files back to their original locations?\nYou can move them again afterwards.",
            parent=self.root,
        ):
            return
        self._say_on_results("Reverting…")
        _mat_disable(self.revert_all_btn)
        _mat_disable(self.accept_btn)

        def _do() -> None:
            restored: list = []
            reverted = errors = in_bin = 0
            problem = ""
            try:
                reverted, errors, problem = moves.revert(restored_out=restored)
                in_bin = moves.in_bin()
            except Exception as exc:
                problem = str(exc)
            report = None
            if restored:
                msg = self._reverted_text(reverted, errors, in_bin)
                self.root.after(0, lambda: self._say_on_results(msg + _REPORT_NOTE))
                follow_restored(groups, solo, restored)
                left = moves.everything()
                try:
                    if self._moves is moves:
                        report = generate_report(
                            groups, Path(out), Path(self.settings.src_folder), n_files,
                            replace(self.settings, dry_run=not left), moved=left)
                except Exception as exc:
                    print(f"[revert] report not updated: {exc}", file=sys.stderr)
            self.root.after(0, lambda: self._on_reverted(
                reverted, errors, in_bin, problem, report, entry, moves))

        threading.Thread(target=_do, daemon=True).start()

    def _on_reverted(self, reverted: int, errors: int, in_bin: int,
                     problem: str, report: "Path | None",
                     entry: "dict | None", moves: MovedFiles) -> None:
        """The files are back, so they can be reviewed and moved again."""
        msg = self._reverted_text(reverted, errors, in_bin)
        left = bool(moves.everything())
        if reverted and entry:
            # Also the entry in the history: it is the same object.
            self._mark_applied(entry, applied=left)
        if self._moves is moves:            # still the scan on screen
            self._say_on_results(msg)
            if report is not None:
                self.report_path = report
            if reverted and entry:
                self._update_results_tab_ui()
            if self._anything_left(self.scan_groups, moves):
                _mat_enable(self.accept_btn)
            if left:
                _mat_enable(self.revert_all_btn)
        self._say_revert_problem(msg, reverted, in_bin, problem)

    def _say_revert_problem(self, msg: str, reverted: int, in_bin: int, problem: str) -> None:
        if problem:
            error_handler.show_error(self.root, "Revert Failed", problem)
        elif in_bin and not reverted:
            error_handler.show_info(self.root, "Files Are in the Recycle Bin", msg)

    @staticmethod
    def _reverted_text(reverted: int, errors: int, in_bin: int) -> str:
        return (f"Reverted {count_of(reverted, 'file')}."
                + (f" ({count_of(errors, 'error')})" if errors else "")
                + (f" {count_of(in_bin, 'file')} went to the Windows Recycle Bin; "
                   "restore them there." if in_bin else ""))

    def _custom_revert_all(self) -> None:
        """Bring back what was moved for the Compare Scan on screen."""
        out = (getattr(self, "_custom_last_scan_out", None)
               or self._custom_out_var.get().strip())
        moves, entry, groups = self._custom_moves, self._custom_history_entry, self._custom_groups
        if not out or not moves.everything():
            error_handler.show_info(self.root, "Nothing to Revert",
                "No files have been moved yet — nothing to revert.")
            return
        if not messagebox.askyesno(
            "Revert All",
            "Move all files back to their original locations?\nYou can move them again afterwards.",
            parent=self.root,
        ):
            return
        self._say_on_custom_results("Reverting…")
        _mat_disable(self._cr_revert_btn)
        _mat_disable(self._cr_accept_btn)

        def _do() -> None:
            restored: list = []
            reverted = errors = in_bin = 0
            problem = ""
            try:
                reverted, errors, problem = moves.revert(restored_out=restored)
                in_bin = moves.in_bin()
            except Exception as exc:
                problem = str(exc)
            if restored:
                msg = self._reverted_text(reverted, errors, in_bin)
                self.root.after(0, lambda: self._say_on_custom_results(msg + _REPORT_NOTE))
                follow_restored(groups, [], restored)
                try:
                    self._after_custom_move(out, None, moves, groups)       # the report
                except Exception as exc:
                    print(f"[revert] report not updated: {exc}", file=sys.stderr)
            self.root.after(0, lambda: self._on_custom_reverted(
                reverted, errors, in_bin, problem, entry, moves))

        threading.Thread(target=_do, daemon=True).start()

    def _on_custom_reverted(self, reverted: int, errors: int, in_bin: int,
                            problem: str, entry: "dict | None", moves: MovedFiles) -> None:
        msg = self._reverted_text(reverted, errors, in_bin)
        left = bool(moves.everything())
        if reverted:
            self._mark_applied(entry, applied=left)
        if self._custom_moves is moves:     # still the scan on screen
            self._say_on_custom_results(msg)
            if left:
                _mat_enable(self._cr_revert_btn)
            if self._anything_left(self._custom_groups, moves):
                _mat_enable(self._cr_accept_btn)
        self._say_revert_problem(msg, reverted, in_bin, problem)

    # ── clean shutdown ────────────────────────────────────────────────────

    def _moving_files(self) -> bool:
        """A merge or an Organize run is moving files, or bringing them back."""
        return (self._merging and self._merge_moving) or (
            self._date_org_running and not self._date_org_dry)

    def _ask_to_close(self) -> bool:
        """True: close at once, everything has ended meanwhile.  Otherwise the
        window stays, or closes by itself after the file that is being moved."""
        if not messagebox.askyesno(
            "Files Are Being Moved",
            "Files are being moved right now.\n\nStop after the current file and close? "
            "A revert is finished first. What was moved so far can still be reverted "
            "later.", parent=self.root,
        ):
            return False
        if not self._moving_files():
            return True
        self._closing = True
        self._merge_stop_flag[0] = True
        self._date_org_stop_flag[0] = True
        for label in (self._merge_phase_label, self._date_org_phase_var):
            label.set("Closing after the current file…")

        def _wait() -> None:
            if self._moving_files():
                self.root.after(150, _wait)
            else:
                self._on_window_close()
        self.root.after(150, _wait)
        return False

    def _on_window_close(self) -> None:
        """Handle the window's X button.

        Tkinter's default behaviour only destroys the root — it does not
        signal scanner/library workers to stop, and a ``ThreadPoolExecutor``
        keeps non-daemon worker threads alive until their current file
        finishes hashing.  On a slow HDD that can mean the app icon lingers
        in the taskbar and the drive keeps spinning for seconds after the
        user clicked close.

        This handler:

          1. Flips every scan stop-flag so in-flight workers short-circuit
             at the next checkpoint (file boundary) and the ``finally``
             block inside ``collect_images`` / ``update_folder`` drains the
             pool cleanly.
          2. Cancels every scheduled Tk ``after`` callback so nothing tries
             to touch a destroyed widget.
          3. Flushes pending settings to disk (the debounced 500-ms writer
             may be mid-delay).
          4. Destroys the root so the user sees the window vanish.
          5. Calls ``os._exit(0)`` to guarantee the process ends — daemon
             threads stop on interpreter exit, but ``ThreadPoolExecutor``
             uses non-daemon workers by default, so a bare ``destroy()``
             can leave the process alive for the duration of one more
             hash per active worker.
        """
        import os as _os

        if self._closing and self._moving_files():
            return                      # asked already
        if self._moving_files() and not self._ask_to_close():
            return

        try:
            self._keep_review_choices()
        except Exception as exc:
            print(f"[main] ticks not saved on close: {exc}", file=sys.stderr)

        # 1. Signal stop to every known background task.
        for flag_attr in ("_stop_flag", "_custom_stop_flag"):
            flag = getattr(self, flag_attr, None)
            if flag is not None:
                try:
                    flag[0] = True
                except Exception:
                    pass
        for pause_attr in ("_pause_flag", "_custom_pause_flag"):
            flag = getattr(self, pause_attr, None)
            if flag is not None:
                try:
                    flag[0] = False
                except Exception:
                    pass
        # Library tab keeps its own per-scan stop flags.
        lib_ctrl = getattr(self, "_library_ctrl", None)
        if lib_ctrl is not None:
            try:
                lib_ctrl.request_stop()
            except Exception:
                pass

        # 2. Cancel any pending Tk timers.
        for attr in ("_estimate_after_id",
                     "_heartbeat_after_id", "_custom_estimate_after_id"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

        # 3. Write settings that were changed in the last half second.
        try:
            if self._save_after_id is not None:
                self.root.after_cancel(self._save_after_id)
                self._save_settings_now()
        except Exception as exc:
            print(f"[main] settings not saved on close: {exc}", file=sys.stderr)

        # 4. Destroy the window so the user sees immediate feedback.
        try:
            self.root.destroy()
        except Exception:
            pass

        # 5. Hard-exit so ThreadPoolExecutor's non-daemon workers can't keep
        # the process alive.  Stop flags set in step 1 gave them a clean
        # checkpoint; any still mid-hash are terminated by the OS.
        _os._exit(0)

    # ── Startup update notification ───────────────────────────────────────

    def _check_for_updates_on_startup(self) -> None:
        """
        Background GitHub-Releases check that fires a modal popup if a newer
        version is available and the user hasn't clicked "Skip This Version".

        Runs ~3 s after window-deiconify so the main UI feels instant; the
        actual HTTP request happens on a daemon thread, the popup is shown
        on the Tk main thread via root.after(0, …).

        No-op when ``Settings.auto_update`` is False or when the network
        request fails (offline, GitHub down, parse error — all silent).
        """
        if not self.auto_update_var.get():
            return

        def _worker() -> None:
            import time as _time
            _time.sleep(3)   # let the main window finish drawing
            try:
                from about_tab import check_once
                result = check_once()
            except Exception:
                return
            if not result or not result.get("url"):
                return                                      # offline or up-to-date
            new_ver = result["version"]
            skipped = list(getattr(self.settings, "skipped_update_versions", []) or [])
            if new_ver in skipped:
                return                                      # user opted out for this version
            try:
                if not self.root.winfo_exists():
                    return
                self.root.after(0, lambda: self._show_update_prompt(
                    new_ver, result.get("url"), result.get("notes", "")
                ))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _show_update_prompt(self, new_version: str, url: str | None, notes: str) -> None:
        """
        Modal popup announcing a newer version on GitHub.

        Three actions:
          • Download Now      → opens the .exe asset URL (or releases page)
          • Remind Me Later   → closes the dialog, will re-prompt next start
          • Skip This Version → records the version in settings so it's never
                                announced again until a still-newer one ships
        """
        from about_tab import APP_VERSION as _CUR_VER, GITHUB_URL as _GH_URL

        # Guard: don't stack popups if one is already open
        if getattr(self, "_update_prompt_open", False):
            return
        self._update_prompt_open = True

        win = tk.Toplevel(self.root)
        win.title("Update available")
        win.configure(bg=_CARD_BG)
        win.resizable(False, False)
        win.transient(self.root)
        try:
            _ico = _find_ico()
            if _ico:
                win.iconbitmap(str(_ico))
        except Exception:
            pass

        def _on_close() -> None:
            self._update_prompt_open = False
            try:
                win.grab_release()
            except Exception:
                pass
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_close)

        # ── Hero header ────────────────────────────────────────────────────
        hero = tk.Frame(win, bg=_M_HEADER_BG, padx=24, pady=16)
        hero.pack(fill=tk.X)
        tk.Label(hero, text="🎉  A new version is available!",
                 font=("Segoe UI", 14, "bold"),
                 bg=_M_HEADER_BG, fg="#FFFFFF").pack(anchor=tk.W)
        tk.Label(hero,
                 text=f"You have {_CUR_VER}  →  Latest is {new_version}",
                 font=("Segoe UI", 10),
                 bg=_M_HEADER_BG, fg=_M_HEADER_SUB).pack(anchor=tk.W, pady=(4, 0))

        # ── Body ───────────────────────────────────────────────────────────
        body = tk.Frame(win, bg=_CARD_BG, padx=24, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(body, text="What's new",
                 font=("Segoe UI", 10, "bold"),
                 bg=_CARD_BG, fg=_M_TEXT1).pack(anchor=tk.W)

        notes_frame = tk.Frame(body, bg=_M_DETAIL_BG, highlightthickness=1,
                                highlightbackground=_M_DIVIDER)
        notes_frame.pack(fill=tk.BOTH, expand=True, pady=(6, 12))

        notes_text = tk.Text(notes_frame, wrap=tk.WORD, relief=tk.FLAT,
                             padx=10, pady=8, bg=_M_DETAIL_BG, fg=_M_TEXT2,
                             font=("Segoe UI", 9), height=10, width=60)
        notes_sb = ttk.Scrollbar(notes_frame, orient=tk.VERTICAL,
                                  command=notes_text.yview)
        notes_text.configure(yscrollcommand=notes_sb.set)
        notes_sb.pack(side=tk.RIGHT, fill=tk.Y)
        notes_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        notes_text.insert("1.0", (notes or "(No release notes provided.)").strip())
        notes_text.configure(state=tk.DISABLED)

        # ── Action buttons ─────────────────────────────────────────────────
        btn_row = tk.Frame(win, bg=_CARD_BG, padx=24, pady=18)
        btn_row.pack(fill=tk.X)

        def _do_download() -> None:
            target = url or _GH_URL + "/releases/latest"
            try:
                webbrowser.open(target)
            except Exception:
                pass
            _on_close()

        def _do_skip() -> None:
            try:
                skipped = list(getattr(self.settings, "skipped_update_versions", []) or [])
                if new_version not in skipped:
                    skipped.append(new_version)
                    self.settings.skipped_update_versions = skipped
                    save_settings(self.settings, SETTINGS_PATH)
            except Exception:
                pass
            _on_close()

        # Right-aligned: Skip | Later | [Download]
        skip_btn  = _mat_btn(btn_row, "Skip This Version", _do_skip,
                              _M3_SURFACE3, fg=_M_TEXT2, font_size=9)
        later_btn = _mat_btn(btn_row, "Remind Me Later", _on_close,
                              _M3_SURFACE3, fg=_M_TEXT2, font_size=9)
        dl_btn    = _mat_btn(btn_row, f"⬇  Download {new_version}",
                              _do_download, _BTN_PRIMARY, font_size=9)

        dl_btn.pack(side=tk.RIGHT)
        later_btn.pack(side=tk.RIGHT, padx=(0, 8))
        skip_btn.pack(side=tk.RIGHT, padx=(0, 8))

        # Centre on parent window
        win.update_idletasks()
        try:
            pw = self.root.winfo_width()  or 1160
            ph = self.root.winfo_height() or 800
            px = self.root.winfo_rootx()
            py = self.root.winfo_rooty()
            ww = win.winfo_width()
            wh = win.winfo_height()
            x = px + (pw - ww) // 2
            y = py + (ph - wh) // 3
            win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except Exception:
            pass

        win.grab_set()
        dl_btn.focus_set()

    # ── rawpy installer ───────────────────────────────────────────────────

    def _install_rawpy(self) -> None:
        import subprocess
        if getattr(sys, "frozen", False):
            # In the frozen build sys.executable is ImageDeduper.exe itself, so
            # "-m pip install" would just relaunch the app. RAW support ships
            # bundled; if rawpy is missing here the installation is damaged.
            error_handler.show_info(
                self.root, "RAW Support",
                "RAW support is built into the installed app and cannot be "
                "added with pip.\n\nIf RAW files are not being processed, "
                "please reinstall Image Deduper — the installation may be "
                "damaged.",
            )
            return
        win = tk.Toplevel(self.root)
        win.title("Installing rawpy…")
        win.geometry("480x220")
        win.grab_set()
        win.resizable(False, False)
        ttk.Label(win, text="Installing rawpy via pip…",
                  font=("Segoe UI", 10, "bold")).pack(pady=(18, 6))
        log = tk.Text(win, height=6, state=tk.DISABLED,
                      font=("Consolas", 8), relief=tk.FLAT, bg=_M_DETAIL_BG)
        log.pack(fill=tk.BOTH, expand=True, padx=12)
        close_btn = ttk.Button(win, text="Close", state=tk.DISABLED, command=win.destroy)
        close_btn.pack(pady=8)

        def _append(text: str) -> None:
            log.config(state=tk.NORMAL)
            log.insert(tk.END, text)
            log.see(tk.END)
            log.config(state=tk.DISABLED)

        def _run() -> None:
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "rawpy"],
                    capture_output=True, text=True,
                )
                out  = (proc.stdout + proc.stderr).strip()
                success = proc.returncode == 0
            except Exception as exc:
                out     = str(exc)
                success = False

            def _done() -> None:
                _append(out + "\n")
                if success:
                    _append("\nrawpy installed! Restart the app to enable RAW support.\n")
                else:
                    _append("\nInstallation failed. Check your Python/pip setup.\n")
                close_btn.config(state=tk.NORMAL)

            win.after(0, _done)

        threading.Thread(target=_run, daemon=True).start()


# ── entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    from single_instance import SingleInstance
    si = SingleInstance()
    if si.is_secondary():
        si.signal_and_exit()   # focus the first window, then exit immediately

    root = tk.Tk()
    root.withdraw()                          # hide during UI construction
    app  = App(root)
    si.start_listener(root, app.bring_to_front)
    root.update_idletasks()                  # finalise geometry before showing
    root.deiconify()                         # show fully-built window
    root.mainloop()
    si.cleanup()


if __name__ == "__main__":
    main()
