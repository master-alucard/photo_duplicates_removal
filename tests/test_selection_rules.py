"""
tests/test_selection_rules.py — bulk keep-rule policies for the review screen.

Added 2026-09-06 from the competitor comparison: every comparable tool lets the
user say "keep the newest" or "keep the largest" across a whole result set, and
we only had per-image checkboxes.

These tests pin the two properties that make the feature safe to use on a real
photo library:

  * determinism -- the same group and rule always produce the same split, so
    the review screen never appears to shuffle itself between renders;
  * format awareness -- with keep_all_formats on, applying "keep newest" to a
    RAW + JPEG pair must not quietly propose trashing the RAW.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from selection_rules import (
    RULES,
    apply_rule,
    invert_split,
    pick_keepers,
    rule_label,
    would_change,
)


class Rec:
    """Minimal stand-in for scanner.ImageRecord (the module is duck-typed)."""

    def __init__(self, path, mtime=0.0, file_size=0, width=0, height=0):
        self.path = Path(path)
        self.mtime = mtime
        self.file_size = file_size
        self.width = width
        self.height = height

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Rec({self.path.name})"


class Grp:
    def __init__(self, originals, previews):
        self.originals = list(originals)
        self.previews = list(previews)


def _names(recs):
    return sorted(r.path.name for r in recs)


# ── rule semantics ────────────────────────────────────────────────────────────

class TestEachRulePicksTheRightFile:

    def _members(self):
        return [
            Rec("/photos/aaa/old_big.jpg", mtime=100, file_size=900, width=100, height=100),
            Rec("/photos/x.jpg", mtime=300, file_size=100, width=10, height=10),
            Rec("/photos/deep/nested/huge.jpg", mtime=200, file_size=500, width=400, height=400),
        ]

    @pytest.mark.parametrize("rule,expected", [
        ("newest", "x.jpg"),
        ("oldest", "old_big.jpg"),
        ("largest", "old_big.jpg"),
        ("highest_res", "huge.jpg"),
        ("shortest_path", "x.jpg"),
    ])
    def test_rule_keeps_expected_file(self, rule, expected):
        keepers = pick_keepers(self._members(), rule)
        assert [r.path.name for r in keepers] == [expected]

    def test_every_declared_rule_is_implemented(self):
        """RULES drives the menu; a label without an implementation is a crash."""
        members = self._members()
        for rule in RULES:
            assert len(pick_keepers(members, rule)) == 1

    def test_unknown_rule_raises_rather_than_guessing(self):
        with pytest.raises(ValueError, match="unknown selection rule"):
            pick_keepers(self._members(), "keep_the_pretty_one")

    def test_rule_label_falls_back_to_the_id(self):
        assert rule_label("newest") == RULES["newest"]
        assert rule_label("nonexistent") == "nonexistent"


class TestDeterminism:

    def test_ties_are_broken_by_path_not_by_input_order(self):
        a = Rec("/photos/a.jpg", mtime=500)
        b = Rec("/photos/b.jpg", mtime=500)
        assert [r.path.name for r in pick_keepers([a, b], "newest")] == ["a.jpg"]
        assert [r.path.name for r in pick_keepers([b, a], "newest")] == ["a.jpg"]

    def test_empty_input_is_not_an_error(self):
        assert pick_keepers([], "newest") == []

    def test_single_member_is_always_the_keeper(self):
        only = Rec("/photos/one.jpg", mtime=1)
        assert pick_keepers([only], "oldest") == [only]

    def test_missing_fields_do_not_crash(self):
        """Cache-restored and video records can carry 0/None for size fields."""
        class Sparse:
            path = Path("/photos/sparse.jpg")

        recs = [Sparse(), Rec("/photos/full.jpg", mtime=5, file_size=5, width=5, height=5)]
        for rule in RULES:
            assert len(pick_keepers(recs, rule)) == 1


# ── format awareness ──────────────────────────────────────────────────────────

class TestRespectFormats:

    def _raw_and_jpeg(self):
        return [
            Rec("/p/IMG_1.CR2", mtime=100, file_size=20_000, width=6000, height=4000),
            Rec("/p/IMG_1.jpg", mtime=300, file_size=2_000, width=6000, height=4000),
            Rec("/p/IMG_1_copy.jpg", mtime=200, file_size=2_000, width=6000, height=4000),
        ]

    def test_off_by_default_one_winner_overall(self):
        keepers = pick_keepers(self._raw_and_jpeg(), "newest")
        assert _names(keepers) == ["IMG_1.jpg"], "the RAW loses to the newer JPEG"

    def test_on_keeps_one_of_each_extension(self):
        keepers = pick_keepers(self._raw_and_jpeg(), "newest", respect_formats=True)
        assert _names(keepers) == ["IMG_1.CR2", "IMG_1.jpg"], (
            "keep_all_formats must not be silently overridden by a bulk rule"
        )

    def test_extension_comparison_is_case_insensitive(self):
        recs = [
            Rec("/p/a.JPG", mtime=100),
            Rec("/p/b.jpg", mtime=200),
        ]
        keepers = pick_keepers(recs, "newest", respect_formats=True)
        assert _names(keepers) == ["b.jpg"], ".JPG and .jpg are one format family"


# ── group re-splitting ────────────────────────────────────────────────────────

class TestApplyRule:

    def test_returns_a_new_split_without_mutating_the_group(self):
        keep_rec = Rec("/p/keep.jpg", mtime=100)
        trash_rec = Rec("/p/newer.jpg", mtime=900)
        grp = Grp([keep_rec], [trash_rec])

        keep, trash = apply_rule(grp, "newest")

        assert _names(keep) == ["newer.jpg"]
        assert _names(trash) == ["keep.jpg"]
        assert grp.originals == [keep_rec], "apply_rule must not mutate its input"
        assert grp.previews == [trash_rec]

    def test_every_member_lands_on_exactly_one_side(self):
        members = [Rec(f"/p/{i}.jpg", mtime=i) for i in range(6)]
        grp = Grp(members[:2], members[2:])

        keep, trash = apply_rule(grp, "oldest")

        assert len(keep) + len(trash) == 6
        assert not ({id(r) for r in keep} & {id(r) for r in trash})

    def test_no_op_when_the_rule_agrees_with_the_scan(self):
        winner = Rec("/p/win.jpg", mtime=900)
        loser = Rec("/p/lose.jpg", mtime=100)
        grp = Grp([winner], [loser])

        assert would_change(grp, "newest") is False
        keep, trash = apply_rule(grp, "newest")
        assert _names(keep) == ["win.jpg"] and _names(trash) == ["lose.jpg"]

    def test_would_change_is_true_when_the_keeper_moves(self):
        grp = Grp([Rec("/p/old.jpg", mtime=100)], [Rec("/p/new.jpg", mtime=900)])
        assert would_change(grp, "newest") is True

    def test_would_change_ignores_ordering_within_a_side(self):
        a = Rec("/p/a.jpg", mtime=100)
        b = Rec("/p/b.jpg", mtime=100)
        c = Rec("/p/c.jpg", mtime=50)
        grp = Grp([b, a], [c])
        # respect_formats keeps both .jpg? No -- same extension, one winner.
        # a and b tie on mtime; a wins on path, so the keep set changes.
        assert would_change(grp, "newest") is True

    def test_a_group_can_end_up_with_nothing_to_trash(self):
        """With respect_formats every extension survives; the caller must cope."""
        grp = Grp([Rec("/p/a.cr2", mtime=1)], [Rec("/p/a.jpg", mtime=2)])
        keep, trash = apply_rule(grp, "newest", respect_formats=True)
        assert len(keep) == 2 and trash == []


class TestInvertSplit:

    def test_swaps_the_two_sides(self):
        o = Rec("/p/o.jpg")
        p1 = Rec("/p/p1.jpg")
        p2 = Rec("/p/p2.jpg")
        keep, trash = invert_split(Grp([o], [p1, p2]))

        assert _names(keep) == ["p1.jpg", "p2.jpg"]
        assert _names(trash) == ["o.jpg"]

    def test_inverting_twice_returns_the_original_split(self):
        grp = Grp([Rec("/p/o.jpg")], [Rec("/p/p.jpg")])
        keep, trash = invert_split(grp)
        keep2, trash2 = invert_split(Grp(keep, trash))

        assert _names(keep2) == _names(grp.originals)
        assert _names(trash2) == _names(grp.previews)

    def test_does_not_mutate_the_group(self):
        o, p = Rec("/p/o.jpg"), Rec("/p/p.jpg")
        grp = Grp([o], [p])
        invert_split(grp)
        assert grp.originals == [o] and grp.previews == [p]
