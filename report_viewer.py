"""
report_viewer.py — In-app report viewer with Material Design, per-group
                   confirmation, calibration-from-review, and revert support.
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable, Iterator, List, Optional

# Limit simultaneous thumbnail-decode threads so we don't spawn hundreds at once
_THUMB_SEMAPHORE = threading.Semaphore(12)

import tkinter as tk
from tkinter import font as tkfont, ttk

try:
    from PIL import Image as PILImage, ImageTk
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

import dialogs as messagebox
import false_positives
import selection_rules
import ui_icons
from info_texts import count_of, HEIC_HINT
from theme import on_colour
from media_decode import open_for_display
from media_formats import is_heif
from scanner import DuplicateGroup, ImageRecord
import error_handler


class _TrueStub:
    """Lightweight stand-in for a tk.BooleanVar that always returns True."""
    __slots__ = ()
    @staticmethod
    def get() -> bool:
        return True

_TRUE_STUB = _TrueStub()


def _norm_path(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _spare_last_copies(groups: list, paths: "list[Path]") -> "list[Path]":
    """Drop repeats from *paths* and make sure no group loses every file.

    One video can be listed twice: as the copy kept in a confirmed group, and
    next to an edited version in a group that needs a decision.  Combined with
    a bulk rule that swaps keep and trash, both groups together could put all
    copies on the list; the kept file is spared then.
    """
    chosen = set(paths)
    for grp in groups:
        if not any(r.path in chosen for r in grp.previews):
            continue
        kept = [r.path for r in grp.originals]
        if kept and all(p in chosen for p in kept):
            chosen.discard(kept[0])
    return [p for p in dict.fromkeys(paths) if p in chosen]


def _split_paths(orig: list, prev: list) -> "tuple[list[str], list[str]]":
    return [str(r.path) for r in orig], [str(r.path) for r in prev]


def restore_splits(groups: list, cache: "Optional[dict]") -> None:
    """Give *groups* the keep / trash split they had in the review.

    The ticks in *cache* count positions, so they only fit that split.  Groups
    loaded from disk again (Night Mode does that) come back with the scan's.
    """
    for idx, (keep, trash) in (cache or {}).get("splits", {}).items():
        if idx >= len(groups):
            continue
        members = {str(r.path): r
                   for r in [*groups[idx].originals, *groups[idx].previews]}
        if set(members) == set(keep) | set(trash):
            groups[idx].originals = [members[p] for p in keep]
            groups[idx].previews = [members[p] for p in trash]


def follow_restored(groups: list, solo: list,
                    restored: "list[tuple[Path, Path, Path]]") -> None:
    """Point the records at the files again after a revert.

    *restored* is what mover.revert_operations() hands out: old place, place
    in the trash, place now (another name when the old one was taken).
    """
    now_at = {}
    for old, trash, now in restored:
        now_at[trash] = now
        if now != old:
            now_at[old] = now
    for rec in [r for g in groups for r in [*g.originals, *g.previews]] + list(solo):
        rec.path = now_at.get(rec.path, rec.path)


def _moved_away(path: Path) -> bool:
    """True when the file is gone but its folder is there.  With the folder
    missing too, a drive is probably not connected, and that has to be said."""
    return not os.path.exists(path) and os.path.isdir(os.path.dirname(path))


def _ticked(groups: list, cache: "Optional[dict]") -> "Iterator[tuple]":
    """(group, its ticked duplicates) for every group that is ticked."""
    group_ticks = (cache or {}).get("groups", {})
    image_ticks = (cache or {}).get("images", {})
    for idx, grp in enumerate(groups):
        sure = not getattr(grp, "is_ambiguous", False)
        if group_ticks.get(idx, sure):
            yield grp, [r for i, r in enumerate(grp.previews)
                        if image_ticks.get(str((idx, "prev", i)), sure)]


def rejected_files(groups: list, cache: "Optional[dict]") -> "set[Path]":
    """Files the user has looked at in the review and does not want moved.
    Empty when there was no review (*cache* is None)."""
    if cache is None:
        return set()
    chosen = {r.path for _g, files in _ticked(groups, cache) for r in files}
    return {r.path for g in groups for r in [*g.originals, *g.previews]} - chosen


def anything_ticked(groups: list, cache: "Optional[dict]", gone: "Iterable[Path]") -> bool:
    """Whether Move Duplicates has something to do.  Asks the disk nothing."""
    gone = set(gone)
    return any(r.path not in gone for _g, files in _ticked(groups, cache) for r in files)


def ticked_groups(groups: list, cache: "Optional[dict]",
                  protected: "Optional[Callable[[Path], bool]]" = None,
                  in_trash: "Iterable[Path]" = ()) -> list:
    """What the review's Move Duplicates would move, as copies of the groups.

    *cache* is ``ReportViewer.export_selection_cache()``, or None when the
    result was never reviewed.  Groups the scan was unsure about only count
    when the user ticked them.  Files that are gone already are left out, and
    so are those *in_trash*: the records follow a moved file there, and moving
    it again would take it away from Revert.
    """
    in_trash = set(in_trash)
    restore_splits(groups, cache)
    picked = [(grp, [r for r in files if not (protected and protected(r.path))])
              for grp, files in _ticked(groups, cache)]
    chosen = set(_spare_last_copies(groups, [r.path for _g, files in picked for r in files]))
    result = []
    for grp, files in picked:
        files = [r for r in files if r.path in chosen and r.path not in in_trash
                 and not _moved_away(r.path)]
        if files:
            part = copy.copy(grp)
            part.previews, part.is_ambiguous = files, False
            result.append(part)
    return result


def _make_checkbox_pair(
    size: int = 22,
    check_fill: str = "#2E7D32",
    check_outline: str = "#1B5E20",
    box_outline: str = "#757575",
    box_fill: str = "#FFFFFF",
) -> "tuple[ImageTk.PhotoImage, ImageTk.PhotoImage]":
    """Render a crisp unchecked/checked checkbox pair at 4× and downscale."""
    from PIL import ImageDraw
    S = size * 4  # supersample factor
    r = int(S * 0.14)  # corner radius

    # ── unchecked ────────────────────────────────────────────────────────
    img = PILImage.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(
        [3, 3, S - 4, S - 4], radius=r,
        outline=box_outline, width=max(3, S // 12), fill=box_fill,
    )
    unchecked = ImageTk.PhotoImage(
        img.resize((size, size), PILImage.LANCZOS))

    # ── checked (green box + white ✓) ────────────────────────────────────
    img = PILImage.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(
        [3, 3, S - 4, S - 4], radius=r,
        fill=check_fill, outline=check_outline, width=max(2, S // 16),
    )
    # ✓  checkmark: left leg from (22%, 52%) → (40%, 72%), right leg → (78%, 24%)
    lw = max(4, S // 8)
    pts = [
        (int(S * 0.22), int(S * 0.52)),
        (int(S * 0.40), int(S * 0.72)),
        (int(S * 0.78), int(S * 0.24)),
    ]
    d.line(pts, fill="white", width=lw, joint="curve")
    # Round the endpoints
    hr = lw // 2
    for px, py in (pts[0], pts[-1]):
        d.ellipse([px - hr, py - hr, px + hr, py + hr], fill="white")
    checked = ImageTk.PhotoImage(
        img.resize((size, size), PILImage.LANCZOS))

    return unchecked, checked


# ── Material Design colour palette (light defaults, overwritten by _apply_theme) ──

_M_BG           = "#F4F4F5"
_M_SURFACE      = "#FFFFFF"
_M_PRIMARY      = "#1565C0"
_M_PRIMARY_DARK = "#0D47A1"
_M_PRIMARY_TINT = "#E8EFF9"
_M_SUCCESS      = "#2E7D32"
_M_SUCCESS_TINT = "#DCEDC8"
_M_ERROR        = "#C62828"
_M_ERROR_TINT   = "#FFCDD2"
_M_WARNING      = "#E65100"
_M_WARNING_TINT = "#FFF3E0"
_M_UNSURE_TINT  = "#FFF3E0"
_M_UNSURE_FG    = "#BF360C"
_M_TRASHED_BG   = "#EEEEEE"
_M_TRASHED_TILE = "#E0E0E0"
_M_PURPLE       = "#6A1B9A"
_M_DIVIDER      = "#DDE1E6"
_M_TEXT1        = "#1B1B1F"
_M_TEXT2        = "#49454F"
_M_TEXT3        = "#79747E"
_M_DISABLED_FG  = "#4F4F53"
_M_SOLO_TINT    = "#E1F5FE"
_M_SOLO_BORDER  = "#01579B"
_M_BROKEN_TINT  = "#FCE4EC"
_M_BROKEN_BDR   = "#AD1457"
_M_MANUAL      = "#3F51B5"
_M_MANUAL_TINT = "#E8EAF6"
_M_MANUAL_HDR  = "#EDE7F6"
_M_MANUAL_DARK = "#4527A0"


def _apply_theme(dark: bool = False) -> None:
    """Overwrite module colours from the theme palette."""
    global _M_BG, _M_SURFACE, _M_PRIMARY, _M_PRIMARY_DARK, _M_PRIMARY_TINT
    global _M_SUCCESS, _M_SUCCESS_TINT, _M_ERROR, _M_ERROR_TINT
    global _M_WARNING, _M_WARNING_TINT, _M_PURPLE, _M_UNSURE_TINT, _M_UNSURE_FG
    global _M_DIVIDER, _M_TEXT1, _M_TEXT2, _M_TEXT3, _M_DISABLED_FG, _M_TRASHED_BG, _M_TRASHED_TILE
    global _M_SOLO_TINT, _M_SOLO_BORDER, _M_BROKEN_TINT, _M_BROKEN_BDR
    global _M_MANUAL, _M_MANUAL_TINT, _M_MANUAL_HDR, _M_MANUAL_DARK
    global _RV_REVERT_BG, _RV_CALIB_BG, _RV_SELECT_BG, _RV_SELECT_FG
    global _RV_HEADER_STATS, _RV_HEADER_BG, _RV_BTN_PRIMARY, _RV_BTN_SUCCESS, _RV_BTN_ERROR
    global _CARD_BG, _ORIG_BG, _PREV_BG, _HEADER_BG, _SERIES_COLOR
    global _SOLO_BG, _BROKEN_BG
    import theme as _t
    p = _t.get_palette(dark)
    _M_BG           = p["BG"]
    _M_SURFACE      = p["CARD_BG"]
    _M_PRIMARY      = p["ACCENT"]
    _M_PRIMARY_DARK = p["ACCENT_DARK"]
    _M_PRIMARY_TINT = p["PRIMARY_TINT"]
    _M_SUCCESS      = p["SUCCESS"]
    _M_SUCCESS_TINT = p["SUCCESS_TINT"]
    _M_ERROR        = p["ERROR"]
    _M_ERROR_TINT   = p["ERROR_TINT"]
    _M_WARNING      = p["WARNING"]
    _M_WARNING_TINT = p["WARNING_TINT"]
    _M_UNSURE_TINT  = p["UNSURE_TINT"]
    _M_UNSURE_FG    = p["UNSURE_FG"]
    _M_TRASHED_BG   = p["SURFACE2"]
    _M_TRASHED_TILE = p["SURFACE3"]
    _M_DIVIDER      = p["DIVIDER"]
    _M_TEXT1        = p["TEXT1"]
    _M_TEXT2        = p["TEXT2"]
    _M_TEXT3        = p["TEXT3"]
    _M_DISABLED_FG  = p["DISABLED_FG"]
    # Report-specific semantic colours — keep readable in both themes
    if dark:
        _M_PURPLE       = "#CE93D8"   # Purple 200
        _M_SOLO_TINT    = "#1A2A33"   # Dark teal tint
        _M_SOLO_BORDER  = "#4FC3F7"   # Light Blue 300
        _M_BROKEN_TINT  = "#2E1A22"   # Dark pink tint
        _M_BROKEN_BDR   = "#F48FB1"   # Pink 200
        _M_MANUAL       = "#9FA8DA"   # Indigo 200
        _M_MANUAL_TINT  = "#1A1D33"   # Dark indigo tint
        _M_MANUAL_HDR   = "#1E1A2E"   # Dark purple tint
        _M_MANUAL_DARK  = "#B39DDB"   # Deep Purple 200
    else:
        _M_PURPLE       = "#6A1B9A"
        _M_SOLO_TINT    = "#E1F5FE"
        _M_SOLO_BORDER  = "#01579B"
        _M_BROKEN_TINT  = "#FCE4EC"
        _M_BROKEN_BDR   = "#AD1457"
        _M_MANUAL       = "#3F51B5"
        _M_MANUAL_TINT  = "#E8EAF6"
        _M_MANUAL_HDR   = "#EDE7F6"
        _M_MANUAL_DARK  = "#4527A0"
    _RV_REVERT_BG    = p["RV_REVERT_BG"]
    _RV_CALIB_BG     = p["RV_CALIB_BG"]
    _RV_SELECT_BG    = p["RV_SELECT_BG"]
    _RV_SELECT_FG    = p["RV_SELECT_FG"]
    _RV_HEADER_STATS = p["RV_HEADER_STATS"]
    _RV_HEADER_BG    = p["HEADER_BG"]
    _RV_BTN_PRIMARY  = p["BTN_PRIMARY"]
    _RV_BTN_ERROR    = p["BTN_ERROR"]
    _RV_BTN_SUCCESS  = p["BTN_SUCCESS"]
    # Legacy aliases
    _CARD_BG      = _M_SURFACE
    _ORIG_BG      = _M_SUCCESS_TINT
    _PREV_BG      = _M_ERROR_TINT
    _HEADER_BG    = _M_PRIMARY
    _SERIES_COLOR = _M_PURPLE
    _SOLO_BG      = _M_SOLO_TINT
    _BROKEN_BG    = _M_BROKEN_TINT


_RV_REVERT_BG    = "#455A64"
_RV_CALIB_BG     = "#5C6BC0"
_RV_SELECT_BG    = "#FFFFFF"
_RV_SELECT_FG    = "#1565C0"
_RV_HEADER_STATS = "#BBDEFB"
_RV_HEADER_BG    = "#1565C0"
_RV_BTN_PRIMARY  = "#1565C0"
_RV_BTN_ERROR    = "#C62828"
_RV_BTN_SUCCESS  = "#2E7D32"

_THUMB_SIZE = 156

# Working size for frames cached in _video_frame_cache. Must stay >= the
# largest thumbnail rendered from the cache (currently _THUMB_SIZE).
_VIDEO_CACHE_THUMB_PX = 384

# Max distinct videos held in _video_frame_cache at once (LRU-evicted beyond
# this). Frames are downscaled to _VIDEO_CACHE_THUMB_PX (~50-150 KB each), so
# 200 entries is a generous bound (~10-30 MB) that comfortably spans several
# review pages while still capping memory on a scan with thousands of videos.
_VIDEO_FRAME_CACHE_MAX = 200

# Keep legacy aliases used elsewhere
_CARD_BG    = _M_SURFACE
_ORIG_BG    = _M_SUCCESS_TINT
_PREV_BG    = _M_ERROR_TINT
_HEADER_BG  = _M_PRIMARY
_SERIES_COLOR = _M_PURPLE
_SOLO_BG    = _M_SOLO_TINT
_BROKEN_BG  = _M_BROKEN_TINT


# ── helper: info popup ────────────────────────────────────────────────────────

_INFO_TEXTS = {
    "same_image": (
        "Same Image — confirm duplicate",
        "Press this button when all images in this group are confirmed to be the same photo "
        "(original + compressed / resized copies).\n\n"
        "Confirming helps the Calibrate from Review feature learn what correct matches look like. "
        "Confirmed groups are shown with a green border.",
    ),
    "wrong_group": (
        "Wrong Group — incorrect match",
        "Press this button when the app wrongly grouped photos that are actually DIFFERENT scenes "
        "or different photos.\n\n"
        "Marking a group as wrong helps the Calibrate from Review feature avoid similar mistakes. "
        "Wrong groups are shown with a red border.",
    ),
    "different_image": (
        "Different image",
        "Uncheck this image to mark it as a DIFFERENT photo — it does not actually belong to this "
        "duplicate group.\n\n"
        "Unchecked images will be treated as independent originals when you use "
        "'Calibrate from Review'.",
    ),
    "calibrate_review": (
        "Calibrate from Review",
        "Uses your manual review choices to automatically improve the detection settings.\n\n"
        "Before clicking this button:\n"
        "  ✓  Check groups where all images are real duplicates\n"
        "  ✗  Uncheck groups where photos were wrongly matched\n"
        "  ✗  Uncheck individual images that don't belong in a group\n\n"
        "The app will create a calibration dataset from your choices and run the 3-round "
        "calibration search to find the best threshold and ratio for your library.",
    ),
}

def _show_info(parent: tk.Widget, key: str) -> None:
    title, text = _INFO_TEXTS.get(key, ("Help", "No help text available."))
    win = tk.Toplevel(parent)
    win.title(title)
    win.geometry("480x260")
    win.grab_set()
    win.resizable(False, False)
    win.configure(bg=_M_SURFACE)
    tk.Label(win, text=title, font=("Segoe UI", 11, "bold"),
             bg=_M_SURFACE, fg=_M_TEXT1).pack(anchor=tk.W, padx=16, pady=(14, 4))
    tk.Frame(win, height=1, bg=_M_DIVIDER).pack(fill=tk.X, padx=16, pady=(0, 8))
    txt = tk.Text(win, wrap=tk.WORD, padx=14, pady=8, relief=tk.FLAT,
                  bg=_M_SURFACE, fg=_M_TEXT2, font=("Segoe UI", 9))
    txt.insert("1.0", text)
    txt.config(state=tk.DISABLED)
    txt.pack(fill=tk.BOTH, expand=True, padx=4)
    _mat_btn(win, "Close", win.destroy, _RV_BTN_PRIMARY).pack(pady=10)
    win.bind("<Escape>", lambda _e: win.destroy())


def _tkframe(parent, bg, **kw) -> tk.Frame:
    """Create tk.Frame and apply bg via configure (ttkbootstrap-safe)."""
    f = tk.Frame(parent, **kw)
    f.configure(bg=bg)
    return f


def _tklabel(parent, bg, fg=None, **kw) -> tk.Label:
    """Create tk.Label and apply bg/fg via configure (ttkbootstrap-safe)."""
    lbl = tk.Label(parent, **kw)
    cfg = {"bg": bg}
    if fg:
        cfg["fg"] = fg
    lbl.configure(**cfg)
    return lbl


def _mat_btn(
    parent: tk.Widget,
    text: str,
    command: Callable,
    bg: str,
    fg: str = "#FFFFFF",
    font_size: int = 9,
    **kw,
) -> tk.Button:
    """Flat Material-style button."""
    # Strip state from kw so we can apply it properly via _mat_disable
    initial_disabled = kw.pop("state", None) == tk.DISABLED

    btn = tk.Button(
        parent, text=text, command=command,
        relief=tk.FLAT, bd=0,
        font=("Segoe UI", font_size, "bold"),
        cursor="hand2", **kw,
    )
    # Apply colors after creation (ttkbootstrap patches tk.Button constructor)
    btn.configure(bg=bg, fg=fg, activebackground=_darken_color(bg),
                  activeforeground=fg, padx=11, pady=4)
    # Which button the keyboard is on; dark on light bars, white on dark ones.
    # The padding is a pixel less for it, so the size stays the same.
    around = str(parent.cget("bg"))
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

    ui_icons.decorate(btn, font_size)
    if initial_disabled:
        _mat_disable(btn)
    return btn


def _mat_enable(btn: tk.Button) -> None:
    btn.configure(state=tk.NORMAL, bg=btn._mat_bg, fg=btn._mat_fg,
                  activebackground=_darken_color(btn._mat_bg),
                  activeforeground=btn._mat_fg, cursor="hand2")


def _mat_disable(btn: tk.Button) -> None:
    btn.configure(state=tk.DISABLED, bg=_M_DIVIDER, fg=_M_DISABLED_FG,
                  disabledforeground=_M_DISABLED_FG, cursor="")


def _darken_color(hex_color: str) -> str:
    """Return a slightly darker shade of a hex color."""
    try:
        r = int(hex_color[1:3], 16)
        g = int(hex_color[3:5], 16)
        b = int(hex_color[5:7], 16)
        factor = 0.85
        r, g, b = int(r * factor), int(g * factor), int(b * factor)
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return hex_color


def _composite_duration_label(
    img: "PILImage.Image", duration_s: float
) -> "PILImage.Image":
    """Draw a semi-transparent duration label (e.g. '0:42') in the top-left corner.

    Returns the composited image.  Never raises; returns *img* unchanged on any
    error (e.g. when Pillow ImageDraw is unavailable).
    """
    try:
        from PIL import ImageDraw
        w, h = img.size
        minutes = int(duration_s // 60)
        seconds = int(duration_s % 60)
        label = f"{minutes}:{seconds:02d}"

        font_size = max(10, min(w, h) // 8)
        # Approximate char width to size the pill background
        char_w = int(font_size * 0.6)
        pad_x, pad_y = 4, 2
        pill_w = len(label) * char_w + pad_x * 2
        pill_h = font_size + pad_y * 2

        overlay = PILImage.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        d.rounded_rectangle(
            [4, 4, 4 + pill_w, 4 + pill_h],
            radius=3, fill=(0, 0, 0, 160),
        )
        d.text((4 + pad_x, 4 + pad_y), label, fill=(255, 255, 255, 230))

        base = img.convert("RGBA")
        base.alpha_composite(overlay)
        return base.convert("RGB")
    except Exception:
        return img


def _composite_play_badge(img: "PILImage.Image") -> "PILImage.Image":
    """Draw a semi-transparent ▶ play badge in the bottom-right corner of *img*.

    Returns the composited image.  Never raises; returns *img* unchanged on any
    error (e.g. when Pillow ImageDraw is unavailable).
    """
    try:
        from PIL import ImageDraw, ImageFont
        w, h = img.size
        badge_size = max(18, min(w, h) // 5)
        margin = max(4, badge_size // 4)
        bx = w - badge_size - margin
        by = h - badge_size - margin

        # Semi-transparent dark circle
        overlay = PILImage.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        d.ellipse(
            [bx, by, bx + badge_size, by + badge_size],
            fill=(0, 0, 0, 140),
        )
        # ▶ triangle: centred inside the circle
        cx = bx + badge_size // 2
        cy = by + badge_size // 2
        r = badge_size // 3
        pts = [
            (cx - r // 2, cy - r),
            (cx - r // 2, cy + r),
            (cx + r, cy),
        ]
        d.polygon(pts, fill=(255, 255, 255, 220))

        base = img.convert("RGBA")
        base.alpha_composite(overlay)
        return base.convert("RGB")
    except Exception:
        return img


def _info_btn(parent: tk.Widget, key: str, bg: str = _M_SURFACE) -> tk.Button:
    """Small ⓘ info button (Material-style, same bg as parent)."""
    btn = tk.Button(
        parent, text=" ⓘ ", command=lambda k=key: _show_info(parent.winfo_toplevel(), k),
        relief=tk.FLAT, bd=0, padx=2, pady=2,
        font=("Segoe UI", 9), cursor="hand2",
    )
    btn.configure(bg=bg, fg=_M_PRIMARY, activebackground=bg, activeforeground=_M_PRIMARY_DARK)
    return btn


def _detail_text(rec: ImageRecord) -> str:
    """Size line under a thumbnail; videos add their length."""
    dims = f"{rec.width}×{rec.height}" if rec.width else ""
    length = rec.length_label() if getattr(rec, "is_video", False) else ""
    return "  ".join(p for p in (dims, length, rec.size_label()) if p)


def _fit_text(widget: tk.Widget, text: str, width: int) -> str:
    """Shorten *text* in the middle until it is at most *width* px wide."""
    font = tkfont.Font(font=widget.cget("font"))
    if width <= 1 or font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)                       # characters kept
    while lo < hi:
        mid = (lo + hi + 1) // 2
        head = mid // 3
        if font.measure(text[:head] + "…" + text[len(text) - (mid - head):]) <= width:
            lo = mid
        else:
            hi = mid - 1
    head = lo // 3
    return text[:head] + "…" + text[len(text) - (lo - head):]


def _fit_parts(widget: tk.Widget, parts: "list[str]", width: int) -> str:
    """As many whole *parts* as fit, from the left; "…" stands for the rest."""
    font = tkfont.Font(font=widget.cget("font"))
    for n in range(len(parts), 0, -1):
        text = "  ·  ".join(parts[:n] + (["…"] if n < len(parts) else []))
        if width <= 1 or font.measure(text) <= width:
            return text
    return _fit_text(widget, parts[0], width) if parts else ""


def _fit_path(widget: tk.Widget, text: str, width: int) -> str:
    """Shorten the path in "Label: path" from its start; its end says most."""
    font = tkfont.Font(font=widget.cget("font"))
    label, colon, path = text.partition(": ")
    if width <= 1 or not colon or font.measure(text) <= width:
        return _fit_text(widget, text, width)
    folders = Path(path).parts
    for start in (label, label.split()[0]):
        for n in range(1, len(folders)):
            short = f"{start}: …{os.sep}" + os.sep.join(folders[n:])
            if font.measure(short) <= width:
                return short
    return _fit_text(widget, text, width)


# Widgets that use the arrow keys themselves.
_KEEP_THEIR_KEYS = {"Entry", "TEntry", "TCombobox", "Text", "Listbox", "Spinbox",
                    "TSpinbox", "Scale", "TScale", "Radiobutton", "TRadiobutton",
                    "Treeview", "Menu"}


def _listen_for_keys(viewer: "ReportViewer") -> None:
    """Send scroll and page keys of the window to the review on screen.

    Bound once per window: Scan and Compare Scan have a review each, and every
    look at one builds a new one.
    """
    top = viewer.winfo_toplevel()
    viewers = getattr(top, "_reviews", None)
    if viewers is None:
        viewers = top._reviews = []         # type: ignore[attr-defined]

        def _pressed(event: tk.Event) -> "Optional[str]":
            viewers[:] = [v for v in viewers if v.winfo_exists()]
            shown = next((v for v in viewers if v.winfo_ismapped()), None)
            try:
                kind = event.widget.winfo_class()
                own = kind in _KEEP_THEIR_KEYS or (
                    kind == "TNotebook" and event.keysym in ("Left", "Right"))
            except (AttributeError, tk.TclError):   # an open drop-down list
                own = True
            if shown is None or own:
                return None
            shown._on_key(event.keysym)
            return "break"
        for key in ("Up", "Down", "Prior", "Next", "Home", "End", "Left", "Right"):
            top.bind(f"<{key}>", _pressed, add="+")
    viewers.append(viewer)


def _bind_tooltip(widget: tk.Widget, text: "str | Callable[[], str]") -> None:
    """Show *text* in a small borderless popup on hover, hide it on leave.

    Mantis #2747: an ambiguous video group's badge said THAT it was
    unconfirmed but never WHY (extraction failed vs. checked-and-
    inconclusive), even though find_video_duplicates already knows
    internally. A hover tooltip surfaces it without needing new dialog
    plumbing or a wider badge that would crowd the group header row.

    No-op if *text* is falsy, so callers can bind unconditionally for
    every badge and only groups that actually set a reason get a tooltip.
    """
    if not text:
        return

    state: "dict[str, Optional[tk.Toplevel]]" = {"win": None}

    def _show(event: "tk.Event") -> None:
        if state["win"] is not None:
            return
        win = tk.Toplevel(widget)
        win.wm_overrideredirect(True)
        win.wm_attributes("-topmost", True)
        win.wm_geometry(f"+{event.x_root + 12}+{event.y_root + 12}")
        tk.Label(
            win, text=text() if callable(text) else text,
            justify=tk.LEFT, wraplength=320,
            bg="#FFFFE0", fg="#000000", font=("Segoe UI", 8),
            relief=tk.SOLID, borderwidth=1, padx=6, pady=4,
        ).pack()
        state["win"] = win

    def _hide(_event: "tk.Event" = None) -> None:
        if state["win"] is not None:
            try:
                state["win"].destroy()
            except Exception:
                pass
            state["win"] = None

    widget.bind("<Enter>", _show, add="+")      # buttons have a hover colour
    widget.bind("<Leave>", _hide, add="+")
    widget.bind("<Destroy>", _hide, add="+")


def _clamp_popup_x(x: int, menu_width: int, screen_width: int) -> int:
    """Slide a popup menu's left edge left just enough to stay fully on
    screen, without ever pushing it past the LEFT edge either.

    Mantis #2662: tk_popup does not auto-reposition on Windows, and the
    "Keep..." button is the rightmost widget in its nav bar -- on a
    maximized window near the screen's right edge, the unclamped popup can
    render partially off-screen. A pure function, deliberately: the
    geometry math is what needs to be right, and it's directly testable
    without a real window, menu, or screen.
    """
    if menu_width <= 0 or screen_width <= 0:
        return x   # nothing to clamp against; leave the caller's position alone
    return max(0, min(x, screen_width - menu_width))


# ── main viewer ───────────────────────────────────────────────────────────────

def _fill_rows(grid: tk.Frame) -> None:
    """Put as many tiles in a row of *grid* as its width has room for, now and
    whenever the window is resized.  A tile beyond the edge cannot be reached:
    the review only scrolls up and down."""
    tiles = sorted(grid.grid_slaves(),
                   key=lambda t: (int(t.grid_info()["row"]), int(t.grid_info()["column"])))
    laid_out = [0]

    def _lay_out(_event=None) -> None:
        width = grid.winfo_width()
        if width <= 1 or not tiles:
            return
        # 8 = the space between two tiles
        per_row = max(1, width // (max(t.winfo_reqwidth() for t in tiles) + 8))
        if per_row == laid_out[0]:
            return
        laid_out[0] = per_row
        for n, tile in enumerate(tiles):
            tile.grid_configure(row=n // per_row, column=n % per_row)

    grid.bind("<Configure>", _lay_out)
    for tile in tiles:
        tile.bind("<Configure>", _lay_out, add="+")


class ReportViewer(tk.Frame):
    """Material-style in-app report viewer with confirmation, calibration-from-review."""

    def __init__(
        self,
        parent: tk.Widget,
        groups: List[DuplicateGroup],
        ops_log_path: Optional[Path] = None,
        on_apply_cb: Optional[Callable] = None,
        moves: "Optional[object]" = None,
        solo_originals: Optional[List[ImageRecord]] = None,
        broken_files: Optional[List[Path]] = None,
        settings=None,
        on_close_cb: Optional[Callable] = None,
        selection_cache: Optional[dict] = None,
        protected: Optional[Callable[[Path], bool]] = None,
        pagination_mode: str = "groups",
        folder_groups: "Optional[dict]" = None,
        out_folder: Optional[str] = None,
        folder_setting: str = "out_folder",
        folder_cb=None,             # gets the folder chosen with "Change Folder"
        threshold_cb=None,          # gets the threshold found by the calibration here
        trash_cb: "Optional[Callable[[list, list], tuple[int, list]]]" = None,
        trash_text: str = "",
    ) -> None:
        """Create the viewer.

        Parameters
        ----------
        pagination_mode : str
            ``"groups"`` (default) — standard N-groups-per-page pagination used by
            Scan and Compare Scan.  All existing behaviour is unchanged.

            ``"per_folder"`` — one page per source folder.  Each page shows a
            folder header with summary statistics followed by the duplicate groups
            that belong to that folder.  Pass the source-folder mapping via
            *folder_groups*.

        folder_groups : dict[str, list[DuplicateGroup]] | None
            Required when *pagination_mode* is ``"per_folder"``.  Maps a
            human-readable folder label (the source-folder path string, or any
            label) to the list of ``DuplicateGroup`` objects for that folder.
            The ``groups`` positional argument should be the flat union of all
            groups in this dict (needed for ``_ensure_group_vars`` bookkeeping).

        trash_cb, trash_text
            For a merge, which has trash folders of its own: moves the files of
            the first list, adds ``(from, to)`` to the second one and returns
            (moved, errors).  The text says where they go.
        """
        super().__init__(parent, bg=_M_BG)

        self._groups          = groups
        self._ops_log_path    = ops_log_path
        self._on_apply_cb     = on_apply_cb
        # Shared with the main window: its "Revert All" knows every file that
        # was moved here, also when this screen is closed before the end.
        from mover import MovedFiles
        self._moves: "MovedFiles" = MovedFiles() if moves is None else moves
        self._solo_originals  = solo_originals or []
        self._broken_files    = broken_files or []
        self._settings        = settings
        self._on_close_cb     = on_close_cb
        self._trash_cb        = trash_cb
        self._trash_text      = trash_text
        self._selection_cache = selection_cache  # restored selection state (or None)
        # Compare Scan: files of the main folder never go to the trash side.
        self._is_protected: Callable[[Path], bool] = protected or (lambda _path: False)
        restore_splits(groups, selection_cache)

        # The viewer's working output folder. Initialized to the scan-time
        # value passed by the caller (regular and compare scans use different
        # settings fields; the settings fallback covers callers with no scan
        # out folder, e.g. the merge viewer). Edits to the settings FIELD
        # after the scan never redirect moves; only the in-viewer
        # "Change Folder" action updates this value.
        self._folder_setting = folder_setting       # what "Change Folder" changes
        self._folder_cb      = folder_cb
        self._threshold_cb   = threshold_cb
        self._out_folder: str = (
            out_folder.strip() if out_folder is not None
            else (settings.out_folder.strip() if settings else "")
        )

        # ── per-folder pagination (Mode B in-app report) ──────────────────
        self._pagination_mode: str = pagination_mode  # "groups" | "per_folder"
        # folder_groups: ordered dict  label → [DuplicateGroup, ...]
        # Built from the caller-supplied mapping (or empty in "groups" mode).
        if pagination_mode == "per_folder" and folder_groups:
            self._folder_labels: list = list(folder_groups.keys())
            self._folder_group_map: dict = dict(folder_groups)
        else:
            self._folder_labels = []
            self._folder_group_map = {}

        # Photo reference storage (prevent GC)
        self._photo_refs: list = []
        # (size, bg, video) -> photo. Deliberately NOT pruned across page
        # cycles: keys are drawn from a small fixed set (a handful of thumb
        # sizes x theme tile colors x video-flag), so the whole cache stays
        # at a few dozen entries of a few KB each for the life of the viewer.
        # Clearing it per page would only force re-rendering the same
        # placeholders on every navigation for no memory benefit.
        self._placeholder_cache: dict[tuple, ImageTk.PhotoImage] = {}

        # In-memory cache for extracted video frames.  Keyed by Path so paging
        # back and forth doesn't re-invoke ffmpeg for a recently-viewed file.
        # Maps path → PIL Image (RGB) or None when extraction was attempted
        # but failed (avoids repeated failed attempts). LRU-bounded via
        # OrderedDict (see _VIDEO_FRAME_CACHE_MAX / _touch_video_frame_cache)
        # so a scan with thousands of videos can't accumulate unbounded
        # memory across page cycles.
        self._video_frame_cache: "OrderedDict[Path, Optional[PILImage.Image]]" = OrderedDict()

        # In-memory cache for video durations (seconds).  Maps path → float or
        # None when ffprobe failed / was not called.
        self._video_duration_cache: dict[Path, "Optional[float]"] = {}

        # Per-group: include checkbox, status, border-frame ref
        # (pre-created for ALL groups so page changes don't lose state)
        self._group_vars: dict[int, tk.BooleanVar] = {}
        self._group_status: dict[int, str] = {}       # "confirmed" | "wrong" | ""
        self._group_border_frames: dict[int, tk.Frame] = {}  # only current page
        self._group_frames: dict[int, tk.Frame] = {}  # outer frame per group card
        self._group_calib_containers: dict[int, tk.Frame] = {}  # calibration button area per group
        self._group_calib_badges: dict[int, tk.Label] = {}     # "In calibration" badge per group
        self._active_traces: list[tuple[tk.BooleanVar, str]] = []  # (var, trace_id) for cleanup

        # True right after a Select All that left out unsure groups.
        self._select_all_again = False

        self._calib_base: "Optional[Path]" = None      # temporary folder

        # Applied state — paths successfully moved to trash (populated after apply)
        # "Move Duplicates" on the results screen points the records at the
        # trash, this screen leaves them: both places count as moved.
        self._trashed_paths: set[Path] = (
            set(self._moves.everything()) | set(self._moves.in_trash().values()))

        # Manual trash selection (from originals / solo images)
        self._manual_trash_selected: set[Path] = set()
        self._manual_trashed_items: list[dict] = []   # {"original": Path, "trash": Path, "rec": Optional[ImageRecord]}
        self._manual_trash_tile_frames: dict[Path, tk.Frame] = {}  # selectable tile refs

        # Per-image: belongs-to-group checkbox  (group_idx, role, img_idx) → BoolVar
        self._image_vars: dict[tuple, tk.BooleanVar] = {}

        # Solo original checkboxes
        self._solo_vars: dict[int, tk.BooleanVar] = {}

        # Groups flagged for false-positive calibration
        self._fp_calib_groups: set[int] = set()

        # The scanner's own keep/trash split per group index, captured the
        # first time a bulk rule runs so "Reset to scan result" can undo it.
        self._pristine_split: dict[int, tuple[list, list]] = {}
        for i, (keep, trash) in (selection_cache or {}).get("pristine", {}).items():
            members = {str(r.path): r for r in
                       (groups[i].originals + groups[i].previews if i < len(groups) else [])}
            if set(members) == set(keep) | set(trash):
                self._pristine_split[i] = ([members[p] for p in keep],
                                           [members[p] for p in trash])

        # Manual calibration groups (list of path lists, created by user in the review)
        self._manual_calib_groups: list[list[Path]] = []
        self._manual_group_vars: dict[int, tk.BooleanVar] = {}    # per-manual-group include checkbox
        self._manual_used_paths: set[Path] = set()                 # paths assigned to manual groups or unsorted
        self._manual_selected_paths: set[Path] = set()             # currently selected tile paths
        self._manual_tile_frames: dict[Path, tk.Frame] = {}        # path → tile frame
        self._unsorted_paths: list[Path] = []                      # images removed from manual groups
        self._solo_visible_paths: list[Path] = []                  # ordered visible solo paths (for shift-select)
        self._last_solo_click_path: Optional[Path] = None          # anchor for shift-click range

        # Pagination
        self._current_page: int = 0
        self._page_size: int = (settings.report_page_size
                                if settings and hasattr(settings, "report_page_size")
                                else 100)

        # Deferred thumbnail loading
        self._pending_thumbs: list[tuple] = []  # (path, label, max_px, grayscale) queued during build
        self._thumb_batch_id: int = 0           # bumped on page change to cancel stale loads

        # O(1) path → record lookup (built once; replaces O(n) linear scan in _path_to_record).
        # Guard against None originals/previews so a single corrupted group never
        # prevents the viewer from initialising (mirrors the per-card resilience pattern).
        self._record_by_path: dict[Path, ImageRecord] = {
            r.path: r
            for g in groups
            for r in (g.originals or []) + (g.previews or [])
        }
        self._record_by_path.update({r.path: r for r in self._solo_originals})

        self._build_ui()

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._setup_style()
        self._create_checkbox_images()

        # ── Header bar ────────────────────────────────────────────────────
        hdr = _tkframe(self, bg=_RV_HEADER_BG)
        hdr.pack(fill=tk.X)
        self._header_frame = hdr  # saved for revert-frame packing

        if self._on_close_cb:
            _mat_btn(hdr, "◀  Back to Results", self._on_close_cb,
                     _RV_HEADER_BG, fg=_RV_HEADER_STATS, font_size=9,
                     ).pack(side=tk.LEFT, padx=(12, 0), pady=8)

        _tklabel(
            hdr, bg=_RV_HEADER_BG, fg="#FFFFFF", text="Review Scan Results",
            font=("Segoe UI", 14, "bold"),
        ).pack(side=tk.LEFT, padx=18, pady=12)

        n_groups   = len(self._groups)
        n_sure, n_unsure = (sum(len(g.previews) for g in self._groups
                                if bool(getattr(g, "is_ambiguous", False)) == unsure)
                            for unsure in (False, True))
        n_series   = sum(1 for g in self._groups if g.is_series)
        parts = [count_of(n_groups, "group"), count_of(n_sure, "duplicate")]
        if n_unsure:
            parts.append(f"{n_unsure:,} possible {'copy' if n_unsure == 1 else 'copies'}")
        if n_series:
            parts.append(f"{n_series} series")
        if self._solo_originals:
            parts.append(f"{len(self._solo_originals)} unique")
        if self._broken_files:
            parts.append(f"{len(self._broken_files)} broken")
        # Right side of header: status, revert, apply
        self._status_lbl = _tklabel(hdr, bg=_RV_HEADER_BG, fg=_RV_HEADER_STATS,
                                    text="", font=("Segoe UI", 9))

        # Revert buttons — always created, revealed only after first successful apply
        self._revert_frame = _tkframe(hdr, bg=_RV_HEADER_BG)
        self._revert_selected_btn = _mat_btn(
            self._revert_frame, "↩  Revert Selected", self._on_revert_selected, _RV_REVERT_BG)
        self._revert_selected_btn.pack(side=tk.LEFT, padx=4)
        self._revert_all_btn = _mat_btn(
            self._revert_frame, "↩  Revert All", self._on_revert_all, _RV_REVERT_BG)
        self._revert_all_btn.pack(side=tk.LEFT, padx=4)
        # Do NOT pack _revert_frame yet — only shown after _on_apply_done succeeds

        self._apply_btn = _mat_btn(hdr, "📦  Move Duplicates", self._on_apply, _RV_BTN_SUCCESS)
        self._apply_btn.pack(side=tk.RIGHT, padx=(4, 12), pady=8)

        # Change Folder button — lets user redirect trash before applying
        self._change_folder_btn = _mat_btn(
            hdr, "📁  Change Folder", self._on_change_folder,
            _RV_HEADER_BG, fg=_RV_HEADER_STATS, font_size=9)
        self._change_folder_btn.pack(side=tk.RIGHT, padx=(0, 4), pady=8)
        if self._trash_cb is not None:
            _mat_disable(self._change_folder_btn)
        # Left of the buttons, or every message would push them aside.
        self._status_lbl.pack(side=tk.RIGHT, padx=12)

        # The numbers, and below them where "Move Duplicates" puts the files.
        # Side by side they did not fit, and the path was cut off mid-word.
        info = _tkframe(hdr, bg=_RV_HEADER_BG)
        info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 12))
        self._header_info = info        # gives way to the Revert buttons
        self._number_parts = parts
        self._numbers_text = "  ·  ".join(parts)
        self._numbers_lbl = _tklabel(
            info, bg=_RV_HEADER_BG, fg=_RV_HEADER_STATS,
            text=self._numbers_text, font=("Segoe UI", 9), anchor=tk.W, width=1)
        self._numbers_lbl.pack(fill=tk.X)
        _bind_tooltip(self._numbers_lbl, self._numbers_text)
        _bind_tooltip(self._change_folder_btn,
                      lambda: f"{self._numbers_text}\n{self._destination_text()}")
        self._trash_folder_lbl = _tklabel(
            info, bg=_RV_HEADER_BG, fg=_RV_HEADER_STATS,
            font=("Segoe UI", 8), anchor=tk.W, width=1)
        self._trash_folder_lbl.pack(fill=tk.X)
        self._trash_folder_lbl.bind("<Configure>", self._show_trash_folder)
        _bind_tooltip(self._trash_folder_lbl, self._destination_text)
        self._show_trash_folder()

        # ── Header separator line ─────────────────────────────────────────
        _tkframe(self, bg=_M_DIVIDER, height=1).pack(fill=tk.X)

        # ── Pagination nav bar ────────────────────────────────────────────
        nav = _tkframe(self, bg=_M_SURFACE, highlightthickness=0)
        nav.pack(fill=tk.X)
        self._nav_bar_frame = nav   # saved for show/hide during inline panels

        # First / Prev / Next / Last buttons (left side)
        self._first_btn = _mat_btn(nav, "◀◀", self._first_page,
                                   _RV_BTN_PRIMARY, font_size=8, state=tk.DISABLED)
        self._first_btn.pack(side=tk.LEFT, padx=(10, 2), pady=4)
        self._prev_btn = _mat_btn(nav, "◀  Prev", self._prev_page,
                                  _RV_BTN_PRIMARY, font_size=8, state=tk.DISABLED)
        self._prev_btn.pack(side=tk.LEFT, padx=(0, 2), pady=4)
        self._next_btn = _mat_btn(nav, "Next  ▶", self._next_page,
                                  _RV_BTN_PRIMARY, font_size=8)
        self._next_btn.pack(side=tk.LEFT, padx=(2, 0), pady=4)
        self._last_btn = _mat_btn(nav, "▶▶", self._last_page,
                                  _RV_BTN_PRIMARY, font_size=8)
        self._last_btn.pack(side=tk.LEFT, padx=(2, 10), pady=4)

        # Packed last: it gives way when the window is too narrow for all of
        # the bar, instead of the "Keep…" button.
        self._page_info_var = tk.StringVar(value="")
        self._page_info_lbl = _tklabel(nav, bg=_M_SURFACE, fg=_M_TEXT2,
                                       font=("Segoe UI", 9), anchor=tk.W, width=1)
        self._page_info_lbl.bind("<Configure>", self._show_page_info)
        self._page_info_var.trace_add("write", lambda *_: self._show_page_info())
        _bind_tooltip(self._page_info_lbl, self._page_info_var.get)

        # Jump-to-unique / back-to-groups toggle button
        self._saved_groups_page: int = 0       # page to restore when leaving unique
        self._saved_groups_scroll: float = 0.0 # scroll position in pixels
        self._on_unique_page: bool = False      # toggle state
        if self._solo_originals:
            self._unique_btn = _mat_btn(
                nav,
                f"★  Unique  ({len(self._solo_originals)})",
                self._toggle_unique_page,
                _M_SOLO_BORDER, font_size=9,
            )
            self._unique_btn.pack(side=tk.LEFT, padx=(0, 4), pady=4)

        # Calibrate False Positives button (hidden until groups are flagged).
        # On a line of its own: in the bar above it got no room at all in a
        # window of the smallest size.
        self._fp_calib_row = _tkframe(self, bg=_M_SURFACE, highlightthickness=0)
        self._fp_calib_btn = _mat_btn(self._fp_calib_row, "🔧  Calibrate False Positives",
                                       self._run_fp_calibration, _RV_CALIB_BG, font_size=8)
        # Don't pack yet — shown by _update_fp_calib_btn when groups are flagged

        # Per-page size selector (right side — dropdown at far right, label to its left)
        self._page_size_var = tk.StringVar(value=str(self._page_size))
        ps_cb = ttk.Combobox(nav, textvariable=self._page_size_var,
                             values=["5", "10", "20", "50"],
                             width=5, state="readonly")
        ps_cb.pack(side=tk.RIGHT, padx=(0, 12))
        _tklabel(nav, bg=_M_SURFACE, fg=_M_TEXT2, text="Per page:",
                 font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=(0, 4))
        self._page_size_var.trace_add("write", self._on_page_size_change)

        # Select All / Select None (right side of nav, before page-size selector)
        _mat_btn(nav, "Select None", self._select_none, _RV_SELECT_BG, fg=_RV_SELECT_FG,
                 ).pack(side=tk.RIGHT, padx=6, pady=4)
        _mat_btn(nav, "Select All", self._select_all, _RV_SELECT_BG, fg=_RV_SELECT_FG,
                 ).pack(side=tk.RIGHT, padx=2, pady=4)

        # Bulk keep-rules ("keep newest" and friends).  A menu rather than a
        # row of buttons: six more buttons would crowd the nav bar out.
        self._bulk_btn = _mat_btn(nav, "Keep\u2026  \u25be",
                                  lambda: self._post_bulk_menu(self._bulk_btn),
                                  _RV_SELECT_BG, fg=_RV_SELECT_FG)
        self._bulk_btn.pack(side=tk.RIGHT, padx=2, pady=4)
        self._page_info_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)

        # ── Divider between nav bar and scroll area ────────────────────────
        _tkframe(self, bg=_M_DIVIDER, height=1).pack(fill=tk.X)
        _tkframe(self, bg=_M_TEXT3, height=1).pack(fill=tk.X)

        # ── Scrollable canvas ─────────────────────────────────────────────
        container = _tkframe(self, bg=_M_BG)
        container.pack(fill=tk.BOTH, expand=True)
        self._canvas_container = container   # saved for show/hide during inline panels

        self._canvas = tk.Canvas(container, bg=_M_BG, highlightthickness=0,
                                yscrollincrement=1)   # 1-pixel granularity for smooth scroll
        scrollbar = ttk.Scrollbar(container, orient=tk.VERTICAL,
                                  command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._inner_frame = _tkframe(self._canvas, bg=_M_BG)
        self._canvas_window = self._canvas.create_window(
            (0, 0), window=self._inner_frame, anchor=tk.NW)

        self._inner_frame.bind("<Configure>", self._on_frame_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)

        # Bind mousewheel directly on the canvas and container — no bind_all so
        # the global mouse input is never intercepted (fixes sensitivity on Windows).
        self._canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._canvas_container.bind("<MouseWheel>", self._on_mousewheel)
        self._inner_frame.bind("<MouseWheel>", self._on_mousewheel)

        _listen_for_keys(self)
        self._canvas.focus_set()

        # Init solo vars; group vars are created lazily per page by _ensure_group_vars
        self._init_vars()
        # Render the first page
        self._render_page(0)
        if self._trashed_paths:             # moved before this screen was opened
            self._update_move_buttons()

    def _setup_style(self) -> None:
        style = ttk.Style()
        try:
            style.configure("TScrollbar", troughcolor=_M_BG, background=_M_PRIMARY)
        except Exception:
            pass

    def _touch_video_frame_cache(self, path: Path, frame=None, _write: bool = False) -> None:
        """Read/write _video_frame_cache with LRU touch + eviction.

        Called from background thumbnail-loader threads, so this only relies
        on individually-atomic dict/OrderedDict operations (no lock) -- worst
        case under a race is an off-by-a-few eviction count, never corruption.
        """
        cache = self._video_frame_cache
        if _write:
            cache[path] = frame
        cache.move_to_end(path)
        while len(cache) > _VIDEO_FRAME_CACHE_MAX:
            try:
                cache.popitem(last=False)
            except KeyError:
                break

    def _get_placeholder(self, size: int, bg: str, video: bool = False) -> "ImageTk.PhotoImage":
        """Return a cached placeholder image of the given pixel size.

        When *video* is True the placeholder has a faint ▶ glyph drawn over it
        so video tiles are visually distinct from image tiles even before the
        frame arrives (or when ffmpeg is unavailable).
        Cached separately from _photo_refs so page changes don't destroy them.
        """
        key = (size, bg, video)
        ph = self._placeholder_cache.get(key)
        if ph is not None:
            return ph
        if _PIL_AVAILABLE:
            try:
                r = int(bg[1:3], 16)
                g = int(bg[3:5], 16)
                b = int(bg[5:7], 16)
            except Exception:
                r, g, b = 240, 240, 240
            img = PILImage.new("RGB", (size, size), (r, g, b))
            if video:
                try:
                    from PIL import ImageDraw
                    d = ImageDraw.Draw(img)
                    cx, cy = size // 2, size // 2
                    tri_r = max(8, size // 4)
                    pts = [
                        (cx - tri_r // 2, cy - tri_r),
                        (cx - tri_r // 2, cy + tri_r),
                        (cx + tri_r, cy),
                    ]
                    # Draw a faint triangle in a contrasting dark/light shade
                    fill_r = max(0, r - 40)
                    fill_g = max(0, g - 40)
                    fill_b = max(0, b - 40)
                    d.polygon(pts, fill=(fill_r, fill_g, fill_b))
                except Exception:
                    pass
            ph = ImageTk.PhotoImage(img)
        else:
            ph = tk.PhotoImage(width=size, height=size)
        self._placeholder_cache[key] = ph
        return ph

    def _create_checkbox_images(self):
        """Create 22x22 checkbox images rendered at 4× for crisp anti-aliasing."""
        if not _PIL_AVAILABLE:
            self._cb_checked = self._cb_unchecked = None
            return
        self._cb_unchecked, self._cb_checked = _make_checkbox_pair(22)

    # ── group card ────────────────────────────────────────────────────────────

    def _build_group_card(self, idx: int, group: DuplicateGroup) -> None:
        self._ensure_group_vars(idx)
        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)
        self._group_frames[idx] = outer

        # ── Calculate applied state for this group ───────────────────────
        prev_paths = [rec.path for rec in group.previews]
        n_prev     = len(prev_paths)
        n_trashed  = sum(1 for p in prev_paths if p in self._trashed_paths)
        # Only count previews whose checkbox is checked (the ones selected for trash)
        n_checked  = sum(
            1 for img_idx in range(n_prev)
            if (self._image_vars.get((idx, "prev", img_idx)) or _TRUE_STUB).get()
        )
        if n_trashed > 0 and n_trashed >= n_checked and n_checked > 0:
            apply_state = "full"    # all selected previews trashed
        elif n_trashed > 0:
            apply_state = "partial" # some selected previews trashed
        else:
            apply_state = "none"

        # Card with left-colour border
        if idx in self._fp_calib_groups:
            border_color = _M_WARNING
        elif apply_state == "full":
            border_color = _M_SUCCESS
        elif apply_state == "partial":
            border_color = _M_WARNING
        else:
            border_color = _M_PRIMARY

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        left_border = _tkframe(card_wrap, bg=border_color, width=4)
        left_border.pack(side=tk.LEFT, fill=tk.Y)
        self._group_border_frames[idx] = left_border

        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # ── Header ──────────────────────────────────────────────────────
        head = _tkframe(card, bg=_M_PRIMARY_TINT, pady=0)
        head.pack(fill=tk.X)

        g_var = self._group_vars[idx]  # pre-created by _init_vars; preserves state across pages
        _cb_kw = {}
        if self._cb_unchecked and self._cb_checked:
            _cb_kw = dict(image=self._cb_unchecked, selectimage=self._cb_checked,
                          indicatoron=False, bd=0, relief=tk.FLAT, selectcolor=_M_PRIMARY_TINT)
        else:
            _cb_kw = dict(selectcolor=_M_SUCCESS)
        cb = tk.Checkbutton(
            head, variable=g_var,
            command=lambda i=idx: self._on_group_toggle(i),
            **_cb_kw,
        )
        cb.configure(bg=_M_PRIMARY_TINT, activebackground=_M_PRIMARY_TINT)
        cb.pack(side=tk.LEFT, padx=(10, 0), pady=8)

        n_orig = len(group.originals)
        _is_video_group = any(getattr(r, "is_video", False) for r in group.originals + group.previews)
        _kind = "video" if _is_video_group else "original"
        _unsure = getattr(group, "is_ambiguous", False)
        if _unsure:
            _found = f"{n_prev} possible cop{'ies' if n_prev != 1 else 'y'}"
        else:
            _found = f"{n_prev} duplicate{'s' if n_prev != 1 else ''}"
        lbl = (
            f"Group #{idx + 1}  ·  {n_orig} {_kind}{'s' if n_orig != 1 else ''}"
            f"  ·  {_found}"
        )
        _tklabel(
            head, bg=_M_PRIMARY_TINT, fg=_M_PRIMARY, text=lbl,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=8, pady=8)

        if _is_video_group:
            ui_icons.decorate(_tklabel(
                head, bg="#5C6BC0", fg="#FFFFFF", text="🎬 VIDEO",
                font=("Segoe UI", 8, "bold"),
                padx=8, pady=2,
            ), 8).pack(side=tk.LEFT, padx=4)

        if group.is_series:
            _tklabel(
                head, bg=_M_PURPLE, fg=on_colour(_M_PURPLE), text=" SERIES — all kept ",
                font=("Segoe UI", 8, "bold"),
                padx=6, pady=2,
            ).pack(side=tk.LEFT, padx=4)

        if _unsure:
            _amb_text = (
                " ≈ UNCONFIRMED — verify " if _is_video_group
                else " ≈ UNCERTAIN — verify "
            )
            _amb_badge = _tklabel(
                head, bg=_M_WARNING, fg=on_colour(_M_WARNING), text=_amb_text,
                font=("Segoe UI", 8, "bold"),
                padx=6, pady=2,
            )
            _amb_badge.pack(side=tk.LEFT, padx=4)
            _bind_tooltip(_amb_badge, getattr(group, "ambiguous_reason", ""))

        # Applied state badge
        if apply_state == "full":
            _tklabel(
                head, bg=_M_SUCCESS, fg=on_colour(_M_SUCCESS),
                text=f" ✓ {n_trashed} trashed ",
                font=("Segoe UI", 8, "bold"),
                padx=6, pady=2,
            ).pack(side=tk.LEFT, padx=4)
        elif apply_state == "partial":
            _tklabel(
                head, bg=_M_WARNING, fg=on_colour(_M_WARNING),
                text=f" ⚠ {n_trashed}/{n_checked} trashed ",
                font=("Segoe UI", 8, "bold"),
                padx=6, pady=2,
            ).pack(side=tk.LEFT, padx=4)

        # "In calibration" badge — always created, shown/hidden dynamically
        calib_badge = _tklabel(head, bg=_M_WARNING, fg=on_colour(_M_WARNING),
                               text=" 📋 In calibration ",
                               font=("Segoe UI", 8, "bold"),
                               padx=6, pady=2)
        if idx in self._fp_calib_groups:
            calib_badge.pack(side=tk.LEFT, padx=4)
        self._group_calib_badges[idx] = calib_badge

        # Calibration toggle container — always created, populated by helper
        calib_btn_frame = _tkframe(head, bg=_M_PRIMARY_TINT)
        calib_btn_frame.pack(side=tk.RIGHT, padx=8, pady=6)
        self._group_calib_containers[idx] = calib_btn_frame
        self._populate_calib_area(idx)

        # Why the scan was not sure, readable without hovering over the badge
        _why = getattr(group, "ambiguous_reason", "") if _unsure else ""
        if _why:
            why_lbl = _tklabel(
                card, bg=_M_UNSURE_TINT, fg=_M_TEXT1, text=_why,
                font=("Segoe UI", 9), justify=tk.LEFT, anchor=tk.W,
                padx=12, pady=6, wraplength=900)
            why_lbl.pack(fill=tk.X)
            why_lbl.bind("<Configure>", lambda e, w=why_lbl: w.configure(
                wraplength=max(200, e.width - 24)))

        # ── Body: originals | separator | previews ───────────────────────
        body = _tkframe(card, bg=_M_SURFACE)
        body.pack(fill=tk.X)

        # Use grid with uniform columns so the divider is always at 50%
        body.columnconfigure(0, weight=1, uniform="half")
        body.columnconfigure(1, weight=0)
        body.columnconfigure(2, weight=1, uniform="half")
        body.rowconfigure(0, weight=1)

        # Originals column — label changes after apply
        orig_col = tk.Frame(body, padx=10, pady=8)
        orig_col.configure(bg=_M_SUCCESS_TINT)
        orig_col.grid(row=0, column=0, sticky="nsew")
        _orig_kind = "Videos" if _is_video_group else "Originals"
        orig_lbl_text = f"{_orig_kind} — kept in place ✓" if apply_state != "none" else f"{_orig_kind} — kept in place"
        _orig_lbl = tk.Label(
            orig_col, text=orig_lbl_text,
            font=("Segoe UI", 8, "bold"),
        )
        _orig_lbl.configure(bg=_M_SUCCESS_TINT, fg=_M_SUCCESS)
        _orig_lbl.pack(anchor=tk.W, pady=(0, 6))

        orig_grid = tk.Frame(orig_col)
        orig_grid.configure(bg=_M_SUCCESS_TINT)
        orig_grid.pack(fill=tk.X)
        for img_idx, rec in enumerate(group.originals):
            key = (idx, "orig", img_idx)
            v = self._image_vars[key]  # pre-created by _init_vars
            tile = self._build_image_tile(orig_grid, rec, v, img_idx % 3, img_idx // 3,
                                          bg=_M_SUCCESS_TINT, show_checkbox=False, group_idx=idx,
                                   # kept here, but moved through another group
                                   trashed=rec.path in self._trashed_paths)
        _fill_rows(orig_grid)

        _tkframe(body, bg=_M_DIVIDER, width=1).grid(row=0, column=1, sticky="ns")

        # Previews column — label and tile state change after apply
        # amber instead of red while nothing is decided yet
        prev_col_bg = (_M_TRASHED_BG if apply_state == "full"
                       else _M_UNSURE_TINT if _unsure else _M_ERROR_TINT)
        prev_col = tk.Frame(body, padx=10, pady=8)
        prev_col.configure(bg=prev_col_bg)
        prev_col.grid(row=0, column=2, sticky="nsew")

        _dup_kind = "Videos" if _is_video_group else "Duplicates"
        _goal = "Recycle Bin" if self._to_bin() else "trash/"
        if apply_state == "full":
            prev_lbl_text = f"{_dup_kind} trashed ✓  →  {_goal}"
            prev_lbl_fg   = _M_TEXT2
        elif apply_state == "partial":
            prev_lbl_text = f"{_dup_kind} — {n_trashed}/{n_checked} trashed  →  {_goal}"
            prev_lbl_fg   = _M_WARNING
        elif _unsure:
            prev_lbl_text = f"Possible copies — tick the ones to move to {_goal}"
            prev_lbl_fg   = _M_UNSURE_FG
        else:
            prev_lbl_text = f"{_dup_kind} to trash  →  {_goal}"
            prev_lbl_fg   = _M_ERROR
        _prev_lbl = tk.Label(
            prev_col, text=prev_lbl_text,
            font=("Segoe UI", 8, "bold"),
        )
        _prev_lbl.configure(bg=prev_col_bg, fg=prev_lbl_fg)
        _prev_lbl.pack(anchor=tk.W, pady=(0, 6))

        prev_grid = tk.Frame(prev_col)
        prev_grid.configure(bg=prev_col_bg)
        prev_grid.pack(fill=tk.X)
        for img_idx, rec in enumerate(group.previews):
            key = (idx, "prev", img_idx)
            v = self._image_vars[key]  # pre-created by _init_vars
            trashed = rec.path in self._trashed_paths
            tile_bg = _M_TRASHED_TILE if trashed else prev_col_bg
            # Same picture size as the original, so the two can be compared
            self._build_image_tile(prev_grid, rec, v, img_idx % 3, img_idx // 3,
                                   bg=tile_bg, trashed=trashed, group_idx=idx)
        _fill_rows(prev_grid)

    # ── per-folder page (Mode B in-app report) ────────────────────────────────

    def _build_per_folder_page(self, page: int) -> None:
        """Render one source-folder page for Mode B per-folder pagination.

        The rendering body lives in :mod:`per_folder_report`; this is a thin
        delegate so report_viewer stays focused.  Imported lazily to avoid an
        import cycle (per_folder_report pulls theme tokens back from here).
        """
        from per_folder_report import build_per_folder_page
        build_per_folder_page(self, page)

    # ── solo & broken sections ────────────────────────────────────────────────

    def _build_solo_section(self) -> None:
        # (number in the list, file); the numbers belong to the ticks
        visible = self._visible_unique()
        if not visible:
            return
        first = (self._current_page - self._unique_page_index()) * self._page_size
        shown = visible[first:first + self._page_size]

        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        _tkframe(card_wrap, bg=_M_SOLO_BORDER, width=4).pack(side=tk.LEFT, fill=tk.Y)
        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        head = _tkframe(card, bg=_M_SOLO_TINT)
        head.pack(fill=tk.X)
        _tklabel(
            head, bg=_M_SOLO_TINT, fg=_M_SOLO_BORDER,
            text=f"Unique images — no duplicates found  ({count_of(len(visible), 'file')}"
                 + (f", {first + 1}–{first + len(shown)} on this page)"
                    if len(shown) < len(visible) else ")"),
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=12, pady=8)
        _tklabel(
            head, bg=_M_SOLO_TINT, fg=_M_TEXT3,
            text="The ticks here are only used by Calibrate from Review.",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT, padx=2)
        # "All"/"None" acts only on the visible (non-manual-grouped) subset
        # and covers every page of it, as the count in the headline does.
        visible_idxs = [i for i, _rec in visible]
        _mat_btn(head, "None",
                 lambda vi=visible_idxs: [self._solo_vars[i].set(False) for i in vi],
                 _M_SOLO_TINT, fg=_M_SOLO_BORDER, font_size=8
                 ).pack(side=tk.RIGHT, padx=(0, 8), pady=4)
        _mat_btn(head, "All",
                 lambda vi=visible_idxs: [self._solo_vars[i].set(True) for i in vi],
                 _M_SOLO_TINT, fg=_M_SOLO_BORDER, font_size=8
                 ).pack(side=tk.RIGHT, padx=4, pady=4)

        grid_frame = _tkframe(card, bg=_M_SOLO_TINT, padx=10, pady=8)
        grid_frame.pack(fill=tk.X)
        # Tiles of this page, and the files of all pages: a Shift-click range
        # can start on another page.
        self._manual_tile_frames = {}
        self._solo_visible_paths = [rec.path for _i, rec in visible]
        _trashed_originals = {item["original"] for item in self._manual_trashed_items}
        for n, (img_idx, rec) in enumerate(shown):
            v = self._solo_vars[img_idx]
            tile = self._build_image_tile(grid_frame, rec, v, n % 5, n // 5, bg=_M_SOLO_TINT)
            self._manual_tile_frames[rec.path] = tile
            if rec.path not in _trashed_originals:
                self._manual_trash_tile_frames[rec.path] = tile
                self._bind_trash_select(tile, rec.path)
                if rec.path in self._manual_trash_selected:
                    tile.configure(highlightbackground=_M_ERROR, highlightthickness=3)
        _fill_rows(grid_frame)
        # Reset anchor if it left the visible set
        if self._last_solo_click_path not in self._solo_visible_paths:
            self._last_solo_click_path = None

    def _build_broken_section(self) -> None:
        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        _tkframe(card_wrap, bg=_M_BROKEN_BDR, width=4).pack(side=tk.LEFT, fill=tk.Y)
        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        head = _tkframe(card, bg=_M_BROKEN_TINT)
        head.pack(fill=tk.X)
        _tklabel(
            head, bg=_M_BROKEN_TINT, fg=_M_BROKEN_BDR,
            text=f"Unreadable / broken files  ({count_of(len(self._broken_files), 'file')})",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=12, pady=8)
        _tklabel(
            head, bg=_M_BROKEN_TINT, fg=_M_TEXT3,
            text="Could not be opened — check for corruption or unsupported format",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT, padx=4)

        lst = _tkframe(card, bg=_M_BROKEN_TINT, padx=12, pady=8)
        lst.pack(fill=tk.X)
        for p in self._broken_files:
            _tklabel(
                lst, bg=_M_BROKEN_TINT, fg=_M_TEXT2,
                text=str(p), font=("Consolas", 8), anchor=tk.W,
            ).pack(fill=tk.X, pady=1)
        if any(is_heif(p) for p in self._broken_files):
            _tklabel(
                lst, bg=_M_BROKEN_TINT, fg=_M_TEXT2, justify=tk.LEFT, wraplength=820,
                text=HEIC_HINT,
                font=("Segoe UI", 8), anchor=tk.W,
            ).pack(fill=tk.X, pady=(6, 0))

    # ── image tile ────────────────────────────────────────────────────────────

    def _build_image_tile(
        self,
        parent: tk.Frame,
        rec: ImageRecord,
        var: tk.BooleanVar,
        col: int, row: int,
        bg: str,
        max_thumb: int = _THUMB_SIZE,
        trashed: bool = False,
        show_checkbox: bool = True,
        group_idx: int = -1,
    ) -> tk.Frame:
        tile = tk.Frame(parent, padx=4, pady=4)
        tile.configure(bg=bg)
        tile.grid(row=row, column=col, padx=4, pady=4, sticky=tk.NW)

        # Thumbnail with placeholder image (fixed pixel size prevents layout reflow).
        # Video records get a placeholder with a faint ▶ glyph so the tile is
        # recognisable as a video even before the frame arrives (or if ffmpeg
        # is unavailable and the frame never arrives).
        _is_video_tile = getattr(rec, "is_video", False)
        if getattr(rec, "duration", None):
            self._video_duration_cache[rec.path] = rec.duration
        _placeholder = self._get_placeholder(max_thumb, bg, video=_is_video_tile)
        thumb_lbl = tk.Label(tile, image=_placeholder)
        thumb_lbl.configure(bg=bg)
        thumb_lbl.pack()
        # Moved files are shown from where they are now.
        self._load_thumbnail_async(self._moves.now(rec.path),
                                   thumb_lbl, max_thumb, grayscale=trashed,
                                   is_video=_is_video_tile)

        if trashed:
            # ── Trashed tile: show badge, gray out, disable checkbox ─────
            ui_icons.decorate(_tklabel(
                tile, bg=bg, fg=_M_TEXT2, text="🗑  Trashed",
                font=("Segoe UI", 8, "bold"),
            ), 8).pack(pady=(2, 0))

            fname = rec.path.name
            _tklabel(
                tile, bg=bg, fg=_M_TEXT2, text=fname,
                font=("Segoe UI", 8),
                wraplength=max_thumb,
            ).pack()
            _tklabel(
                tile, bg=bg, fg=_M_TEXT2,
                text=_detail_text(rec),
                font=("Segoe UI", 8),
            ).pack()
        else:
            # ── Normal tile ───────────────────────────────────────────────
            fname = rec.path.name

            if show_checkbox:
                cb_frame = _tkframe(tile, bg=bg)
                cb_frame.pack(fill=tk.X)

                _cb_kw = {}
                if self._cb_unchecked and self._cb_checked:
                    _cb_kw = dict(image=self._cb_unchecked, selectimage=self._cb_checked,
                                  indicatoron=False, bd=0, relief=tk.FLAT, selectcolor=bg)
                else:
                    _cb_kw = dict(selectcolor=_M_SUCCESS)

                def _on_image_cb(gi=group_idx, ticked=var):
                    if gi < 0:
                        return
                    # Ticking one file in an un-ticked group means "trash this
                    # one".  Files of un-ticked groups are never moved, so
                    # without this the tick had no effect at all.
                    g_var = self._group_vars.get(gi)
                    if ticked.get() and g_var is not None:
                        g_var.set(True)
                    self._populate_calib_area(gi)

                cb = tk.Checkbutton(
                    cb_frame, variable=var,
                    command=_on_image_cb,
                    **_cb_kw,
                )
                cb.configure(bg=bg, activebackground=bg)
                cb.pack(side=tk.LEFT)

                _tklabel(
                    cb_frame, bg=bg, fg=_M_TEXT1, text=fname,
                    font=("Segoe UI", 8),
                    wraplength=max_thumb,
                ).pack(side=tk.LEFT)

                _info_btn(cb_frame, "different_image", bg=bg).pack(side=tk.LEFT, padx=0)

                # "Different image" badge (shown when unchecked).
                # For video tiles, clarify that the match was by file size only.
                _diff_text = (
                    "≠ different video" if getattr(rec, "is_video", False)
                    else "≠ different image"
                )
                diff_badge = _tklabel(
                    tile, bg=bg, fg=_M_WARNING, text=_diff_text,
                    font=("Segoe UI", 8, "italic"),
                )
                def _toggle_badge(*_):
                    try:
                        if not diff_badge.winfo_exists():
                            return
                    except Exception:
                        return
                    if var.get():
                        diff_badge.pack_forget()
                    else:
                        diff_badge.pack(pady=(0, 2))
                _tid = var.trace_add("write", _toggle_badge)
                self._active_traces.append((var, _tid))
            else:
                _tklabel(
                    tile, bg=bg, fg=_M_TEXT1, text=fname,
                    font=("Segoe UI", 8, "bold"),
                    wraplength=max_thumb,
                ).pack()

            _tklabel(
                tile, bg=bg, fg=_M_TEXT2,
                text=_detail_text(rec),
                font=("Segoe UI", 8),
            ).pack()
            _tklabel(
                tile, bg=bg, fg=_M_TEXT2,
                text=rec.date_label(),
                font=("Segoe UI", 8),
            ).pack()

        return tile

    def _bind_tile_select(self, widget: tk.Widget, path: Path) -> None:
        """Recursively bind <Button-1> for manual-group selection, skipping Checkbutton."""
        if not isinstance(widget, tk.Checkbutton):
            widget.bind("<Button-1>", lambda e, p=path: self._manual_toggle_shift(e, p))
        for child in widget.winfo_children():
            self._bind_tile_select(child, path)

    def _load_thumbnail_async(self, path: Path, label: tk.Label, max_px: int,
                              grayscale: bool = False, is_video: bool = False) -> None:
        """Queue a thumbnail for deferred loading (batched after page renders)."""
        self._pending_thumbs.append((path, label, max_px, grayscale, is_video))

    def _flush_pending_thumbs(self) -> None:
        """Spawn thumbnail-loading threads in staggered batches to avoid flooding."""
        if not self._pending_thumbs:
            return
        batch_id = self._thumb_batch_id
        pending = list(self._pending_thumbs)
        self._pending_thumbs.clear()
        self._drain_thumb_batch(pending, 0, batch_id)

    _THUMB_BATCH = 12   # thumbnails to start loading per tick

    def _drain_thumb_batch(self, items: list, offset: int, batch_id: int) -> None:
        """Start the next slice of thumbnail threads, then schedule the rest."""
        if batch_id != self._thumb_batch_id:
            return  # page changed — cancel
        end = min(offset + self._THUMB_BATCH, len(items))
        for i in range(offset, end):
            path, label, max_px, grayscale, is_video = items[i]
            self._spawn_thumb_thread(path, label, max_px, grayscale, batch_id, is_video)
        if end < len(items):
            try:
                self._canvas.after(16, lambda: self._drain_thumb_batch(items, end, batch_id))
            except Exception:
                pass

    def _spawn_thumb_thread(self, path: Path, label: tk.Label, max_px: int,
                            grayscale: bool, batch_id: int, is_video: bool = False) -> None:
        """Start a single thumbnail-loading thread.

        PIL image decoding happens in the background thread; ALL Tk calls
        (winfo_exists, ImageTk.PhotoImage creation, label.configure, photo_refs)
        are marshalled to the main thread via label.after(0, ...) so they never
        race against the Tcl interpreter.
        """
        def _build_video_img(frame: "Optional[PILImage.Image]") -> "Optional[PILImage.Image]":
            """Resize, color-correct, and composite overlays for a video frame.

            Returns the composited PIL Image, or None when *frame* is None.
            Always runs in the background thread — no Tk calls.
            """
            if frame is None:
                return None
            try:
                work = frame.copy()
                work.thumbnail((max_px, max_px), PILImage.LANCZOS)
                if grayscale:
                    work = work.convert("L").convert("RGB")
                elif work.mode not in ("RGB", "RGBA"):
                    work = work.convert("RGB")
                if not grayscale:
                    # Duration overlay (top-left) — probe once, cache result
                    if path not in self._video_duration_cache:
                        try:
                            from video_scan import probe
                            self._video_duration_cache[path] = probe(path).duration
                        except Exception:
                            self._video_duration_cache[path] = None
                    dur = self._video_duration_cache.get(path)
                    if dur is not None and dur > 0:
                        work = _composite_duration_label(work, dur)
                    # Play badge (bottom-right)
                    work = _composite_play_badge(work)
                return work
            except Exception:
                return None

        def _dispatch_img(img_copy: "Optional[PILImage.Image]") -> None:
            """Schedule the appropriate Tk callback (set image or show error text).

            Must only be called from the background thread — uses label.after(0).
            """
            if img_copy is None:
                _err_text = "▶ preview\nunavailable" if is_video else "[no preview]"
                def _set_err(lbl=label, bid=batch_id, txt=_err_text):
                    if bid != self._thumb_batch_id:
                        return
                    try:
                        if lbl.winfo_exists():
                            lbl.configure(text=txt, fg=_M_TEXT3,
                                          font=("Segoe UI", 8), wraplength=100,
                                          justify="center")
                    except Exception:
                        pass
                try:
                    label.after(0, _set_err)
                except Exception:
                    pass
            else:
                def _set_img(pil_img=img_copy, lbl=label, bid=batch_id):
                    if bid != self._thumb_batch_id:
                        return
                    try:
                        if not lbl.winfo_exists():
                            return
                        photo = ImageTk.PhotoImage(pil_img)
                        self._photo_refs.append(photo)
                        lbl.configure(image=photo)
                    except Exception:
                        pass
                try:
                    label.after(0, _set_img)
                except Exception:
                    pass

        def _load() -> None:
            if not _PIL_AVAILABLE:
                return
            if batch_id != self._thumb_batch_id:
                return

            if is_video and not getattr(self._settings, "video_use_thumb", True):
                return          # "Show video thumbnails" is off: keep the placeholder
            if is_video:
                # ── Fast path: cache hit — skip the semaphore entirely ────────
                # Cache holds the raw extracted frame (or None if extraction failed).
                # Processing (resize + overlays) is cheap and doesn't need the slot.
                if path in self._video_frame_cache:
                    frame = self._video_frame_cache[path]
                    self._touch_video_frame_cache(path)
                    _dispatch_img(_build_video_img(frame))
                    return

                # ── Cache miss: acquire semaphore, call ffmpeg/OpenCV ─────────
                with _THUMB_SEMAPHORE:
                    if batch_id != self._thumb_batch_id:
                        return
                    # Double-check after acquiring the lock in case a concurrent
                    # thread for the same path already ran extraction.
                    if path in self._video_frame_cache:
                        frame = self._video_frame_cache[path]
                        self._touch_video_frame_cache(path)
                    else:
                        try:
                            from video_scan import video_thumbnail
                            frame = video_thumbnail(path, _VIDEO_CACHE_THUMB_PX)
                        except Exception:
                            frame = None
                        if frame is not None:
                            # Cache a bounded working copy, not the raw frame:
                            # a 1080p RGB frame is ~6 MB each. Entry count is
                            # additionally LRU-bounded (_VIDEO_FRAME_CACHE_MAX)
                            # so a scan with thousands of videos can't
                            # accumulate unbounded memory.
                            frame.thumbnail(
                                (_VIDEO_CACHE_THUMB_PX, _VIDEO_CACHE_THUMB_PX),
                                PILImage.LANCZOS,
                            )
                        self._touch_video_frame_cache(path, frame, _write=True)
                    _dispatch_img(_build_video_img(frame))
            else:
                # ── Standard image path — always needs the semaphore ─────────
                with _THUMB_SEMAPHORE:
                    if batch_id != self._thumb_batch_id:
                        return
                    img_copy = None
                    try:
                        # Handles RAW and HEIC, and turns portrait photos
                        # upright (they used to be shown lying on their side).
                        img_copy = open_for_display(path, max_px)
                        if grayscale:
                            img_copy = img_copy.convert("L").convert("RGB")
                    except Exception:
                        pass
                    _dispatch_img(img_copy)

        threading.Thread(target=_load, daemon=True).start()

    # ── group confirmation ────────────────────────────────────────────────────

    def _group_has_deselected(self, idx: int) -> bool:
        """Check if any preview image in the group is deselected."""
        if idx >= len(self._groups):
            return False
        grp = self._groups[idx]
        for img_idx in range(len(grp.previews)):
            key = (idx, "prev", img_idx)
            v = self._image_vars.get(key)
            if v is not None and not v.get():
                return True
        return False

    def _populate_calib_area(self, idx: int) -> None:
        """Fill the calibration button container for a single group (no page redraw)."""
        container = self._group_calib_containers.get(idx)
        if container is None or not container.winfo_exists():
            return
        # Clear existing content
        for w in container.winfo_children():
            w.destroy()

        has_deselected = self._group_has_deselected(idx)
        if has_deselected:
            # Appears exactly when the user has unticked something, which
            # is the moment they have said "these two are not the same".
            _mat_btn(container, "\U0001f6ab  Not a duplicate",
                     lambda i=idx: self._remember_not_duplicates(i),
                     bg=_RV_SELECT_BG, fg=_RV_SELECT_FG, font_size=8,
                     ).pack(side=tk.RIGHT, padx=4)
        if has_deselected or idx in self._fp_calib_groups:
            if idx in self._fp_calib_groups:
                _mat_btn(container, "✗  Remove from Calibration",
                         lambda i=idx: self._toggle_fp_calib(i),
                         bg=_M_WARNING, fg=on_colour(_M_WARNING), font_size=8,
                         ).pack(side=tk.RIGHT, padx=4)
            else:
                _mat_btn(container, "+  Add to Calibration",
                         lambda i=idx: self._toggle_fp_calib(i),
                         bg=_M_WARNING_TINT, fg=_M_UNSURE_FG, font_size=8,
                         ).pack(side=tk.RIGHT, padx=4)

    def _update_group_calib_area(self, idx: int) -> None:
        """Update just the calibration button + badge + border colour for one group."""
        self._populate_calib_area(idx)
        # Toggle "In calibration" badge
        badge = self._group_calib_badges.get(idx)
        if badge is not None:
            try:
                if not badge.winfo_exists():
                    badge = None
            except Exception:
                badge = None
        if badge is not None:
            if idx in self._fp_calib_groups:
                if not badge.winfo_ismapped():
                    badge.pack(side=tk.LEFT, padx=4)
            else:
                badge.pack_forget()
        # Update left-border colour to reflect calibration state
        border = self._group_border_frames.get(idx)
        if border and border.winfo_exists():
            if idx in self._fp_calib_groups:
                border.configure(bg=_M_WARNING)
            else:
                border.configure(bg=_M_PRIMARY)

    def _toggle_fp_calib(self, idx: int) -> None:
        """Toggle a group's membership in the false-positive calibration set."""
        if idx in self._fp_calib_groups:
            self._fp_calib_groups.discard(idx)
        else:
            self._fp_calib_groups.add(idx)
        self._update_fp_calib_btn()
        self._update_group_calib_area(idx)

    def _update_fp_calib_btn(self) -> None:
        """Show/hide the 'Calibrate False Positives' button in nav bar."""
        if self._fp_calib_groups:
            if not self._fp_calib_row.winfo_manager():
                self._fp_calib_btn.pack(side=tk.LEFT, padx=(10, 0), pady=4)
                self._fp_calib_row.pack(fill=tk.X, after=self._nav_bar_frame)
        else:
            self._fp_calib_btn.pack_forget()
            self._fp_calib_row.pack_forget()

    def _refresh_page_keep_scroll(self) -> None:
        """Re-render the current page while preserving scroll position."""
        self._render_page(self._current_page)

    # ── selection helpers ─────────────────────────────────────────────────────

    def _select_all(self) -> None:
        # Ensure vars exist for ALL groups (not just visited pages)
        for idx in range(len(self._groups)):
            self._ensure_group_vars(idx)
        # Groups the scan was unsure about are left alone at first: one click
        # must not send files to the trash that nobody has looked at.  A second
        # click right after it takes them too.
        unsure = {i for i in self._group_vars if self._is_undecided(i)}
        skip = set() if self._select_all_again else unsure
        self._select_all_again = bool(skip)
        for i, v in self._group_vars.items():
            if i not in skip:
                v.set(True)
        for key, v in self._image_vars.items():
            if key[0] not in skip:
                v.set(True)
        n = len(unsure)
        try:
            self._status_lbl.configure(text=(
                f"{n} unsure left out. Select All again adds them." if skip
                else f"{n} unsure ticked too." if n else ""))
        except Exception:
            pass
        # Update calibration buttons for visible groups only
        for idx in list(self._group_calib_containers):
            self._populate_calib_area(idx)

    def _select_none(self) -> None:
        self._select_all_again = False
        # Ensure vars exist for ALL groups (not just visited pages)
        for idx in range(len(self._groups)):
            self._ensure_group_vars(idx)
        for v in self._group_vars.values():
            v.set(False)
        for v in self._image_vars.values():
            v.set(False)
        # Update calibration buttons for visible groups only
        for idx in list(self._group_calib_containers):
            self._populate_calib_area(idx)

    # ── bulk keep-rules ───────────────────────────────────────────────────────

    def _snapshot_pristine_split(self) -> None:
        """Remember the scanner's keep/trash split once, so Reset can restore it."""
        for i, g in enumerate(self._groups):
            self._pristine_split.setdefault(i, (list(g.originals), list(g.previews)))

    def _reset_group_vars(self, idx: int) -> None:
        """Rebuild one group's checkbox vars after its split changed.

        The old vars are keyed by position, so reusing them after a re-split
        would apply the previous run's un-ticks to unrelated files.  Everything
        the rule put on the trash side starts checked, which is what the user
        just asked for -- except in groups the scan was not sure about, which
        still have to be ticked one by one.
        """
        for key in [k for k in self._image_vars if k[0] == idx]:
            del self._image_vars[key]
        grp = self._groups[idx]
        sure = not getattr(grp, "is_ambiguous", False)
        self._group_vars[idx] = tk.BooleanVar(value=sure)
        self._group_status[idx] = ""
        for img_idx in range(len(grp.originals)):
            self._image_vars[(idx, "orig", img_idx)] = tk.BooleanVar(value=True)
        for img_idx in range(len(grp.previews)):
            self._image_vars[(idx, "prev", img_idx)] = tk.BooleanVar(value=sure)

    def _is_undecided(self, idx: int) -> bool:
        """True for a group the scan was unsure about and the user has not
        ticked.  It starts un-ticked, so that is no statement either way."""
        return (idx < len(self._groups)
                and getattr(self._groups[idx], "is_ambiguous", False)
                and not self._group_vars[idx].get())

    def _group_is_locked(self, grp: DuplicateGroup) -> bool:
        """True when a group holds files that were already moved to trash.

        Re-labelling a file that is no longer where the group says it is would
        produce a keep/trash split the user cannot act on, so those groups are
        left exactly as they are.
        """
        if not self._trashed_paths:
            return False
        for rec in list(grp.originals) + list(grp.previews):
            if rec.path in self._trashed_paths:
                return True
        return False

    def _build_bulk_menu(self) -> tk.Menu:
        """Construct the Keep... menu, fully configured but not yet shown.

        Split out from _post_bulk_menu so the gating logic below is testable
        directly (inspecting entrycget("state")) without invoking tk_popup,
        which expects a real event loop delivering the click or Escape that
        ends it -- not available in a headless test run.

        Every item disables itself when activating it is guaranteed to be a
        no-op, matching the one item ("Forget remembered non-duplicates")
        that already worked this way -- a consistent rule across the whole
        menu, rather than the previous mix of gated and ungated items for
        no stated reason.
        """
        menu = tk.Menu(self, tearoff=0)
        # Groups holding an already-moved file are skipped entirely by
        # _apply_bulk_split; excluding them here too so the menu reflects
        # what clicking a rule would actually attempt, not a theoretical
        # split _apply_bulk_split would never apply.
        _eligible_groups = [g for g in self._groups if not self._group_is_locked(g)]
        for rule, label in selection_rules.RULES.items():
            _would_change = any(
                self._proposed_split(g, self._rule_splitter(rule))
                for g in _eligible_groups
            )
            menu.add_command(
                label=label,
                state=(tk.NORMAL if _would_change else tk.DISABLED),
                command=lambda r=rule: self._apply_keep_rule(r))
        menu.add_separator()
        menu.add_command(
            label="Invert keep / trash in every group",
            state=(tk.NORMAL if _eligible_groups else tk.DISABLED),
            command=self._invert_groups)
        menu.add_command(
            label="Reset to scan result",
            state=(tk.NORMAL if self._pristine_split else tk.DISABLED),
            command=self._reset_scan_split)
        menu.add_separator()
        try:
            _n_remembered = len(false_positives.load_default())
        except Exception:
            _n_remembered = 0
        menu.add_command(
            label=f"Forget remembered non-duplicates ({_n_remembered})",
            state=(tk.NORMAL if _n_remembered else tk.DISABLED),
            command=self._forget_remembered_nonduplicates)
        return menu

    def _post_bulk_menu(self, widget: tk.Widget) -> None:
        """Drop the keep-rule menu under the nav-bar button."""
        menu = self._build_bulk_menu()
        try:
            # Force geometry computation without mapping the menu on screen,
            # so its real width is known before choosing where to post it.
            menu.update_idletasks()
            x = _clamp_popup_x(
                widget.winfo_rootx(),
                menu.winfo_reqwidth(),
                widget.winfo_screenwidth(),
            )
            menu.tk_popup(x, widget.winfo_rooty() + widget.winfo_height())
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _rule_splitter(self, rule: str):
        # keep_all_formats is a promise the scan made to the user; a bulk rule
        # must not quietly break it by trashing the RAW next to the JPEG.  It
        # is about photos: a .mov and the .mp4 made from it are copies, and
        # applying it there left every rule without effect on videos.
        respect = bool(getattr(self._settings, "keep_all_formats", False))
        return lambda g: selection_rules.apply_rule(g, rule, respect and not any(
            getattr(r, "is_video", False) for r in [*g.originals, *g.previews]))

    def _proposed_split(self, grp, splitter) -> "Optional[tuple[list, list]]":
        """What *splitter* makes of *grp*, or None when nothing would change.
        Files of a Compare Scan's main folder always stay on the keep side."""
        keep, trash = splitter(grp)
        stay = {id(r) for r in trash if self._is_protected(r.path)}
        if stay:
            keep = [*keep, *(r for r in trash if id(r) in stay)]
            trash = [r for r in trash if id(r) not in stay]
        if not keep or not trash:
            return None
        if ({id(r) for r in keep} == {id(r) for r in grp.originals}
                and {id(r) for r in trash} == {id(r) for r in grp.previews}):
            return None
        return list(keep), list(trash)

    def _apply_bulk_split(self, splitter, description: str) -> int:
        """Re-split every eligible group with *splitter*; return groups changed.

        *splitter* takes a group and returns ``(keep, trash)``.  A split that
        empties either side is discarded: a rule with nothing to say about a
        group must not be read as an instruction to clear it.  Nothing is moved
        here -- this only changes what is proposed, and Reset undoes it.
        """
        self._snapshot_pristine_split()
        changed = 0
        locked = 0
        for idx, grp in enumerate(self._groups):
            if self._group_is_locked(grp):
                locked += 1
                continue
            try:
                split = self._proposed_split(grp, splitter)
            except Exception as exc:
                print(f"[bulk-select] rule failed on group {getattr(grp, 'group_id', idx)}: "
                      f"{exc}", file=sys.stderr)
                continue
            if split is None:
                continue
            grp.originals, grp.previews = split
            self._reset_group_vars(idx)
            changed += 1

        total = len(self._groups)
        msg = f"{description}: {changed}/{total} re-picked"
        if locked:
            msg += f", {locked} locked"
        msg += "."
        try:
            self._status_lbl.configure(text=msg)
        except Exception:
            pass
        self._refresh_page_keep_scroll()
        return changed

    def _apply_keep_rule(self, rule: str) -> int:
        """Apply one of selection_rules.RULES across every group."""
        return self._apply_bulk_split(
            self._rule_splitter(rule), selection_rules.rule_label(rule))

    def _invert_groups(self) -> int:
        """Swap keep and trash in every group -- for when the scan chose wrong."""
        return self._apply_bulk_split(selection_rules.invert_split, "Inverted")

    def _reset_scan_split(self) -> int:
        """Restore the split the scan produced, discarding any bulk rule."""
        if not self._pristine_split:
            try:
                self._status_lbl.configure(text="Already showing the scan result.")
            except Exception:
                pass
            return 0
        restored = 0
        for idx, (orig, prev) in self._pristine_split.items():
            if idx >= len(self._groups):
                continue
            grp = self._groups[idx]
            if self._group_is_locked(grp):
                continue
            if ([id(r) for r in grp.originals] == [id(r) for r in orig]
                    and [id(r) for r in grp.previews] == [id(r) for r in prev]):
                continue
            grp.originals = list(orig)
            grp.previews = list(prev)
            self._reset_group_vars(idx)
            restored += 1
        try:
            self._status_lbl.configure(
                text=f"Reset: {restored} restored.")
        except Exception:
            pass
        self._refresh_page_keep_scroll()
        return restored

    def _remember_not_duplicates(self, idx: int) -> int:
        """Persist this group's unticked previews as "not a duplicate".

        Records each unticked file against every file on the keep side, so a
        later scan can tell the difference between "not a duplicate of this
        original" and "not a duplicate of anything".  Returns the number of new
        pairs recorded.

        The rescue is applied to the live view as well, so the effect is
        visible immediately rather than only on the next scan.
        """
        if idx >= len(self._groups):
            return 0
        grp = self._groups[idx]
        unticked = [
            rec for i, rec in enumerate(grp.previews)
            if not self._image_vars.get((idx, "prev", i), _TRUE_STUB).get()
        ]
        if not unticked:
            return 0

        unticked_ids = {id(r) for r in unticked}
        others = list(grp.originals) or [
            r for r in grp.previews if id(r) not in unticked_ids
        ]
        if not others:
            # Nothing to be "not a duplicate of" -- recording the pair would be
            # meaningless and would rescue the file on every future scan.
            try:
                self._status_lbl.configure(
                    text="Nothing to compare against in this group.")
            except Exception:
                pass
            return 0

        store = false_positives.load_default()
        new_pairs = 0
        for rec in unticked:
            for other in others:
                if store.remember(rec, other):
                    new_pairs += 1
        saved = false_positives.save_default(store)

        # Rescue in place: move the unticked files to the keep side.
        self._snapshot_pristine_split()
        grp.originals = list(grp.originals) + unticked
        grp.previews = [r for r in grp.previews if id(r) not in unticked_ids]
        self._reset_group_vars(idx)

        if saved:
            msg = f"Remembered {count_of(new_pairs, 'pair')}."
        else:
            msg = "Not saved -- this review only."
        try:
            self._status_lbl.configure(text=msg)
        except Exception:
            pass
        self._refresh_page_keep_scroll()
        return new_pairs

    def _forget_remembered_nonduplicates(self) -> int:
        """Clear the whole remembered "not a duplicate" list, after
        confirming.

        Deliberately all-or-nothing: a per-pair editor would need a screen of
        its own, and the list is cheap to rebuild by unticking again.

        Mantis #2659: this and the Settings tab's "Forget all" button are two
        entry points to the same irreversible, all-or-nothing clear. The
        Settings version confirmed via messagebox.askyesno from the start;
        this one didn't, which was an unexplained inconsistency in safety
        posture for the identical action depending only on which screen the
        user clicked from. Resolved by making this one confirm too, rather
        than removing the Settings tab's confirmation -- an irreversible,
        whole-list clear warrants the safer default, and every other item in
        this menu (Reset, Invert) is non-destructive in a way this action is
        not: those can be undone by running another rule or hitting Reset;
        a cleared list has no undo.
        """
        try:
            _n_current = len(false_positives.load_default())
        except Exception:
            _n_current = 0
        if not _n_current:
            return 0
        if not messagebox.askyesno(
            "Forget remembered non-duplicates",
            f"Forget {count_of(_n_current, 'remembered pair')} marked as \"not a duplicate\"?\n\n"
            "Those matches will be proposed again on the next scan. "
            "No file is changed.",
            parent=self.winfo_toplevel(),
        ):
            return 0

        store = false_positives.load_default()
        n = store.clear()
        saved = false_positives.save_default(store)
        if saved:
            msg = f"Forgot {count_of(n, 'pair')}."
        else:
            msg = "Not saved -- list unchanged on disk."
        try:
            self._status_lbl.configure(text=msg)
        except Exception:
            pass
        return n

    def _on_group_toggle(self, group_idx: int) -> None:
        self._select_all_again = False
        checked = self._group_vars[group_idx].get()
        for key, var in self._image_vars.items():
            if key[0] == group_idx:
                var.set(checked)
        # Update only the calibration button for this group (no full redraw)
        self._update_group_calib_area(group_idx)

    # ── apply / revert ────────────────────────────────────────────────────────

    def _revertable(self) -> "set[Path]":
        """Moved files the app can bring back; not those in the Recycle Bin."""
        return self._trashed_paths & set(self._moves.in_trash())

    def _tell_window(self, call: Callable) -> None:
        """Hand *call* from a worker to the window.  "Back" may have closed
        this screen meanwhile; the files are on the shared list all the same."""
        try:
            self.after(0, call)
        except (RuntimeError, tk.TclError):
            pass

    def _to_bin(self) -> bool:
        """True when files go to the Windows Recycle Bin."""
        from mover import uses_recycle_bin
        return self._trash_cb is None and uses_recycle_bin(self._settings)

    def _destination_text(self) -> str:
        if self._trash_text:
            return self._trash_text
        return ("Files go to the Windows Recycle Bin" if self._to_bin()
                else f"Trash folder: {self._trash_folder()}")

    def _show_trash_folder(self, event: "tk.Event | None" = None) -> None:
        """Write the destination into the header, shortened to what fits."""
        lbl = self._trash_folder_lbl
        width = event.width if event is not None else lbl.winfo_width()
        # Next to the Revert buttons of a small window there is no room for
        # them; "T...ash" helps nobody.  Change Folder has both as its tooltip.
        room = width >= 120 or width <= 1       # 1: not laid out yet
        lbl.configure(text=_fit_path(
            lbl, self._destination_text(), width - 4) if room else "")
        self._numbers_lbl.configure(text=_fit_parts(
            self._numbers_lbl, self._number_parts, width - 4) if room else "")

    def _trash_folder(self) -> Path:
        """Where "Move Duplicates" puts the files."""
        out = self._out_folder
        if out:
            return Path(out) / "trash"
        first_preview = next(
            (r for g in self._groups for r in (g.previews or [])), None)
        return (first_preview.path.parent / "trash") if first_preview else Path("trash")

    def _on_change_folder(self) -> None:
        """Open a folder browser so the user can redirect the trash destination."""
        from tkinter import filedialog
        initial = self._out_folder or "/"
        new_folder = filedialog.askdirectory(
            title="Select Output Folder  (duplicates go to <folder>/trash)",
            initialdir=initial,
            parent=self.winfo_toplevel(),
        )
        if not new_folder:
            return
        self._out_folder = new_folder
        if self._settings:
            setattr(self._settings, self._folder_setting, new_folder)
            self._save_settings()
        if self._folder_cb:
            self._folder_cb(new_folder)
        if hasattr(self, "_trash_folder_lbl"):
            self._show_trash_folder()

    def _on_apply(self) -> None:
        """Collect checked-preview paths and move them to trash. Originals stay."""
        # Collect only previews from checked groups whose per-image checkbox is also checked.
        # Groups the user never viewed get their default state first: ticked,
        # or un-ticked when the scan was not sure about them.
        paths_to_trash: list[Path] = []
        for idx, grp in enumerate(self._groups):
            self._ensure_group_vars(idx)
            g_var = self._group_vars.get(idx)
            if g_var is not None and not g_var.get():
                continue
            for img_idx, rec in enumerate(grp.previews):
                key = (idx, "prev", img_idx)
                v = self._image_vars.get(key)
                if v is not None and not v.get():
                    continue
                if self._is_protected(rec.path):
                    continue
                paths_to_trash.append(rec.path)
        paths_to_trash = _spare_last_copies(self._groups, paths_to_trash)

        if not paths_to_trash:
            self._show_results_panel(0, 0, [],
                note="No duplicates selected for trashing.\n"
                     "Check at least one group to move its duplicates to trash.")
            return

        # Determine trash directory
        out = self._out_folder
        if out:
            trash_dir = Path(out) / "trash"
        else:
            trash_dir = paths_to_trash[0].parent / "trash"

        # Filter out files already inside trash_dir — they were moved by move_groups()
        # during a non-dry-run scan (preview.path is mutated in-place by mover.py).
        # Moving them again would re-trash already-trashed files to trash/_1 etc.
        try:
            _trash_dir_resolved = trash_dir.resolve()
            paths_to_trash = [
                p for p in paths_to_trash
                if not p.resolve().is_relative_to(_trash_dir_resolved)
            ]
        except Exception:
            pass  # is_relative_to is Python 3.9+; skip guard on older builds
        # The same for files that went to another folder before "Change Folder".
        went = self._moves.everything()
        in_trash = set(self._moves.in_trash().values())
        paths_to_trash = [p for p in paths_to_trash if p not in in_trash
                          and not (p in went and _moved_away(p))]

        if not paths_to_trash:
            self._show_results_panel(0, 0, [],
                note="These files were already moved.\n"
                     "Nothing left to move.")
            return

        # Validate that the output drive is accessible before starting the move
        _anchor = trash_dir.anchor  # e.g. "G:\\" on Windows, "/" on Unix
        if _anchor and not Path(_anchor).exists():
            messagebox.showerror(
                "Trash Folder Unavailable",
                f"The output drive is not accessible:\n\n  {trash_dir}\n\n"
                "Use the \U0001f4c1 Change Folder button to select a folder "
                "on a connected drive.",
                parent=self.winfo_toplevel(),
            )
            return

        dry = False  # Move Duplicates always performs the real move
        _use_os_trash = self._to_bin()

        _mat_disable(self._apply_btn)
        self.keep_choices()
        self._status_lbl.configure(
            text="Moving to the Recycle Bin…" if _use_os_trash else "Moving to trash…")
        self.update_idletasks()

        def _do() -> None:
            from mover import safe_to_remove, trash_files
            ready, stay = safe_to_remove(self._groups, paths_to_trash)
            with self._moves.moving(ready, trash_dir.parent) as went:
                try:
                    moved, errors = (
                        self._trash_cb(ready, went) if self._trash_cb else trash_files(
                            ready, trash_dir, dry_run=dry,
                            use_os_trash=_use_os_trash, moved_out=went))
                except Exception as exc:
                    moved, errors = len(went), [str(exc)]
            kept = max(0, len(ready) - moved - len(errors))
            errors = stay + errors
            newly_trashed = {src for src, _dest in went}
            # Notify main.py (e.g. for report generation / history update)
            if self._on_apply_cb and went:
                try:
                    self._on_apply_cb([src for src, _dest in went])
                except Exception:
                    pass
            to_bin = sum(1 for _src, dest in went if dest is None)
            self._tell_window(lambda: self._on_apply_done(
                newly_trashed, moved, kept, errors, trash_dir, dry, to_bin,
                asked_for_bin=_use_os_trash))

        threading.Thread(target=_do, daemon=True).start()

    def _on_apply_done(
        self,
        newly_trashed: set,
        moved: int,
        kept: int,
        errors: list,
        trash_dir: Path,
        dry: bool,
        to_bin: int = 0,
        asked_for_bin: bool = False,
    ) -> None:
        """Store applied state, re-render the review with status badges, then show results.

        *to_bin* of the moved files went to the Recycle Bin.
        """
        self._trashed_paths.update(newly_trashed)
        # Update ops log path so revert works against the log just written
        if not dry and moved > to_bin:
            from mover import ops_log_path as _ops_log_path_fn
            self._ops_log_path = _ops_log_path_fn(trash_dir.parent)
        self._update_move_buttons()
        # Re-render so cards immediately reflect trashed state
        self._render_page(self._current_page)
        self._show_results_panel(
            moved, kept, errors, dry=dry, trashed_paths=sorted(newly_trashed),
            trash_dir=trash_dir if moved > to_bin or not asked_for_bin else None,
            to_bin=to_bin, asked_for_bin=asked_for_bin)

    def _files_left(self) -> bool:
        """True while there is a duplicate that was not moved yet."""
        trash = _norm_path(self._trash_folder()) + os.sep
        in_trash = set(self._moves.in_trash().values())
        return any(r.path not in self._trashed_paths and r.path not in in_trash
                   and not _norm_path(r.path).startswith(trash)
                   for g in self._groups for r in g.previews)

    def _update_move_buttons(self) -> None:
        """Move Duplicates while something is left to move (unsure groups can
        be ticked after the first round), Revert while something was moved."""
        if self._files_left():
            if not self._apply_btn.winfo_manager():
                # Where it was; packed last, it got no room at all.
                self._apply_btn.pack(side=tk.RIGHT, padx=(4, 12), pady=8,
                                     before=self._change_folder_btn)
            _mat_enable(self._apply_btn)
        else:
            self._apply_btn.pack_forget()
        if self._revertable():
            self._show_revert_buttons()
        else:
            self._revert_frame.pack_forget()

    def _show_revert_buttons(self) -> None:
        """Reveal the revert buttons in the header bar (idempotent)."""
        if hasattr(self, "_revert_frame") and not self._revert_frame.winfo_ismapped():
            self._revert_frame.pack(side=tk.RIGHT, padx=(0, 4), pady=8,
                                    before=self._header_info)

    def _show_results_panel(
        self,
        moved: int,
        kept: int,
        errors: list,
        trash_dir: Optional[Path] = None,
        dry: bool = False,
        note: str = "",
        trashed_paths: Optional[list] = None,
        to_bin: int = 0,
        asked_for_bin: bool = False,
    ) -> None:
        """Hide the canvas/nav and show an inline results card with a Back button."""
        self._status_lbl.configure(text="")

        # Hide scrollable area
        self._nav_bar_frame.pack_forget()
        self._fp_calib_row.pack_forget()
        self._canvas_container.pack_forget()

        self._results_frame = tk.Frame(self, bg=_M_BG)
        self._results_frame.pack(fill=tk.BOTH, expand=True)

        # ── Back bar ──────────────────────────────────────────────────────
        back_bar = tk.Frame(self._results_frame, bg=_M_SURFACE,
                            highlightthickness=0)
        back_bar.pack(fill=tk.X)
        _mat_btn(back_bar, "◀  Back to Review", self._restore_review,
                 "#455A64").pack(side=tk.LEFT, padx=10, pady=6)

        # ── Results card ──────────────────────────────────────────────────
        scroll_host = tk.Canvas(self._results_frame, bg=_M_BG, highlightthickness=0,
                                yscrollincrement=1)
        scrollbar = ttk.Scrollbar(self._results_frame, orient=tk.VERTICAL,
                                  command=scroll_host.yview)
        scroll_host.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        scroll_host.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._results_canvas = scroll_host
        inner = tk.Frame(scroll_host, bg=_M_BG)
        window = scroll_host.create_window((0, 0), window=inner, anchor=tk.NW)
        scroll_host.bind("<Configure>",
                         lambda e: scroll_host.itemconfig(window, width=e.width))
        inner.bind("<Configure>",
                   lambda _: scroll_host.configure(scrollregion=scroll_host.bbox("all")))

        card_wrap = tk.Frame(inner, bg=_M_BG)
        card_wrap.pack(fill=tk.X, padx=30, pady=24)

        card = tk.Frame(card_wrap, bg=_M_SURFACE,
                        highlightthickness=0,
                        padx=24, pady=20)
        card.pack(fill=tk.X)

        if note:
            title = note
            title_color = _M_TEXT2
        elif dry:
            title = "Dry Run — no files were moved"
            title_color = _M_WARNING
        elif errors and moved == 0:
            title = "Failed — no files moved"
            title_color = _M_ERROR
        elif errors:
            title = f"{count_of(moved, 'file')} moved, {len(errors):,} could not be moved"
            title_color = _M_WARNING
        else:
            title = ("Done — duplicates moved to the Recycle Bin" if to_bin == moved and to_bin
                     else "Done — duplicates moved to the Recycle Bin and to trash" if to_bin
                     else "Done — duplicates moved to trash")
            title_color = _M_SUCCESS

        tk.Label(card, text=title,
                 font=("Segoe UI", 13, "bold"),
                 bg=_M_SURFACE, fg=title_color).pack(anchor=tk.W, pady=(0, 12))
        tk.Frame(card, height=1, bg=_M_DIVIDER).pack(fill=tk.X, pady=(0, 14))

        def _stat_row(label: str, value: str, fg: str = _M_TEXT1) -> None:
            row = tk.Frame(card, bg=_M_SURFACE)
            row.pack(fill=tk.X, pady=3)
            tk.Label(row, text=label, font=("Segoe UI", 9),
                     bg=_M_SURFACE, fg=_M_TEXT2, width=26, anchor=tk.W).pack(side=tk.LEFT)
            tk.Label(row, text=value, font=("Segoe UI", 9, "bold"),
                     bg=_M_SURFACE, fg=fg).pack(side=tk.LEFT)

        in_folder = moved - to_bin
        good = _M_SUCCESS if moved else _M_TEXT2
        if to_bin or (asked_for_bin and not moved):
            _stat_row("Moved to Recycle Bin:", count_of(to_bin, "file"), fg=good)
        if in_folder or not asked_for_bin:
            _stat_row("Would move:" if dry else "Moved to trash:",
                      count_of(in_folder, "file"), fg=good)
        if trash_dir:
            _stat_row("Trash folder:", self._trash_text.partition(": ")[2] or str(trash_dir),
                      fg=_M_TEXT2)
        if asked_for_bin and in_folder:
            _stat_row("Why not the Recycle Bin:",
                      "Windows would have deleted these for good", fg=_M_TEXT2)
        if to_bin:
            _stat_row("To bring files back:", "open the Windows Recycle Bin and restore them there",
                      fg=_M_TEXT2)
        if kept > 0:
            _stat_row("Kept (unchecked):", f"{kept} file{'s' if kept != 1 else ''}")
        if errors:
            _stat_row("Errors:", f"{len(errors)}", fg=_M_ERROR)
            tk.Frame(card, height=1, bg=_M_DIVIDER).pack(fill=tk.X, pady=(10, 6))
            self._line_list(card, [f"•  {msg}" for msg in errors], _M_ERROR,
                            ("Segoe UI", 8)).pack(fill=tk.X)

        # ── Expandable file list ───────────────────────────────────────────
        file_list = trashed_paths or []
        if file_list:
            tk.Frame(card, height=1, bg=_M_DIVIDER).pack(fill=tk.X, pady=(14, 8))
            list_frame = tk.Frame(card, bg=_M_SURFACE)
            _list_visible = [False]

            def _toggle_list():
                if _list_visible[0]:
                    for w in list_frame.winfo_children():
                        w.destroy()
                    list_frame.pack_forget()
                    toggle_btn.configure(text=f"▼  Show {count_of(len(file_list), 'file')} moved")
                    _list_visible[0] = False
                else:
                    self._line_list(
                        list_frame, [f"•  {Path(p).name}" for p in file_list], _M_TEXT2,
                        ("Consolas", 8)).pack(fill=tk.X)
                    list_frame.pack(fill=tk.X, pady=(4, 0))
                    toggle_btn.configure(text=f"▲  Hide file list")
                    _list_visible[0] = True

            toggle_btn = _mat_btn(
                card,
                f"▼  Show {count_of(len(file_list), 'file')} moved",
                _toggle_list,
                bg=_M_PRIMARY_TINT, fg=_M_PRIMARY, font_size=8,
            )
            toggle_btn.pack(anchor=tk.W)
        self._bind_mousewheel_recursive(scroll_host)

    def _line_list(self, parent: tk.Widget, lines: "list[str]", colour: str,
                   font: tuple) -> tk.Frame:
        """Any number of lines; more than 20 scroll in a box of their own.

        Tk cannot show a column of labels higher than 32,767 pixels, which
        about 1,700 file names reach.
        """
        box = tk.Frame(parent, bg=_M_SURFACE)
        text = tk.Text(box, height=min(20, len(lines)), wrap=tk.WORD, font=font,
                       relief=tk.FLAT, bd=0, padx=8, pady=2, highlightthickness=0,
                       cursor="arrow")
        text.configure(bg=_M_SURFACE, fg=colour)
        text.insert("1.0", "\n".join(lines))
        text.configure(state=tk.DISABLED)
        if len(lines) > 20:
            bar = ttk.Scrollbar(box, orient=tk.VERTICAL, command=text.yview)
            text.configure(yscrollcommand=bar.set)
            bar.pack(side=tk.RIGHT, fill=tk.Y)
        else:
            text.bind("<MouseWheel>", self._on_mousewheel)
        text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        return box

    def destroy(self) -> None:
        super().destroy()
        self._drop_calib_folder()

    def _drop_calib_folder(self) -> None:
        """Delete the temporary folder with links to photos (or copies of them).

        Left behind, it kept the space of photos deleted later.  A calibration
        that is just stopping may have one of the files open for a moment.
        """
        base, self._calib_base = self._calib_base, None
        if base is None:
            return
        shutil.rmtree(base, ignore_errors=True)
        if not base.exists():
            return

        def _again() -> None:
            for _ in range(20):
                time.sleep(0.5)
                shutil.rmtree(base, ignore_errors=True)
                if not base.exists():
                    return
        threading.Thread(target=_again, daemon=True).start()

    def _restore_review(self) -> None:
        """Destroy any inline panel and restore the scrollable review canvas."""
        for attr in ("_results_frame", "_calib_inline_frame"):
            frame = getattr(self, attr, None)
            if frame and frame.winfo_exists():
                frame.destroy()
        self._drop_calib_folder()
        self._nav_bar_frame.pack(fill=tk.X)
        self._update_fp_calib_btn()
        self._canvas_container.pack(fill=tk.BOTH, expand=True)
        self._render_page(self._current_page)
        # Re-enable apply button
        try:
            _mat_enable(self._apply_btn)
        except Exception:
            pass

    def _on_revert_selected(self) -> None:
        if not self._ops_log_path:
            return
        # If the results panel is open, "selected" means all trashed groups from this apply
        results_open = (
            hasattr(self, "_results_frame") and self._results_frame.winfo_exists()
        )
        if results_open:
            # Revert groups that had any paths trashed in this session
            selected = [
                grp for grp in self._groups
                if any(rec.path in self._trashed_paths for rec in grp.previews)
            ]
        else:
            selected = [
                self._groups[idx]
                for idx, var in self._group_vars.items() if var.get()
            ]
        if not selected:
            error_handler.show_warning(
                self, "Revert",
                user_msg="No groups are selected. Tick at least one group to revert.",
            )
            return
        # By file, not by group number: every scan counts its groups from one.
        self._do_revert([r.path for g in selected for r in [*g.originals, *g.previews]])

    def _on_revert_all(self) -> None:
        if not self._ops_log_path:
            return
        if not messagebox.askyesno("Revert All",
                                   "Move all files back to their original locations?",
                                   parent=self):
            return
        self._do_revert(list(self._moves.in_trash()))

    def _do_revert(self, paths: "list[Path]") -> None:
        self._status_lbl.config(text="Reverting…")
        self.update_idletasks()

        def _worker() -> None:
            restored: "list[tuple[Path, Path, Path]]" = []
            reverted, errors, problem = self._moves.revert(paths, restored)
            if problem and not reverted:    # the undo log is in use
                self._tell_window(lambda: self._on_revert_failed(problem))
                return
            msg = f"Reverted {count_of(reverted, 'file')}."
            if errors:
                msg += f" ({count_of(errors, 'error')})"
            self._tell_window(lambda: self._on_revert_done(msg, restored))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_revert_failed(self, msg: str) -> None:
        self._status_lbl.config(text="")
        error_handler.show_error(self, "Revert Failed", user_msg=msg)

    def _note_restored(self, restored: "list[tuple[Path, Path, Path]]") -> None:
        """Update the review for files that left the trash again."""
        self._moves.came_back(restored)
        for old, trash, now in restored:
            self._trashed_paths -= {old, trash}
            self._manual_trashed_items = [
                it for it in self._manual_trashed_items if it["original"] != old]
            # A scan that moved the files itself points the records at the trash.
            for where in (trash, old):
                rec = self._record_by_path.get(where)
                if rec is not None and where != now:
                    del self._record_by_path[where]
                    rec.path = now
                    self._record_by_path[now] = rec

    def _on_revert_done(self, msg: str,
                        restored: "list[tuple[Path, Path, Path]]") -> None:
        """After revert: only files that really came back lose their mark."""
        self._note_restored(restored)
        self._status_lbl.config(text=msg)
        self._update_move_buttons()
        # If we're on the results panel, go back to review; otherwise just re-render
        results_open = (
            hasattr(self, "_results_frame")
            and self._results_frame.winfo_exists()
        )
        if results_open:
            self._restore_review()
        else:
            self._render_page(self._current_page)

    # ── calibrate from review ─────────────────────────────────────────────────

    def _show_calibration_info(self) -> None:
        """Build calibration data and show the calibration panel inline."""
        has_checked   = any(v.get() for v in self._group_vars.values())
        has_unchecked = any(
            not v.get() and not self._is_undecided(i)
            for i, v in self._group_vars.items())
        has_manual    = any(v.get() for v in self._manual_group_vars.values())
        has_solo      = any(v.get() for v in self._solo_vars.values())
        if not has_checked and not has_unchecked and not has_manual and not has_solo:
            error_handler.show_info(
                self, "Nothing to calibrate",
                user_msg=(
                    "No groups or images are selected for calibration.\n\n"
                    "Check some scan groups, manual groups, or unique images first."
                ),
            )
            return

        # Create temp calibration folder
        self._drop_calib_folder()
        base = Path(tempfile.mkdtemp(prefix="deduper_review_calib_"))
        self._calib_base = base
        groups_dir  = base / "groups"
        neg_dir     = base / "negatives"
        singles_dir = base / "singles"
        groups_dir.mkdir()
        neg_dir.mkdir()
        singles_dir.mkdir()

        errors: list[str] = []

        def _link(src: Path, dst: Path) -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                # A link shares "read-only" with the photo and could not be
                # deleted afterwards without changing the photo.
                if not os.access(src, os.W_OK):
                    raise PermissionError(src)
                os.link(src, dst)
            except (OSError, NotImplementedError, PermissionError):
                try:
                    shutil.copyfile(src, dst)
                    st = os.stat(src)
                    os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
                except Exception as e:
                    errors.append(f"{src.name}: {e}")

        for idx, g_var in self._group_vars.items():
            if idx >= len(self._groups):
                continue
            grp = self._groups[idx]
            all_recs = grp.originals + grp.previews
            # Calibration only looks at photos; linking (or copying) videos
            # into the temp folder would only fill the disk.
            if any(getattr(r, "is_video", False) for r in all_recs):
                continue
            if self._is_undecided(idx):
                continue

            if g_var.get():
                confirmed_paths: list[Path] = []
                skipped_paths:   list[Path] = []
                for img_idx, rec in enumerate(grp.originals):
                    key = (idx, "orig", img_idx)
                    if self._image_vars.get(key, _TRUE_STUB).get():
                        confirmed_paths.append(rec.path)
                    else:
                        skipped_paths.append(rec.path)
                for img_idx, rec in enumerate(grp.previews):
                    key = (idx, "prev", img_idx)
                    if self._image_vars.get(key, _TRUE_STUB).get():
                        confirmed_paths.append(rec.path)
                    else:
                        skipped_paths.append(rec.path)

                if len(confirmed_paths) >= 2:
                    gdir = groups_dir / f"g{idx:04d}"
                    gdir.mkdir(exist_ok=True)
                    for p in confirmed_paths:
                        _link(p, gdir / p.name)
                elif len(confirmed_paths) == 1:
                    _link(confirmed_paths[0], singles_dir / confirmed_paths[0].name)
                for p in skipped_paths:
                    _link(p, singles_dir / p.name)
            else:
                ndir = neg_dir / f"n{idx:04d}"
                ndir.mkdir(exist_ok=True)
                for rec in all_recs:
                    _link(rec.path, ndir / rec.path.name)

        for gi, paths in enumerate(self._manual_calib_groups):
            if not self._manual_group_vars.get(gi, _TRUE_STUB).get():
                continue
            if len(paths) < 2:
                continue
            gdir = groups_dir / f"manual_{gi:04d}"
            gdir.mkdir(exist_ok=True)
            for p in paths:
                _link(p, gdir / p.name)

        for img_idx, rec in enumerate(self._solo_originals):
            if self._solo_vars.get(img_idx, tk.BooleanVar(value=False)).get():
                _link(rec.path, singles_dir / rec.path.name)

        if errors:
            error_handler.show_warning(
                self, "Some files skipped",
                user_msg=f"{count_of(len(errors), 'file')} could not be prepared for calibration.",
                detail="\n".join(errors[:10]),
            )

        n_groups = sum(1 for d in groups_dir.iterdir() if d.is_dir())
        n_negs   = sum(1 for d in neg_dir.iterdir() if d.is_dir())
        if n_groups == 0 and n_negs == 0:
            error_handler.show_info(
                self, "Not enough data",
                user_msg=(
                    "Need at least one confirmed group or one wrong-match group to calibrate.\n\n"
                    "Check some groups as correct or uncheck wrongly matched groups first."
                ),
            )
            self._drop_calib_folder()
            return

        # Build inline calibration panel
        from calibration_window import CalibrationPanel
        from config import Settings

        calib_settings = copy.deepcopy(self._settings) if self._settings else Settings()
        calib_settings.calib_folder = str(base)

        def _apply_cb(threshold: int, preview_ratio: float) -> None:
            pass  # main.py handles settings persistence via calibration_applied_cb

        # Hide scrollable area, show inline panel
        self._nav_bar_frame.pack_forget()
        self._fp_calib_row.pack_forget()
        self._canvas_container.pack_forget()

        self._calib_inline_frame = tk.Frame(self, bg=_M_BG)
        self._calib_inline_frame.pack(fill=tk.BOTH, expand=True)

        # Back bar
        back_bar = tk.Frame(self._calib_inline_frame, bg=_M_SURFACE,
                            highlightthickness=0)
        back_bar.pack(fill=tk.X)
        _mat_btn(back_bar, "◀  Back to Review", self._restore_review,
                 "#455A64").pack(side=tk.LEFT, padx=10, pady=6)
        tk.Label(back_bar,
                 text=f"Dataset: {n_groups} group folder{'s' if n_groups != 1 else ''}",
                 font=("Segoe UI", 8), bg=_M_SURFACE, fg=_M_TEXT2,
                 ).pack(side=tk.LEFT, padx=12)

        # Embed calibration panel (starts on "Run" tab since data is pre-loaded)
        panel = CalibrationPanel(
            self._calib_inline_frame,
            calib_settings,
            apply_cb=_apply_cb,
            start_on_run_tab=True,
        )
        panel.pack(fill=tk.BOTH, expand=True)

    # ── false-positive calibration popup ────────────────────────────────────

    def _is_video_group(self, idx: int) -> bool:
        grp = self._groups[idx]
        return any(getattr(r, "is_video", False) for r in grp.originals + grp.previews)

    def _run_fp_calibration(self) -> None:
        """Open false-positive calibration popup."""
        if not self._fp_calib_groups:
            return

        win = tk.Toplevel(self)
        win.title("Calibrate False Positives")
        win.geometry("500x400")
        win.resizable(False, False)
        win.configure(bg=_M_BG)
        win.transient(self.winfo_toplevel())
        win.grab_set()

        # Summary
        n_groups = len(self._fp_calib_groups)
        # The threshold is for photos.  Videos are compared by picture and
        # sound and would only add wrong zero distances.
        n_videos = sum(
            1 for idx in self._fp_calib_groups
            if idx < len(self._groups) and self._is_video_group(idx))
        n_fp = 0
        for idx in self._fp_calib_groups:
            if idx >= len(self._groups) or self._is_video_group(idx):
                continue
            grp = self._groups[idx]
            for img_idx in range(len(grp.previews)):
                key = (idx, "prev", img_idx)
                if not self._image_vars.get(key, _TRUE_STUB).get():
                    n_fp += 1

        tk.Label(win, text="False-Positive Calibration",
                 font=("Segoe UI", 14, "bold"), bg=_M_BG, fg=_M_TEXT1,
                 ).pack(padx=20, pady=(20, 4))
        tk.Label(win, text=f"{n_groups} group{'s' if n_groups != 1 else ''}  \u00b7  {n_fp} false-positive image{'s' if n_fp != 1 else ''}",
                 font=("Segoe UI", 9), bg=_M_BG, fg=_M_TEXT2,
                 ).pack(padx=20, pady=(0, 16))

        tk.Frame(win, height=1, bg=_M_DIVIDER).pack(fill=tk.X, padx=20)

        # Description
        tk.Label(win, text=(
            "This will compute pHash distances between false-positive images\n"
            "and the originals, then suggest a tighter threshold that avoids\n"
            "these wrong matches.\n\n"
            "Selected images = correctly matched duplicates\n"
            "Deselected images = false positives (not real duplicates)"
            + ("\n\nVideo groups are left out: videos do not use this threshold."
               if n_videos else "")
        ), font=("Segoe UI", 9), bg=_M_BG, fg=_M_TEXT2,
                 justify=tk.LEFT, anchor=tk.W,
                 ).pack(padx=20, pady=16, anchor=tk.W)

        # Progress area
        progress_frame = tk.Frame(win, bg=_M_BG)
        progress_frame.pack(fill=tk.X, padx=20, pady=(0, 8))
        progress_var = tk.DoubleVar(value=0)
        progress_bar = ttk.Progressbar(progress_frame, variable=progress_var, maximum=100)
        progress_bar.pack(fill=tk.X, pady=4)
        progress_lbl = tk.Label(progress_frame, text="Ready", bg=_M_BG, fg=_M_TEXT2,
                                font=("Segoe UI", 9))
        progress_lbl.pack()

        # Result area (hidden until calibration done)
        result_frame = tk.Frame(win, bg=_M_BG)

        # Buttons
        btn_frame = tk.Frame(win, bg=_M_BG)
        btn_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=20, pady=16)

        cancel_btn = _mat_btn(btn_frame, "Cancel", win.destroy, "#455A64")
        cancel_btn.pack(side=tk.RIGHT, padx=4)

        interrupted = [False]

        def _do_calibrate():
            # Disable start, show interrupt
            start_btn.pack_forget()
            cancel_btn.pack_forget()
            interrupt_btn = _mat_btn(btn_frame, "Interrupt", lambda: interrupted.__setitem__(0, True), _RV_BTN_ERROR)
            interrupt_btn.pack(side=tk.RIGHT, padx=4)

            current_threshold = self._settings.threshold if self._settings else 2

            def _worker():
                fp_distances = []
                total_pairs = 0

                # Count total work
                for idx in self._fp_calib_groups:
                    if idx >= len(self._groups) or self._is_video_group(idx):
                        continue
                    grp = self._groups[idx]
                    n_orig = len(grp.originals)
                    n_fp_in_grp = sum(
                        1 for i in range(len(grp.previews))
                        if not self._image_vars.get((idx, "prev", i), _TRUE_STUB).get()
                    )
                    total_pairs += n_orig * n_fp_in_grp

                if total_pairs == 0:
                    self.after(0, lambda: _show_result(win, result_frame, progress_lbl, btn_frame,
                                                        None, current_threshold, interrupted))
                    return

                done = 0
                for idx in self._fp_calib_groups:
                    if interrupted[0]:
                        break
                    if idx >= len(self._groups) or self._is_video_group(idx):
                        continue
                    grp = self._groups[idx]
                    for img_idx, rec in enumerate(grp.previews):
                        if interrupted[0]:
                            break
                        key = (idx, "prev", img_idx)
                        if self._image_vars.get(key, _TRUE_STUB).get():
                            continue  # This is a correctly matched image, skip
                        # This is a false positive — compute rotation-aware distance to originals.
                        # Mirror _can_be_similar(): take the minimum across all 7 orientation
                        # combinations so rotated duplicates produce an accurate calibration signal.
                        for orig in grp.originals:
                            if interrupted[0]:
                                break
                            try:
                                dist_normal = rec.phash - orig.phash
                                dist_r90    = (orig.phash - rec.phash_r90)  if rec.phash_r90  is not None else dist_normal
                                dist_r180   = (orig.phash - rec.phash_r180) if rec.phash_r180 is not None else dist_normal
                                dist_r270   = (orig.phash - rec.phash_r270) if rec.phash_r270 is not None else dist_normal
                                dist_ar90   = (rec.phash_r90  - orig.phash) if rec.phash_r90  is not None else dist_normal
                                dist_ar180  = (rec.phash_r180 - orig.phash) if rec.phash_r180 is not None else dist_normal
                                dist_ar270  = (rec.phash_r270 - orig.phash) if rec.phash_r270 is not None else dist_normal
                                dist = min(dist_normal, dist_r90, dist_r180, dist_r270,
                                           dist_ar90, dist_ar180, dist_ar270)
                                fp_distances.append(dist)
                            except Exception:
                                pass
                            done += 1
                            pct = done / max(total_pairs, 1) * 100
                            self.after(0, lambda p=pct, d=done, t=total_pairs:
                                       _update_progress(progress_var, progress_lbl, p, d, t))

                if interrupted[0]:
                    self.after(0, lambda: _on_interrupted(win, progress_lbl, btn_frame))
                    return

                min_fp = min(fp_distances) if fp_distances else None
                self.after(0, lambda: _show_result(win, result_frame, progress_lbl, btn_frame,
                                                    min_fp, current_threshold, interrupted))

            threading.Thread(target=_worker, daemon=True).start()

        def _update_progress(pvar, plbl, pct, done, total):
            pvar.set(pct)
            plbl.configure(text=f"Computing distances... {done}/{total} pairs")

        def _on_interrupted(w, plbl, bf):
            plbl.configure(text="Calibration interrupted \u2014 no changes applied.")
            for child in bf.winfo_children():
                child.destroy()
            _mat_btn(bf, "Close", w.destroy, "#455A64").pack(side=tk.RIGHT, padx=4)

        def _show_result(w, rf, plbl, bf, min_fp_dist, current_thr, interrupted_flag):
            progress_var.set(100)

            for child in bf.winfo_children():
                child.destroy()

            rf.pack(fill=tk.X, padx=20, pady=8)

            if min_fp_dist is None:
                plbl.configure(text="No false-positive pairs found.")
                tk.Label(rf, text="Could not compute distances. Check that groups have originals.",
                         font=("Segoe UI", 9), bg=_M_BG, fg=_M_TEXT2).pack(anchor=tk.W)
                _mat_btn(bf, "Close", w.destroy, "#455A64").pack(side=tk.RIGHT, padx=4)
                return

            suggested = max(1, min_fp_dist - 1)
            plbl.configure(text="Calibration complete.")

            tk.Label(rf, text=f"Minimum false-positive pHash distance:  {min_fp_dist}",
                     font=("Segoe UI", 10, "bold"), bg=_M_BG, fg=_M_TEXT1).pack(anchor=tk.W, pady=2)
            tk.Label(rf, text=f"Current threshold:  {current_thr}",
                     font=("Segoe UI", 9), bg=_M_BG, fg=_M_TEXT2).pack(anchor=tk.W)

            if suggested < current_thr:
                tk.Label(rf, text=f"Recommended threshold:  {suggested}",
                         font=("Segoe UI", 10, "bold"), bg=_M_BG, fg=_M_SUCCESS).pack(anchor=tk.W, pady=4)
                tk.Label(rf, text="Lowering the threshold will prevent these false-positive matches.",
                         font=("Segoe UI", 9), bg=_M_BG, fg=_M_TEXT2).pack(anchor=tk.W)

                def _apply_and_close():
                    if self._settings:
                        self._settings.threshold = suggested
                        self._save_settings()
                    if self._threshold_cb:
                        self._threshold_cb(suggested)
                    self._fp_calib_groups.clear()
                    self._update_fp_calib_btn()
                    w.destroy()
                    self._refresh_page_keep_scroll()

                _mat_btn(bf, "Apply & Close", _apply_and_close, _RV_BTN_SUCCESS).pack(side=tk.RIGHT, padx=4)
            else:
                tk.Label(rf, text="Current threshold is already optimal for these images.",
                         font=("Segoe UI", 10, "bold"), bg=_M_BG, fg=_M_PRIMARY).pack(anchor=tk.W, pady=4)

            _mat_btn(bf, "Close", w.destroy, "#455A64").pack(side=tk.RIGHT, padx=4)

        start_btn = _mat_btn(btn_frame, "Start Calibration", _do_calibrate, _RV_BTN_PRIMARY)
        start_btn.pack(side=tk.RIGHT, padx=4)

    # ── manual calibration groups section ────────────────────────────────────

    def _build_manual_group_card(self, mg_idx: int) -> None:
        """Render a proper group card for a manually-created calibration group."""
        paths = self._manual_calib_groups[mg_idx]
        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        _tkframe(card_wrap, bg=_M_MANUAL, width=4).pack(side=tk.LEFT, fill=tk.Y)
        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Header
        head = _tkframe(card, bg=_M_MANUAL_TINT, pady=0)
        head.pack(fill=tk.X)

        g_var = self._manual_group_vars.get(mg_idx)
        if g_var is None:
            g_var = tk.BooleanVar(value=True)
            self._manual_group_vars[mg_idx] = g_var

        _mcb_kw = {}
        if self._cb_unchecked and self._cb_checked:
            _mcb_kw = dict(image=self._cb_unchecked, selectimage=self._cb_checked,
                           indicatoron=False, bd=0, relief=tk.FLAT, selectcolor=_M_MANUAL_TINT)
        else:
            _mcb_kw = dict(selectcolor=_M_SUCCESS)
        cb = tk.Checkbutton(
            head, variable=g_var,
            **_mcb_kw,
        )
        cb.configure(bg=_M_MANUAL_TINT, activebackground=_M_MANUAL_TINT)
        cb.pack(side=tk.LEFT, padx=(10, 0), pady=8)

        _tklabel(
            head, bg=_M_MANUAL_TINT, fg=_M_MANUAL,
            text=f"Manual Group #{mg_idx + 1}  ·  {len(paths)} image{'s' if len(paths) != 1 else ''}",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=8, pady=8)

        _tklabel(
            head, bg=_M_MANUAL, fg=on_colour(_M_MANUAL), text=" MANUAL ",
            font=("Segoe UI", 8, "bold"),
            padx=6, pady=2,
        ).pack(side=tk.LEFT, padx=4)

        _tklabel(
            head, bg=_M_MANUAL_TINT, fg=_M_TEXT2, text="↗ calibration only",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT, padx=4)

        _mat_btn(
            head, "✕  Remove Group",
            lambda i=mg_idx: self._manual_remove_group(i),
            bg=_M_ERROR_TINT, fg=_M_ERROR, font_size=8,
        ).pack(side=tk.RIGHT, padx=8, pady=6)

        # Image tiles
        img_frame = _tkframe(card, bg=_M_MANUAL_TINT, padx=10, pady=8)
        img_frame.pack(fill=tk.X)

        COLS = 4
        for i, path in enumerate(paths):
            rec = self._path_to_record(path)
            if rec is not None:
                dummy_var = tk.BooleanVar(value=True)
                tile = self._build_image_tile(img_frame, rec, dummy_var, i % COLS, i // COLS,
                                              bg=_M_MANUAL_TINT)
            else:
                tile = _tkframe(img_frame, bg=_M_MANUAL_TINT, padx=4, pady=4)
                tile.grid(row=i // COLS, column=i % COLS, padx=4, pady=4, sticky=tk.NW)
                lbl = _tklabel(tile, bg=_M_MANUAL_TINT,
                               image=self._get_placeholder(_THUMB_SIZE, _M_MANUAL_TINT))
                lbl.pack()
                self._load_thumbnail_async(path, lbl, _THUMB_SIZE)
                _tklabel(
                    tile, bg=_M_MANUAL_TINT, fg=_M_TEXT2,
                    text=(path.name[:15] + "…" if len(path.name) > 16 else path.name),
                    font=("Segoe UI", 8),
                ).pack()
            # Per-image remove button → sends image to Unsorted
            _mat_btn(tile, "↩  Unsorted",
                     lambda p=path, gi=mg_idx: self._remove_image_from_manual_group(gi, p),
                     bg=_M_WARNING_TINT, fg=_M_WARNING, font_size=7).pack(pady=(2, 0))

    def _update_manual_sel_count(self) -> None:
        n = len(self._manual_selected_paths)
        if hasattr(self, "_manual_sel_lbl") and self._manual_sel_lbl.winfo_exists():
            self._manual_sel_lbl.configure(
                text=f"{n} selected",
                fg=_M_MANUAL if n > 0 else _M_TEXT3,
            )

    def _manual_toggle(self, path: Path) -> None:
        cell = self._manual_tile_frames.get(path)
        if cell is None or not cell.winfo_exists():
            return
        if path in self._manual_selected_paths:
            self._manual_selected_paths.discard(path)
            cell.configure(highlightbackground=cell.cget("bg"), highlightthickness=0)
        else:
            self._manual_selected_paths.add(path)
            cell.configure(highlightbackground=_M_MANUAL, highlightthickness=3)
        self._update_manual_sel_count()

    def _manual_toggle_shift(self, event: tk.Event, path: Path) -> None:
        """Handle click with optional Shift for range selection in the solo section."""
        shift_held = bool(event.state & 0x0001)
        if shift_held and self._last_solo_click_path is not None and self._solo_visible_paths:
            try:
                i1 = self._solo_visible_paths.index(self._last_solo_click_path)
                i2 = self._solo_visible_paths.index(path)
            except ValueError:
                # Fallback to normal toggle if path not in visible list
                self._manual_toggle(path)
                self._last_solo_click_path = path
                return
            lo, hi = min(i1, i2), max(i1, i2)
            for p in self._solo_visible_paths[lo:hi + 1]:
                if p not in self._manual_selected_paths:
                    self._manual_selected_paths.add(p)
                    cell = self._manual_tile_frames.get(p)
                    if cell and cell.winfo_exists():
                        cell.configure(highlightbackground=_M_MANUAL, highlightthickness=3)
            self._update_manual_sel_count()
        else:
            self._manual_toggle(path)
            self._last_solo_click_path = path

    def _remove_image_from_manual_group(self, mg_idx: int, path: Path) -> None:
        """Remove a single image from a manual group; it goes to the Unsorted pool."""
        if mg_idx >= len(self._manual_calib_groups):
            return
        group = self._manual_calib_groups[mg_idx]
        if path not in group:
            return
        group.remove(path)
        self._unsorted_paths.append(path)
        # path stays in _manual_used_paths (now it's in unsorted, not solo)
        if len(group) < 2:
            # Group too small — dissolve it, send remaining to unsorted too
            for p in list(group):
                self._unsorted_paths.append(p)
            self._manual_calib_groups.pop(mg_idx)
        self._reinit_manual_vars()
        self._render_page(self._current_page)

    def _return_unsorted_to_solo(self, path: Path) -> None:
        """Return an unsorted image back to the solo section."""
        if path in self._unsorted_paths:
            self._unsorted_paths.remove(path)
            self._manual_used_paths.discard(path)
            self._render_page(self._current_page)

    def _build_unsorted_section(self) -> None:
        """Card showing images removed from manual groups — staging area before re-grouping."""
        if not self._unsorted_paths:
            return

        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        _tkframe(card_wrap, bg=_M_WARNING, width=4).pack(side=tk.LEFT, fill=tk.Y)
        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        head = _tkframe(card, bg=_M_WARNING_TINT, pady=0)
        head.pack(fill=tk.X)
        _tklabel(
            head, bg=_M_WARNING_TINT, fg=_M_WARNING,
            text=f"Unsorted  ({len(self._unsorted_paths)} image{'s' if len(self._unsorted_paths) != 1 else ''})",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=12, pady=8)
        _tklabel(
            head, bg=_M_WARNING_TINT, fg=_M_TEXT2,
            text="Images removed from manual groups — return to Unique images to re-group",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT, padx=4)

        grid_frame = _tkframe(card, bg=_M_WARNING_TINT, padx=10, pady=8)
        grid_frame.pack(fill=tk.X)

        COLS = 5
        for i, path in enumerate(self._unsorted_paths):
            rec = self._path_to_record(path)
            cell = _tkframe(grid_frame, bg=_M_WARNING_TINT, padx=4, pady=4)
            cell.grid(row=i // COLS, column=i % COLS, padx=4, pady=4, sticky=tk.NW)

            lbl = _tklabel(cell, bg=_M_WARNING_TINT,
                           image=self._get_placeholder(_THUMB_SIZE, _M_WARNING_TINT))
            lbl.pack()
            self._load_thumbnail_async(path, lbl, _THUMB_SIZE)

            if rec is not None:
                _tklabel(cell, bg=_M_WARNING_TINT, fg=_M_TEXT2,
                         text=f"{rec.width}×{rec.height}  {rec.size_label()}",
                         font=("Segoe UI", 8)).pack()

            fname = path.name
            _tklabel(
                cell, bg=_M_WARNING_TINT, fg=_M_TEXT1,
                text=(fname[:14] + "…" if len(fname) > 15 else fname),
                font=("Segoe UI", 8),
            ).pack()

            _mat_btn(cell, "↩  Return to Unique",
                     lambda p=path: self._return_unsorted_to_solo(p),
                     bg=_M_SOLO_TINT, fg=_M_SOLO_BORDER, font_size=7).pack(pady=(3, 0))

    def _manual_create_group(self) -> None:
        if len(self._manual_selected_paths) < 2:
            if hasattr(self, "_manual_sel_lbl") and self._manual_sel_lbl.winfo_exists():
                self._manual_sel_lbl.configure(
                    text="Select at least 2 images first", fg=_M_ERROR)
            return
        paths = list(self._manual_selected_paths)
        self._manual_calib_groups.append(paths)
        self._manual_used_paths.update(paths)
        self._manual_selected_paths.clear()
        self._reinit_manual_vars()
        self._render_page(self._current_page)

    def _manual_remove_group(self, idx: int) -> None:
        if 0 <= idx < len(self._manual_calib_groups):
            paths = self._manual_calib_groups.pop(idx)
            # Send all images in the removed group to Unsorted
            still_in_other_groups = {p for g in self._manual_calib_groups for p in g}
            for p in paths:
                if p not in still_in_other_groups and p not in self._unsorted_paths:
                    self._unsorted_paths.append(p)
                    # Keep in _manual_used_paths since it's now in unsorted
            self._reinit_manual_vars()
            self._render_page(self._current_page)

    # ── manual trash selection ────────────────────────────────────────────────

    def _bind_trash_select(self, widget: tk.Widget, path: Path) -> None:
        """Recursively bind <Button-1> for manual trash selection, skipping Checkbutton."""
        if not isinstance(widget, tk.Checkbutton):
            widget.bind("<Button-1>", lambda e, p=path: self._manual_trash_toggle_shift(e, p))
        for child in widget.winfo_children():
            self._bind_trash_select(child, path)

    def _manual_trash_toggle_shift(self, event: tk.Event, path: Path) -> None:
        """Handle click with optional Shift for range selection."""
        shift_held = bool(event.state & 0x0001)
        if shift_held and self._last_solo_click_path is not None and self._solo_visible_paths:
            try:
                i1 = self._solo_visible_paths.index(self._last_solo_click_path)
                i2 = self._solo_visible_paths.index(path)
            except ValueError:
                self._manual_trash_toggle(path)
                self._last_solo_click_path = path
                return
            lo, hi = min(i1, i2), max(i1, i2)
            for p in self._solo_visible_paths[lo:hi + 1]:
                if p not in self._manual_trash_selected:
                    self._manual_trash_selected.add(p)
                    cell = self._manual_trash_tile_frames.get(p)
                    if cell and cell.winfo_exists():
                        cell.configure(highlightbackground=_M_ERROR, highlightthickness=3)
            self._update_trash_sel_count()
        else:
            self._manual_trash_toggle(path)
            self._last_solo_click_path = path

    def _manual_trash_toggle(self, path: Path) -> None:
        """Toggle a path's selection state for manual trash."""
        cell = self._manual_trash_tile_frames.get(path)
        if path in self._manual_trash_selected:
            self._manual_trash_selected.discard(path)
            if cell and cell.winfo_exists():
                cell.configure(highlightthickness=0)
        else:
            self._manual_trash_selected.add(path)
            if cell and cell.winfo_exists():
                cell.configure(highlightbackground=_M_ERROR, highlightthickness=3)
        self._update_trash_sel_count()

    def _update_trash_sel_count(self) -> None:
        n = len(self._manual_trash_selected)
        if hasattr(self, "_trash_sel_count_lbl") and self._trash_sel_count_lbl.winfo_exists():
            self._trash_sel_count_lbl.configure(
                text=f"{n} selected",
                fg=_M_ERROR if n > 0 else _M_TEXT3,
            )
        if hasattr(self, "_trash_sel_btn") and self._trash_sel_btn.winfo_exists():
            self._trash_sel_btn.configure(state=tk.NORMAL if n > 0 else tk.DISABLED)

    def _on_trash_selected(self) -> None:
        """Move manually-selected images (from originals/solo) to trash."""
        if not self._manual_trash_selected:
            return
        paths = list(self._manual_trash_selected)

        # Use the folder that was active when the viewer was opened, not the
        # current field value (which the user may have edited since scanning).
        out = self._out_folder
        if out and not os.path.exists(out):
            error_handler.show_warning(
                self, "Output Folder Missing",
                f"The output folder no longer exists:\n{out}\n\n"
                "Re-run the scan with a valid output folder.",
            )
            return
        trash_dir = Path(out) / "trash" if out else paths[0].parent / "trash"
        dry = bool(self._settings.dry_run) if self._settings else False
        _use_os_trash = self._to_bin()

        self._trash_sel_btn.configure(state=tk.DISABLED)
        self._status_lbl.configure(text="Moving selected to trash…")
        self.update_idletasks()

        def _do() -> None:
            from mover import trash_files
            went: "list[tuple[Path, Optional[Path]]]" = []
            try:
                moved, errors = trash_files(
                    paths, trash_dir, dry_run=dry, use_os_trash=_use_os_trash,
                    moved_out=went)
            except Exception as exc:
                moved, errors = len(went), [str(exc)]
            # Build items list for the duplicates card
            items: list[dict] = [
                {"original": p, "trash": tp or trash_dir / p.name, "bin": tp is None,
                 "rec": self._path_to_record(p)}
                for p, tp in went]
            if not dry:
                self._moves.add(went, trash_dir.parent)
            self._tell_window(lambda: self._on_trash_selected_done(
                items, moved, errors, trash_dir, dry))

        threading.Thread(target=_do, daemon=True).start()

    def _on_trash_selected_done(
        self,
        items: list[dict],
        moved: int,
        errors: list,
        trash_dir: Path,
        dry: bool,
    ) -> None:
        self._manual_trashed_items.extend(items)
        newly = {it["original"] for it in items}
        self._manual_trash_selected -= newly
        self._trashed_paths.update(newly)
        if trash_dir and not dry and moved > 0:
            from mover import ops_log_path as _ops_log_path_fn
            self._ops_log_path = _ops_log_path_fn(trash_dir.parent)
            if self._revertable():
                self._show_revert_buttons()
        where = "the Recycle Bin" if any(it["bin"] for it in items) and not dry else "trash"
        msg = f"Moved {count_of(moved, 'file')} to {where}."
        if errors:
            msg += f"  ({len(errors)} error{'s' if len(errors) != 1 else ''})"
        if dry:
            msg = f"Dry run: would move {moved} file{'s' if moved != 1 else ''}."
        self._status_lbl.configure(text=msg)
        self._render_page(self._current_page)
        self._update_trash_sel_count()

    def _on_revert_manual_item(self, item: dict) -> None:
        """Move a single manually-trashed file back to its original location."""
        original: Path = item["original"]
        trash_path: Path = item["trash"]
        if not trash_path.exists():
            error_handler.show_warning(
                self, "Revert",
                user_msg=f"'{trash_path.name}' could not be found in the trash folder.\nIt may have already been moved or deleted.",
                detail=f"Expected path: {trash_path}",
            )
            return
        from mover import undo_log_in_use
        if self._ops_log_path and undo_log_in_use(self._ops_log_path.parent):
            error_handler.show_warning(
                self, "Revert", user_msg="Files are being moved right now.\nTry again in a moment.")
            return
        try:
            restored: "list[tuple[Path, Path, Path]]" = []
            if self._ops_log_path:
                # Through the log, or "Revert All" would look for it later.
                from mover import revert_operations
                revert_operations(self._ops_log_path, paths=[trash_path],
                                  restored_out=restored)
            if not restored:
                from mover import _unique_path
                original.parent.mkdir(parents=True, exist_ok=True)
                now = _unique_path(original)        # never over a newer file
                shutil.move(str(trash_path), str(now))
                if now != original:
                    restored.append((original, trash_path, now))
            self._note_restored(restored)
            if item in self._manual_trashed_items:
                self._manual_trashed_items.remove(item)
            self._trashed_paths.discard(original)
            self._status_lbl.configure(text=f"Reverted: {original.name}")
            self._update_move_buttons()
            self._render_page(self._current_page)
        except Exception as exc:
            error_handler.show_error(
                self, "Revert Failed",
                user_msg="Could not move the file back to its original location.\nCheck that you have permission to write to the destination folder.",
                detail=str(exc),
                exc=exc,
            )

    def _build_manual_duplicates_section(self) -> None:
        """Card showing images manually moved to trash, with per-item revert."""
        if not self._manual_trashed_items:
            return

        outer = _tkframe(self._inner_frame, bg=_M_BG, pady=5, padx=12)
        outer.pack(fill=tk.X)

        card_wrap = _tkframe(outer, bg=_M_SURFACE, highlightthickness=0)
        card_wrap.pack(fill=tk.X)

        _tkframe(card_wrap, bg=_M_ERROR, width=4).pack(side=tk.LEFT, fill=tk.Y)
        card = _tkframe(card_wrap, bg=_M_SURFACE)
        card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        head = _tkframe(card, bg=_M_ERROR_TINT, pady=0)
        head.pack(fill=tk.X)
        _tklabel(
            head, bg=_M_ERROR_TINT, fg=_M_ERROR,
            text=f"Duplicates  ({len(self._manual_trashed_items)} manually trashed)",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=12, pady=8)
        _tklabel(
            head, bg=_M_ERROR_TINT, fg=_M_TEXT3,
            text=("Images you moved to the Windows Recycle Bin — restore them there"
                  if all(it.get("bin") for it in self._manual_trashed_items)
                  else "Images you manually moved to trash — click Revert to restore"),
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT, padx=4)

        grid_frame = _tkframe(card, bg=_M_ERROR_TINT, padx=10, pady=8)
        grid_frame.pack(fill=tk.X)

        COLS = 5
        for i, item in enumerate(self._manual_trashed_items):
            path: Path = item["original"]
            trash_path: Path = item["trash"]
            rec: Optional[ImageRecord] = item["rec"]

            cell = _tkframe(grid_frame, bg=_M_ERROR_TINT, padx=4, pady=4)
            cell.grid(row=i // COLS, column=i % COLS, padx=4, pady=4, sticky=tk.NW)

            thumb_lbl = _tklabel(cell, bg=_M_ERROR_TINT,
                                 image=self._get_placeholder(_THUMB_SIZE, _M_ERROR_TINT))
            thumb_lbl.pack()
            self._load_thumbnail_async(trash_path if trash_path.exists() else path,
                                       thumb_lbl, _THUMB_SIZE, grayscale=True)

            _tklabel(cell, bg=_M_ERROR_TINT, fg=_M_TEXT2, text="🗑  Trashed",
                     font=("Segoe UI", 8, "bold"),
                     ).pack(pady=(2, 0))

            fname = path.name
            _tklabel(
                cell, bg=_M_ERROR_TINT, fg=_M_TEXT2,
                text=(fname[:15] + "…" if len(fname) > 16 else fname),
                font=("Segoe UI", 8),
                wraplength=_THUMB_SIZE,
            ).pack()
            if rec is not None:
                _tklabel(cell, bg=_M_ERROR_TINT, fg=_M_TEXT3,
                         text=f"{rec.width}×{rec.height}  {rec.size_label()}",
                         font=("Segoe UI", 8)).pack()

            if item.get("bin"):
                _tklabel(cell, bg=_M_ERROR_TINT, fg=_M_TEXT3, text="in the Recycle Bin",
                         font=("Segoe UI", 8)).pack(pady=(3, 0))
                continue
            _mat_btn(cell, "↩  Revert",
                     lambda it=item: self._on_revert_manual_item(it),
                     bg=_M_WARNING_TINT, fg=_M_WARNING, font_size=7).pack(pady=(3, 0))

    # ── var initialisation (runs once, preserves state across page changes) ──────

    def _init_vars(self) -> None:
        """Pre-create BooleanVars for solo images only.
        Group/image vars are created lazily by _ensure_group_vars()."""
        sc = self._selection_cache or {}
        solo_cached = sc.get("solo", {})
        for img_idx in range(len(self._solo_originals)):
            if img_idx not in self._solo_vars:
                default = solo_cached.get(img_idx, False)
                self._solo_vars[img_idx] = tk.BooleanVar(value=default)

    def _ensure_group_vars(self, idx: int) -> None:
        """Lazily create BooleanVars for a single group (idempotent)."""
        if idx in self._group_vars:
            return  # already initialised
        sc = self._selection_cache or {}
        grp_cached = sc.get("groups", {})
        img_cached = sc.get("images", {})
        grp = self._groups[idx]
        # Ticked unless the scan itself was not sure.  "UNCONFIRMED -- verify"
        # groups used to come ticked like all others, so Move Duplicates would
        # have trashed files nobody had verified.
        sure = not getattr(grp, "is_ambiguous", False)
        g_default = grp_cached.get(idx, sure)
        self._group_vars[idx] = tk.BooleanVar(value=g_default)
        self._group_status[idx] = ""
        for img_idx in range(len(grp.originals)):
            key = (idx, "orig", img_idx)
            default = img_cached.get(str(key), True)
            self._image_vars[key] = tk.BooleanVar(value=default)
        for img_idx in range(len(grp.previews)):
            key = (idx, "prev", img_idx)
            default = img_cached.get(str(key), sure)
            self._image_vars[key] = tk.BooleanVar(value=default)

    def keep_choices(self) -> dict:
        """Keep ticks and splits with the list of moved files, for the next
        start: what the user has rejected must not be offered as a duplicate."""
        choices = self.export_selection_cache()
        self._moves.keep_review(choices)
        return choices

    def export_selection_cache(self) -> dict:
        """Export current checkbox states so they can be restored later."""
        groups = {idx: var.get() for idx, var in self._group_vars.items()}
        images = {str(key): var.get() for key, var in self._image_vars.items()}
        solo = {idx: var.get() for idx, var in self._solo_vars.items()}
        # Splits a keep rule changed; the ticks above belong to those.
        splits, pristine = {}, {}
        for idx, (orig, prev) in self._pristine_split.items():
            grp = self._groups[idx]
            before = _split_paths(orig, prev)
            now = _split_paths(grp.originals, grp.previews)
            if now != before:
                splits[idx], pristine[idx] = now, before
        return {"groups": groups, "images": images, "solo": solo,
                "splits": splits, "pristine": pristine}

    def _reinit_manual_vars(self) -> None:
        """Rebuild per-manual-group BooleanVars after the group list changes."""
        new_vars: dict[int, tk.BooleanVar] = {}
        for i in range(len(self._manual_calib_groups)):
            new_vars[i] = self._manual_group_vars.get(i, tk.BooleanVar(value=True))
        self._manual_group_vars = new_vars

    def _path_to_record(self, path: Path) -> Optional[ImageRecord]:
        """Look up an ImageRecord by path — O(1) via pre-built dict."""
        return self._record_by_path.get(path)

    # ── pagination ────────────────────────────────────────────────────────────

    def _total_pages(self) -> int:
        if self._pagination_mode == "per_folder":
            # One page per source folder; no unique-images page in this mode
            return max(1, len(self._folder_labels))
        import math
        group_pages = max(1, math.ceil(len(self._groups) / self._page_size)) if self._groups else 1
        # Unique images get their own pages when present
        extra = (max(1, math.ceil(len(self._visible_unique()) / self._page_size))
                 if self._solo_originals else 0)
        return group_pages + extra

    def _visible_unique(self) -> "list[tuple[int, ImageRecord]]":
        """The unique files not used in a group made by hand, each with its
        number in the list."""
        return [(i, r) for i, r in enumerate(self._solo_originals)
                if r.path not in self._manual_used_paths]

    def _unique_page_index(self) -> int:
        """Return the index of the first page with unique images, or -1."""
        if self._pagination_mode == "per_folder":
            return -1  # no unique page in per_folder mode
        if not self._solo_originals:
            return -1
        import math
        return max(1, math.ceil(len(self._groups) / self._page_size)) if self._groups else 1

    def _is_unique_page(self, page: int) -> bool:
        if self._pagination_mode == "per_folder":
            return False
        return bool(self._solo_originals) and page >= self._unique_page_index()

    def _render_page(self, page: int, scroll: "float | None" = None) -> None:
        """Destroy current page widgets and build the requested page.

        *scroll* is where to start, in pixels.  Without it a page that is only
        drawn again stays where it is and another one starts at the top.
        """
        if scroll is None:
            same = page == self._current_page and self._inner_frame.winfo_children()
            scroll = self._canvas.canvasy(0) if same else 0.0
        # Cancel pending thumbnails
        self._thumb_batch_id += 1
        self._pending_thumbs.clear()

        # Remove accumulated var traces from previous page (prevents leaks)
        for var, tid in self._active_traces:
            try:
                var.trace_remove("write", tid)
            except Exception:
                pass
        self._active_traces.clear()
        # Clear photo refs from previous page to free memory
        self._photo_refs.clear()
        # Clear old widgets and per-page widget refs
        for widget in self._inner_frame.winfo_children():
            widget.destroy()
        self._group_border_frames.clear()
        self._group_calib_containers.clear()
        self._group_calib_badges.clear()
        self._manual_trash_tile_frames.clear()

        self._current_page = max(0, min(page, self._total_pages() - 1))
        # Also after a page was reached with the arrows or got empty
        self._on_unique_page = self._is_unique_page(self._current_page)

        # Update nav bar immediately so the user sees page info change at once.
        # NOTE: do NOT call update_idletasks() here — that would flush geometry
        # on the empty inner_frame and reset the scrollregion to zero before
        # content is built, which makes groups at the bottom of large pages vanish.
        self._update_page_nav()

        # Force canvas window to the correct width before building content so
        # group cards lay out at the right width from the start.
        canvas_w = self._canvas.winfo_width()
        if canvas_w > 1:
            self._canvas.itemconfig(self._canvas_window, width=canvas_w)

        if self._pagination_mode == "per_folder":
            self._build_per_folder_page(self._current_page)
        elif self._is_unique_page(self._current_page):
            self._build_solo_section()
        else:
            if not self._groups:
                tk.Label(
                    self._inner_frame, text="No duplicate groups found.",
                    font=("Segoe UI", 13), bg=_M_BG, fg=_M_TEXT3,
                ).pack(pady=40)
            else:
                start = self._current_page * self._page_size
                end   = min(start + self._page_size, len(self._groups))
                for idx in range(start, end):
                    try:
                        self._build_group_card(idx, self._groups[idx])
                    except Exception as exc:
                        import traceback
                        tb_str = traceback.format_exc()
                        print(tb_str)
                        # Show error placeholder so the group isn't invisible
                        try:
                            err_frame = _tkframe(self._inner_frame, bg="#FFEBEE",
                                                 pady=8, padx=12)
                            err_frame.pack(fill=tk.X, padx=12, pady=4)
                            _tklabel(err_frame, bg="#FFEBEE", fg="#C62828",
                                     text=f"⚠ Group #{idx + 1} failed to render: {exc}",
                                     font=("Segoe UI", 9)).pack(anchor=tk.W)
                        except Exception:
                            pass

            # Manual groups / broken shown on last duplicate-groups page
            last_dup_page = (self._unique_page_index() - 1
                             if self._solo_originals
                             else self._total_pages() - 1)
            if self._current_page >= last_dup_page:
                self._build_manual_duplicates_section()
                for mg_idx in range(len(self._manual_calib_groups)):
                    self._build_manual_group_card(mg_idx)
                self._build_unsorted_section()
                if self._broken_files:
                    self._build_broken_section()

        # Finalise: bind mousewheel, then schedule scrollregion via after_idle so
        # it runs only after ALL pending geometry events have been processed.
        # With large pages (100+ groups / thousands of widgets) a single
        # update_idletasks() call is not enough — geometry needs multiple
        # propagation passes before bbox("all") returns the correct full height.
        self._bind_mousewheel_recursive(self._inner_frame)

        def _finalize_scroll():
            # Two update_idletasks() passes ensure geometry is fully propagated
            # even for very large pages before we read bbox.
            self._inner_frame.update_idletasks()
            self._inner_frame.update_idletasks()
            bbox = self._canvas.bbox("all")
            if bbox:
                self._canvas.configure(scrollregion=bbox)
                self._canvas.yview_moveto(scroll / max(1, bbox[3]))

        # after_idle runs after all current events are processed (including
        # any <Configure> events triggered while packing group cards above).
        self._canvas.after_idle(_finalize_scroll)
        # Additional safety nets for very slow machines or huge pages
        self._canvas.after(300, self._on_frame_configure)
        self._canvas.after(1000, self._on_frame_configure)
        # Load thumbnails after the layout is stable
        self._flush_pending_thumbs()

    def _update_page_nav(self) -> None:
        total  = self._total_pages()
        page   = self._current_page
        n      = len(self._groups)
        start  = page * self._page_size + 1

        # Enable / disable First, Prev, Next & Last buttons
        for btn_name in ("_first_btn", "_prev_btn"):
            btn = getattr(self, btn_name, None)
            if btn and btn.winfo_exists():
                if page > 0:
                    _mat_enable(btn)
                else:
                    _mat_disable(btn)
        for btn_name in ("_next_btn", "_last_btn"):
            btn = getattr(self, btn_name, None)
            if btn and btn.winfo_exists():
                if page < total - 1:
                    _mat_enable(btn)
                else:
                    _mat_disable(btn)

        # Toggle unique button text & highlight based on state
        if hasattr(self, "_unique_btn") and self._unique_btn.winfo_exists():
            on_unique = self._on_unique_page
            if on_unique:
                _ubg = _M_SOLO_BORDER
                _ufg = on_colour(_ubg)
                self._unique_btn.configure(text="◀  Groups")
            else:
                _ubg = _M_SURFACE
                _ufg = _M_SOLO_BORDER
                self._unique_btn.configure(
                    text=f"★  Unique  ({len(self._solo_originals)})")
            self._unique_btn._mat_bg = _ubg
            self._unique_btn._mat_fg = _ufg
            self._unique_btn.configure(
                bg=_ubg, fg=_ufg,
                activebackground=_darken_color(_ubg), activeforeground=_ufg,
            )

        if self._pagination_mode == "per_folder":
            if self._folder_labels:
                folder_label = self._folder_labels[page] if page < len(self._folder_labels) else ""
                short_label = folder_label
                if len(short_label) > 60:
                    short_label = "…" + short_label[-57:]
                self._page_info_var.set(
                    f"Folder {page + 1} of {total}  ·  {short_label}")
            else:
                self._page_info_var.set(f"Page {page + 1} of {total}")
        elif self._is_unique_page(page):
            self._page_info_var.set(
                f"Unique Images  ·  {count_of(len(self._solo_originals), 'file')}  ·  page {page + 1} of {total}")
        elif n > 0:
            end = min((page + 1) * self._page_size, n)
            first = self._unique_page_index() + 1
            unique = ("" if not self._solo_originals else
                      f"  ·  unique files on page {first}" if first == total else
                      f"  ·  unique files on pages {first}–{total}")
            self._page_info_var.set(
                f"Page {page + 1} of {total}  ·  groups {start}–{end} of {n}{unique}")
        else:
            self._page_info_var.set("")

    def _toggle_unique_page(self) -> None:
        """Toggle between groups view and unique-images page."""
        if not self._solo_originals:
            return
        if self._on_unique_page:
            # Returning to groups — restore saved page + scroll
            self._render_page(self._saved_groups_page, self._saved_groups_scroll)
        else:
            # Going to unique — save current page + scroll
            self._saved_groups_page = self._current_page
            self._saved_groups_scroll = self._canvas.canvasy(0)
            self._render_page(self._unique_page_index())

    def _first_page(self) -> None:
        if self._current_page > 0:
            self._render_page(0)

    def _prev_page(self) -> None:
        if self._current_page > 0:
            self._render_page(self._current_page - 1)

    def _next_page(self) -> None:
        if self._current_page < self._total_pages() - 1:
            self._render_page(self._current_page + 1)

    def _last_page(self) -> None:
        last = self._total_pages() - 1
        if self._current_page < last:
            self._render_page(last)

    def _on_page_size_change(self, *_) -> None:
        try:
            new_size = max(1, int(self._page_size_var.get()))
        except ValueError:
            return
        # Keep the first group or unique file of this page on the new page
        unique = self._is_unique_page(self._current_page)
        first = (self._current_page - (self._unique_page_index() if unique else 0)
                 ) * self._page_size
        self._page_size = new_size
        self._render_page((self._unique_page_index() if unique else 0) + first // new_size,
                          scroll=0.0)
        # Persist the choice for next launch
        if self._settings and hasattr(self._settings, "report_page_size"):
            self._settings.report_page_size = new_size
            self._save_settings()

    def _save_settings(self) -> None:
        try:
            from config import save_settings, user_data_path
            save_settings(self._settings, user_data_path("settings.json"))
        except Exception as exc:
            print(f"[review] settings not saved: {exc}", file=sys.stderr)

    # ── scroll helpers ────────────────────────────────────────────────────────

    def _bind_mousewheel_recursive(self, widget: tk.Widget) -> None:
        """Bind mousewheel scroll to widget and all descendants (iterative, non-blocking)."""
        _skip = (ttk.Scrollbar, ttk.Scale, ttk.Combobox, tk.Text)
        stack = [widget]
        handler = self._on_mousewheel
        while stack:
            w = stack.pop()
            try:
                if not isinstance(w, _skip):
                    w.bind("<MouseWheel>", handler)
                stack.extend(w.winfo_children())
            except Exception:
                pass

    def _on_mousewheel(self, event: tk.Event) -> str:
        # yscrollincrement=1 → each unit = 1 pixel; scroll ~100 px per notch
        self._scroll_by(int(-1 * (event.delta / 120) * 100))
        return "break"   # stop event propagation → prevents duplicate scrolls

    def _scroll_canvas(self) -> tk.Canvas:
        """What the wheel and the keys move: the page, or the panel over it."""
        panel = getattr(self, "_results_canvas", None)
        return panel if panel is not None and panel.winfo_exists() else self._canvas

    def _scroll_by(self, px: int) -> None:
        canvas = self._scroll_canvas()
        if canvas.yview() != (0.0, 1.0):        # else Tk moves a short page away
            canvas.yview_scroll(px, "units")

    def _on_key(self, key: str) -> None:
        """Arrows, Page Up/Down, Home and End scroll; Left and Right turn pages."""
        canvas = self._scroll_canvas()
        page = max(60, canvas.winfo_height() - 80)
        steps = {"Up": -60, "Down": 60, "Prior": -page, "Next": page}
        if key in steps:
            self._scroll_by(steps[key])
        elif key in ("Home", "End"):
            canvas.yview_moveto(0.0 if key == "Home" else 1.0)
        elif canvas is self._canvas and self._canvas_container.winfo_manager():
            self._prev_page() if key == "Left" else self._next_page()

    def _show_page_info(self, _event: "tk.Event | None" = None) -> None:
        lbl = self._page_info_lbl
        width = lbl.winfo_width()
        lbl.configure(text=_fit_text(lbl, self._page_info_var.get(), width - 4)
                      if width > 1 else self._page_info_var.get())

    def _on_frame_configure(self, _event=None) -> None:
        # Update scrollregion only when the frame actually changed size
        # (placeholder images keep layout stable so this rarely fires after initial render)
        bbox = self._canvas.bbox("all")
        if bbox:
            self._canvas.configure(scrollregion=bbox)

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self._canvas.itemconfig(self._canvas_window, width=event.width)
