"""tests/test_scan_options.py -- RAW and video options in the main window, and
whole scans run through the real workers."""
import sys
import tkinter as tk
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from raw_fakes import install, jpeg_bytes, picture
from test_report_viewer import _get_root


@pytest.fixture(scope="module")
def app():
    import main
    root = _get_root()
    app = main.App(root)
    root.update_idletasks()
    return app


@pytest.fixture(autouse=True)
def _reset(app):
    for var, value in ((app.include_videos_var, True), (app.video_match_content_var, True),
                       (app.video_match_format_var, True), (app.video_match_size_var, True),
                       (app.rawpy_var, True)):
        var.set(value)
    yield
    app._unlock_settings()


def _texts(widget: tk.Widget) -> "list[str]":
    out = []
    for w in widget.winfo_children():
        try:
            out.append(str(w.cget("text")))
        except tk.TclError:
            pass
        out += _texts(w)
    return out


VIDEO_OPTIONS = ("Also find video duplicates", "Show video thumbnails",
                 "Compare picture and sound (finds converted and resized copies)",
                 "Same format", "Same file size")


def test_every_screen_offers_the_same_options(app):
    import main
    for place in ("_quick_speed_frame", "_compact_adv_frame", "_custom_ks_frame",
                  "_tab_settings"):
        texts = _texts(getattr(app, place))
        missing = [t for t in (*VIDEO_OPTIONS, main._RAW_OPTION_TEXT) if t not in texts]
        assert not missing, (place, missing)


def _states(app) -> "set[tuple]":
    return {tuple(str(w.cget("state")) for w in basic + conditions[1:])
            for basic, conditions in app._video_option_rows}


def test_options_without_effect_are_greyed_out(app):
    n, d = "normal", "disabled"
    assert _states(app) == {(n, n, d, d)}
    app.video_match_content_var.set(False)
    assert _states(app) == {(n, n, n, n)}
    app.include_videos_var.set(False)
    assert _states(app) == {(d, d, d, d)}


def test_unlocking_after_a_scan_keeps_them_grey(app):
    app._lock_settings()
    app._refresh_video_options()            # must not unlock anything mid-scan
    assert _states(app) != {("normal", "normal", "disabled", "disabled")}
    app._unlock_settings()
    assert _states(app) == {("normal", "normal", "disabled", "disabled")}


def test_one_condition_stays_on_only_without_content_matching(app):
    app.video_match_format_var.set(False)
    app.video_match_size_var.set(False)
    app._collect_settings()
    assert not app.settings.video_match_size
    app.video_match_content_var.set(False)
    app._collect_settings()
    assert app.settings.video_match_size and app.video_match_size_var.get()


def test_help_text_exists_for_every_option():
    from info_texts import INFO_TEXTS
    for key in ("use_rawpy", "include_videos", "video_use_thumb",
                "video_match_content", "video_match_format", "video_match_size"):
        title, text = INFO_TEXTS[key]
        assert title and len(text) > 60


def test_estimate_names_what_is_left_out(app):
    counts = {"photos": 10, "raw": 3, "videos": 2}
    assert app._estimate_text(counts).endswith("10 photos, 3 RAW, 2 videos")
    app.rawpy_var.set(False)
    app.include_videos_var.set(False)
    assert app._estimate_text(counts).endswith("10 photos, 3 RAW (off), 2 videos (off)")


# ── whole scans ───────────────────────────────────────────────────────────────

@pytest.fixture
def run(app, tmp_path, monkeypatch):
    """Run a worker in this thread; returns the text shown when it is done."""
    import library
    from config import Settings
    from scan_request import ScanRequest
    lib = tmp_path / "_library"
    lib.mkdir()
    monkeypatch.setattr(library, "get_library_dir", lambda: lib)
    errors = []
    monkeypatch.setattr(app, "_on_error", lambda *a: errors.append(a))
    monkeypatch.setattr(app, "_on_custom_error", lambda *a: errors.append(a), raising=False)
    for name in ("_embed_report_viewer", "_open_inapp_report"):
        monkeypatch.setattr(app, name, lambda *a, **k: None, raising=False)

    def _run(settings: dict, **folders) -> str:
        s = Settings(**{"scan_threads": 2, "dry_run": True, **settings})
        app._stop_flag[0] = app._pause_flag[0] = False
        app._custom_stop_flag[0] = app._custom_pause_flag[0] = False
        out = tmp_path / "out"
        if "src" in folders:
            app._worker(ScanRequest.single(out_folder=out, settings=s, **folders))
            label = app._phase_label_var
        else:
            app._custom_worker(ScanRequest.compare(out_folder=out, settings=s, **folders))
            label = app._custom_phase_label
        app.root.update()
        assert not errors, errors
        return label.get()
    return _run


def _folder(path: Path, **files) -> Path:
    path.mkdir()
    for name, data in files.items():
        (path / name.replace("__", ".")).write_bytes(data)
    return path


def test_scan_reports_photos_raw_and_videos(run, app, tmp_path, monkeypatch):
    shot = picture(1, (900, 600))
    src = _folder(tmp_path / "src", a__jpg=jpeg_bytes(shot), b__NEF=b"raw",
                  c__mp4=b"not a video" * 9, d__mp4=b"not a video" * 9)
    install(monkeypatch, {"b.NEF": {"preview": shot, "size": (900, 600)}})
    text = run({"keep_all_formats": False}, src=src)
    assert "1 photo, 1 RAW, 2 videos scanned" in text
    assert "2 groups, 2 kept, 2 duplicates" in text
    # Nobody could read these files; that is said instead of staying silent.
    assert "2 videos could not be read" in text


def test_video_failure_is_shown(run, tmp_path, monkeypatch):
    import video_scan

    def _boom(*_a, **_k):
        raise RuntimeError("no codec")
    monkeypatch.setattr(video_scan, "find_video_duplicates", _boom)
    src = _folder(tmp_path / "src", a__jpg=jpeg_bytes(picture(1)), c__mp4=b"x" * 50)
    assert "Videos could not be compared: no codec" in run({}, src=src)


def test_compare_scan_with_videos(run, app, tmp_path):
    main = _folder(tmp_path / "main", a__mp4=b"same bytes" * 9)
    check = _folder(tmp_path / "check", b__mp4=b"same bytes" * 9, c__mp4=b"other" * 9)
    text = run({}, main_folder=main, check_folder=check)
    assert "1 main + 2 check files scanned (0 photos, 3 videos)" in text
    [group] = app._custom_groups
    assert [r.path.name for r in group.previews] == ["b.mp4"]


def test_files_that_only_lack_a_decoder_are_never_moved(run, tmp_path, monkeypatch):
    src = _folder(tmp_path / "src", a__jpg=jpeg_bytes(picture(1)), new__CR3=b"raw" * 99,
                  broken__jpg=jpeg_bytes(picture(2))[:2500])
    install(monkeypatch, {"new.CR3": {"error": True}})
    run({"dry_run": False}, src=src)
    assert (src / "new.CR3").exists() and (src / "a.jpg").exists()
    assert not (src / "broken.jpg").exists()
    assert list((tmp_path / "out").rglob("broken.jpg"))


def test_raw_and_jpeg_kept_together_are_reported(run, app, tmp_path, monkeypatch):
    """No group is right here, but silence looked like "RAW not recognised"."""
    shot = picture(1, (900, 600))
    src = _folder(tmp_path / "src", a__jpg=jpeg_bytes(shot), b__NEF=b"raw",
                  other__jpg=jpeg_bytes(picture(5, (900, 600))))
    install(monkeypatch, {"b.NEF": {"preview": shot, "size": (900, 600)}})
    text = run({"keep_all_formats": True}, src=src)
    note = "1 photo in several formats (like RAW + JPEG or JPG + PNG), all kept"
    assert "0 groups" in text and note in text
    assert any(note in t for t in _texts(app._results_info_card))
    assert note not in run({"keep_all_formats": False}, src=src)


def test_unsure_videos_are_not_counted_as_duplicates(run, app, tmp_path, monkeypatch):
    import video_scan
    from scanner import DuplicateGroup

    def _unsure(records, *_a, **_k):
        a, b = sorted(records, key=lambda r: r.path.name)
        return [DuplicateGroup(originals=[a], previews=[b], is_ambiguous=True,
                               group_id="v1", ambiguous_reason="why")]
    monkeypatch.setattr(video_scan, "find_video_duplicates", _unsure)
    main = _folder(tmp_path / "main", a__mp4=b"one" * 9)
    check = _folder(tmp_path / "check", b__mp4=b"two" * 9)
    text = run({}, main_folder=main, check_folder=check)
    assert "(0 dups from check folder)" in text and "1 to check by hand" in text
