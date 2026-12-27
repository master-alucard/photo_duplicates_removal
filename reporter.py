"""
reporter.py — Generate a self-contained HTML report with embedded thumbnails.
v2: accepts Settings object, supports series badges, extended metadata, and
    per-image EXIF sections.
"""
from __future__ import annotations

import base64
import html
import io
import time as _time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutTimeout, wait as _wait, FIRST_COMPLETED as _FIRST_COMPLETED
from pathlib import Path
from typing import List, Optional

from PIL import Image as PILImage

from config import Settings
from media_decode import open_for_display


# ── thumbnail helpers ─────────────────────────────────────────────────────────

def _thumb_b64(path: Path, max_px: int = 400) -> str:
    """Base64 data-URI thumbnail, resized to fit max_px. Returns '' on error.

    Goes through media_decode, so RAW and HEIC files get a picture as well and
    portrait photos are shown upright.
    """
    try:
        img = open_for_display(path, max_px)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        data = base64.b64encode(buf.getvalue()).decode()
        return f"data:image/jpeg;base64,{data}"
    except Exception:
        return ""


def _video_thumb_b64(path: Path, max_px: int = 400) -> str:
    """Extract a representative frame from a video and return a data-URI.

    Uses :func:`video_scan.video_thumbnail` to grab the frame, then encodes it
    the same way :func:`_thumb_b64` does for images.
    Returns ``''`` if the video cannot be decoded or if no extraction tool is
    available — the caller will render a placeholder instead.
    """
    try:
        from video_scan import video_thumbnail
        img = video_thumbnail(path, max_px)
        if img is None:
            return ""
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_px, max_px), PILImage.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        data = base64.b64encode(buf.getvalue()).decode()
        return f"data:image/jpeg;base64,{data}"
    except Exception:
        return ""


def _any_thumb_b64(path: Path, max_px: int = 400) -> str:
    """Route to the correct thumbnail extractor based on file extension."""
    from scanner import VIDEO_EXTENSIONS
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        return _video_thumb_b64(path, max_px)
    return _thumb_b64(path, max_px)


def _exif_section_html(path: Path) -> str:
    """Return a collapsible HTML block showing all EXIF fields."""
    try:
        from metadata import read_exif
        exif = read_exif(path)
    except Exception:
        return ""
    if not exif:
        return '<div class="exif-empty">No EXIF data</div>'

    rows = ""
    for k, v in sorted(exif.items()):
        if k in ("MakerNote", "UserComment", "PrintImageMatching"):
            continue  # Skip large binary blobs
        v_str = html.escape(str(v)[:200])
        k_str = html.escape(str(k))
        rows += f'<tr><td class="exif-key">{k_str}</td><td class="exif-val">{v_str}</td></tr>'

    uid = abs(hash(str(path))) % 1_000_000
    return f"""
    <details class="exif-details">
      <summary>EXIF ({len(exif)} fields)</summary>
      <table class="exif-table" id="exif-{uid}">
        <tbody>{rows}</tbody>
      </table>
    </details>"""


# ── main entry ────────────────────────────────────────────────────────────────

# Embed base64 thumbnails only when the total number of images across all groups
# is at or below this limit.  Beyond it, thumbnails are skipped so the HTML stays
# lightweight and report generation stays fast.  The in-app viewer always shows
# full previews regardless of this setting.
_THUMB_MAX_IMAGES = 200

# Per-thumbnail wall-clock timeout (seconds).  A stuck PIL decode (e.g. a
# corrupted TIFF or a file on a disconnected NAS) is abandoned after this long
# so one bad file cannot freeze the entire report step.
_THUMB_TIMEOUT_S = 10.0


def generate_report(
    groups: List,
    output_folder: Path,
    source_folder: Path,
    total_scanned: int,
    settings: Settings,
    progress_cb=None,   # Optional[Callable[[str, int, int, str], None]]
    moved: "Optional[dict]" = None,
) -> Path:
    """Write report.html.  *moved* says what became of the files, as
    mover.MovedFiles.everything() does: old place -> place in the trash, or
    None for the Recycle Bin."""
    report_path = output_folder / "report.html"
    gone = {} if settings.dry_run else dict(moved or {})
    in_trash = {dest for dest in gone.values() if dest is not None}

    def _moved(rec) -> bool:
        return rec.path in gone or rec.path in in_trash

    def _unsure(group) -> bool:
        """Nobody has decided about it yet; moving files of it is a decision."""
        return getattr(group, "is_ambiguous", False) and not any(
            _moved(r) for r in group.previews)

    # Nothing in a group that needs a decision is a duplicate yet.
    sure = [g for g in groups if not _unsure(g)]
    n_moved = sum(1 for g in groups for r in g.previews if _moved(r))
    moved_stat = "" if settings.dry_run or moved is None else (
        f'<div class="stat"><div class="val">{n_moved}</div>'
        '<div class="lbl">Files moved</div></div>')
    unsure_count = len(groups) - len(sure)
    total_previews = sum(len(g.previews) for g in sure)
    total_originals = sum(len(g.originals) for g in sure)
    total_bytes_saved = sum(sum(p.file_size for p in g.previews) for g in sure)
    saved_mb = total_bytes_saved / (1024 * 1024)
    series_count = sum(1 for g in groups if g.is_series)

    strategy_label = "Oldest file date" if settings.keep_strategy == "oldest" else "Largest pixels"
    format_label = "Yes" if settings.keep_all_formats else "No"
    dry_run = settings.dry_run
    unsure_stat = (f'<div class="stat"><div class="val">{unsure_count}</div>'
                   '<div class="lbl">Groups to check by hand</div></div>'
                   if unsure_count else "")

    # Decide whether to embed thumbnails based on total image count (not group
    # count) so a scan with 300 groups × 2 images doesn't try to decode 600 files.
    total_group_images = sum(len(g.originals) + len(g.previews) for g in groups)
    embed_thumbs = total_group_images <= _THUMB_MAX_IMAGES

    # ── Pre-generate all thumbnails in parallel ───────────────────────────────
    # Build a (path, max_px) → data-URI cache before assembling any HTML so that
    # the card-building loop is pure string concatenation with no I/O.
    # Originals use max_px=280, previews use max_px=160.
    _b64: dict[tuple, str] = {}
    if embed_thumbs:
        _orig_jobs = [(r.path, 280) for g in groups for r in g.originals]
        _prev_jobs = [(r.path, 160) for g in groups for r in g.previews]
        _all_jobs: list[tuple[Path, int]] = _orig_jobs + _prev_jobs
        _total_thumbs = len(_all_jobs)

        if progress_cb and _total_thumbs > 0:
            progress_cb("Generating thumbnails…", 0, _total_thumbs, "Report")

        _pool = ThreadPoolExecutor(max_workers=4)
        # Map future → (path, max_px) key so results can be stored as futures finish.
        _futs: dict = {_pool.submit(_any_thumb_b64, gone.get(p) or p, px): (p, px)
                       for p, px in _all_jobs}

        # Drain futures using wait(FIRST_COMPLETED, timeout=_THUMB_TIMEOUT_S) so:
        #   a) futures that finish quickly return immediately without waiting 10 s;
        #   b) a single stuck PIL decode (e.g. corrupted TIFF) causes at most one
        #      _THUMB_TIMEOUT_S stall before we move on — not a per-future chain.
        _pending = set(_futs.keys())
        _done_count = 0
        while _pending:
            _done, _pending = _wait(_pending, timeout=_THUMB_TIMEOUT_S,
                                    return_when=_FIRST_COMPLETED)
            if not _done:
                # Nothing finished within the timeout window → cancel remaining stubs
                # (best-effort; stuck threads cannot be interrupted but we stop waiting)
                for _f in _pending:
                    _f.cancel()
                    _b64[_futs[_f]] = ""
                _done_count += len(_pending)
                _pending = set()
            for _fut in _done:
                _key = _futs[_fut]
                try:
                    _b64[_key] = _fut.result(timeout=0)
                except Exception:
                    _b64[_key] = ""
                _done_count += 1
                if progress_cb and _total_thumbs > 0 and (
                    _done_count % 10 == 0 or _done_count == _total_thumbs
                ):
                    progress_cb(
                        f"Generating thumbnails… {_done_count}/{_total_thumbs}",
                        _done_count, _total_thumbs, "Report",
                    )
        # Don't wait for threads that timed out; they'll be GC'd with the pool.
        _pool.shutdown(wait=False)

    # ── Cached img-tag helper (uses pre-built b64 dict) ──────────────────────
    def _img_tag_c(path: Path, max_w: int, max_h: int) -> str:
        src = _b64.get((path, max(max_w, max_h)), "")
        name = html.escape(path.name)
        if not src:
            return f'<div class="no-img">! {name}</div>'
        return (
            f'<img src="{src}" '
            f'style="max-width:{max_w}px;max-height:{max_h}px;object-fit:contain;" '
            f'title="{html.escape(str(path))}" />'
        )

    def _orig_card_maybe(rec, extended=False):
        if not embed_thumbs:
            name = html.escape(rec.path.name)
            return (
                f'<div class="img-wrap">'
                f'<div class="no-img" title="{html.escape(str(rec.path))}">{name}</div>'
                f'<div class="meta"><span class="sz">{rec.size_label()}</span>'
                f'<span class="dt">{rec.date_label()}</span></div></div>'
            )
        ext_badge = f'<span class="ext-badge">{rec.path.suffix.upper().lstrip(".")}</span>'
        companions_html = ""
        if rec.companions:
            names = ", ".join(c.name for c in rec.companions[:3])
            companions_html = f'<span class="companions">+ RAW: {html.escape(names)}</span>'
        exif_html = _exif_section_html(rec.path) if extended else ""
        return f"""
      <div class="orig-item">
        <div class="orig-thumb">{_img_tag_c(rec.path, 280, 240)}</div>
        <div class="ometa">
          {ext_badge}
          <span class="fname" title="{html.escape(str(rec.path))}">{html.escape(rec.path.name)}</span>
          <span class="dim">{rec.dim_label()}</span>
          <span class="sz">{rec.size_label()}</span>
          <span class="dt">{rec.date_label()}</span>
          {companions_html}
          {exif_html}
        </div>
      </div>"""

    def _preview_card_maybe(rec, extended=False):
        if not embed_thumbs:
            name = html.escape(rec.path.name)
            return (
                f'<div class="img-wrap">'
                f'<div class="no-img" title="{html.escape(str(rec.path))}">{name}</div>'
                f'<div class="meta"><span class="sz">{rec.size_label()}</span>'
                f'<span class="dt">{rec.date_label()}</span></div></div>'
            )
        ext_badge = f'<span class="ext-badge trash-ext">{rec.path.suffix.upper().lstrip(".")}</span>'
        if gone:
            ext_badge += (' <span class="ext-badge trash-ext">MOVED</span>' if _moved(rec)
                          else ' <span class="ext-badge">STILL THERE</span>')
        exif_html = _exif_section_html(rec.path) if extended else ""
        return f"""
            <div class="preview-card">
              <div class="thumb">{_img_tag_c(rec.path, 160, 140)}</div>
              <div class="pmeta">
                {ext_badge}
                <span class="fname" title="{html.escape(str(rec.path))}">{html.escape(rec.path.name)}</span>
                <span class="dim">{rec.dim_label()}</span>
                <span class="sz">{rec.size_label()}</span>
                <span class="dt">{rec.date_label()}</span>
                {exif_html}
              </div>
            </div>"""

    # ── group cards ──────────────────────────────────────────────────────
    cards: list[str] = []
    for idx, group in enumerate(groups, 1):
        is_ambiguous = _unsure(group)
        orig_html = "".join(_orig_card_maybe(o, extended=settings.extended_report) for o in group.originals)
        prev_html = "".join(_preview_card_maybe(p, extended=settings.extended_report) for p in group.previews)

        n_kept = len(group.originals)
        n_trashed = len(group.previews)
        kept_lbl = f"{n_kept} original{'s' if n_kept != 1 else ''} kept"
        trash_lbl = f"{n_trashed} {'possible cop' if is_ambiguous else 'duplicate'}" + (
            ("y" if n_trashed == 1 else "ies") if is_ambiguous
            else "" if n_trashed == 1 else "s")

        badges = ""
        if group.is_series:
            badges += '<span class="series-badge">SERIES \u2014 all images kept</span>'
        if is_ambiguous:
            # Mantis #2747: find_video_duplicates records WHY a video group
            # is ambiguous (currently: content could not be checked for
            # either file); image ambiguity has no reason text yet, so this
            # is empty for image groups and the title attribute is simply
            # absent.
            _amb_reason = getattr(group, "ambiguous_reason", "")
            _title_attr = f' title="{html.escape(_amb_reason)}"' if _amb_reason else ""
            badges += (
                f'<span class="ambig-badge"{_title_attr}>'
                '\u26a0 UNCERTAIN MATCH \u2014 review manually, no files moved</span>'
            )

        group_id = getattr(group, "group_id", f"g{idx:04d}")
        card_class = "card card-ambiguous" if is_ambiguous else "card"

        if is_ambiguous:
            body_html = f"""
          <div class="original-col" style="width:100%">
            <div class="col-label ambig">Similar images &mdash; check before deleting</div>
            <div class="orig-grid">{orig_html}</div>
          </div>"""
        else:
            body_html = f"""
          <div class="original-col">
            <div class="col-label keep">Kept</div>
            <div class="orig-grid">{orig_html}</div>
          </div>

          <div class="previews-col">
            <div class="col-label trash">Duplicates</div>
            <div class="preview-grid">{prev_html}</div>
          </div>"""

        cards.append(f"""
      <div class="{card_class}" id="{group_id}">
        <div class="card-head">
          <span class="gnum">#{idx}</span>
          <span class="gid">({group_id})</span>
          <span class="gsub">{kept_lbl} &nbsp;&middot;&nbsp; {trash_lbl}</span>
          {badges}
        </div>
        <div class="card-body">{body_html}
        </div>
      </div>""")

    cards_html = "\n".join(cards) if cards else (
        '<div class="empty">No duplicate groups found among the files that could be read.</div>'
    )

    dry_tag = (
        '<span class="tag dry">DRY RUN &mdash; no files were moved</span>'
        if dry_run else
        '<span class="tag dry">NO FILES WERE MOVED</span>'
        if moved is not None and not n_moved else
        '<span class="tag live">FILES MOVED</span>'
    )

    no_thumbs_note = (
        f'<div style="background:#fff8e1;border-left:4px solid #f9a825;'
        f'padding:10px 18px;margin:0 32px 16px;border-radius:4px;font-size:.85rem;">'
        f'&#9432; Thumbnails are not embedded in this report because the scan produced '
        f'{total_group_images:,} images across all groups (limit: {_THUMB_MAX_IMAGES:,}). '
        f'Use the <strong>In-App Viewer</strong> to browse groups with full previews.</div>'
    ) if not embed_thumbs else ""

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Image Deduper Report</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:"Segoe UI",Arial,sans-serif;background:#f0f2f5;color:#1f1f1f;font-size:14px}}

.hdr{{background:#1a73e8;color:#fff;padding:22px 32px}}
.hdr h1{{font-size:1.5rem;font-weight:700}}
.hdr .src{{opacity:.8;font-size:.85rem;margin-top:4px;word-break:break-all}}
.hdr .opts{{font-size:.8rem;opacity:.75;margin-top:6px}}

.stats{{display:flex;flex-wrap:wrap;gap:14px;padding:20px 32px}}
.stat{{background:#fff;border-radius:10px;padding:14px 22px;
       box-shadow:0 1px 4px rgba(0,0,0,.1);min-width:130px}}
.stat .val{{font-size:1.9rem;font-weight:700;color:#1a73e8}}
.stat .lbl{{font-size:.75rem;color:#777;margin-top:2px}}

.tag{{display:inline-block;padding:3px 12px;border-radius:99px;font-size:.8rem;
      font-weight:700;margin-left:10px;vertical-align:middle}}
.tag.dry{{background:#f59e0b;color:#fff}}
.tag.live{{background:#22c55e;color:#fff}}

.series-badge{{display:inline-block;padding:2px 10px;border-radius:99px;
               background:#7c3aed;color:#fff;font-size:.75rem;font-weight:700;
               margin-left:10px;vertical-align:middle}}
.ambig-badge{{display:inline-block;padding:2px 10px;border-radius:99px;
              background:#d97706;color:#fff;font-size:.75rem;font-weight:700;
              margin-left:10px;vertical-align:middle}}
.card-ambiguous .card-head{{background:#fef3c7}}
.col-label.ambig{{background:#fef3c7;color:#92400e}}

.content{{padding:8px 32px 48px}}

.card{{background:#fff;border-radius:12px;box-shadow:0 1px 5px rgba(0,0,0,.1);
       margin-bottom:24px;overflow:hidden}}
.card-head{{background:#e8f0fe;padding:10px 20px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
.gnum{{font-weight:700;color:#1a73e8;font-size:1rem}}
.gid{{color:#999;font-size:.8rem}}
.gsub{{color:#555;font-size:.85rem}}

.card-body{{display:flex}}
.original-col{{padding:20px;flex:1;border-right:1px solid #eee;min-width:0}}
.previews-col{{padding:20px;flex:1;min-width:0}}

.col-label{{font-size:.78rem;font-weight:700;letter-spacing:.4px;
            text-transform:uppercase;margin-bottom:12px;padding:4px 10px;
            border-radius:4px;display:inline-block}}
.col-label.keep{{background:#dcfce7;color:#16a34a}}
.col-label.trash{{background:#fee2e2;color:#dc2626}}

.orig-grid{{display:flex;flex-wrap:wrap;gap:16px}}
.orig-item{{display:flex;flex-direction:column;align-items:center;max-width:300px}}
.orig-thumb{{text-align:center;margin-bottom:8px}}
.orig-thumb img{{border-radius:6px;max-width:100%}}

.preview-grid{{display:flex;flex-wrap:wrap;gap:14px}}
.preview-card{{background:#fafafa;border:1px solid #e5e7eb;border-radius:8px;
               padding:10px;display:flex;flex-direction:column;align-items:center;width:190px}}
.preview-card .thumb{{text-align:center;margin-bottom:8px}}
.preview-card img{{border-radius:4px}}

.ometa,.pmeta{{display:flex;flex-direction:column;gap:3px;align-items:center;text-align:center;width:100%}}
.fname{{font-weight:600;font-size:.82rem;white-space:nowrap;overflow:hidden;
        text-overflow:ellipsis;max-width:100%;display:block}}
.dim{{color:#555;font-size:.8rem}}
.sz{{color:#888;font-size:.79rem}}
.dt{{color:#aaa;font-size:.75rem;font-style:italic}}
.companions{{color:#7c3aed;font-size:.72rem;font-style:italic}}

.ext-badge{{display:inline-block;background:#1a73e8;color:#fff;font-size:.7rem;
            font-weight:700;padding:1px 7px;border-radius:99px;margin-bottom:4px}}
.trash-ext{{background:#dc2626}}

.no-img{{color:#aaa;font-size:.8rem;text-align:center;padding:12px}}
.empty{{text-align:center;padding:60px;color:#888;font-size:1.1rem}}

/* EXIF collapsible */
.exif-details{{margin-top:6px;width:100%;text-align:left}}
.exif-details summary{{cursor:pointer;font-size:.75rem;color:#1a73e8;padding:2px 0}}
.exif-table{{width:100%;border-collapse:collapse;font-size:.72rem;margin-top:4px}}
.exif-table tr:nth-child(even){{background:#f9fafb}}
.exif-key{{color:#555;padding:1px 6px 1px 0;white-space:nowrap;font-weight:600}}
.exif-val{{color:#333;padding:1px 0;word-break:break-all}}
.exif-empty{{color:#aaa;font-size:.75rem;font-style:italic}}

@media(max-width:700px){{
  .card-body{{flex-direction:column}}
  .original-col{{border-right:none;border-bottom:1px solid #eee}}
}}
</style>
</head>
<body>

<div class="hdr">
  <h1>Image Deduper Report {dry_tag}</h1>
  <div class="src">Source: {html.escape(str(source_folder))}</div>
  <div class="opts">
    Keep strategy: <strong>{strategy_label}</strong>
    &nbsp;&middot;&nbsp; Keep all formats: <strong>{format_label}</strong>
    &nbsp;&middot;&nbsp; AR tolerance: <strong>{settings.ar_tolerance_pct}%</strong>
    &nbsp;&middot;&nbsp; Dual hash: <strong>{"ON" if settings.use_dual_hash else "OFF"}</strong>
    &nbsp;&middot;&nbsp; Histogram: <strong>{"ON" if settings.use_histogram else "OFF"}</strong>
  </div>
</div>

<div class="stats">
  <div class="stat"><div class="val">{total_scanned}</div><div class="lbl">Files scanned</div></div>
  <div class="stat"><div class="val">{len(sure)}</div><div class="lbl">Duplicate groups</div></div>
  {unsure_stat}
  <div class="stat"><div class="val">{series_count}</div><div class="lbl">Series groups</div></div>
  <div class="stat"><div class="val">{total_originals}</div><div class="lbl">Originals kept</div></div>
  <div class="stat"><div class="val">{total_previews}</div><div class="lbl">{"Duplicates found" if dry_run else "Duplicates"}</div></div>
  <div class="stat"><div class="val">{saved_mb:.1f} MB</div><div class="lbl">{"Space to free" if dry_run else "Size of duplicates"}</div></div>
  {moved_stat}
</div>

{no_thumbs_note}
<div class="content">
{cards_html}
</div>

</body>
</html>"""

    output_folder.mkdir(parents=True, exist_ok=True)
    report_path.write_text(page, encoding="utf-8", errors="xmlcharrefreplace")
    return report_path
