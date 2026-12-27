"""The Merge tab says what it could not do, and can take everything back (#3989)."""
from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

import main as app_main
import merger
import mover
from config import Settings
from scanner import find_groups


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
    assert result == {"trashed": 1, "errors": [], "dry_run": False}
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

class _Tab(SimpleNamespace):
    """The part of the window the merge steps touch."""

    def __init__(self):
        super().__init__(
            root=SimpleNamespace(after=lambda _ms, call: self.calls.append(call),
                                 after_cancel=lambda _id: None),
            calls=[], _merging=True, _scanning=False, _merge_pending_progress=None,
            _merge_progress_tick_after_id=None, _merge_progress_bar=MagicMock(),
            _merge_pulse_dot=MagicMock(), _merge_active_frame=MagicMock(),
            _merge_idle_frame=MagicMock(), _merge_phase_label=MagicMock(),
            _merge_trash_btn=MagicMock(), _merge_plan=SimpleNamespace(mode="destructive"))

    def __getattr__(self, name):
        method = getattr(app_main.App, name)
        return method.__get__(self)


@pytest.fixture
def notes(monkeypatch):
    seen = []
    monkeypatch.setattr(app_main.error_handler, "show_warning",
                        lambda _p, title, text, **_k: seen.append((title, text)))
    monkeypatch.setattr(app_main.error_handler, "show_error",
                        lambda _p, title, text, **_k: seen.append((title, text)))
    monkeypatch.setattr(app_main, "_set_sleep_prevention", lambda _on: None)
    monkeypatch.setattr(app_main, "_mat_enable", lambda _b: None)
    return seen


def test_problems_of_apply_and_trash_are_shown(notes):
    tab = _Tab()
    tab._on_merge_apply_done({"completed": 2, "errors": ["x.jpg: in use"]})
    tab._on_merge_trash_done({"trashed": 0, "errors": [f"{n}.jpg: in use" for n in range(20)]})
    assert "x.jpg: in use" in notes[0][1]
    assert "0.jpg: in use" in notes[1][1] and "and 8 more" in notes[1][1]
    assert "20 problems" in tab._merge_phase_label.set.call_args[0][0]


def test_nothing_is_shown_without_problems(notes):
    tab = _Tab()
    tab._on_merge_apply_done({"completed": 2, "errors": []})
    tab._on_merge_trash_done({"trashed": 1, "errors": []})
    assert notes == []


def test_an_error_frees_the_tab(notes, monkeypatch):
    """The callback used the name of an exception that was already gone."""
    tab = _Tab()
    tab._merging = False
    tab.settings = Settings()
    tab._merge_main_var = SimpleNamespace(get=lambda: os.getcwd())
    tab._merge_source_folders = [os.getcwd()]
    for name in ("_merge_mode_var", "_merge_subfolder_var", "_merge_sidecars_var",
                 "_merge_recursive_var", "_merge_apply_btn"):
        setattr(tab, name, MagicMock())
    tab._merge_stop_flag, tab._merge_pause_flag = [False], [False]
    tab._merge_drive_disconnect_paths = []
    monkeypatch.setattr(app_main, "_mat_disable", lambda _b: None)
    monkeypatch.setattr(app_main.threading, "Thread",
                        lambda target, daemon: SimpleNamespace(start=target))

    def broken(**_kwargs):
        raise OSError("the drive is gone")
    tab._merge_scan_worker = broken
    tab._start_merge_scan()
    assert tab._merging
    for call in tab.calls:
        call()
    assert not tab._merging and len(notes) == 1
