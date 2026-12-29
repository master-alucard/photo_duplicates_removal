"""
about_tab.py — About page for Image Deduper.

Provides build_about_tab(parent, app) which fills a ttk.Frame with:
  - App identity (name, version, copyright, links)
  - Auto-update toggle + Check Now button
  - Support development link (katador.net/support)
  - Privacy policy (in-app text + link to the online policy)
  - Open-source library attributions, including the bundled FFmpeg binary
  - System information
"""
from __future__ import annotations

import platform
import sys
import threading
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

import ui_icons

if TYPE_CHECKING:
    from main import App   # type-check only; no runtime circular import

# ── App metadata ─────────────────────────────────────────────────────────────

APP_NAME      = "Image Deduper"
APP_VERSION   = "1.4.6"
APP_COPYRIGHT = "© 2026 Katador.net  ·  Free software under the MIT License"
APP_EMAIL     = "support@katador.net"
GITHUB_URL    = "https://github.com/master-alucard/photo_duplicates_removal"
WEBSITE_URL   = "https://katador.net"
SUPPORT_URL   = "https://katador.net/support/"
PRIVACY_URL   = "https://katador.net/imagededuper/privacy/"
RELEASES_API  = "https://api.github.com/repos/master-alucard/photo_duplicates_removal/releases/latest"

# ── Material Design 3 colour palette (light defaults, overwritten by _apply_theme) ──

_BG          = "#F4F4F5"
_SURFACE     = "#FFFFFF"
_PRIMARY     = "#1565C0"
_PRIMARY_TINT= "#E8EFF9"
_SUCCESS     = "#2E7D32"
_SUCCESS_TINT= "#E8F5E9"
_ERROR       = "#C62828"
_ERROR_TINT  = "#FFEBEE"
_WARNING     = "#E65100"
_DIVIDER     = "#DDE1E6"
_TEXT1       = "#1B1B1F"
_TEXT2       = "#49454F"
_TEXT3       = "#79747E"
_SURFACE2    = "#ECEEF2"
_HERO_BG     = "#1565C0"
_HERO_NAME   = "#FFFFFF"
_HERO_VER    = "#BBDEFB"
_HERO_SUB    = "#90CAF9"
_HERO_BTN    = "#0D47A1"
_PRIVACY_BG  = "#F4F4F5"
_BTN_PRIMARY = "#1565C0"


def _apply_theme(dark: bool = False) -> None:
    """Overwrite module colours from the theme palette."""
    global _BG, _SURFACE, _PRIMARY, _PRIMARY_TINT
    global _SUCCESS, _SUCCESS_TINT, _ERROR, _ERROR_TINT, _WARNING
    global _DIVIDER, _TEXT1, _TEXT2, _TEXT3, _SURFACE2
    global _HERO_BG, _HERO_NAME, _HERO_VER, _HERO_SUB, _HERO_BTN
    global _PRIVACY_BG, _BTN_PRIMARY
    import theme as _t
    p = _t.get_palette(dark)
    _BG          = p["BG"]
    _SURFACE     = p["CARD_BG"]
    _PRIMARY     = p["ACCENT"]
    _PRIMARY_TINT= p["PRIMARY_TINT"]
    _SUCCESS     = p["SUCCESS"]
    _SUCCESS_TINT= p["SUCCESS_TINT"]
    _ERROR       = p["ERROR"]
    _ERROR_TINT  = p["ERROR_TINT"]
    _WARNING     = p["WARNING"]
    _DIVIDER     = p["DIVIDER"]
    _TEXT1       = p["TEXT1"]
    _TEXT2       = p["TEXT2"]
    _TEXT3       = p["TEXT3"]
    _SURFACE2    = p["SURFACE2"]
    _HERO_BG     = p["HERO_BG"]
    _HERO_NAME   = p["HERO_NAME_FG"]
    _HERO_VER    = p["HERO_VERSION_FG"]
    _HERO_SUB    = p["HERO_SUBTLE_FG"]
    _HERO_BTN    = p["HERO_BTN_BG"]
    _PRIVACY_BG  = p["PRIVACY_BG"]
    _BTN_PRIMARY = p["BTN_PRIMARY"]

# ── Privacy policy text ───────────────────────────────────────────────────────

_PRIVACY_POLICY = """\
Image Deduper does all its work on your PC. It never sends your photos, \
videos, file names, folder paths or metadata to anyone.

What this app reads
  • Photos (including RAW and HEIC) and videos in the folders you select. \
Photos are compared by picture, videos by picture and sound.
  • Information stored in photos, such as date, camera and GPS position.

What this app does with your files
  • Duplicates are moved to a trash folder inside your output folder, or to \
the Recycle Bin if you choose that.
  • Merge and Organize by Date move or copy files when you ask for it.
  • Calibration from the review screen links the chosen photos into the \
Windows temp folder. If linking is not possible, it copies them there.

What is stored on your PC
  • Settings and scan history: %APPDATA%\\ImageDeduper
  • Library: %APPDATA%\\Katador\\ImageDeduper\\library. It holds file paths, \
sizes, dates and picture fingerprints. For videos it also holds very small \
frames and a loudness curve. Your "Not a duplicate" decisions are kept here.
  • Your output folder: the report (it can contain small pictures), scan \
results, a log of moved files, and metadata files if the export is on. The \
metadata export can contain GPS positions.

Update check
  If "Check for updates automatically on startup" is on, the app asks GitHub \
(api.github.com) for the newest version when it starts. "Check Now" does the \
same at any time. The request contains the app name and version, and nothing \
about you or your files. As with any web request, GitHub sees your IP \
address. GitHub's privacy policy applies: \
https://docs.github.com/en/site-policy/privacy-policies
  You can turn the automatic check off on this page.

Data collection
  None. The app has no analytics, telemetry, crash reporting or user tracking.

Other network use
  None. Links and download buttons open in your web browser.

Removing your data
  The uninstaller asks two questions: whether to delete the settings and scan \
history, and whether to delete the Library. The default answer is No, so the \
data stays unless you choose Yes. Files in your output folder are never \
deleted by the uninstaller. Katador.net holds none of your data.

Contact
  Questions about privacy: support@katador.net

Last updated: December 2026
"""

# ── Open-source attributions ─────────────────────────────────────────────────

_LIBRARIES = [
    ("Pillow",      "≥ 13.0",  "HPND License",    "https://python-pillow.org"),
    ("imagehash",   "≥ 4.3.1", "MIT License",      "https://github.com/JohannesBuchner/imagehash"),
    ("NumPy",       "",        "BSD-3-Clause",      "https://numpy.org"),
    ("SciPy",       "",        "BSD-3-Clause",      "https://scipy.org"),
    ("PyWavelets",  "",        "MIT License",       "https://pywavelets.readthedocs.io"),
    ("piexif",      "≥ 1.1.3", "MIT License",       "https://piexif.readthedocs.io"),
    ("rawpy",       "≥ 0.18",  "MIT License (opt)", "https://letmaik.github.io/rawpy"),
    ("ttkbootstrap", "≥ 1.10", "MIT License",       "https://ttkbootstrap.readthedocs.io"),
    ("send2trash",  "≥ 1.8",   "BSD-3-Clause",      "https://github.com/arsenetar/send2trash"),
    ("imageio-ffmpeg", "≥ 0.5.1", "BSD-2-Clause",   "https://github.com/imageio/imageio-ffmpeg"),
    ("FFmpeg",      "",        "LGPL v2.1+ / GPL",  "https://ffmpeg.org"),
    ("Python",      sys.version.split()[0], "PSF License", "https://python.org"),
]

# Shown under the library table. FFmpeg is a separate binary shipped inside the
# imageio-ffmpeg wheel, not a Python package, so it gets its own notice.
_FFMPEG_NOTICE = (
    "Video thumbnails and video duplicate detection use the FFmpeg program "
    "bundled by imageio-ffmpeg. FFmpeg is licensed under the GNU LGPL v2.1 or "
    "later; the bundled build may include GPL-licensed components, in which "
    "case the GNU GPL applies to that binary. FFmpeg is a trademark of Fabrice "
    "Bellard. Source code and licence details: https://ffmpeg.org/legal.html"
)
_FFMPEG_LEGAL_URL = "https://ffmpeg.org/legal.html"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _mat_btn(parent, text, command, bg, fg="#FFFFFF", font_size=9, **kw):
    def _darken(c):
        try:
            r, g, b = int(c[1:3],16), int(c[3:5],16), int(c[5:7],16)
            f = 0.82
            return f"#{int(r*f):02x}{int(g*f):02x}{int(b*f):02x}"
        except Exception:
            return c
    btn = tk.Button(parent, text=text, command=command,
                    relief=tk.FLAT, bd=0,
                    font=("Segoe UI", font_size, "bold"), cursor="hand2", **kw)
    # Apply colors after creation (ttkbootstrap patches tk.Button constructor)
    btn.configure(bg=bg, fg=fg, activebackground=_darken(bg),
                  activeforeground=fg, padx=15, pady=5)
    from theme import bg_of, on_colour
    around = bg_of(parent)                 # which button the keyboard is on
    btn.configure(highlightthickness=2, highlightbackground=around,
                  highlightcolor=on_colour(around))
    btn.bind("<Enter>", lambda _: btn.configure(bg=_darken(bg)))
    btn.bind("<Leave>", lambda _: btn.configure(bg=bg))
    ui_icons.decorate(btn, font_size)
    return btn


def _section(parent, title: str) -> tk.Frame:
    """Render a titled card section. Returns the inner content frame."""
    outer = tk.Frame(parent, bg=_BG)
    outer.pack(fill=tk.X, padx=20, pady=(0, 12))

    card = tk.Frame(outer, bg=_SURFACE, highlightthickness=0)
    card.pack(fill=tk.X)

    tk.Frame(card, width=4, bg=_PRIMARY).pack(side=tk.LEFT, fill=tk.Y)
    inner = tk.Frame(card, bg=_SURFACE, padx=16, pady=12)
    inner.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    tk.Label(inner, text=title, font=("Segoe UI", 10, "bold"),
             bg=_SURFACE, fg=_TEXT1).pack(anchor=tk.W, pady=(0, 8))
    tk.Frame(inner, height=1, bg=_DIVIDER).pack(fill=tk.X, pady=(0, 10))
    return inner


def _open_url(url: str) -> None:
    import webbrowser
    webbrowser.open(url)


def _link_btn(parent, text: str, url: str, bg=_SURFACE) -> tk.Label:
    """Clickable hyperlink label."""
    lbl = tk.Label(parent, text=text, font=("Segoe UI", 9, "underline"),
                   bg=bg, fg=_PRIMARY, cursor="hand2")
    lbl.bind("<Button-1>", lambda _: _open_url(url))
    return lbl


# ── GitHub update check ───────────────────────────────────────────────────────

_first_check: dict = {}
_first_check_lock = threading.Lock()


def check_once() -> "dict | None":
    """The automatic check at the start: asked once, used by the message and by
    this tab.  "Check Now" always asks again."""
    with _first_check_lock:                 # the second caller waits for the answer
        if "result" not in _first_check:
            _first_check["result"] = _check_github()
        return _first_check["result"]


def _check_github(timeout: int = 8) -> dict | None:
    """
    Poll GitHub Releases API for a newer version.
    Returns {'version': str, 'url': str, 'notes': str} or None.
    Runs on a background thread — never call from the main thread.
    """
    import json, urllib.request
    try:
        req = urllib.request.Request(
            RELEASES_API,
            headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
        tag = data["tag_name"].lstrip("v")
        current = tuple(int(x) for x in APP_VERSION.split("."))
        latest  = tuple(int(x) for x in tag.split("."))
        if latest > current:
            asset = next(
                (a for a in data.get("assets", []) if a["name"].endswith(".exe")),
                None,
            )
            return {
                "version": tag,
                "url": asset["browser_download_url"] if asset else None,
                "notes": data.get("body", ""),
            }
        return {"version": tag, "url": None, "notes": ""}  # up to date
    except Exception:
        return None   # network unavailable or parse error


# ── Main builder ─────────────────────────────────────────────────────────────

def build_about_tab(frame: ttk.Frame, app: "App") -> None:
    """
    Populate *frame* (a ttk.Frame already added to the notebook) with
    the full About page content.
    Called once from App._build_about_tab().
    """

    # ── Scrollable canvas (matches report_viewer pattern) ─────────────────
    container = tk.Frame(frame, bg=_BG)
    container.pack(fill=tk.BOTH, expand=True)

    canvas = tk.Canvas(container, bg=_BG, highlightthickness=0)
    vsb = ttk.Scrollbar(container, orient=tk.VERTICAL, command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    inner = tk.Frame(canvas, bg=_BG)
    win_id = canvas.create_window((0, 0), window=inner, anchor=tk.NW)

    inner.bind("<Configure>",
               lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>",
                lambda e: canvas.itemconfig(win_id, width=e.width))
    canvas.bind("<Enter>",
                lambda _: canvas.bind_all("<MouseWheel>",
                    lambda e: canvas.yview_scroll(int(-e.delta/120), "units")))
    canvas.bind("<Leave>", lambda _: canvas.unbind_all("<MouseWheel>"))

    # top padding
    tk.Frame(inner, bg=_BG, height=16).pack()

    # ── 1. Identity card ──────────────────────────────────────────────────
    id_outer = tk.Frame(inner, bg=_BG)
    id_outer.pack(fill=tk.X, padx=20, pady=(0, 12))

    id_card = tk.Frame(id_outer, bg=_HERO_BG, highlightthickness=0)
    id_card.pack(fill=tk.X)

    id_body = tk.Frame(id_card, bg=_HERO_BG, padx=24, pady=18)
    id_body.pack(fill=tk.X)

    tk.Label(id_body, text=APP_NAME,
             font=("Segoe UI", 20, "bold"), bg=_HERO_BG, fg=_HERO_NAME,
             ).pack(anchor=tk.W)
    tk.Label(id_body, text=f"Version {APP_VERSION}",
             font=("Segoe UI", 10), bg=_HERO_BG, fg=_HERO_VER,
             ).pack(anchor=tk.W, pady=(2, 0))
    tk.Label(id_body, text=APP_COPYRIGHT,
             font=("Segoe UI", 9), bg=_HERO_BG, fg=_HERO_SUB,
             ).pack(anchor=tk.W, pady=(4, 12))

    _email_lbl = tk.Label(id_body, text=APP_EMAIL,
                          font=("Segoe UI", 9), bg=_HERO_BG, fg=_HERO_SUB,
                          cursor="hand2")
    _email_lbl.pack(anchor=tk.W, pady=(0, 10))
    _email_lbl.bind("<Button-1>", lambda _: _open_url(f"mailto:{APP_EMAIL}"))

    btn_row = tk.Frame(id_body, bg=_HERO_BG)
    btn_row.pack(anchor=tk.W)
    _mat_btn(btn_row, "🐙  GitHub",
             lambda: _open_url(GITHUB_URL),
             _HERO_BTN, font_size=9).pack(side=tk.LEFT, padx=(0, 8))
    _mat_btn(btn_row, "🌐  katador.net",
             lambda: _open_url(WEBSITE_URL),
             _HERO_BTN, font_size=9).pack(side=tk.LEFT, padx=(0, 8))
    _mat_btn(btn_row, "✉  Email",
             lambda: _open_url(f"mailto:{APP_EMAIL}"),
             _HERO_BTN, font_size=9).pack(side=tk.LEFT)

    # ── 2. Updates card ───────────────────────────────────────────────────
    upd_inner = _section(inner, "Updates")

    auto_row = tk.Frame(upd_inner, bg=_SURFACE)
    auto_row.pack(fill=tk.X, pady=(0, 10))

    ttk.Checkbutton(
        auto_row,
        text="Check for updates automatically on startup",
        variable=app.auto_update_var,
        command=app._on_setting_change,
    ).pack(side=tk.LEFT)

    status_var = tk.StringVar(value="Not checked yet.")
    status_lbl = tk.Label(upd_inner, textvariable=status_var,
                          font=("Segoe UI", 9), bg=_SURFACE, fg=_TEXT2)
    status_lbl.pack(anchor=tk.W, pady=(0, 8))

    _download_btn: list[tk.Widget] = []   # single-element list so inner funcs can rebind it

    def _do_check(ask=None) -> None:
        status_var.set("Checking…")
        check_btn.configure(state=tk.DISABLED)

        def _run():
            result = (ask or _check_github)()
            def _update():
                # Remove any previous download button before potentially creating a new one
                if _download_btn:
                    try:
                        _download_btn[0].destroy()
                    except Exception:
                        pass
                    _download_btn.clear()

                check_btn.configure(state=tk.NORMAL)
                if result is None:
                    status_var.set("Could not reach GitHub — check your internet connection.")
                    status_lbl.configure(fg=_WARNING)
                elif result["url"] is None and result["version"]:
                    status_var.set(
                        f"✓  You have the latest version ({APP_VERSION}).")
                    status_lbl.configure(fg=_SUCCESS)
                elif result.get("url"):
                    status_var.set(
                        f"⬆  Version {result['version']} is available!")
                    status_lbl.configure(fg=_PRIMARY)
                    btn = _mat_btn(upd_inner, f"⬇  Download {result['version']}",
                                   lambda: _open_url(result["url"]),
                                   _BTN_PRIMARY, font_size=9)
                    btn.pack(anchor=tk.W, pady=(4, 0))
                    _download_btn.append(btn)
                else:
                    status_var.set("No update found.")
                    status_lbl.configure(fg=_TEXT2)
            inner.after(0, _update)

        threading.Thread(target=_run, daemon=True).start()

    check_btn = _mat_btn(upd_inner, "Check Now", _do_check, _BTN_PRIMARY, font_size=9)
    check_btn.pack(anchor=tk.W)

    # Run auto-check in background if enabled.  The `inner.after()` call
    # can fail in two cases:
    #   1. The widget was destroyed while we were sleeping (tests, app
    #      closed during the 2-second delay).
    #   2. We are running under a pytest session where no Tk mainloop is
    #      actually serving — ``after()`` tries to register a Tcl command
    #      and raises ``RuntimeError: main thread is not in main loop``.
    # Swallow both so the app / test session stays clean.
    def _auto_check_bg() -> None:
        import time as _time
        _time.sleep(2)
        try:
            if inner.winfo_exists():
                inner.after(0, lambda: _do_check(check_once))
        except Exception:
            pass

    if app.auto_update_var.get():
        threading.Thread(target=_auto_check_bg, daemon=True).start()

    # ── 3. Support card ───────────────────────────────────────────────────
    sup_inner = _section(inner, "Support development")

    tk.Label(
        sup_inner,
        text=("Image Deduper is free, with no ads and no tracking. If it has "
              "saved you time or disk space, you can support its development."),
        font=("Segoe UI", 9), bg=_SURFACE, fg=_TEXT2,
        wraplength=640, justify=tk.LEFT,
    ).pack(anchor=tk.W, pady=(0, 8))

    _mat_btn(sup_inner, "Support development",
             lambda: _open_url(SUPPORT_URL),
             _BTN_PRIMARY, font_size=9).pack(anchor=tk.W)

    # ── 4. Privacy Policy card ────────────────────────────────────────────
    priv_inner = _section(inner, "Privacy Policy")

    priv_row = tk.Frame(priv_inner, bg=_SURFACE)
    priv_row.pack(fill=tk.X)

    priv_text = tk.Text(
        priv_row, wrap=tk.WORD, relief=tk.FLAT, padx=4, pady=4,
        bg=_PRIVACY_BG, fg=_TEXT2, font=("Segoe UI", 9),
        height=14, state=tk.DISABLED,
    )
    priv_sb = ttk.Scrollbar(priv_row, orient=tk.VERTICAL,
                             command=priv_text.yview)
    priv_text.configure(yscrollcommand=priv_sb.set)
    priv_sb.pack(side=tk.RIGHT, fill=tk.Y)
    priv_text.pack(fill=tk.X)

    priv_text.configure(state=tk.NORMAL)
    priv_text.insert("1.0", _PRIVACY_POLICY)
    priv_text.configure(state=tk.DISABLED)

    priv_link_row = tk.Frame(priv_inner, bg=_SURFACE)
    priv_link_row.pack(fill=tk.X, pady=(8, 0))
    tk.Label(priv_link_row, text="Full policy online:",
             font=("Segoe UI", 9), bg=_SURFACE, fg=_TEXT2).pack(side=tk.LEFT, padx=(0, 6))
    _link_btn(priv_link_row, PRIVACY_URL.replace("https://", ""), PRIVACY_URL,
              bg=_SURFACE).pack(side=tk.LEFT)

    # ── 5. Open-source libraries card ─────────────────────────────────────
    lib_inner = _section(inner, "Open-Source Libraries")

    for name, ver, lic, url in _LIBRARIES:
        row = tk.Frame(lib_inner, bg=_SURFACE)
        row.pack(fill=tk.X, pady=3)

        name_lbl = tk.Label(row, text=name + (" " + ver if ver else ""),
                            font=("Segoe UI", 9, "bold"),
                            bg=_SURFACE, fg=_TEXT1, width=22, anchor=tk.W)
        name_lbl.pack(side=tk.LEFT)

        tk.Label(row, text=lic, font=("Segoe UI", 9),
                 bg=_SURFACE, fg=_TEXT3, width=22, anchor=tk.W).pack(side=tk.LEFT)

        _link_btn(row, url, url, bg=_SURFACE).pack(side=tk.LEFT)

    tk.Frame(lib_inner, height=1, bg=_DIVIDER).pack(fill=tk.X, pady=(10, 8))
    tk.Label(lib_inner, text=_FFMPEG_NOTICE,
             font=("Segoe UI", 9), bg=_SURFACE, fg=_TEXT2,
             wraplength=640, justify=tk.LEFT).pack(anchor=tk.W)
    _link_btn(lib_inner, "FFmpeg licence and source", _FFMPEG_LEGAL_URL,
              bg=_SURFACE).pack(anchor=tk.W, pady=(4, 0))

    # ── 6. System information card ────────────────────────────────────────
    sys_inner = _section(inner, "System Information")

    def _sys_row(label: str, value: str) -> None:
        row = tk.Frame(sys_inner, bg=_SURFACE)
        row.pack(fill=tk.X, pady=2)
        tk.Label(row, text=label, font=("Segoe UI", 9),
                 bg=_SURFACE, fg=_TEXT2, width=20, anchor=tk.W).pack(side=tk.LEFT)
        tk.Label(row, text=value, font=("Segoe UI", 9, "bold"),
                 bg=_SURFACE, fg=_TEXT1).pack(side=tk.LEFT)

    _sys_row("App version",  APP_VERSION)
    _sys_row("Python",       sys.version.split()[0])
    _sys_row("Platform",     platform.system() + " " + platform.release())
    _sys_row("Architecture", platform.machine())
    _sys_row("Frozen (EXE)", "Yes" if getattr(sys, "frozen", False) else "No (source)")

    # bottom padding
    tk.Frame(inner, bg=_BG, height=20).pack()
