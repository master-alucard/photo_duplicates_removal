"""Merge and Organize by Date must not destroy a photo that nobody chose to replace."""
from __future__ import annotations

import json
import os
import stat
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
    assert mover.revert_operations(log) == (2, 0)       # the photo and its edits
    assert (src / "IMG_1.jpg").read_bytes() == b"another photo"
    assert (src / "IMG_1.xmp").read_bytes() == b"edits of the other photo"
    assert (main / "IMG_1.jpg").read_bytes() == b"main photo the scan did not record"


def test_merge_logs_a_file_even_when_the_hash_library_fails(tmp_path):
    main, src = tmp_path / "main", tmp_path / "src"
    photo = _write(src / "IMG_1.jpg", b"photo")
    record = SimpleNamespace(path=photo, width=9, height=9, file_size=5, mtime=1.0)
    plan = build_merge_plan([record], [], main, [src], "destructive", False, "pixels")

    def locked(*_):
        raise PermissionError("library is locked")

    result = MergeExecutor(plan, SimpleNamespace(relocate=locked)).apply()
    assert result["completed"] == 1 and not result["errors"]
    assert mover.revert_operations(mover.ops_log_path(main)) == (1, 0) and photo.exists()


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


def _junction(link: Path, target: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    target.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))


def test_overwrite_sees_through_a_linked_subfolder(tmp_path):
    src = tmp_path / "src"
    _junction(src / "2024", tmp_path / "elsewhere")
    _write(src / "2024" / NAME, b"already sorted")
    _write(src / "phone" / NAME, b"from the phone")
    _organize(src, None)
    assert _contents(tmp_path / "elsewhere") == [b"already sorted", b"from the phone"]


def test_overwrite_sees_that_source_and_target_are_one_folder(tmp_path):
    out = tmp_path / "out"
    _write(out / "2024" / NAME, b"already sorted")
    _write(out / "phone" / NAME, b"from the phone")
    _junction(tmp_path / "src", out)
    _organize(tmp_path / "src", out)
    assert _contents(out) == [b"already sorted", b"from the phone"]


def test_overwrite_ignores_letter_case(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / "a" / NAME, b"photo a")
    _write(src / "b" / NAME.upper(), b"photo b")
    _organize(src, out)
    assert _contents(out) == [b"photo a", b"photo b"]


@pytest.mark.parametrize("policy", ["rename", "overwrite"])
def test_edits_stay_with_their_photo(tmp_path, policy):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / "a" / NAME, b"photo a")
    _write(src / "b" / NAME, b"photo b")
    _write((src / "b" / NAME).with_suffix(".xmp"), b"edits of b")
    _organize(src, out, conflict_policy=policy, move_sidecars=True)
    (edits,) = out.rglob("*.xmp")
    assert edits.with_suffix(".jpg").read_bytes() == b"photo b"


def test_overwrite_with_a_folder_name_that_windows_changes(tmp_path):
    """Windows drops the dot at the end of a folder name."""
    src, out = tmp_path / "src", tmp_path / "out"
    for sub in "abc":
        _write(src / sub / "photo.jpg", f"photo {sub}".encode())
    _organize(src, out, unknown_folder="unsorted.", use_filename=False)
    assert _contents(out) == [b"photo a", b"photo b", b"photo c"]


# ── a move or copy that fails half way ────────────────────────────────────────

def _copied_but_source_locked(src, dst):
    Path(dst).write_bytes(Path(src).read_bytes())
    raise PermissionError("the file is open in another program")


@pytest.mark.parametrize("read_only", [False, True])
def test_old_file_returns_when_the_source_is_locked(tmp_path, monkeypatch, read_only):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / NAME, b"new")
    _write(out / "2024" / NAME, b"old")

    def move(a, b):
        try:
            _copied_but_source_locked(a, b)
        finally:
            if read_only:
                os.chmod(b, stat.S_IREAD)       # copied from a protected SD card

    monkeypatch.setattr(mover.shutil, "move", move)
    assert _organize(src, out)["errors"] == 1
    assert [(p.name, p.read_bytes()) for p in (out / "2024").iterdir()] == [(NAME, b"old")]


def test_old_file_returns_when_the_source_is_gone(tmp_path, monkeypatch):
    src, out = tmp_path / "src", tmp_path / "out"
    photo = _write(src / NAME, b"new")
    _write(out / "2024" / NAME, b"old")

    def unplugged(_a, _b):
        photo.unlink()
        raise FileNotFoundError("drive is gone")

    monkeypatch.setattr(mover.shutil, "move", unplugged)
    assert _organize(src, out)["errors"] == 1
    assert [(p.name, p.read_bytes()) for p in (out / "2024").iterdir()] == [(NAME, b"old")]


def test_a_read_only_file_can_be_replaced(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    _write(src / NAME, b"new")
    os.chmod(_write(out / "2024" / NAME, b"old"), stat.S_IREAD)
    assert _organize(src, out)["errors"] == 0
    assert [(p.name, p.read_bytes()) for p in (out / "2024").iterdir()] == [(NAME, b"new")]


def test_repeated_failures_leave_no_copies_behind(tmp_path, monkeypatch):
    main, src = tmp_path / "main", tmp_path / "src"
    main.mkdir()
    photo = _write(src / NAME, b"photo")
    monkeypatch.setattr(mover.shutil, "move", _copied_but_source_locked)
    record = SimpleNamespace(path=photo, width=9, height=9, file_size=5, mtime=1.0)
    for _ in range(3):
        _organize(src, tmp_path / "out", conflict_policy="rename")
        plan = build_merge_plan([record], [], main, [src], "destructive", False, "pixels")
        assert MergeExecutor(plan, None).apply()["errors"]
        assert mover.trash_files([photo], tmp_path / "trash")[1]
    for folder in ("out", "main", "trash"):
        assert _contents(tmp_path / folder) == [], folder
    assert photo.read_bytes() == b"photo"


def test_copy_does_not_double_shared_edits(tmp_path):
    """IMG.CR2 and IMG.jpg share one XMP; IMG_1 has its own."""
    main, src = tmp_path / "main", tmp_path / "src"
    records = [SimpleNamespace(path=_write(src / n, n.encode()), width=9, height=9,
                               file_size=9, mtime=1.0) for n in ("IMG.CR2", "IMG.jpg", "IMG_1.CR2")]
    _write(src / "IMG.xmp", b"edits of IMG")
    _write(src / "IMG_1.xmp", b"edits of IMG_1")
    plan = build_merge_plan(records, [], main, [src], "nondestructive", False, "pixels")
    MergeExecutor(plan, None).apply()
    assert {p.name: p.read_bytes() for p in main.glob("*.xmp")} == {
        "IMG.xmp": b"edits of IMG", "IMG_1.xmp": b"edits of IMG_1"}
