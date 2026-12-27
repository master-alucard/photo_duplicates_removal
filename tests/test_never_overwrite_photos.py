"""Merge and Organize by Date must not destroy a photo that nobody chose to replace."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import mover
from merger import MergeExecutor, build_merge_plan


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _contents(folder: Path) -> list[bytes]:
    return sorted(p.read_bytes() for p in folder.rglob("*.jpg"))


# ── Merge ─────────────────────────────────────────────────────────────────────

def _merge(tmp_path, mode):
    main, src = tmp_path / "main", tmp_path / "src"
    _write(main / "IMG_1.jpg", b"main photo the scan did not record")
    photo = _write(src / "IMG_1.jpg", b"another photo")
    _write(src / "IMG_1.xmp", b"edits of the other photo")
    record = SimpleNamespace(path=photo, width=9, height=9, file_size=13, mtime=1.0)
    plan = build_merge_plan([record], [], main, [src], mode, False, "pixels")
    return main, src, MergeExecutor(plan, None).apply()


@pytest.mark.parametrize("mode", ["destructive", "nondestructive"])
def test_merge_keeps_a_main_file_the_scan_did_not_record(tmp_path, mode):
    main, src, result = _merge(tmp_path, mode)
    assert result["completed"] == 1 and not result["errors"]
    assert (main / "IMG_1.jpg").read_bytes() == b"main photo the scan did not record"
    assert (main / "IMG_1_1.jpg").read_bytes() == b"another photo"
    assert (src / "IMG_1.jpg").exists() == (mode == "nondestructive")


def test_merge_sidecar_keeps_the_name_of_its_photo(tmp_path):
    main, _src, _result = _merge(tmp_path, "destructive")
    assert (main / "IMG_1_1.xmp").read_bytes() == b"edits of the other photo"
    assert not (main / "IMG_1.xmp").exists()


def test_merge_can_be_reverted_after_a_late_rename(tmp_path):
    main, src, _result = _merge(tmp_path, "destructive")
    log = mover.ops_log_path(main)
    assert json.loads(log.read_text("utf-8"))["operations"][0]["to"].endswith("IMG_1_1.jpg")
    assert mover.revert_operations(log) == (1, 0)
    assert (src / "IMG_1.jpg").read_bytes() == b"another photo"
    assert (main / "IMG_1.jpg").read_bytes() == b"main photo the scan did not record"


# ── Organize by Date ──────────────────────────────────────────────────────────

NAME = "IMG_20240101_120000.jpg"


def _organize(src, out, **changes):
    options = dict(
        in_place=out is None, operation="move", date_format="%Y", use_exif=False,
        use_filename=True, use_mtime=False, unknown_folder="", conflict_policy="overwrite",
        recursive=True, include_raw=False, move_sidecars=False, dry_run=False)
    return mover.organize_by_date_standalone(src, out, **{**options, **changes})


@pytest.mark.parametrize("operation", ["move", "copy"])
def test_overwrite_keeps_both_photos_of_one_run(tmp_path, operation):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / "a" / NAME, b"photo a")
    _write(src / "b" / NAME, b"photo b")
    _organize(src, out, operation=operation)
    assert _contents(out) == [b"photo a", b"photo b"]


@pytest.mark.parametrize("operation", ["move", "copy"])
def test_overwrite_still_replaces_a_file_from_before_the_run(tmp_path, operation):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / NAME, b"new")
    _write(out / "2024" / NAME, b"old")
    result = _organize(src, out, operation=operation)
    assert result["errors"] == 0
    assert [p.name for p in (out / "2024").iterdir()] == [NAME]
    assert _contents(out) == [b"new"]


def test_overwrite_in_place_does_not_destroy_a_photo_of_the_same_folder(tmp_path):
    _write(tmp_path / "2024" / NAME, b"already sorted")
    _write(tmp_path / "phone" / NAME, b"from the phone")
    _organize(tmp_path, None)
    assert _contents(tmp_path) == [b"already sorted", b"from the phone"]


def test_preview_changes_nothing(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / NAME, b"new")
    _write(out / "2024" / NAME, b"old")
    result = _organize(src, out, dry_run=True)
    assert result["moved"] == 1
    assert _contents(out) == [b"old"] and _contents(src) == [b"new"]


@pytest.mark.parametrize("operation,call", [("move", "move"), ("copy", "copy2")])
def test_a_failed_overwrite_puts_the_old_file_back(tmp_path, monkeypatch, operation, call):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / NAME, b"new")
    _write(out / "2024" / NAME, b"old")

    def disk_full(_from, to, *_a, **_k):
        Path(to).write_bytes(b"ne")                     # a cut-off copy
        raise OSError("disk full")

    monkeypatch.setattr(mover.shutil, call, disk_full)
    result = _organize(src, out, operation=operation)
    assert result["errors"] == 1
    assert _contents(out) == [b"old"] and _contents(src) == [b"new"]
    assert len(list((out / "2024").iterdir())) == 1


def test_skip_and_rename_are_unchanged(tmp_path):
    for policy, expected in (("skip", [b"old"]), ("rename", [b"new", b"old"])):
        src, out = tmp_path / policy / "src", tmp_path / policy / "out"
        _write(src / NAME, b"new")
        _write(out / "2024" / NAME, b"old")
        _organize(src, out, conflict_policy=policy)
        assert _contents(out) == expected
