"""What a scan could not read is said, and never called clean (#3991)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import deduper
import main as app_main
from config import Settings
from info_texts import unread_notes
from reporter import generate_report
from test_report_viewer import _get_root, _make_group
from test_scan_options import _texts


@pytest.fixture(scope="module")
def app():
    app = app_main.App(_get_root())
    app.root.update_idletasks()
    return app


def _card(app, **info) -> str:
    app._last_scan_info = {"src_folder": "x", "total_files": 5, "groups": 0, "duplicates": 0}
    app._update_results_tab_ui(info)
    return "\n".join(_texts(app._results_info_card))


def test_notes():
    assert unread_notes([], []) == []
    assert unread_notes([Path("a")], []) == ["1 photo could not be read"]
    assert unread_notes([], [Path("a"), Path("b"), Path("c"), Path("d"), Path("e")]) == [
        "5 folders could not be opened: a, b, c and 2 more"]


def test_clean_is_only_said_when_everything_was_read(app):
    assert "looks clean" in _card(app)
    text = _card(app, unread=["2 photos could not be read"], unread_heic=True)
    assert "clean" not in text
    assert "2 photos could not be read" in text and "HEIF Image Extensions" in text
    text = _card(app, total_files=0)
    assert "clean" not in text and "No photos or videos" in text


def test_the_review_opens_for_unreadable_files_alone(app, monkeypatch):
    opened, notes = [], []
    monkeypatch.setattr(app, "_embed_report_viewer", lambda *a: opened.append(a))
    monkeypatch.setattr(app, "_show_results_tab", lambda: None)
    monkeypatch.setattr(app_main.error_handler, "show_info", lambda *a, **k: notes.append(a))
    app.scan_groups, app.scan_records = [], []
    app._broken_files = [Path("a.heic")]
    app._open_inapp_report()
    assert len(opened) == 1 and not notes
    app._broken_files = []
    app._open_inapp_report()
    assert len(opened) == 1 and len(notes) == 1


def _compare_card(app, n_cross, groups, broken=()) -> str:
    app._custom_groups, app._custom_broken, app._custom_lost = groups, list(broken), []
    app._update_custom_results_ui(3, 4, n_cross, 0, True, "x")
    return "\n".join(_texts(app._custom_results_info_card))


def test_compare_scan_card(app):
    app._custom_video_note = ""      # a result of another test may be restored
    assert "folders look clean" in _compare_card(app, 0, [])
    inside = _compare_card(app, 0, [object()])
    assert "clean" not in inside and "1 group of similar files inside the check folder" in inside
    unread = _compare_card(app, 0, [], [Path("a.heic")])
    assert "clean" not in unread and "1 photo could not be read" in unread


def test_compare_scan_without_matches_shows_its_result(app, monkeypatch):
    shown = []
    monkeypatch.setattr(app, "_show_custom_results_in_tab", lambda: shown.append(1))
    monkeypatch.setattr(app, "_save_scan_history", lambda: None)
    app._custom_groups, app._custom_broken, app._custom_lost = [], [], []
    app._on_custom_done("Done.", success=True, n_main=2, n_check=2, src_folder="x")
    assert shown == [1]


def _stats(path: Path) -> dict:
    page = path.read_text(encoding="utf-8")
    return {label: value for value, label in re.findall(
        r'<div class="val">([^<]*)</div><div class="lbl">([^<]*)</div>', page)}


@pytest.mark.parametrize("dry", [True, False])
def test_the_html_report_counts_unsure_groups_on_their_own(tmp_path, dry):
    sure, unsure = _make_group(), _make_group()
    unsure.is_ambiguous = True
    settings = Settings()
    settings.dry_run = dry
    stats = _stats(generate_report([sure, unsure], tmp_path, tmp_path, 9, settings))
    size = sum(r.file_size for r in sure.previews) / (1024 * 1024)
    assert stats["Duplicate groups"] == "1" and stats["Groups to check by hand"] == "1"
    assert stats["Duplicates found" if dry else "Duplicates"] == str(len(sure.previews))
    assert stats["Space to free" if dry else "Size of duplicates"] == f"{size:.1f} MB"
    assert stats["Originals kept"] == str(len(sure.originals))
    assert "Groups to check by hand" not in _stats(
        generate_report([sure], tmp_path, tmp_path, 9, settings))


def test_the_command_line_names_what_it_did_not_compare(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "pics"
    folder.mkdir()
    small = np.random.default_rng(1).integers(0, 255, (9, 12, 3), dtype=np.uint8)
    Image.fromarray(small).resize((400, 300)).save(folder / "ok.jpg")
    (folder / "bad.jpg").write_bytes(b"no photo")
    (folder / "clip.mp4").write_bytes(b"no video")
    monkeypatch.setattr(deduper, "_load_library_cache", lambda _f: {})
    target = tmp_path / "out.json"
    assert deduper.main(["--scan", str(folder), "--out", str(tmp_path / "o"),
                         "--json", str(target)]) == 0
    out = capsys.readouterr().out
    assert "bad.jpg" in out and "1 not compared" in out
    assert "No duplicates found among the files that could be read." in out
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert [Path(p).name for p in doc["unreadable_files"]] == ["bad.jpg"]
    assert doc["unreadable_folders"] == [] and doc["summary"]["videos_not_compared"] == 1


# ── Videos on the result card, and after a restart ────────────────────────────

NOTE = "1 video could not be read and was only checked for identical files."


def test_unreadable_videos_are_on_the_card(app):
    assert unread_notes([], [], NOTE) == [NOTE[:-1]]
    app._custom_video_note = NOTE
    text = _compare_card(app, 0, [])
    app._custom_video_note = ""
    assert "1 video could not be read" in text and "clean" not in text


@pytest.mark.parametrize("kind", ["scan", "compare"])
def test_what_was_not_read_is_still_said_after_a_restart(app, tmp_path, kind, monkeypatch):
    """The saved result only knew unreadable photos."""
    import scan_state
    for name in ("last_results_folder", "custom_last_results_folder"):
        monkeypatch.setattr(app.settings, name, "")     # of an earlier test
    unread = dict(lost_folders=[Path("X:/locked")], video_note=NOTE)
    if kind == "scan":
        scan_state.save_results([], [], [], 5, tmp_path, "x", **unread)
        app.settings.out_folder = str(tmp_path)
        app._check_last_results()
        card = app._results_info_card
    else:
        scan_state.save_custom_results([], [], 3, 4, tmp_path, "x", "y", **unread)
        app.settings.custom_out_folder = str(tmp_path)
        app._check_custom_last_results()
        card = app._custom_results_info_card
    text = "\n".join(_texts(card))
    assert "1 video could not be read" in text and "locked" in text and "clean" not in text


def test_a_setting_changed_right_before_closing_is_saved(app, monkeypatch):
    saved, left = [], []
    monkeypatch.setattr(app, "_save_settings_now", lambda: saved.append(1))
    monkeypatch.setattr(app.root, "destroy", lambda: None)
    monkeypatch.setattr("os._exit", lambda code: left.append(code))
    monkeypatch.setattr(app, "_save_after_id", None)
    for name in ("_stop_flag", "_custom_stop_flag"):
        monkeypatch.setattr(app, name, [False])
    monkeypatch.setattr(app, "_library_ctrl", None)
    app._on_window_close()
    assert saved == [] and left == [0]
    app._schedule_settings_save()
    app._on_window_close()
    assert saved == [1]
