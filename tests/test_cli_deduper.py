"""
tests/test_cli_deduper.py — CLI mode (deduper.py, Mantis #130).

Covers:
  * similarity percentage -> pHash Hamming distance conversion
  * argument validation (missing --scan, out-of-range --threshold)
  * dry run: duplicates reported on stdout, no files touched
  * --auto-move-trash: duplicate copy moved to <scan>/trash/, original kept,
    operations_log.json written
  * --out: trash/ + operations log redirected, scan folder untouched
  * clean-folder scan reports no duplicates

Run with:
    python -m pytest tests/test_cli_deduper.py -v
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from PIL import Image, ImageDraw

import deduper


def _make_photo(path: Path, seed: int) -> None:
    """Write a structured, non-uniform test image so pHash is stable and
    distinct images are far apart in Hamming distance."""
    img = Image.new("RGB", (320, 240), (seed * 37 % 256, seed * 83 % 256, 200))
    draw = ImageDraw.Draw(img)
    for i in range(12):
        x = (seed * 13 + i * 29) % 300
        y = (seed * 7 + i * 17) % 220
        color = ((seed + i * 31) % 256, (seed * 5 + i * 47) % 256, (i * 21) % 256)
        draw.rectangle([x, y, x + 40 + (i % 3) * 15, y + 25 + (i % 4) * 10],
                       fill=color)
        draw.ellipse([x // 2, y // 2, x // 2 + 30, y // 2 + 30], fill=color)
    img.save(path, "JPEG", quality=92)


class _CliTestBase(unittest.TestCase):
    """Shared temp-folder setup + isolated settings/library."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="deduper_cli_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        # Isolate from the developer's settings.json (use pure defaults) and
        # from the persistent library cache (empty).
        self._orig_settings_path = deduper.SETTINGS_PATH
        deduper.SETTINGS_PATH = self.tmp / "no_such_settings.json"
        self.addCleanup(setattr, deduper, "SETTINGS_PATH",
                        self._orig_settings_path)

        self._orig_cache_loader = deduper._load_library_cache
        deduper._load_library_cache = lambda folder: {}
        self.addCleanup(setattr, deduper, "_load_library_cache",
                        self._orig_cache_loader)

        # Isolate from the user's persistent "not a duplicate" list, which the
        # scan now consults.  Without this a decision made in the developer's
        # own GUI would change what these tests see.
        import false_positives
        self.fp_store_path = self.tmp / "not_duplicates.json"
        self._orig_fp_path = false_positives.default_store_path
        false_positives.default_store_path = lambda: self.fp_store_path
        self.addCleanup(setattr, false_positives, "default_store_path",
                        self._orig_fp_path)

    def remember_pair(self, a, b) -> None:
        """Record *a* and *b* as not duplicates, as the review screen would."""
        import false_positives

        class _R:
            def __init__(self, p):
                self.path = p
                self.file_size = p.stat().st_size

        store = false_positives.FalsePositiveStore()
        store.remember(_R(a), _R(b))
        store.save(self.fp_store_path)

    def run_cli(self, *argv: str) -> tuple[int, str]:
        """Run deduper.main() in-process, capturing stdout."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = deduper.main(list(argv))
        return code, buf.getvalue()

    def _files_in(self, folder: Path) -> set[str]:
        return {p.name for p in folder.rglob("*") if p.is_file()}


class TestThresholdConversion(unittest.TestCase):

    def test_percent_maps_to_hamming_bits(self):
        self.assertEqual(deduper.similarity_to_hamming(100), 0)
        self.assertEqual(deduper.similarity_to_hamming(90), 6)   # ticket example
        self.assertEqual(deduper.similarity_to_hamming(50), 32)
        self.assertEqual(deduper.similarity_to_hamming(0), 64)

    def test_result_is_clamped_to_hash_width(self):
        self.assertEqual(deduper.similarity_to_hamming(-10), 64)
        self.assertEqual(deduper.similarity_to_hamming(150), 0)


class TestArgumentValidation(_CliTestBase):

    def test_missing_scan_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            deduper.build_parser().parse_args([])
        self.assertEqual(ctx.exception.code, 2)

    def test_threshold_out_of_range_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                deduper.main(["--scan", str(self.tmp), "--threshold", "101"])
        self.assertEqual(ctx.exception.code, 2)

    def test_nonexistent_scan_folder_fails_cleanly(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code, _ = self.run_cli("--scan", str(self.tmp / "missing"))
        self.assertEqual(code, 1)


class TestDryRunAndAutoMove(_CliTestBase):

    def setUp(self):
        super().setUp()
        # One duplicate pair (byte-identical copies) + one distinct image.
        self.original = self.tmp / "photo_a.jpg"
        self.duplicate = self.tmp / "photo_a_copy.jpg"
        self.distinct = self.tmp / "photo_b.jpg"
        _make_photo(self.original, seed=3)
        shutil.copy2(self.original, self.duplicate)
        _make_photo(self.distinct, seed=44)

    def test_dry_run_reports_but_moves_nothing(self):
        before = self._files_in(self.tmp)
        code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "90")

        self.assertEqual(code, 0)
        self.assertIn("dry run", out.lower())
        self.assertIn("Duplicate groups  : 1", out)
        self.assertIn("Duplicate files   : 1", out)
        # Both pair members appear in the report, distinct image in no group.
        self.assertIn("photo_a", out)
        self.assertNotIn("photo_b.jpg  (", out)
        # Nothing on disk changed; no trash folder, no ops log.
        self.assertEqual(self._files_in(self.tmp), before)
        self.assertFalse((self.tmp / "trash").exists())
        self.assertFalse((self.tmp / "operations_log.json").exists())

    def test_auto_move_trash_moves_duplicate_and_keeps_original(self):
        code, out = self.run_cli(
            "--scan", str(self.tmp), "--threshold", "90", "--auto-move-trash",
        )

        self.assertEqual(code, 0)
        self.assertIn("Moved 1", out)

        trash = self.tmp / "trash"
        self.assertTrue(trash.exists())
        trashed = self._files_in(trash)
        self.assertEqual(len(trashed), 1)
        # Exactly one copy of the pair moved; distinct image untouched;
        # exactly one pair member remains outside trash.
        self.assertTrue(self.distinct.exists())
        remaining_pair = [p for p in (self.original, self.duplicate)
                          if p.exists()]
        self.assertEqual(len(remaining_pair), 1)

        # Move logged in the standard revertable operations log.
        ops_file = self.tmp / "operations_log.json"
        self.assertTrue(ops_file.exists())
        ops = json.loads(ops_file.read_text(encoding="utf-8"))["operations"]
        moved_ops = [o for o in ops if o.get("status") == "moved"]
        self.assertEqual(len(moved_ops), 1)

    def test_low_threshold_auto_move_refused_noninteractively(self):
        # --threshold takes a percentage; a Hamming-style value like 2 means
        # 2% similarity (63 bits tolerance). Combined with --auto-move-trash
        # and no TTY to confirm on, the CLI must refuse rather than move.
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_cli(
                "--scan", str(self.tmp), "--threshold", "2",
                "--auto-move-trash",
            )
        self.assertEqual(code, 2)
        self.assertIn("PERCENTAGE", err.getvalue())
        self.assertFalse((self.tmp / "trash").exists())
        self.assertTrue(self.original.exists() and self.duplicate.exists())

    def test_low_threshold_dry_run_still_allowed(self):
        # Without --auto-move-trash the low threshold is harmless; only warn
        # when files would actually move.
        with contextlib.redirect_stderr(io.StringIO()):
            code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "2")
        self.assertEqual(code, 0)
        self.assertIn("dry run", out.lower())

    def test_out_flag_redirects_trash_and_ops_log(self):
        out_dir = Path(tempfile.mkdtemp(prefix="deduper_cli_out_"))
        self.addCleanup(shutil.rmtree, out_dir, ignore_errors=True)

        code, out = self.run_cli(
            "--scan", str(self.tmp), "--threshold", "90",
            "--auto-move-trash", "--out", str(out_dir),
        )

        self.assertEqual(code, 0)
        self.assertIn("Moved 1", out)

        # Trash and ops log land under --out, not under the scan folder.
        trash = out_dir / "trash"
        self.assertTrue(trash.exists())
        self.assertEqual(len(self._files_in(trash)), 1)
        self.assertTrue((out_dir / "operations_log.json").exists())
        self.assertFalse((self.tmp / "trash").exists())
        self.assertFalse((self.tmp / "operations_log.json").exists())

        # Original kept, distinct image untouched.
        self.assertTrue(self.distinct.exists())
        remaining_pair = [p for p in (self.original, self.duplicate)
                          if p.exists()]
        self.assertEqual(len(remaining_pair), 1)

    def test_clean_folder_reports_no_duplicates(self):
        clean = self.tmp / "clean"
        clean.mkdir()
        _make_photo(clean / "one.jpg", seed=5)
        _make_photo(clean / "two.jpg", seed=77)

        code, out = self.run_cli("--scan", str(clean))
        self.assertEqual(code, 0)
        self.assertIn("No duplicates found", out)
        self.assertFalse((clean / "trash").exists())


class TestRememberedNonDuplicates(_CliTestBase):
    """The CLI honours decisions made in the GUI review screen.

    A scripted run that proposed a different set from the GUI would be worse
    than no CLI at all: whichever one the user trusted would be wrong half the
    time.
    """

    def setUp(self):
        super().setUp()
        self.original = self.tmp / "photo_a.jpg"
        self.duplicate = self.tmp / "photo_a_copy.jpg"
        _make_photo(self.original, seed=3)
        shutil.copy2(self.original, self.duplicate)

    def test_a_remembered_pair_is_not_proposed_again(self):
        self.remember_pair(self.original, self.duplicate)

        code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "90")

        self.assertEqual(code, 0)
        self.assertIn("No duplicates found", out)

    def test_no_remembered_shows_it_again(self):
        self.remember_pair(self.original, self.duplicate)

        code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "90",
                                 "--no-remembered")

        self.assertEqual(code, 0)
        self.assertIn("Duplicate groups  : 1", out)

    def test_an_empty_store_changes_nothing(self):
        code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "90")

        self.assertEqual(code, 0)
        self.assertIn("Duplicate groups  : 1", out)

    def test_the_gui_setting_is_honoured_too_not_only_the_cli_flag(self):
        """Turning the checkbox off in the GUI (apply_remembered_nonduplicates
        in settings.json) must have the same effect as --no-remembered on a
        CLI run against that same settings file -- a user should not have to
        remember a separate CLI flag for a decision they already made in the
        GUI."""
        import json
        self.remember_pair(self.original, self.duplicate)
        deduper.SETTINGS_PATH.write_text(
            json.dumps({"apply_remembered_nonduplicates": False}),
            encoding="utf-8",
        )

        code, out = self.run_cli("--scan", str(self.tmp), "--threshold", "90")

        self.assertEqual(code, 0)
        self.assertIn("Duplicate groups  : 1", out)

    def test_a_remembered_pair_is_not_moved_either(self):
        """Suppression must reach the move, not only the report."""
        self.remember_pair(self.original, self.duplicate)

        code, _out = self.run_cli("--scan", str(self.tmp), "--threshold", "90",
                                  "--auto-move-trash")

        self.assertEqual(code, 0)
        self.assertFalse((self.tmp / "trash").exists())
        self.assertTrue(self.duplicate.exists())


if __name__ == "__main__":
    unittest.main()


class TestJsonExport(_CliTestBase):
    """--json makes results machine-readable (competitor comparison 2026-09-06:
    rmlint/fclones/jdupes all emit JSON; ours had no scriptable output)."""

    def setUp(self):
        super().setUp()
        self.original = self.tmp / "photo_a.jpg"
        self.duplicate = self.tmp / "photo_a_copy.jpg"
        _make_photo(self.original, seed=3)
        shutil.copy2(self.original, self.duplicate)
        _make_photo(self.tmp / "photo_b.jpg", seed=44)

    def _run_json(self, *extra):
        out_file = self.tmp / "result.json"
        code, _ = self.run_cli("--scan", str(self.tmp), "--threshold", "90",
                               "--json", str(out_file), *extra)
        self.assertEqual(code, 0)
        return json.loads(out_file.read_text(encoding="utf-8"))

    def test_writes_valid_json_with_expected_shape(self):
        doc = self._run_json()
        self.assertEqual(doc["schema"], 1)
        for key in ("generated", "scan_folder", "settings", "summary", "groups"):
            self.assertIn(key, doc)

    def test_records_the_settings_that_produced_the_result(self):
        """A grouping is meaningless without the threshold behind it."""
        doc = self._run_json()
        self.assertIn("threshold", doc["settings"])
        self.assertIsInstance(doc["settings"]["threshold"], int)

    def test_group_contents_match_the_scan(self):
        doc = self._run_json()
        self.assertEqual(len(doc["groups"]), 1)
        g = doc["groups"][0]
        self.assertEqual(len(g["keep"]), 1)
        self.assertEqual(len(g["trash"]), 1)
        names = {Path(r["path"]).name for r in g["keep"] + g["trash"]}
        self.assertEqual(names, {"photo_a.jpg", "photo_a_copy.jpg"})

    def test_summary_totals_are_consistent_with_groups(self):
        doc = self._run_json()
        expected = sum(len(g["trash"]) for g in doc["groups"]
                       if not g["is_ambiguous"])
        self.assertEqual(doc["summary"]["movable_files"], expected)
        self.assertEqual(doc["summary"]["groups"], len(doc["groups"]))

    def test_dash_writes_json_to_stdout_and_report_to_stderr(self):
        """Piping must yield parseable JSON, not JSON mixed with a report."""
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = deduper.main(["--scan", str(self.tmp), "--threshold", "90",
                                 "--json", "-"])
        self.assertEqual(code, 0)
        doc = json.loads(buf.getvalue())      # must parse with nothing else in it
        self.assertEqual(doc["schema"], 1)
        self.assertIn("Scanned images", err.getvalue())

    def test_json_export_moves_nothing(self):
        before = self._files_in(self.tmp)
        self._run_json()
        after = {n for n in self._files_in(self.tmp) if n != "result.json"}
        self.assertEqual(after, before)

    def test_unwritable_path_fails_loudly(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_cli("--scan", str(self.tmp),
                                   "--json", str(self.tmp / "photo_a.jpg" / "x.json"))
        self.assertEqual(code, 1)
        self.assertIn("could not write JSON", err.getvalue())


@pytest.mark.parametrize("target", ["-", "x.json"])
def test_file_names_the_console_cannot_show(tmp_path, target):
    """A pipe on Windows uses the old code page; Cyrillic stopped the run."""
    import json
    import os
    import subprocess
    from test_scan_characterization import _make_photo
    (tmp_path / "in").mkdir()
    for name in ("a.jpg", "Фото.jpg"):
        _make_photo(tmp_path / "in" / name, 3)
    root = Path(__file__).parent.parent
    run = subprocess.run(
        [sys.executable, str(root / "deduper.py"), "--scan", "in", "--json", target],
        cwd=tmp_path, capture_output=True, timeout=120,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"})
    assert run.returncode == 0, run.stderr.decode("cp1252")
    text = run.stdout.decode() if target == "-" else (
        tmp_path / target).read_text(encoding="utf-8")
    assert "Фото.jpg" in json.dumps(json.loads(text), ensure_ascii=False)
