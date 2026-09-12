"""Tests for video duplicate detection (issue #300).

Covers the Compare Conditions feature: format match + size match, and the
ambiguous-vs-confirmed classification within a same-size bucket.  Uses
synthetic ``ImageRecord`` instances so no real video files / ffmpeg are
needed -- see tests/test_video_content_matching.py for the multi-frame
content-confirmation logic in more depth, and
tests/test_real_video_duplicates.py for real-ffmpeg fixtures.
"""
from __future__ import annotations

from pathlib import Path

import imagehash
import numpy as np

from config import Settings, DEFAULTS
from scanner import ImageRecord, find_video_duplicates


def _zero_hash() -> imagehash.ImageHash:
    return imagehash.ImageHash(np.zeros((8, 8), dtype=bool))


def _video_rec(path: str, size: int, mtime: float = 0.0) -> ImageRecord:
    return ImageRecord(
        path=Path(path),
        width=0,
        height=0,
        file_size=size,
        phash=_zero_hash(),
        dhash=_zero_hash(),
        mtime=mtime,
        brightness=128.0,
        histogram=[],
        is_video=True,
    )


def test_default_settings_enable_video_detection():
    """Issue #300: out of the box, videos must NOT be silently skipped."""
    s = Settings()
    assert s.include_videos is True
    assert s.video_match_format is True
    assert s.video_match_size is True


def test_same_size_same_format_grouped():
    """Two videos with same size + same extension are flagged as duplicates."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1
    assert len(groups[0].originals) + len(groups[0].previews) == 2


def test_same_size_different_format_not_grouped_when_format_required():
    """When format-match is ON, .mp4 and .mov of identical bytes do NOT group."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mov", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert groups == []


def test_same_size_different_format_grouped_when_format_off():
    """When format-match is OFF, identical-byte videos group across containers."""
    s = Settings(video_match_format=False, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mov", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1


def test_same_format_different_size_not_grouped():
    """Same extension but different bytes never group when size-match is required."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 2048),
    ]
    groups = find_video_duplicates(recs, s)
    assert groups == []


def test_format_only_matches_grouping():
    """When only format-match is enabled, all same-extension videos group together."""
    s = Settings(video_match_format=True, video_match_size=False,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 9999),
        _video_rec("c.mov", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    # Two .mp4 records bucket together; the lone .mov drops.
    assert len(groups) == 1
    members = groups[0].originals + groups[0].previews
    assert {m.path.suffix.lower() for m in members} == {".mp4"}
    assert len(members) == 2


def test_neither_condition_returns_empty():
    """Belt-and-braces: with both flags OFF the function refuses to group."""
    s = Settings(video_match_format=False, video_match_size=False,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert groups == []


def test_extension_match_is_case_insensitive():
    """`.MP4` and `.mp4` must be treated as the same format."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.MP4", 4096),
        _video_rec("b.mp4", 4096),
    ]
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1


# ── ambiguous flag for size-only matches ─────────────────────────────────────

def test_size_only_group_marked_ambiguous_when_no_thumbs():
    """Groups formed on size alone (no thumbnails) must be is_ambiguous=True."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=True)
    # Both have zero hash (extraction failed / not attempted)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1
    assert groups[0].is_ambiguous is True


def test_size_only_group_marked_ambiguous_when_thumb_disabled():
    """With video_use_thumb=False, every group must be is_ambiguous=True."""
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 1024),
    ]
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1
    assert groups[0].is_ambiguous is True


def _nonzero_hash_video() -> imagehash.ImageHash:
    arr = np.zeros((8, 8), dtype=bool)
    arr[0, 0] = True
    return imagehash.ImageHash(arr)


def test_visually_confirmed_group_not_ambiguous():
    """A same-size pair confirmed via the multi-frame content signal must NOT
    be ambiguous.

    Grouping decisions no longer read .phash at all (see
    scanner.find_video_duplicates' docstring for why the single fixed-frame
    check was removed) -- confirmation goes through the
    _video_duration / _video_frame_hashes attributes collect_videos attaches.
    video_use_thumb only controls a cosmetic display thumbnail now and has no
    bearing on this.
    """
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    h = str(_nonzero_hash_video())
    recs = [
        _video_rec("a.mp4", 1024),
        _video_rec("b.mp4", 1024),
    ]
    recs[0]._video_duration = recs[1]._video_duration = 10.0
    recs[0]._video_frame_hashes = recs[1]._video_frame_hashes = [h] * 5
    groups = find_video_duplicates(recs, s)
    assert len(groups) == 1
    assert groups[0].is_ambiguous is False


def test_one_confirmed_one_unconfirmed_does_not_group():
    """If one video in a same-size bucket has usable content data and the
    other does not, they must NOT be merged into one group at all.

    This replaces the old expectation that such a pair still gets grouped
    (marked ambiguous) purely on extraction failure: that was the exact
    transitivity bug that let one broken file drag unrelated same-size files
    into one "duplicate" group.  With no positive evidence connecting them,
    the correct result is no group -- see
    tests/test_video_content_matching.py's
    test_one_confirmed_one_failed_never_bridges for the case with a real
    content mismatch made explicit.
    """
    s = Settings(video_match_format=True, video_match_size=True,
                 video_use_thumb=False)
    h = str(_nonzero_hash_video())
    confirmed = _video_rec("a.mp4", 1024)
    confirmed._video_duration = 10.0
    confirmed._video_frame_hashes = [h] * 5
    failed = _video_rec("b.mp4", 1024)  # no _video_duration / _video_frame_hashes set

    groups = find_video_duplicates([confirmed, failed], s)
    assert groups == []
