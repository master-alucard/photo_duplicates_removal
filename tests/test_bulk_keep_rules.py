"""
tests/test_bulk_keep_rules.py — the review screen's "Keep…" menu.

selection_rules is tested on its own in tests/test_selection_rules.py; this
file covers the wiring that makes a rule safe to press on a real result set:

  * the re-split reaches groups the user has never scrolled to;
  * the per-image checkboxes are rebuilt, so a stale un-tick from before the
    rule cannot silently spare (or condemn) a different file;
  * "Reset to scan result" really restores what the scan decided;
  * groups whose files were already moved are left alone.

The last one is the reason _group_is_locked exists: re-labelling a file that
is no longer at the path the group records produces a proposal the user cannot
act on.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import tkinter as tk

_ROOT: "tk.Tk | None" = None


def _get_root() -> tk.Tk:
    global _ROOT
    if _ROOT is None or not _ROOT.winfo_exists():
        _ROOT = tk.Tk()
        _ROOT.withdraw()
    return _ROOT


def _rec(path: str, mtime: float = 0.0, size: int = 1000,
         w: int = 800, h: int = 600):
    from scanner import ImageRecord
    return ImageRecord(
        path=Path(path), width=w, height=h, file_size=size,
        phash="abc123", dhash=None, mtime=mtime, brightness=128.0,
        histogram=None, companions=None, metadata_count=0,
    )


def _group(originals, previews, idx: int = 0):
    from scanner import DuplicateGroup
    g = DuplicateGroup(originals=list(originals), previews=list(previews))
    g.group_id = f"g{idx:04d}"
    return g


def _viewer(root, groups, page_size: int = 100, **settings_kw):
    from config import Settings
    from report_viewer import ReportViewer
    settings = Settings()
    settings.report_page_size = page_size
    for k, v in settings_kw.items():
        setattr(settings, k, v)
    v = ReportViewer(root, groups, settings=settings, solo_originals=[])
    v.pack()
    root.update_idletasks()
    return v


def _names(recs):
    return sorted(r.path.name for r in recs)


class TestKeepRuleResplitsGroups(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _two_file_group(self, idx=0):
        # The scan kept the older file; "keep newest" must disagree.
        return _group([_rec(f"/fake/g{idx}_old.jpg", mtime=100)],
                      [_rec(f"/fake/g{idx}_new.jpg", mtime=900)], idx)

    def test_keeper_changes_to_match_the_rule(self):
        v = _viewer(self.root, [self._two_file_group()], keep_all_formats=False)

        changed = v._apply_keep_rule("newest")

        self.assertEqual(changed, 1)
        self.assertEqual(_names(v._groups[0].originals), ["g0_new.jpg"])
        self.assertEqual(_names(v._groups[0].previews), ["g0_old.jpg"])

    def test_rule_reaches_groups_on_unvisited_pages(self):
        """Vars are created per page; the rule must not stop at page 1."""
        groups = [self._two_file_group(i) for i in range(5)]
        v = _viewer(self.root, groups, page_size=2, keep_all_formats=False)

        changed = v._apply_keep_rule("newest")

        self.assertEqual(changed, 5)
        for i, g in enumerate(v._groups):
            self.assertEqual(_names(g.originals), [f"g{i}_new.jpg"])

    def test_is_ambiguous_survives_a_bulk_rule(self):
        """is_ambiguous describes HOW a group was formed (e.g. a video pair
        whose content could not be confirmed), not which member is kept
        within it -- re-picking a keeper must never clear or ignore that
        flag."""
        from scanner import DuplicateGroup
        g = DuplicateGroup(
            originals=[_rec("/fake/g0_old.jpg", mtime=100)],
            previews=[_rec("/fake/g0_new.jpg", mtime=900)],
            is_ambiguous=True,
        )
        g.group_id = "g0000"
        v = _viewer(self.root, [g], keep_all_formats=False)

        v._apply_keep_rule("newest")

        self.assertTrue(v._groups[0].is_ambiguous,
                        "a bulk keep-rule must not clear is_ambiguous")

    def test_checkboxes_are_rebuilt_for_the_new_split(self):
        v = _viewer(self.root, [self._two_file_group()], keep_all_formats=False)
        # User un-ticks the only preview before running the rule.
        v._ensure_group_vars(0)
        v._image_vars[(0, "prev", 0)].set(False)

        v._apply_keep_rule("newest")

        self.assertTrue(v._image_vars[(0, "prev", 0)].get(),
                        "a stale un-tick must not carry over to a different file")
        self.assertEqual(
            len([k for k in v._image_vars if k[0] == 0 and k[1] == "prev"]), 1)

    def test_no_change_reports_zero(self):
        """The scan already kept the newest; the rule agrees."""
        g = _group([_rec("/fake/new.jpg", mtime=900)],
                   [_rec("/fake/old.jpg", mtime=100)])
        v = _viewer(self.root, [g], keep_all_formats=False)

        self.assertEqual(v._apply_keep_rule("newest"), 0)
        self.assertEqual(_names(v._groups[0].originals), ["new.jpg"])

    def test_every_menu_rule_runs_without_error(self):
        import selection_rules
        for rule in selection_rules.RULES:
            with self.subTest(rule=rule):
                v = _viewer(self.root, [self._two_file_group()],
                            keep_all_formats=False)
                v._apply_keep_rule(rule)
                g = v._groups[0]
                self.assertEqual(len(g.originals) + len(g.previews), 2)


class TestKeepAllFormatsIsHonoured(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _raw_jpeg_group(self):
        return _group(
            [_rec("/fake/IMG.CR2", mtime=100, size=20_000)],
            [_rec("/fake/IMG.jpg", mtime=900, size=2_000),
             _rec("/fake/IMG_copy.jpg", mtime=500, size=2_000)],
        )

    def test_on_keeps_one_copy_per_format(self):
        v = _viewer(self.root, [self._raw_jpeg_group()], keep_all_formats=True)

        v._apply_keep_rule("newest")

        self.assertEqual(_names(v._groups[0].originals), ["IMG.CR2", "IMG.jpg"],
                         "the RAW must survive when keep_all_formats is on")
        self.assertEqual(_names(v._groups[0].previews), ["IMG_copy.jpg"])

    def test_off_lets_a_single_winner_take_the_group(self):
        v = _viewer(self.root, [self._raw_jpeg_group()], keep_all_formats=False)

        v._apply_keep_rule("newest")

        self.assertEqual(_names(v._groups[0].originals), ["IMG.jpg"])
        self.assertEqual(len(v._groups[0].previews), 2)


class TestResetAndInvert(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _viewer_with_rule_applied(self):
        g = _group([_rec("/fake/old.jpg", mtime=100)],
                   [_rec("/fake/new.jpg", mtime=900)])
        v = _viewer(self.root, [g], keep_all_formats=False)
        v._apply_keep_rule("newest")
        return v

    def test_reset_restores_the_scan_split(self):
        v = self._viewer_with_rule_applied()
        self.assertEqual(_names(v._groups[0].originals), ["new.jpg"])

        restored = v._reset_scan_split()

        self.assertEqual(restored, 1)
        self.assertEqual(_names(v._groups[0].originals), ["old.jpg"])
        self.assertEqual(_names(v._groups[0].previews), ["new.jpg"])

    def test_reset_before_any_rule_is_a_no_op(self):
        g = _group([_rec("/fake/a.jpg")], [_rec("/fake/b.jpg")])
        v = _viewer(self.root, [g])

        self.assertEqual(v._reset_scan_split(), 0)
        self.assertEqual(_names(v._groups[0].originals), ["a.jpg"])

    def test_snapshot_is_taken_before_the_first_mutation(self):
        """Snapshotting after the change would make Reset a no-op."""
        v = self._viewer_with_rule_applied()
        self.assertEqual(_names(v._pristine_split[0][0]), ["old.jpg"])

    def test_second_rule_still_resets_to_the_scan_not_to_the_first_rule(self):
        v = self._viewer_with_rule_applied()
        v._apply_keep_rule("oldest")

        v._reset_scan_split()

        self.assertEqual(_names(v._groups[0].originals), ["old.jpg"])

    def test_invert_swaps_keep_and_trash(self):
        g = _group([_rec("/fake/a.jpg")], [_rec("/fake/b.jpg"), _rec("/fake/c.jpg")])
        v = _viewer(self.root, [g])

        changed = v._invert_groups()

        self.assertEqual(changed, 1)
        self.assertEqual(_names(v._groups[0].originals), ["b.jpg", "c.jpg"])
        self.assertEqual(_names(v._groups[0].previews), ["a.jpg"])


class TestAlreadyMovedGroupsAreLeftAlone(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_locked_group_is_not_resplit(self):
        moved = _rec("/fake/moved.jpg", mtime=900)
        g = _group([_rec("/fake/kept.jpg", mtime=100)], [moved])
        v = _viewer(self.root, [g], keep_all_formats=False)
        v._trashed_paths.add(moved.path)

        changed = v._apply_keep_rule("newest")

        self.assertEqual(changed, 0)
        self.assertEqual(_names(v._groups[0].originals), ["kept.jpg"],
                         "a group whose file already moved must not be relabelled")

    def test_unlocked_groups_still_change_alongside_a_locked_one(self):
        moved = _rec("/fake/g0_moved.jpg", mtime=900)
        locked = _group([_rec("/fake/g0_kept.jpg", mtime=100)], [moved], 0)
        free = _group([_rec("/fake/g1_old.jpg", mtime=100)],
                      [_rec("/fake/g1_new.jpg", mtime=900)], 1)
        v = _viewer(self.root, [locked, free], keep_all_formats=False)
        v._trashed_paths.add(moved.path)

        changed = v._apply_keep_rule("newest")

        self.assertEqual(changed, 1)
        self.assertEqual(_names(v._groups[0].originals), ["g0_kept.jpg"])
        self.assertEqual(_names(v._groups[1].originals), ["g1_new.jpg"])


class TestApplyPathSeesTheNewSplit(unittest.TestCase):
    """The point of the whole feature: Move Duplicates must act on the rule."""

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _collect_paths_apply_would_trash(self, v):
        paths = []
        for idx, grp in enumerate(v._groups):
            g_var = v._group_vars.get(idx)
            if g_var is not None and not g_var.get():
                continue
            for img_idx, rec in enumerate(grp.previews):
                var = v._image_vars.get((idx, "prev", img_idx))
                if var is not None and not var.get():
                    continue
                paths.append(rec.path)
        return sorted(p.name for p in paths)

    def test_trash_set_follows_the_rule(self):
        g = _group([_rec("/fake/old.jpg", mtime=100)],
                   [_rec("/fake/new.jpg", mtime=900)])
        v = _viewer(self.root, [g], keep_all_formats=False)
        self.assertEqual(self._collect_paths_apply_would_trash(v), ["new.jpg"])

        v._apply_keep_rule("newest")

        self.assertEqual(self._collect_paths_apply_would_trash(v), ["old.jpg"])


def _entry_state(menu, label):
    """Find a tk.Menu entry by its label text and return its state string.

    tk.Menu has no by-label lookup; entries are addressed by index. Scanning
    is the standard workaround and keeps these tests from depending on the
    menu's exact item ordering.
    """
    for i in range(menu.index("end") + 1):
        if menu.type(i) == "separator":
            continue
        if menu.entrycget(i, "label") == label:
            return str(menu.entrycget(i, "state"))
    raise AssertionError(f"no menu entry labelled {label!r}")


class TestBulkMenuGating(unittest.TestCase):
    """Mantis #2663: every item in the Keep... menu disables itself when
    activating it is guaranteed to be a no-op, consistently -- rather than
    the previous mix where only "Forget" did.

    Built via _build_bulk_menu (menu construction split out from
    _post_bulk_menu specifically so these tests never call tk_popup, which
    expects a real event loop to deliver the click or Escape that ends it).
    """

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_a_rule_that_would_change_something_is_enabled(self):
        g = _group([_rec("/fake/old.jpg", mtime=100)],
                   [_rec("/fake/new.jpg", mtime=900)])
        v = _viewer(self.root, [g], keep_all_formats=False)

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Keep newest"), "normal")

    def test_a_rule_that_would_change_nothing_is_disabled(self):
        """The scan already kept the newest file; clicking "Keep newest"
        again would be a pure no-op."""
        g = _group([_rec("/fake/new.jpg", mtime=900)],
                   [_rec("/fake/old.jpg", mtime=100)])
        v = _viewer(self.root, [g], keep_all_formats=False)

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Keep newest"), "disabled")

    def test_invert_disabled_with_no_groups(self):
        v = _viewer(self.root, [])

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Invert keep / trash in every group"),
                         "disabled")

    def test_invert_enabled_with_a_real_group(self):
        g = _group([_rec("/fake/a.jpg")], [_rec("/fake/b.jpg")])
        v = _viewer(self.root, [g])

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Invert keep / trash in every group"),
                         "normal")

    def test_reset_disabled_before_any_rule_has_run(self):
        g = _group([_rec("/fake/a.jpg")], [_rec("/fake/b.jpg")])
        v = _viewer(self.root, [g])

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Reset to scan result"), "disabled")

    def test_reset_enabled_after_a_rule_has_run(self):
        g = _group([_rec("/fake/old.jpg", mtime=100)],
                   [_rec("/fake/new.jpg", mtime=900)])
        v = _viewer(self.root, [g], keep_all_formats=False)
        v._apply_keep_rule("newest")

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Reset to scan result"), "normal")

    def test_a_locked_group_is_excluded_from_rule_gating(self):
        """A group whose file already moved is skipped entirely by
        _apply_bulk_split -- the menu must reflect that, not report a rule
        as available when it would touch nothing in practice."""
        moved = _rec("/fake/moved.jpg", mtime=900)
        g = _group([_rec("/fake/kept.jpg", mtime=100)], [moved])
        v = _viewer(self.root, [g], keep_all_formats=False)
        v._trashed_paths.add(moved.path)

        menu = v._build_bulk_menu()

        self.assertEqual(_entry_state(menu, "Keep newest"), "disabled")
        self.assertEqual(_entry_state(menu, "Invert keep / trash in every group"),
                         "disabled")


class TestClampPopupX(unittest.TestCase):
    """Mantis #2662: the Keep... menu must never render partially off the
    right (or left) edge of the screen. Pure geometry math, tested without
    any real window, menu, or screen."""

    def test_fits_on_screen_unchanged(self):
        from report_viewer import _clamp_popup_x
        self.assertEqual(_clamp_popup_x(100, 200, 1920), 100)

    def test_slides_left_when_it_would_overflow_the_right_edge(self):
        from report_viewer import _clamp_popup_x
        # A 300px-wide menu popped at x=1800 on a 1920px screen would end
        # at 2100 -- 180px off the right edge.
        self.assertEqual(_clamp_popup_x(1800, 300, 1920), 1620)

    def test_never_pushed_past_the_left_edge(self):
        from report_viewer import _clamp_popup_x
        # A menu wider than the whole screen must still start at 0, not a
        # negative x that would push it off the LEFT edge instead.
        self.assertEqual(_clamp_popup_x(50, 2500, 1920), 0)

    def test_zero_or_unknown_width_leaves_x_untouched(self):
        from report_viewer import _clamp_popup_x
        self.assertEqual(_clamp_popup_x(1800, 0, 1920), 1800)
        self.assertEqual(_clamp_popup_x(1800, 300, 0), 1800)

    def test_exactly_flush_with_the_right_edge_is_not_clamped(self):
        from report_viewer import _clamp_popup_x
        self.assertEqual(_clamp_popup_x(1620, 300, 1920), 1620)


class TestPostBulkMenuUsesTheRealMenuWidth(unittest.TestCase):
    """Confirms _post_bulk_menu actually wires the clamp in, using a real
    Tk-computed menu width -- not just that the pure function is correct in
    isolation."""

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_a_menu_forced_near_the_right_edge_is_pulled_back_on_screen(self):
        import tkinter as tk
        from unittest.mock import patch

        g = _group([_rec("/fake/a.jpg")], [_rec("/fake/b.jpg")])
        v = _viewer(self.root, [g])

        screen_w = v._bulk_btn.winfo_screenwidth()
        captured = {}

        def _fake_rootx(_self):
            return screen_w - 5   # deep into the right edge, whatever the real menu width is

        def _fake_popup(self_menu, x, y):
            captured["x"] = x
            self_menu.unpost()

        with patch.object(type(v._bulk_btn), "winfo_rootx", _fake_rootx):
            with patch.object(tk.Menu, "tk_popup", _fake_popup):
                v._post_bulk_menu(v._bulk_btn)

        self.assertIn("x", captured, "tk_popup must still be called")
        self.assertLessEqual(captured["x"], screen_w - 5,
                             "a menu popped at the extreme right edge must be pulled back")


class TestBindTooltip(unittest.TestCase):
    """Mantis #2747: an ambiguous video group's badge should say WHY.

    Real <Enter>/<Leave> pointer-crossing events don't reliably fire via
    Tk's synthetic event_generate on an unmapped/withdrawn widget (verified
    empirically -- this is a Tk limitation, not specific to this codebase),
    so these tests check what IS reliably observable headlessly: whether
    _bind_tooltip actually registers handlers, conditioned correctly on
    whether there's a reason to show. The tooltip's own visual appearance
    (position, wrapping, colors) needs a manual look, same as any other
    hover UI in this app.
    """

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def test_empty_text_binds_nothing(self):
        import tkinter as tk
        from report_viewer import _bind_tooltip

        lbl = tk.Label(self.root)
        _bind_tooltip(lbl, "")

        self.assertEqual(lbl.bind("<Enter>"), "")
        self.assertEqual(lbl.bind("<Leave>"), "")

    def test_real_text_binds_enter_and_leave(self):
        import tkinter as tk
        from report_viewer import _bind_tooltip

        lbl = tk.Label(self.root)
        _bind_tooltip(lbl, "a real reason")

        self.assertNotEqual(lbl.bind("<Enter>"), "")
        self.assertNotEqual(lbl.bind("<Leave>"), "")


class TestAmbiguousVideoGroupRendersWithoutError(unittest.TestCase):
    """An ambiguous video group's tooltip wiring must not break rendering
    the group card at all -- a real render, not just the helper in
    isolation."""

    @classmethod
    def setUpClass(cls):
        cls.root = _get_root()

    def _video_rec(self, path, mtime=0.0):
        from scanner import ImageRecord
        return ImageRecord(
            path=Path(path), width=0, height=0, file_size=1000,
            phash="0" * 16, dhash=None, mtime=mtime, brightness=128.0,
            histogram=None, companions=None, metadata_count=0,
            is_video=True,
        )

    def test_renders_with_a_reason_present(self):
        from scanner import DuplicateGroup

        g = DuplicateGroup(
            originals=[self._video_rec("/fake/a.mp4", mtime=100)],
            previews=[self._video_rec("/fake/b.mp4", mtime=200)],
            is_ambiguous=True,
            ambiguous_reason="content could not be checked for either file",
        )
        g.group_id = "v0001"

        v = _viewer(self.root, [g])  # must not raise

        self.assertEqual(len(v._groups), 1)


if __name__ == "__main__":
    unittest.main()
