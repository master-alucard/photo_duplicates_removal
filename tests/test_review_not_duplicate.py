"""
tests/test_review_not_duplicate.py — the review screen's "Not a duplicate".

false_positives.py is tested on its own in tests/test_false_positives.py; this
file covers the review-screen action that writes to it, and the end-to-end
claim the feature actually makes: a pair rejected once does not come back on
the next scan.

Every test redirects the store to a temp directory. Writing to the real
library dir from a test run would edit the developer's own ignore list.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import tkinter as tk

import false_positives

_ROOT: "tk.Tk | None" = None


def _get_root() -> tk.Tk:
    global _ROOT
    if _ROOT is None or not _ROOT.winfo_exists():
        _ROOT = tk.Tk()
        _ROOT.withdraw()
    return _ROOT


def _rec(path: str, size: int = 1000):
    from scanner import ImageRecord
    return ImageRecord(
        path=Path(path), width=800, height=600, file_size=size,
        phash="abc123", dhash=None, mtime=0.0, brightness=128.0,
        histogram=None, companions=None, metadata_count=0,
    )


def _group(originals, previews, idx: int = 0):
    from scanner import DuplicateGroup
    g = DuplicateGroup(originals=list(originals), previews=list(previews))
    g.group_id = f"g{idx:04d}"
    return g


def _viewer(root, groups):
    from config import Settings
    from report_viewer import ReportViewer
    settings = Settings()
    settings.report_page_size = 100
    v = ReportViewer(root, groups, settings=settings, solo_originals=[])
    v.pack()
    root.update_idletasks()
    return v


def _names(recs):
    return sorted(r.path.name for r in recs)


class _StoreInTempDir:
    """Point the default store at a throwaway directory for one test."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "not_duplicates.json"
        self._patch = patch.object(false_positives, "default_store_path",
                                   lambda: self.path)
        self._patch.start()
        return self

    def __exit__(self, *exc):
        self._patch.stop()
        self._tmp.cleanup()
        return False


class TestRememberNotDuplicates(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _viewer_with_one_unticked(self):
        grp = _group([_rec("/fake/keep.jpg", 100)],
                     [_rec("/fake/wrong.jpg", 200), _rec("/fake/real.jpg", 300)])
        v = _viewer(self.root, [grp])
        v._ensure_group_vars(0)
        v._image_vars[(0, "prev", 0)].set(False)   # "wrong.jpg" is not a dup
        return v

    def test_records_the_unticked_file_against_the_keeper(self):
        with _StoreInTempDir() as store_dir:
            v = self._viewer_with_one_unticked()

            n = v._remember_not_duplicates(0)

            self.assertEqual(n, 1)
            saved = false_positives.FalsePositiveStore.load(store_dir.path)
            self.assertTrue(saved.is_blocked(_rec("/fake/wrong.jpg", 200),
                                             _rec("/fake/keep.jpg", 100)))

    def test_rescues_the_file_in_the_current_view(self):
        with _StoreInTempDir():
            v = self._viewer_with_one_unticked()

            v._remember_not_duplicates(0)

            self.assertEqual(_names(v._groups[0].originals),
                             ["keep.jpg", "wrong.jpg"])
            self.assertEqual(_names(v._groups[0].previews), ["real.jpg"])

    def test_the_other_preview_is_untouched(self):
        """A decision about one pair must not spill onto the rest."""
        with _StoreInTempDir() as store_dir:
            v = self._viewer_with_one_unticked()

            v._remember_not_duplicates(0)

            saved = false_positives.FalsePositiveStore.load(store_dir.path)
            self.assertFalse(saved.is_blocked(_rec("/fake/real.jpg", 300),
                                              _rec("/fake/keep.jpg", 100)))

    def test_nothing_unticked_records_nothing(self):
        with _StoreInTempDir() as store_dir:
            grp = _group([_rec("/fake/keep.jpg")], [_rec("/fake/dup.jpg")])
            v = _viewer(self.root, [grp])

            self.assertEqual(v._remember_not_duplicates(0), 0)
            self.assertFalse(store_dir.path.exists(),
                             "no decision was made, so nothing should be written")

    def test_records_against_every_file_on_the_keep_side(self):
        with _StoreInTempDir() as store_dir:
            grp = _group([_rec("/fake/k1.jpg", 1), _rec("/fake/k2.jpg", 2)],
                         [_rec("/fake/wrong.jpg", 3), _rec("/fake/real.jpg", 4)])
            v = _viewer(self.root, [grp])
            v._ensure_group_vars(0)
            v._image_vars[(0, "prev", 0)].set(False)

            n = v._remember_not_duplicates(0)

            self.assertEqual(n, 2, "one pair per keeper")
            saved = false_positives.FalsePositiveStore.load(store_dir.path)
            self.assertTrue(saved.blocks_all(
                _rec("/fake/wrong.jpg", 3),
                [_rec("/fake/k1.jpg", 1), _rec("/fake/k2.jpg", 2)]))

    def test_a_group_with_a_single_member_records_nothing(self):
        """There is nothing for the file to be "not a duplicate of"."""
        with _StoreInTempDir() as store_dir:
            grp = _group([], [_rec("/fake/lonely.jpg")])
            v = _viewer(self.root, [grp])
            v._ensure_group_vars(0)
            v._image_vars[(0, "prev", 0)].set(False)

            self.assertEqual(v._remember_not_duplicates(0), 0)
            self.assertFalse(store_dir.path.exists())

    def test_an_unwritable_store_still_rescues_and_says_so(self):
        with _StoreInTempDir():
            v = self._viewer_with_one_unticked()

            with patch.object(false_positives, "save_default", return_value=False):
                v._remember_not_duplicates(0)

            self.assertEqual(_names(v._groups[0].originals),
                             ["keep.jpg", "wrong.jpg"])
            self.assertIn("review only", v._status_lbl.cget("text"))

    def test_reset_to_scan_result_undoes_the_view_rescue(self):
        with _StoreInTempDir():
            v = self._viewer_with_one_unticked()
            v._remember_not_duplicates(0)

            v._reset_scan_split()

            self.assertEqual(_names(v._groups[0].originals), ["keep.jpg"],
                             "the snapshot must predate the rescue")


class TestForgetFromTheReviewScreen(unittest.TestCase):
    """Mantis #2659: this action now confirms before clearing, matching the
    Settings tab's "Forget all" button -- an irreversible, all-or-nothing
    clear warrants the same safer default regardless of which screen it's
    triggered from. messagebox.askyesno is mocked throughout, matching the
    established pattern for testing confirm-then-act code in this codebase
    (see tests/test_v121_guards.py) -- the real dialog would otherwise wait
    on a click that never arrives in a headless test run.
    """

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_forget_clears_the_store_after_confirming(self):
        with _StoreInTempDir() as store_dir:
            store = false_positives.FalsePositiveStore()
            store.remember(_rec("/fake/a.jpg"), _rec("/fake/b.jpg"))
            store.save(store_dir.path)

            v = _viewer(self.root, [_group([_rec("/fake/x.jpg")],
                                           [_rec("/fake/y.jpg")])])
            with patch("report_viewer.messagebox.askyesno", return_value=True) as ask:
                n = v._forget_remembered_nonduplicates()

            ask.assert_called_once()
            self.assertEqual(n, 1)
            self.assertEqual(len(false_positives.FalsePositiveStore.load(store_dir.path)), 0)

    def test_declining_the_confirmation_leaves_the_store_untouched(self):
        with _StoreInTempDir() as store_dir:
            store = false_positives.FalsePositiveStore()
            store.remember(_rec("/fake/a.jpg"), _rec("/fake/b.jpg"))
            store.save(store_dir.path)

            v = _viewer(self.root, [_group([_rec("/fake/x.jpg")],
                                           [_rec("/fake/y.jpg")])])
            with patch("report_viewer.messagebox.askyesno", return_value=False):
                n = v._forget_remembered_nonduplicates()

            self.assertEqual(n, 0)
            self.assertEqual(len(false_positives.FalsePositiveStore.load(store_dir.path)), 1)

    def test_forget_on_an_empty_store_is_harmless_and_never_asks(self):
        """Nothing to forget -- the confirmation would be asking about
        clearing nothing, so it must not even appear."""
        with _StoreInTempDir():
            v = _viewer(self.root, [_group([_rec("/fake/x.jpg")],
                                           [_rec("/fake/y.jpg")])])
            with patch("report_viewer.messagebox.askyesno") as ask:
                self.assertEqual(v._forget_remembered_nonduplicates(), 0)

            ask.assert_not_called()


class TestTheDecisionSurvivesTheNextScan(unittest.TestCase):
    """The claim the whole feature makes, checked end to end."""

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_a_rejected_pair_is_suppressed_in_a_later_result_set(self):
        with _StoreInTempDir():
            first = _group([_rec("/fake/keep.jpg", 100)],
                           [_rec("/fake/wrong.jpg", 200)])
            v = _viewer(self.root, [first])
            v._ensure_group_vars(0)
            v._image_vars[(0, "prev", 0)].set(False)
            v._remember_not_duplicates(0)

            # A later scan produces the same group again, from fresh records.
            rescanned = [_group([_rec("/fake/keep.jpg", 100)],
                                [_rec("/fake/wrong.jpg", 200)])]
            filtered = false_positives.filter_groups(
                rescanned, false_positives.load_default())

            self.assertEqual(filtered, [],
                             "the group has nothing left to decide, so it is gone")

    def test_an_edited_file_brings_the_pair_back(self):
        """The size guard, end to end: new content means a new question."""
        with _StoreInTempDir():
            first = _group([_rec("/fake/keep.jpg", 100)],
                           [_rec("/fake/wrong.jpg", 200)])
            v = _viewer(self.root, [first])
            v._ensure_group_vars(0)
            v._image_vars[(0, "prev", 0)].set(False)
            v._remember_not_duplicates(0)

            rescanned = [_group([_rec("/fake/keep.jpg", 100)],
                                [_rec("/fake/wrong.jpg", 4242)])]
            filtered = false_positives.filter_groups(
                rescanned, false_positives.load_default())

            self.assertEqual(len(filtered), 1)
            self.assertEqual(_names(filtered[0].previews), ["wrong.jpg"])


if __name__ == "__main__":
    unittest.main()
