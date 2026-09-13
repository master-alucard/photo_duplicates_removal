"""
tests/test_false_positives.py — persistent "not a duplicate" memory.

Added 2026-09-06 from the competitor comparison. The behaviour these tests
pin is chosen around one asymmetry: showing a pair the user already rejected
is an annoyance, but hiding a real duplicate is data the user never gets asked
about. So every ambiguous case here resolves towards "show it anyway":

  * a corrupt or unreadable store loads as empty rather than failing a scan;
  * a file whose size no longer matches the recorded one expires the pair;
  * a preview is rescued only when it is blocked against *every* file on the
    keep side, never against some of them;
  * an empty keep side never rescues anything vacuously.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from false_positives import FalsePositiveStore, filter_groups, store_path


class Rec:
    def __init__(self, path, file_size=1000):
        self.path = Path(path)
        self.file_size = file_size

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Rec({self.path.name})"


class Grp:
    def __init__(self, originals, previews, group_id="g0001",
                 is_series=False, is_ambiguous=False):
        self.originals = list(originals)
        self.previews = list(previews)
        self.group_id = group_id
        self.is_series = is_series
        self.is_ambiguous = is_ambiguous


def _names(recs):
    return sorted(r.path.name for r in recs)


# ── pair bookkeeping ──────────────────────────────────────────────────────────

class TestRemembering:

    def test_a_remembered_pair_is_blocked_in_both_directions(self):
        a, b = Rec("/p/a.jpg"), Rec("/p/b.jpg")
        s = FalsePositiveStore()

        assert s.remember(a, b) is True
        assert s.is_blocked(a, b) is True
        assert s.is_blocked(b, a) is True, "the pair is unordered"

    def test_unrelated_pairs_are_not_blocked(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg"), Rec("/p/b.jpg"))
        assert s.is_blocked(Rec("/p/a.jpg"), Rec("/p/c.jpg")) is False

    def test_remembering_a_pair_twice_is_not_a_new_entry(self):
        a, b = Rec("/p/a.jpg"), Rec("/p/b.jpg")
        s = FalsePositiveStore()
        s.remember(a, b)

        assert s.remember(a, b) is False
        assert len(s) == 1

    def test_a_file_cannot_be_a_false_positive_against_itself(self):
        s = FalsePositiveStore()
        assert s.remember(Rec("/p/a.jpg"), Rec("/p/a.jpg")) is False
        assert len(s) == 0

    def test_paths_are_compared_case_and_separator_insensitively_on_windows(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/A.JPG"), Rec("/p/b.jpg"))
        blocked = s.is_blocked(Rec("/p/a.jpg"), Rec("/p/b.jpg"))
        if sys.platform == "win32":
            assert blocked is True, "one file must not produce two entries"
        else:
            assert blocked is False, "paths are case-sensitive off Windows"

    def test_forget_removes_a_pair(self):
        a, b = Rec("/p/a.jpg"), Rec("/p/b.jpg")
        s = FalsePositiveStore()
        s.remember(a, b)

        assert s.forget(a.path, b.path) is True
        assert s.is_blocked(a, b) is False
        assert s.forget(a.path, b.path) is False

    def test_clear_reports_how_many_it_dropped(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg"), Rec("/p/b.jpg"))
        s.remember(Rec("/p/a.jpg"), Rec("/p/c.jpg"))

        assert s.clear() == 2
        assert len(s) == 0

    def test_empty_store_is_falsy_so_callers_can_skip_the_filter(self):
        s = FalsePositiveStore()
        assert not s
        s.remember(Rec("/p/a.jpg"), Rec("/p/b.jpg"))
        assert s


# ── staleness ─────────────────────────────────────────────────────────────────

class TestSizeGuard:

    def test_a_replaced_file_expires_the_judgement(self):
        """Hiding a real duplicate is the failure worth guarding against."""
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 1000), Rec("/p/b.jpg", 2000))

        assert s.is_blocked(Rec("/p/a.jpg", 9999), Rec("/p/b.jpg", 2000)) is False

    def test_unchanged_sizes_keep_the_judgement(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 1000), Rec("/p/b.jpg", 2000))

        assert s.is_blocked(Rec("/p/a.jpg", 1000), Rec("/p/b.jpg", 2000)) is True

    def test_sizes_are_matched_to_the_right_side_when_the_order_flips(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 1000), Rec("/p/b.jpg", 2000))

        assert s.is_blocked(Rec("/p/b.jpg", 2000), Rec("/p/a.jpg", 1000)) is True
        assert s.is_blocked(Rec("/p/b.jpg", 1000), Rec("/p/a.jpg", 2000)) is False

    def test_a_pair_recorded_without_sizes_is_still_honoured(self):
        """Compatibility with a store written before sizes were recorded."""
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", None), Rec("/p/b.jpg", None))

        assert s.is_blocked(Rec("/p/a.jpg", 555), Rec("/p/b.jpg", 777)) is True

    def test_re_remembering_refreshes_the_recorded_sizes(self):
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 1000), Rec("/p/b.jpg", 2000))
        s.remember(Rec("/p/a.jpg", 9999), Rec("/p/b.jpg", 2000))

        assert s.is_blocked(Rec("/p/a.jpg", 9999), Rec("/p/b.jpg", 2000)) is True


class TestPruneMissing:

    def test_drops_pairs_where_both_files_are_gone(self, tmp_path):
        s = FalsePositiveStore()
        s.remember(Rec(str(tmp_path / "gone_a.jpg")), Rec(str(tmp_path / "gone_b.jpg")))

        assert s.prune_missing() == 1
        assert len(s) == 0

    def test_keeps_a_pair_when_one_file_still_exists(self, tmp_path):
        """One missing file usually means an unplugged drive, not a decision."""
        here = tmp_path / "here.jpg"
        here.write_bytes(b"x")
        s = FalsePositiveStore()
        s.remember(Rec(str(here)), Rec(str(tmp_path / "gone.jpg")))

        assert s.prune_missing() == 0
        assert len(s) == 1


# ── persistence ───────────────────────────────────────────────────────────────

class TestPersistence:

    def test_round_trips_through_disk(self, tmp_path):
        p = store_path(tmp_path)
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 10), Rec("/p/b.jpg", 20))
        s.save(p)

        loaded = FalsePositiveStore.load(p)

        assert len(loaded) == 1
        assert loaded.is_blocked(Rec("/p/a.jpg", 10), Rec("/p/b.jpg", 20)) is True

    def test_loading_a_missing_file_gives_an_empty_store(self, tmp_path):
        assert len(FalsePositiveStore.load(tmp_path / "nope.json")) == 0

    def test_a_corrupt_store_does_not_break_the_scan(self, tmp_path):
        p = store_path(tmp_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{ this is not json", encoding="utf-8")

        assert len(FalsePositiveStore.load(p)) == 0

    def test_malformed_entries_are_skipped_not_fatal(self, tmp_path):
        p = store_path(tmp_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"schema": 1, "pairs": [
            {"a": "/p/a.jpg", "b": "/p/b.jpg", "a_size": 1, "b_size": 2},
            {"a": "/p/only_a.jpg"},
            "not even an object",
        ]}), encoding="utf-8")

        s = FalsePositiveStore.load(p)

        assert len(s) == 1
        assert s.is_blocked(Rec("/p/a.jpg", 1), Rec("/p/b.jpg", 2)) is True

    def test_save_creates_the_library_directory(self, tmp_path):
        p = store_path(tmp_path / "does" / "not" / "exist")
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg"), Rec("/p/b.jpg"))

        s.save(p)

        assert p.exists()

    def test_save_leaves_no_temp_file_behind(self, tmp_path):
        p = store_path(tmp_path)
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg"), Rec("/p/b.jpg"))
        s.save(p)

        assert [f.name for f in tmp_path.iterdir()] == [p.name]


# ── applying the store to a result set ────────────────────────────────────────

class TestFilterGroups:

    def _group(self):
        return Grp([Rec("/p/keep.jpg", 100)],
                   [Rec("/p/drop.jpg", 200), Rec("/p/other.jpg", 300)])

    def test_no_store_is_a_passthrough(self):
        groups = [self._group()]
        out = filter_groups(groups, None, group_cls=Grp)
        assert out[0] is groups[0], "the same group object, not a copy"

    def test_empty_store_is_a_passthrough(self):
        groups = [self._group()]
        out = filter_groups(groups, FalsePositiveStore(), group_cls=Grp)
        assert out[0] is groups[0]

    def test_a_blocked_preview_moves_to_the_keep_side(self):
        grp = self._group()
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 200), Rec("/p/keep.jpg", 100))

        out = filter_groups([grp], s, group_cls=Grp)

        assert len(out) == 1
        assert _names(out[0].originals) == ["drop.jpg", "keep.jpg"]
        assert _names(out[0].previews) == ["other.jpg"]

    def test_the_group_disappears_when_nothing_is_left_to_trash(self):
        grp = Grp([Rec("/p/keep.jpg", 100)], [Rec("/p/drop.jpg", 200)])
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 200), Rec("/p/keep.jpg", 100))

        assert filter_groups([grp], s, group_cls=Grp) == []

    def test_blocking_against_only_one_of_several_keepers_is_not_enough(self):
        """Partial evidence must not rescue a file."""
        grp = Grp([Rec("/p/k1.jpg", 1), Rec("/p/k2.jpg", 2)],
                  [Rec("/p/drop.jpg", 3)])
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 3), Rec("/p/k1.jpg", 1))

        out = filter_groups([grp], s, group_cls=Grp)

        assert _names(out[0].previews) == ["drop.jpg"]

    def test_blocking_against_every_keeper_rescues_the_file(self):
        grp = Grp([Rec("/p/k1.jpg", 1), Rec("/p/k2.jpg", 2)],
                  [Rec("/p/drop.jpg", 3), Rec("/p/stay.jpg", 4)])
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 3), Rec("/p/k1.jpg", 1))
        s.remember(Rec("/p/drop.jpg", 3), Rec("/p/k2.jpg", 2))

        out = filter_groups([grp], s, group_cls=Grp)

        assert _names(out[0].originals) == ["drop.jpg", "k1.jpg", "k2.jpg"]
        assert _names(out[0].previews) == ["stay.jpg"]

    def test_two_independently_rescued_previews_are_never_checked_against_each_other(self):
        """Mantis #2749, pinned as accepted rather than fixed: A and B are
        each remembered as not-a-duplicate of the original K, but never of
        each other. Both rescue against the ORIGINAL keep side (K), and
        since nothing is left in previews afterward, the whole group
        disappears -- silently dropping whatever duplicate relationship it
        used to represent, with no check on whether A and B are actually
        duplicates of each other.

        Documented in filter_groups' own docstring as a deliberate,
        judged-acceptable gap: closing it needs a fresh perceptual
        comparison this post-filter has no access to. Pinning it here so a
        future change to this behavior is a conscious decision, not an
        accidental regression rediscovered as a mystery bug.
        """
        k = Rec("/p/k.jpg", 1)
        a = Rec("/p/a.jpg", 2)
        b = Rec("/p/b.jpg", 3)
        grp = Grp([k], [a, b])
        s = FalsePositiveStore()
        s.remember(a, k)
        s.remember(b, k)

        out = filter_groups([grp], s, group_cls=Grp)

        assert out == [], (
            "both previews rescue against K independently, emptying "
            "previews, so the group vanishes -- A and B are never "
            "compared to each other"
        )

    def test_a_group_with_no_keep_side_compares_against_its_siblings(self):
        grp = Grp([], [Rec("/p/a.jpg", 1), Rec("/p/b.jpg", 2), Rec("/p/c.jpg", 3)])
        s = FalsePositiveStore()
        s.remember(Rec("/p/a.jpg", 1), Rec("/p/b.jpg", 2))
        s.remember(Rec("/p/a.jpg", 1), Rec("/p/c.jpg", 3))

        out = filter_groups([grp], s, group_cls=Grp)

        assert _names(out[0].originals) == ["a.jpg"]
        assert _names(out[0].previews) == ["b.jpg", "c.jpg"]

    def test_a_single_member_group_is_never_rescued_vacuously(self):
        grp = Grp([], [Rec("/p/lonely.jpg", 1)])
        s = FalsePositiveStore()
        s.remember(Rec("/p/lonely.jpg", 1), Rec("/p/unrelated.jpg", 2))

        out = filter_groups([grp], s, group_cls=Grp)

        assert _names(out[0].previews) == ["lonely.jpg"]

    def test_group_metadata_survives_the_rebuild(self):
        grp = Grp([Rec("/p/k.jpg", 1)],
                  [Rec("/p/drop.jpg", 2), Rec("/p/stay.jpg", 3)],
                  group_id="g0042", is_series=True, is_ambiguous=True)
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 2), Rec("/p/k.jpg", 1))

        out = filter_groups([grp], s, group_cls=Grp)

        assert out[0].group_id == "g0042"
        assert out[0].is_series is True
        assert out[0].is_ambiguous is True

    def test_the_input_groups_are_not_mutated(self):
        """A paused-scan state or cached result may still hold them."""
        grp = self._group()
        before_orig = list(grp.originals)
        before_prev = list(grp.previews)
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 200), Rec("/p/keep.jpg", 100))

        filter_groups([grp], s, group_cls=Grp)

        assert grp.originals == before_orig
        assert grp.previews == before_prev

    def test_an_expired_pair_does_not_hide_the_duplicate(self):
        """The whole point of the size guard, end to end."""
        s = FalsePositiveStore()
        s.remember(Rec("/p/drop.jpg", 200), Rec("/p/keep.jpg", 100))
        grp = Grp([Rec("/p/keep.jpg", 100)], [Rec("/p/drop.jpg", 999)])

        out = filter_groups([grp], s, group_cls=Grp)

        assert _names(out[0].previews) == ["drop.jpg"]


def test_filter_groups_uses_the_real_DuplicateGroup_by_default():
    """The production path passes no group_cls; it must build a real group."""
    from scanner import DuplicateGroup
    grp = Grp([Rec("/p/k.jpg", 1)], [Rec("/p/drop.jpg", 2), Rec("/p/stay.jpg", 3)])
    s = FalsePositiveStore()
    s.remember(Rec("/p/drop.jpg", 2), Rec("/p/k.jpg", 1))

    out = filter_groups([grp], s)

    assert isinstance(out[0], DuplicateGroup)
    assert _names(out[0].previews) == ["stay.jpg"]
