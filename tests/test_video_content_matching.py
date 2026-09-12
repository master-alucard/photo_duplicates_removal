"""
tests/test_video_content_matching.py -- Tests for the multi-frame content
check used to confirm same-size video duplicates.

All tests use synthetic data; no real video files or ffmpeg calls are needed
here (see tests/test_real_video_duplicates.py for the real-ffmpeg fixtures
that exercise the extraction path itself).

Covers:
  - _video_content_match() predicate in isolation
  - find_video_duplicates() confirming same-(extension,size) pairs via content
  - False-positive guards (duration gate, frame mismatch)
  - The deliberate scope limit: different-size videos are never compared,
    even when their content would otherwise match (see scanner.py's
    find_video_duplicates docstring for why the old size-agnostic pass that
    used to do this was removed)
"""
from __future__ import annotations

from pathlib import Path

import imagehash
import numpy as np

from config import Settings
from scanner import (
    ImageRecord,
    find_video_duplicates,
    _video_content_match,
    _CONTENT_FRAME_HAMMING_THR,
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _zero_hash() -> imagehash.ImageHash:
    return imagehash.ImageHash(np.zeros((8, 8), dtype=bool))


def _nonzero_hash(seed: int = 1) -> imagehash.ImageHash:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 2, (8, 8), dtype=bool)
    return imagehash.ImageHash(arr)


def _phash_str(seed: int) -> str:
    return str(_nonzero_hash(seed))


def _video_rec(
    path: str,
    size: int,
    mtime: float = 0.0,
    duration: "float | None" = None,
    frame_hashes: "list[str] | None" = None,
) -> ImageRecord:
    rec = ImageRecord(
        path=Path(path), width=0, height=0, file_size=size,
        phash=_zero_hash(), dhash=_zero_hash(), mtime=mtime,
        brightness=128.0, histogram=[], is_video=True,
    )
    rec._video_duration = duration           # type: ignore[attr-defined]
    rec._video_frame_hashes = frame_hashes or []  # type: ignore[attr-defined]
    return rec


def _matching_frames(seed: int = 42) -> "list[str]":
    """5 identical hashes -- simulates same-content pair."""
    h = _phash_str(seed)
    return [h] * 5


def _different_frames(base_seed: int = 42) -> "list[str]":
    """5 hashes with high pairwise distances -- different content."""
    return [_phash_str(base_seed + i * 100) for i in range(5)]


def _s(**kw) -> Settings:
    """Default settings: same-size, same-format bucketing (the only mode
    find_video_duplicates supports now), no cosmetic thumbnail extraction."""
    d = dict(video_match_format=True, video_match_size=True,
             video_use_thumb=False)
    d.update(kw)
    return Settings(**d)


# ── _video_content_match unit tests ──────────────────────────────────────────
# These test the predicate directly; it is unchanged in isolation, only its
# role changed (confirmation within an already-size-matched bucket, instead
# of discovering matches across an entire library from scratch) -- see the
# _CONTENT_MATCH_RATIO module constant's comment in scanner.py.

def test_vcm_identical_same_duration():
    h = _matching_frames()
    assert _video_content_match(h, h, 10.0, 10.0) is True


def test_vcm_duration_too_large():
    """13 s vs 12 s = 8.3% > 5% limit -- must not match."""
    h = _matching_frames()
    assert _video_content_match(h, h, 13.0, 12.0) is False


def test_vcm_duration_within_threshold():
    """10.0 s vs 10.4 s = 4% < 5% -- should match."""
    h = _matching_frames()
    assert _video_content_match(h, h, 10.0, 10.4) is True


def test_vcm_none_duration():
    h = _matching_frames()
    assert _video_content_match(h, h, None, 10.0) is False
    assert _video_content_match(h, h, 10.0, None) is False


def test_vcm_empty_hashes():
    assert _video_content_match([], [], 10.0, 10.0) is False
    assert _video_content_match(_matching_frames(), [], 10.0, 10.0) is False


def test_vcm_different_content_no_match():
    """Two different-content videos with matching duration must not group."""
    ha = _different_frames(1)
    hb = _different_frames(200)
    assert _video_content_match(ha, hb, 12.0, 12.0) is False


def test_vcm_mostly_matching_frames():
    """4/5 matching frames (80%) meets the current 0.8 ratio exactly."""
    base = _matching_frames(seed=7)
    modified = list(base)
    modified[-1] = _phash_str(999)
    dist = imagehash.hex_to_hash(base[-1]) - imagehash.hex_to_hash(modified[-1])
    if dist > _CONTENT_FRAME_HAMMING_THR:
        # Only assert if the replacement hash is genuinely far enough
        assert _video_content_match(base, modified, 10.0, 10.0) is True


def test_vcm_three_of_five_no_longer_matches():
    """3/5 (60%) used to satisfy the old ratio; it must NOT satisfy the
    current 0.8 bar, which was raised specifically because this predicate now
    only has to confirm a match inside an already-size-matched bucket rather
    than discover one from scratch across an entire library -- a borderline
    60% inside a size-matched bucket is more likely two unrelated same-size
    files sharing a couple of generic frames than genuine signal loss."""
    base = _matching_frames(seed=23)
    modified = list(base)
    modified[-1] = _phash_str(1001)
    modified[-2] = _phash_str(1002)
    d1 = imagehash.hex_to_hash(base[-1]) - imagehash.hex_to_hash(modified[-1])
    d2 = imagehash.hex_to_hash(base[-2]) - imagehash.hex_to_hash(modified[-2])
    if d1 > _CONTENT_FRAME_HAMMING_THR and d2 > _CONTENT_FRAME_HAMMING_THR:
        assert _video_content_match(base, modified, 10.0, 10.0) is False


def test_vcm_single_shared_intro_frame_no_match():
    """Videos sharing only position-0 frame (1/5 = 20%) must not match."""
    shared = _phash_str(42)
    ha = [shared] + [_phash_str(i) for i in range(1, 5)]
    hb = [shared] + [_phash_str(i + 100) for i in range(1, 5)]
    all_diff = all(
        imagehash.hex_to_hash(ha[i]) - imagehash.hex_to_hash(hb[i]) > _CONTENT_FRAME_HAMMING_THR
        for i in range(1, 5)
    )
    if all_diff:
        assert _video_content_match(ha, hb, 10.0, 10.0) is False


# ── find_video_duplicates: content confirmation within a same-size bucket ───

def test_content_confirms_same_size_pair():
    """Same size, same format, matching content -> grouped and not ambiguous."""
    h = _matching_frames(seed=3)
    recs = [
        _video_rec("a.mp4", 1024, duration=10.0, frame_hashes=h),
        _video_rec("b.mp4", 1024, duration=10.0, frame_hashes=h),
    ]
    groups = find_video_duplicates(recs, _s())
    assert len(groups) == 1
    assert len(groups[0].originals + groups[0].previews) == 2
    assert groups[0].is_ambiguous is False


def test_different_size_never_compared_even_with_matching_content():
    """The deliberate scope limit: content that would match is irrelevant
    once the sizes differ.  This is the behaviour the old size-agnostic pass
    provided and the redesign intentionally removed -- see the user-facing
    rationale in find_video_duplicates' docstring."""
    h = _matching_frames(seed=3)
    recs = [
        _video_rec("a.mp4", 1024, duration=10.0, frame_hashes=h),
        _video_rec("b.mp4", 2048, duration=10.0, frame_hashes=h),  # different size
    ]
    assert find_video_duplicates(recs, _s()) == []


def test_unrelated_same_size_videos_no_group():
    """Two same-size videos with genuinely different content must not group."""
    recs = [
        _video_rec("a.mp4", 1000, duration=12.0, frame_hashes=_different_frames(1)),
        _video_rec("b.mp4", 1000, duration=12.0, frame_hashes=_different_frames(200)),
    ]
    assert find_video_duplicates(recs, _s()) == []


def test_duration_gate_prevents_false_positive_within_a_bucket():
    """Same size and identical frame hashes, but durations 8.3% apart --
    must not group even though every sampled frame matches (e.g. a short
    loop repeated to pad two clips to the same byte size)."""
    h = _matching_frames(seed=9)
    recs = [
        _video_rec("a.mp4", 1000, duration=13.0, frame_hashes=h),
        _video_rec("b.mp4", 1000, duration=12.0, frame_hashes=h),
    ]
    assert find_video_duplicates(recs, _s()) == []


def test_format_restriction_applies_to_content_confirmation_too():
    """Same size, matching content, but video_match_format=True and
    different extensions -- must not group; format and size are independent
    gates applied together, not just size."""
    h = _matching_frames(seed=13)
    recs = [
        _video_rec("a.mp4", 1000, duration=10.0, frame_hashes=h),
        _video_rec("b.mov", 1000, duration=10.0, frame_hashes=h),
    ]
    assert find_video_duplicates(recs, _s(video_match_format=True)) == []


def test_format_off_still_requires_matching_size():
    """With video_match_format=False, different containers of the same size
    and content DO group (format is no longer required), but this never
    reaches across different sizes -- video_match_size is a separate, still
    -enforced gate."""
    h = _matching_frames(seed=15)
    recs = [
        _video_rec("a.mp4", 1000, duration=10.0, frame_hashes=h),
        _video_rec("b.mov", 1000, duration=10.0, frame_hashes=h),
    ]
    groups = find_video_duplicates(recs, _s(video_match_format=False))
    assert len(groups) == 1
    assert groups[0].is_ambiguous is False


def test_three_videos_two_dups_one_unrelated():
    """Only the same-size duplicate pair groups; a third, differently-sized
    unrelated video is not swept in (it is not even in the same bucket)."""
    dup = _matching_frames(seed=19)
    other = _different_frames(500)
    recs = [
        _video_rec("a.mp4", 1000, duration=10.0, frame_hashes=dup),
        _video_rec("b.mp4", 1000, duration=10.0, frame_hashes=dup),
        _video_rec("c.mp4", 3000, duration=10.0, frame_hashes=other),
    ]
    groups = find_video_duplicates(recs, _s())
    assert len(groups) == 1
    names = {m.path.name for m in groups[0].originals + groups[0].previews}
    assert names == {"a.mp4", "b.mp4"}


def test_oldest_mtime_is_original():
    """The record with the smallest mtime is the original in a content-
    confirmed group."""
    h = _matching_frames(seed=21)
    recs = [
        _video_rec("newer.mp4", 1000, mtime=100.0, duration=10.0, frame_hashes=h),
        _video_rec("older.mp4", 1000, mtime=50.0,  duration=10.0, frame_hashes=h),
    ]
    groups = find_video_duplicates(recs, _s())
    assert len(groups) == 1
    assert groups[0].originals[0].path.name == "older.mp4"


def test_missing_content_fields_no_crash():
    """Records without _video_duration / _video_frame_hashes attrs (as if
    collect_videos never attached them) must not crash, and are treated as
    extraction failures -- grouped only via the same-size+format ambiguous
    fallback, never silently confirmed."""
    recs = [
        ImageRecord(path=Path("a.mp4"), width=0, height=0, file_size=1000,
                    phash=_zero_hash(), dhash=_zero_hash(), mtime=0.0,
                    brightness=128.0, histogram=[], is_video=True),
        ImageRecord(path=Path("b.mp4"), width=0, height=0, file_size=1000,
                    phash=_zero_hash(), dhash=_zero_hash(), mtime=0.0,
                    brightness=128.0, histogram=[], is_video=True),
    ]
    groups = find_video_duplicates(recs, _s())
    assert isinstance(groups, list)
    assert len(groups) == 1
    assert groups[0].is_ambiguous is True


def test_very_short_same_size_videos_are_ambiguous_not_confirmed():
    """Videos with duration < 0.5 s have empty frame_hashes (too little
    material to fingerprint) -- with the same size, this must not crash and
    must not be silently confirmed; it falls to the same-size ambiguous
    fallback like any other pair with no usable content signal."""
    recs = [
        _video_rec("short1.mp4", 500, duration=0.3, frame_hashes=[]),
        _video_rec("short2.mp4", 500, duration=0.3, frame_hashes=[]),
    ]
    groups = find_video_duplicates(recs, _s())
    assert len(groups) == 1
    assert groups[0].is_ambiguous is True


def test_one_confirmed_one_failed_never_bridges():
    """The core transitivity fix: a same-size file whose content could not
    be confirmed must not force-union with a file whose content is known and
    simply does not match anyone.  Neither side has positive evidence
    connecting them, so no group forms at all (not even an ambiguous one) --
    unlike the old behaviour, which merged them regardless."""
    valid = _video_rec("valid.mp4", 1000, duration=10.0,
                       frame_hashes=_matching_frames(seed=30))
    failed = _video_rec("failed.mp4", 1000, duration=None, frame_hashes=[])
    assert find_video_duplicates([valid, failed], _s()) == []


def test_failed_extraction_pair_bridging_a_confirmed_pair_stays_separate():
    """Three same-size files: two confirmed duplicates of each other, and a
    third whose extraction failed.  The failed file must not pull the
    confirmed pair into an ambiguous group, and must not form its own group
    either (a single failed-extraction file has nothing to be ambiguous
    WITH)."""
    h = _matching_frames(seed=31)
    a = _video_rec("a.mp4", 1000, duration=10.0, frame_hashes=h)
    b = _video_rec("b.mp4", 1000, duration=10.0, frame_hashes=h)
    failed = _video_rec("failed.mp4", 1000, duration=None, frame_hashes=[])

    groups = find_video_duplicates([a, b, failed], _s())

    assert len(groups) == 1
    names = {m.path.name for m in groups[0].originals + groups[0].previews}
    assert names == {"a.mp4", "b.mp4"}
    assert groups[0].is_ambiguous is False


def test_content_confirms_across_different_sizes_when_size_match_is_off():
    """video_match_size=False is a still-supported, still-visible setting --
    distinct from the removed video_match_content pass. With it off, the
    bucket key drops size entirely, so two same-format videos of DIFFERENT
    sizes land in one bucket and can be confirmed via content, same as any
    other same-bucket pair."""
    h = _matching_frames(seed=33)
    recs = [
        _video_rec("a.mp4", 1000, duration=10.0, frame_hashes=h),
        _video_rec("b.mp4", 2000, duration=10.0, frame_hashes=h),
    ]
    groups = find_video_duplicates(recs, _s(video_match_size=False))
    assert len(groups) == 1
    assert groups[0].is_ambiguous is False
