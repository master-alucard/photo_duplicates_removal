"""Shared edit files, files that could not be deleted, temporary folders and
the one update check at the start (#3998)."""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import about_tab
import mover
from merger import MergeExecutor, build_merge_plan
from test_never_overwrite_photos import _organize as _organize_photos
from test_never_overwrite_photos import _write
from test_report_viewer import _get_root, _make_record, _make_viewer


def _organize(src, out, **changes):
    return _organize_photos(src, out, **{"move_sidecars": True, **changes})


def _review_of_real_files(folder: Path, n_groups: int):
    from scanner import DuplicateGroup
    groups = []
    for i in range(n_groups):
        files = [_write(folder / f"g{i}_{n}.jpg", b"photo") for n in range(3)]
        first, *rest = [_make_record(str(f), 1920, 1080) for f in files]
        groups.append(DuplicateGroup(originals=[first], previews=rest))
    return _make_viewer(_get_root(), groups=groups, page_size=5)


# ── An XMP shared by a RAW and its JPEG ───────────────────────────────────────

def _pair(folder: Path) -> None:
    _write(folder / "IMG_20240105_1.jpg", b"jpeg")
    _write(folder / "IMG_20240105_1.cr2", b"raw")
    _write(folder / "IMG_20240105_1.xmp", b"edits of the raw")


@pytest.mark.parametrize("operation", ["move", "copy"])
def test_edits_of_a_raw_stay_with_a_raw_that_is_not_organized(tmp_path, operation):
    src, out = tmp_path / "src", tmp_path / "out"
    _pair(src)
    _organize(src, out, operation=operation, include_raw=False)
    assert (src / "IMG_20240105_1.xmp").exists()
    assert not list(out.rglob("*.xmp"))
    assert len(list(out.rglob("*.jpg"))) == 1


def test_edits_go_with_the_raw_when_both_are_organized(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    _pair(src)
    _organize(src, out, include_raw=True)
    assert not list(src.rglob("*.*"))
    (xmp,), (raw,) = out.rglob("*.xmp"), out.rglob("*.cr2")
    assert xmp.with_suffix("") == raw.with_suffix("")


def test_merge_leaves_the_edits_with_a_raw_that_stays(tmp_path):
    main, src = tmp_path / "main", tmp_path / "src"
    main.mkdir()
    _pair(src)
    record = SimpleNamespace(path=src / "IMG_20240105_1.jpg", width=9, height=9,
                             file_size=4, mtime=1.0)
    plan = build_merge_plan([record], [], main, [src], "destructive", False, "pixels")
    assert not MergeExecutor(plan, None).apply()["errors"]
    assert (main / "IMG_20240105_1.jpg").exists()
    assert (src / "IMG_20240105_1.xmp").exists()


def test_an_aae_still_goes_with_its_photo_beside_a_raw(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    _pair(src)
    _write(src / "IMG_20240105_1.aae", b"iPhone edits")
    _organize(src, out, include_raw=False)
    assert len(list(out.rglob("*.aae"))) == 1


# ── A replaced file that could not be deleted ─────────────────────────────────

def test_organize_reports_a_replaced_file_it_could_not_delete(tmp_path, monkeypatch):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / "IMG_20240105_1.jpg", b"new")
    _organize(src, out, operation="copy", conflict_policy="overwrite")

    def locked(_path):
        raise PermissionError("in use")
    monkeypatch.setattr(mover, "_delete", locked)
    result = _organize(src, out, operation="copy", conflict_policy="overwrite")
    (left,) = result["left_overs"]
    assert ".replaced" in left and Path(left).exists()
    assert result["errors"] == 0


# ── Calibration from the review ───────────────────────────────────────────────

@pytest.fixture
def calibrated(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    root = _get_root()
    v = _review_of_real_files(tmp_path / "photos", 3)
    v.pack(fill=tk.BOTH, expand=True)
    v._show_calibration_info()
    assert list(temp.glob("deduper_review_calib_*")), "the test needs the folder"
    yield v, temp
    if v.winfo_exists():
        v.destroy()
    root.update()


@pytest.mark.parametrize("leave", ["_restore_review", "destroy"])
def test_calibration_leaves_nothing_in_the_temp_folder(calibrated, leave):
    viewer, temp = calibrated
    getattr(viewer, leave)()
    assert not list(temp.iterdir())


def test_calibration_folder_goes_once_a_busy_file_is_free(calibrated):
    viewer, temp = calibrated
    linked = next(p for p in temp.rglob("*") if p.is_file())
    with open(linked, "rb"):
        viewer._restore_review()
        if os.name == "nt":
            assert linked.exists()
    end = time.time() + 8
    while list(temp.iterdir()) and time.time() < end:
        time.sleep(0.1)
    assert not list(temp.iterdir())


def test_calibration_does_not_touch_a_read_only_photo(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    v = _review_of_real_files(tmp_path / "photos", 2)
    photos = [r.path for g in v._groups for r in g.originals + g.previews]
    try:
        for p in photos:
            os.chmod(p, stat.S_IREAD)
        v._show_calibration_info()
        v._restore_review()
        assert not list(temp.iterdir())
        assert not any(os.access(p, os.W_OK) for p in photos)
    finally:
        for p in photos:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        v.destroy()


# ── The update check ──────────────────────────────────────────────────────────

def test_the_start_asks_github_once(monkeypatch):
    asked = []

    def slow_answer(*_):
        asked.append(1)
        time.sleep(0.2)
        return {"version": "9.9.9", "url": "u", "notes": ""}
    monkeypatch.setattr(about_tab, "_check_github", slow_answer)
    monkeypatch.setattr(about_tab, "_first_check", {})
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(about_tab.check_once()))
               for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(asked) == 1
    assert [a["version"] for a in answers] == ["9.9.9"] * 2


def test_both_automatic_checks_share_the_answer():
    here = Path(__file__).parent.parent
    main_src = (here / "main.py").read_text("utf-8")
    start = main_src.index("def _check_for_updates_on_startup")
    body = main_src[start:main_src.index("def _show_update_prompt")]
    assert "check_once()" in body and "_check_github" not in body
