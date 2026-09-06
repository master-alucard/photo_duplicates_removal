"""
tests/test_os_trash.py — Optional OS Recycle Bin deletion path.

Added 2026-09-06 from the competitor comparison: every major competitor offers
recoverable deletion through the OS, while we only had <out>/trash/.

The folder move stays the DEFAULT, deliberately: it is what makes Revert work,
because the app knows exactly where each file went. The Recycle Bin path cannot
be reverted by the operations log, so these tests pin that the distinction is
recorded rather than silently lost.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from mover import os_trash_available, trash_files


def _files(folder: Path, n: int = 2) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(n):
        p = folder / f"f{i}.jpg"
        p.write_bytes(b"x" * (10 + i))
        out.append(p)
    return out


def _ops(out_folder: Path) -> list[dict]:
    log = out_folder / "operations_log.json"
    if not log.exists():
        return []
    return json.loads(log.read_text(encoding="utf-8"))["operations"]


# ── default behaviour is unchanged ────────────────────────────────────────────

class TestFolderTrashStillDefault:

    def test_default_moves_into_trash_dir(self, tmp_path):
        src = _files(tmp_path / "src")
        trash = tmp_path / "out" / "trash"

        moved, errors = trash_files(src, trash)

        assert moved == 2 and errors == []
        assert sorted(p.name for p in trash.iterdir()) == ["f0.jpg", "f1.jpg"]
        assert not any(p.exists() for p in src)

    def test_default_ops_log_records_destination(self, tmp_path):
        src = _files(tmp_path / "src", 1)
        trash = tmp_path / "out" / "trash"

        trash_files(src, trash)

        ops = _ops(tmp_path / "out")
        assert len(ops) == 1
        assert ops[0]["status"] == "moved"
        assert ops[0]["to"].endswith("f0.jpg"), "revert needs the real destination"
        assert "os_trash" not in ops[0]


# ── recycle bin path ──────────────────────────────────────────────────────────

class TestOsTrashPath:

    def test_sends_to_os_trash_and_does_not_create_trash_dir(self, tmp_path):
        src = _files(tmp_path / "src", 2)
        trash = tmp_path / "out" / "trash"
        sent: list[str] = []

        with patch("mover._send_to_os_trash", side_effect=lambda p: sent.append(str(p))):
            moved, errors = trash_files(src, trash, use_os_trash=True)

        assert moved == 2 and errors == []
        assert len(sent) == 2
        assert not trash.exists(), "recycle-bin mode must not create a trash folder"

    def test_ops_log_marks_entries_as_unrevertable(self, tmp_path):
        """The whole point: revert must be able to tell these apart."""
        src = _files(tmp_path / "src", 1)
        trash = tmp_path / "out" / "trash"

        with patch("mover._send_to_os_trash"):
            trash_files(src, trash, use_os_trash=True)

        ops = _ops(tmp_path / "out")
        assert len(ops) == 1
        assert ops[0]["os_trash"] is True
        assert ops[0]["to"] == "<os-trash>", (
            "no real destination exists, so revert must not try to restore it"
        )

    def test_failure_is_reported_not_swallowed(self, tmp_path):
        src = _files(tmp_path / "src", 1)
        trash = tmp_path / "out" / "trash"

        with patch("mover._send_to_os_trash", side_effect=OSError("denied")):
            moved, errors = trash_files(src, trash, use_os_trash=True)

        assert moved == 0
        assert len(errors) == 1 and "denied" in errors[0]
        assert src[0].exists(), "a failed send must leave the file in place"

    def test_dry_run_touches_nothing(self, tmp_path):
        src = _files(tmp_path / "src", 2)
        trash = tmp_path / "out" / "trash"

        with patch("mover._send_to_os_trash") as send:
            moved, errors = trash_files(src, trash, dry_run=True, use_os_trash=True)

        assert moved == 2 and errors == []
        send.assert_not_called()
        assert all(p.exists() for p in src)

    def test_missing_dependency_degrades_to_folder_move(self, tmp_path):
        """A missing optional package must never silently skip the move."""
        src = _files(tmp_path / "src", 1)
        trash = tmp_path / "out" / "trash"

        with patch("mover.os_trash_available", return_value=False):
            moved, errors = trash_files(src, trash, use_os_trash=True)

        assert moved == 1 and errors == []
        assert (trash / "f0.jpg").exists(), "should fall back to the trash folder"
        assert not src[0].exists()


def test_os_trash_available_reports_a_bool():
    assert isinstance(os_trash_available(), bool)


# ── revert interaction ────────────────────────────────────────────────────────

class TestRevertSkipsOsTrashEntries:
    """Revert must treat recycle-bin entries as 'not revertable', NOT as errors.
    Counting them as errors makes a successful revert look broken."""

    def test_os_trash_entries_are_skipped_silently(self, tmp_path):
        from mover import ops_log_path, revert_operations

        out = tmp_path / "out"
        src = _files(tmp_path / "src", 1)
        with patch("mover._send_to_os_trash"):
            trash_files(src, out / "trash", use_os_trash=True)

        reverted, errors = revert_operations(ops_log_path(out))

        assert reverted == 0
        assert errors == 0, "an unrevertable-by-design entry is not an error"

    def test_mixed_log_reverts_what_it_can_and_skips_the_rest(self, tmp_path):
        """A log holding both kinds must restore the folder move and skip the
        recycle-bin entry without reporting an error.

        The log is built directly rather than by two trash_files() calls,
        because _write_ops_log OVERWRITES rather than appends (its caller's
        docstring says otherwise -- see the note in the commit). Constructing
        the fixture keeps this test about revert's logic, which is what changed.
        """
        from mover import ops_log_path, revert_operations

        out = tmp_path / "out"
        trash = out / "trash"
        trash.mkdir(parents=True)

        moved_file = trash / "restored.jpg"
        moved_file.write_bytes(b"data")
        original = tmp_path / "src" / "restored.jpg"

        ops_log_path(out).write_text(json.dumps({
            "version": 1,
            "operations": [
                {"type": "trash", "from": str(original),
                 "to": str(moved_file), "status": "moved"},
                {"type": "trash", "from": str(tmp_path / "src" / "gone.jpg"),
                 "to": "<os-trash>", "os_trash": True, "status": "moved"},
            ],
        }), encoding="utf-8")

        reverted, errors = revert_operations(ops_log_path(out))

        assert reverted == 1, "the folder-moved file must come back"
        assert errors == 0, "the recycle-bin entry must not count as an error"
        assert original.exists()
