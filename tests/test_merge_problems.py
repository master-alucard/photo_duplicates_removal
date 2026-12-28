"""The Merge tab says what it could not do, and can take everything back (#3989)."""
from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import main as app_main
import merger
import mover
from config import Settings
from scanner import find_groups
from test_revert_and_recycle_bin import app, window                     # noqa: F401


def _photo(path: Path, seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    small = np.random.default_rng(seed).integers(0, 255, (9, 12, 3), dtype=np.uint8)
    Image.fromarray(small).resize((400, 300), Image.BICUBIC).save(path, quality=92)
    return path


@pytest.fixture
def folders(tmp_path):
    main, phone = tmp_path / "main", tmp_path / "phone"
    _photo(main / "old" / "a.jpg", 1)
    _photo(phone / "b.jpg", 2)
    _photo(phone / "deep" / "c.jpg", 3)
    return main, phone


def _names(records) -> "list[str]":
    return sorted(r.path.name for r in records)


def test_the_switch_covers_the_sources_only(folders):
    main, phone = folders
    # Main keeps its subfolders: a.jpg must be known there.
    assert _names(merger.scan_folders(main, [phone], Settings(), recursive=False)[0]) == [
        "a.jpg", "b.jpg"]
    assert _names(merger.scan_folders(main, [phone], Settings(), recursive=True)[0]) == [
        "a.jpg", "b.jpg", "c.jpg"]


def test_a_source_that_cannot_be_read_is_named(folders, monkeypatch):
    main, phone = folders
    gone = phone.parent / "gone"
    records, problems = merger.scan_folders(main, [gone, phone], Settings())
    assert _names(records) == ["a.jpg", "b.jpg", "c.jpg"]
    assert len(problems) == 1 and str(gone) in problems[0]


def test_photos_and_subfolders_that_cannot_be_read_are_named(folders, monkeypatch):
    main, phone = folders
    (phone / "broken.jpg").write_bytes(b"not a photo")
    real = os.scandir

    def scandir(path="."):
        if Path(path).name in ("deep", "old"):
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    records, problems = merger.scan_folders(main, [phone], Settings())
    assert _names(records) == ["b.jpg"]
    text = "\n".join(problems)
    assert str(phone / "deep") in text and f"{phone / 'broken.jpg'}: could not be read" in text
    assert "merged a second time" in next(p for p in problems if str(main / "old") in p)


def test_an_unreadable_main_folder_stops_the_merge(folders, monkeypatch):
    main, phone = folders
    real = os.scandir

    def scandir(path="."):
        if Path(path) == main:
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(OSError):
        merger.scan_folders(main, [phone], Settings())


def test_a_main_folder_that_does_not_exist_yet_is_empty(folders):
    _main, phone = folders
    records, problems = merger.scan_folders(phone.parent / "new", [phone], Settings())
    assert _names(records) == ["b.jpg", "c.jpg"] and problems == []


def _run(folders):
    main, phone = folders
    settings = replace(Settings(), use_rawpy=False)
    records, _ = merger.scan_folders(main, [phone], settings)
    groups, _state = find_groups(records, settings)
    plan = merger.build_merge_plan(records=records, groups=groups, main_folder=main,
                                   source_folders=[phone], mode="destructive",
                                   keep_subfolder=False, keep_strategy="pixels")
    return main, plan


def _all_files(root: Path) -> "dict[str, bytes]":
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*.jpg")}


def test_one_revert_brings_back_the_merge_and_its_trash(folders):
    main, phone = folders
    (phone / "a copy.jpg").write_bytes((main / "old" / "a.jpg").read_bytes())
    before = _all_files(main.parent)
    _main, plan = _run(folders)
    assert merger.MergeExecutor(plan=plan, library=None).apply()["errors"] == []
    result = merger.MergeExecutor(plan=plan, library=None).trash_duplicates()
    assert result["trashed"] == result["total"] == 1 and not result["errors"]
    assert _all_files(main.parent) != before
    mover.revert_operations(mover.ops_log_path(main))
    assert _all_files(main.parent) == before


def test_a_failed_trash_move_is_reported(folders, monkeypatch):
    main, phone = folders
    (phone / "a copy.jpg").write_bytes((main / "old" / "a.jpg").read_bytes())
    _main, plan = _run(folders)

    def locked(*_a, **_k):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(merger, "_transfer", locked)
    result = merger.MergeExecutor(plan=plan, library=None).trash_duplicates()
    assert result["trashed"] == 0 and len(result["errors"]) == 1


# ── the tab ──────────────────────────────────────────────────────────────────

@pytest.fixture
def tab(app, monkeypatch):
    """The Merge tab of the real window, in the middle of a step."""
    monkeypatch.setattr(app_main, "_set_sleep_prevention", lambda _on: None)
    app._merge_plan = SimpleNamespace(mode="destructive", duplicates=lambda: [])
    app._merge_groups, app._merge_left = [], {}
    app._merge_begin("Working…", moving=True)
    yield app
    app._merge_end("")
    app._merge_plan = None


def _applied(errors) -> dict:
    return {"completed": 2, "total": 3, "errors": errors, "stopped": False, "moved": []}


def test_problems_of_apply_and_trash_are_shown(tab):
    tab._on_merge_apply_done(_applied(["x.jpg: in use"]))
    tab._on_merge_trash_done({"trashed": 0, "total": 20, "stopped": False,
                              "errors": [f"{n}.jpg: in use" for n in range(20)]})
    assert "x.jpg: in use" in tab.notes[0][1]
    assert "0.jpg: in use" in tab.notes[1][1] and "and 8 more" in tab.notes[1][1]
    assert "20 problems" in tab._merge_phase_label.get()


def test_nothing_is_shown_without_problems(tab):
    tab._on_merge_apply_done(_applied([]))
    tab._on_merge_trash_done({"trashed": 1, "total": 1, "stopped": False, "errors": []})
    assert tab.notes == []


def test_an_error_frees_the_tab(app, monkeypatch, tmp_path):
    """The callback used the name of an exception that was already gone."""
    app._merge_main_var.set(str(tmp_path))
    monkeypatch.setattr(app, "_merge_source_folders", [str(tmp_path)])

    def broken(**_kwargs):
        assert app._merging
        raise OSError("the drive is gone")
    monkeypatch.setattr(app, "_merge_scan_worker", broken)
    app._start_merge_scan()
    assert not app._merging and len(app.notes) == 1
