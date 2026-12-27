"""tests/test_undo_log.py -- operations_log.json has to bring back every file.

It used to be replaced by each move, and written only after the last file:
a second Move Duplicates or a crash made the earlier files unrecoverable
through the app.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import mover


@pytest.fixture
def place(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    out.mkdir()

    def make(name: str, text: str = "") -> Path:
        p = src / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text or name)
        return p

    def group(gid: str, *names: str):
        return SimpleNamespace(is_ambiguous=False, group_id=gid, originals=[],
                               previews=[SimpleNamespace(path=make(n)) for n in names])
    return SimpleNamespace(
        src=src, out=out, trash=out / "trash", log=mover.ops_log_path(out),
        make=make, group=group,
        left=lambda: sorted(p.name for p in src.rglob("*") if p.is_file()),
        trashed=lambda: sorted(p.name for p in (out / "trash").iterdir()))


def test_revert_all_covers_every_move_since_the_scan(place):
    mover.move_groups([place.group("g1", "a.jpg", "b.jpg")], place.out)
    mover.trash_files([place.make("c.mp4")], place.trash)
    mover.trash_files([place.make("d.jpg")], place.trash)
    assert mover.revert_operations(place.log) == (4, 0)
    assert place.left() == ["a.jpg", "b.jpg", "c.mp4", "d.jpg"]


def test_a_second_revert_has_nothing_left_to_do(place):
    mover.trash_files([place.make("a.jpg")], place.trash)
    assert mover.revert_operations(place.log) == (1, 0)
    assert mover.revert_operations(place.log) == (0, 0)


def test_a_new_scan_starts_a_new_log_and_keeps_the_old_one(place):
    mover.trash_files([place.make("old.jpg")], place.trash)
    mover.start_new_run(place.out)
    mover.trash_files([place.make("new.jpg")], place.trash)
    assert mover.revert_operations(place.log) == (1, 0)
    assert place.left() == ["new.jpg"]
    earlier = list(place.out.glob("operations_log_*.json"))
    assert len(earlier) == 1 and "old.jpg" in earlier[0].read_text(encoding="utf-8")


def test_previous_scan_can_be_reverted_until_something_new_is_moved(place):
    mover.trash_files([place.make("a.jpg"), place.make("b.jpg")], place.trash)
    mover.start_new_run(place.out)
    assert mover.revert_operations(place.log, paths=[place.src / "a.jpg"]) == (1, 0)
    # ... and reverting does not turn the old log into the current one again.
    mover.trash_files([place.make("new.jpg")], place.trash)
    assert mover.revert_operations(place.log) == (1, 0)
    assert place.left() == ["a.jpg", "new.jpg"]


def _die_at(monkeypatch, n: int, after: bool):
    real, calls = mover.shutil.move, []

    def move(a, b):
        calls.append(a)
        if len(calls) == n and not after:
            raise KeyboardInterrupt
        real(a, b)
        if len(calls) == n:
            raise KeyboardInterrupt
    monkeypatch.setattr(mover.shutil, "move", move)
    return real


@pytest.mark.parametrize("after", [False, True], ids=["before the move", "after the move"])
@pytest.mark.parametrize("how", ["scan", "review"])
def test_nothing_is_forgotten_when_the_program_dies(place, monkeypatch, how, after):
    names = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    group = place.group("g1", *names)
    real = _die_at(monkeypatch, 3, after)
    with pytest.raises(KeyboardInterrupt):
        if how == "scan":
            mover.move_groups([group], place.out)
        else:
            mover.trash_files([r.path for r in group.previews], place.trash)
    monkeypatch.setattr(mover.shutil, "move", real)
    n = 3 if after else 2
    assert len(place.trashed()) == n and place.log.exists()
    assert mover.revert_operations(place.log) == (n, 0)
    assert place.left() == names


def test_a_cut_off_journal_line_is_ignored(place):
    mover.trash_files([place.make("a.jpg")], place.trash)
    (place.out / "operations_log.journal").write_text('[1, {"from": "x', encoding="utf-8")
    assert mover.revert_operations(place.log) == (1, 0)


def test_a_damaged_log_is_set_aside_not_overwritten(place):
    place.log.write_text("{ not json", encoding="utf-8")
    mover.trash_files([place.make("a.jpg")], place.trash)
    assert [p.read_text(encoding="utf-8") for p in place.out.glob("operations_log_*.json")] \
        == ["{ not json"]
    assert mover.revert_operations(place.log) == (1, 0)


def test_one_file_by_its_old_or_its_present_place(place):
    a, b = place.make("a.jpg"), place.make("b.jpg")
    went: list = []
    mover.trash_files([a, b], place.trash, moved_out=went)
    back: list = []
    assert mover.revert_operations(place.log, paths=[a], restored_out=back) == (1, 0)
    assert back == [(a, dict(went)[a], a)]
    assert mover.revert_operations(place.log, paths=[dict(went)[b]]) == (1, 0)


def test_two_files_with_the_same_name_go_back_to_their_own_folders(place):
    a, b = place.make("one/x.jpg", "first"), place.make("two/x.jpg", "second")
    mover.trash_files([a, b], place.trash)
    mover.revert_operations(place.log)
    assert (a.read_text(), b.read_text()) == ("first", "second")


def test_organize_reverts_only_the_last_run(place):
    dest = place.out / "sorted"
    for name in ("2024-01-02 a.jpg", "2024-01-03 b.jpg"):
        place.make(name)
        mover.organize_by_date_standalone(
            place.src, dest, in_place=False, operation="move", date_format="%Y",
            use_exif=False, use_filename=False, use_mtime=True,
            unknown_folder="", conflict_policy="rename", recursive=True,
            include_raw=True, move_sidecars=True, dry_run=False)
    assert mover.revert_operations(mover.ops_log_path(dest)) == (1, 0)
    assert place.left() == ["2024-01-03 b.jpg"]


def test_old_logs_can_still_be_reverted(place):
    """Written by 1.2.4 and earlier: no marker, no journal."""
    a = place.make("a.jpg")
    place.trash.mkdir()
    there = place.trash / "a.jpg"
    a.rename(there)
    place.log.write_text(json.dumps({"version": 1, "operations": [
        {"group_id": "g1", "from": str(a), "to": str(there), "status": "moved"}]}),
        encoding="utf-8")
    assert mover.revert_operations(place.log) == (1, 0) and a.exists()
