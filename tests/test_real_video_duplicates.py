"""
tests/test_real_video_duplicates.py -- video duplicate detection against
REAL ffmpeg-decoded video files, not synthetic ImageRecord/hash mocks.

Why this file exists
---------------------
Both tests/test_video_duplicates.py and tests/test_video_content_matching.py
construct fake ImageRecord/hash values directly and never call
scanner.collect_videos or exercise ffmpeg at all (see their own header
docstrings). That is exactly why a real false-positive bug -- the app
grouping genuinely unrelated videos as duplicates -- went undetected despite
~70 passing synthetic tests: none of them ever decoded a real frame.

Every test here builds actual, short video files with ffmpeg (via the
imageio-ffmpeg dependency this project already vendors, resolved through
scanner._ffmpeg_exe()) and runs them through the real collect_videos ->
find_video_duplicates pipeline. Generation uses ffmpeg's lavfi virtual
sources (testsrc, smptebars, a black color field) plus the concat filter, so
every fixture is deterministic, needs no external asset, and takes well
under a second to build. Nothing here touches the large calibration corpora
this repo gates behind @pytest.mark.slow and E:\\MEDIA\\test\\.

Root causes this file directly reproduces (see scanner.py's
find_video_duplicates and _extract_video_multi_frame_hashes docstrings for
the full history):
  1. The old single fixed-1.0s-offset thumbnail frame produced a pHash
     distance of 0 between two videos that shared an identical intro and
     then diverged completely -- confidently "identical" on that one frame
     despite having nothing else in common. Reproduced directly in
     TestSharedIntroDivergingContent.
  2. A same-size bucket with one extraction-failure member used to merge
     transitively with every other member regardless of whether they
     matched each other. Reproduced in TestTransitivityFix.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import scanner
from config import Settings
from scanner import collect_videos, find_video_duplicates


# ── fixture builders ─────────────────────────────────────────────────────────

def _ffmpeg_run(args: "list[str]") -> None:
    proc = subprocess.run(
        [scanner._ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args],
        capture_output=True, timeout=30,
    )
    assert proc.returncode == 0, (
        f"ffmpeg failed: {proc.stderr.decode('utf-8', errors='replace')}"
    )


def _lavfi_spec(source: str, size: str, rate: int, duration: float) -> str:
    """Build an ffmpeg lavfi source spec.

    A bare filter name ("testsrc") needs its first option joined with "=":
    "testsrc=size=...:rate=...".  A source that already carries its own
    option ("color=c=black") needs every further option joined with ":"
    instead: "color=c=black:size=...:rate=...".  Whether "=" already
    appears in *source* tells them apart.
    """
    tail = f"size={size}:rate={rate}:duration={duration}"
    return f"{source}:{tail}" if "=" in source else f"{source}={tail}"


def _make_clip(path: Path, source: str, duration: float,
              size: str = "320x240", rate: int = 10) -> Path:
    """A single-source lavfi clip (testsrc, smptebars, color=c=..., etc.)."""
    _ffmpeg_run([
        "-f", "lavfi", "-i", _lavfi_spec(source, size, rate, duration),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path), "-y",
    ])
    return path


def _make_concat_clip(path: Path, segments: "list[tuple[str, float]]",
                      size: str = "320x240", rate: int = 10) -> Path:
    """A clip built by concatenating several lavfi segments in order, e.g.
    [("color=c=black", 1.5), ("testsrc", 4.5)] for a shared-intro-then-
    diverging-content fixture."""
    args: "list[str]" = []
    for source, dur in segments:
        args += ["-f", "lavfi", "-i", _lavfi_spec(source, size, rate, dur)]
    n = len(segments)
    filt = "".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[outv]"
    _ffmpeg_run([*args, "-filter_complex", filt, "-map", "[outv]",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path), "-y"])
    return path


def _pad_to_size(path: Path, target_size: int) -> None:
    """Append null bytes so *path* reaches exactly *target_size*.

    Used to force two different-content encodes to the same byte count
    without relying on encoder luck -- the padding lands after the valid
    moov/mdat boxes ffmpeg already wrote, so frame extraction (-ss seeks
    into the readable stream) is unaffected.
    """
    current = path.stat().st_size
    pad = target_size - current
    assert pad >= 0, f"{path} ({current} bytes) is already larger than target {target_size}"
    if pad:
        with open(path, "ab") as fh:
            fh.write(b"\x00" * pad)


def _settings(**overrides) -> Settings:
    s = Settings()
    s.include_videos = True
    s.recursive = False
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _scan(folder: Path, **settings_overrides):
    s = _settings(**settings_overrides)
    records = collect_videos(folder, set(), s)
    groups = find_video_duplicates(records, s)
    return records, groups


def _names(records) -> "set[str]":
    return {r.path.name for r in records}


# ── 1. byte-identical duplicate ──────────────────────────────────────────────

def test_byte_identical_copy_is_grouped_and_confirmed(tmp_path):
    orig = _make_clip(tmp_path / "orig.mp4", "testsrc", duration=2.0)
    shutil.copy2(orig, tmp_path / "copy.mp4")

    records, groups = _scan(tmp_path)

    assert len(records) == 2
    assert len(groups) == 1
    assert _names(groups[0].originals + groups[0].previews) == {"orig.mp4", "copy.mp4"}
    assert groups[0].is_ambiguous is False


# ── 2. same size, unrelated content (the false-positive core case) ──────────

class TestSameSizeUnrelatedContent:
    """Two videos forced to the exact same byte count via padding, but with
    genuinely different content throughout their full duration -- no shared
    material of any kind.  This is the single most important case for
    "same size" grouping: it must never be confirmed."""

    def test_not_grouped(self, tmp_path):
        a = _make_clip(tmp_path / "a.mp4", "testsrc", duration=2.0)
        b = _make_clip(tmp_path / "b.mp4", "smptebars", duration=2.0)
        target = max(a.stat().st_size, b.stat().st_size)
        _pad_to_size(a, target)
        _pad_to_size(b, target)
        assert a.stat().st_size == b.stat().st_size

        records, groups = _scan(tmp_path)

        assert len(records) == 2
        assert groups == []


# ── 3. shared intro, diverging content -- the exact bug reproduced ──────────

class TestSharedIntroDivergingContent:
    """Two clips share an identical 1.5s black intro, then diverge into
    completely different content for the remaining 4.5s, forced to the same
    byte count.  The old single-frame check (fixed 1.0s offset) landed
    squarely inside the shared intro and measured these as identical; the
    multi-frame check must sample enough of the diverging body to reject
    them."""

    def test_not_grouped(self, tmp_path):
        a = _make_concat_clip(tmp_path / "a.mp4",
                              [("color=c=black", 1.5), ("testsrc", 4.5)])
        b = _make_concat_clip(tmp_path / "b.mp4",
                              [("color=c=black", 1.5), ("smptebars", 4.5)])
        target = max(a.stat().st_size, b.stat().st_size)
        _pad_to_size(a, target)
        _pad_to_size(b, target)

        records, groups = _scan(tmp_path)

        assert len(records) == 2
        assert groups == [], (
            "a shared intro must not be enough to confirm two otherwise-"
            "unrelated videos as duplicates"
        )


# ── 4. re-encode at a different size: deliberately out of scope now ────────

def test_reencoded_duplicate_at_a_different_size_is_not_grouped(tmp_path):
    """Same content, encoded twice at different quality settings so the
    byte size differs.  This app no longer compares across different sizes
    at all (see find_video_duplicates' docstring) -- a real user's genuine
    re-encode is out of scope by design now, in exchange for eliminating the
    much more damaging false-positive risk that came with matching content
    across an entire library regardless of size."""
    _ffmpeg_run([
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
        str(tmp_path / "high_quality.mp4"), "-y",
    ])
    _ffmpeg_run([
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
        "-c:v", "libx264", "-crf", "35", "-pix_fmt", "yuv420p",
        str(tmp_path / "low_quality.mp4"), "-y",
    ])
    sizes = {p.stat().st_size for p in tmp_path.glob("*.mp4")}
    assert len(sizes) == 2, "the two encodes must land on different sizes for this test to be meaningful"

    records, groups = _scan(tmp_path)

    assert len(records) == 2
    assert groups == []


# ── 5. a broken file beside a genuine matching pair (transitivity fix) ─────

class TestTransitivityFix:
    """A and B are byte-identical copies of a real clip; C is padded to the
    exact same size but contains no valid video data at all (extraction
    fails for it).  C must not drag A/B into an ambiguous group, and must
    not form a group of its own -- there is nothing for it to be ambiguous
    WITH once A and B are already confirmed against each other."""

    def test_confirmed_pair_excludes_the_broken_file(self, tmp_path):
        orig = _make_clip(tmp_path / "A.mp4", "testsrc", duration=2.0)
        shutil.copy2(orig, tmp_path / "B.mp4")
        (tmp_path / "C_broken.mp4").write_bytes(b"\x00" * orig.stat().st_size)

        records, groups = _scan(tmp_path)

        assert len(records) == 3
        assert len(groups) == 1
        assert _names(groups[0].originals + groups[0].previews) == {"A.mp4", "B.mp4"}
        assert groups[0].is_ambiguous is False


# ── 6/7. format gating ───────────────────────────────────────────────────────

class TestFormatGating:
    """Same content, muxed into two different containers, forced to the same
    byte count.  video_match_format defaults True, so these must not group
    by default even though their content is identical -- matching the
    user-facing scope: same type, same size."""

    def _same_content_two_containers(self, tmp_path):
        _ffmpeg_run([
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_path / "clip.mp4"), "-y",
        ])
        _ffmpeg_run([
            "-i", str(tmp_path / "clip.mp4"),
            "-c:v", "copy", str(tmp_path / "clip.mkv"), "-y",
        ])
        mp4 = tmp_path / "clip.mp4"
        mkv = tmp_path / "clip.mkv"
        target = max(mp4.stat().st_size, mkv.stat().st_size)
        _pad_to_size(mp4, target)
        _pad_to_size(mkv, target)
        return mp4, mkv

    def test_default_format_match_keeps_containers_separate(self, tmp_path):
        self._same_content_two_containers(tmp_path)

        records, groups = _scan(tmp_path)  # video_match_format defaults True

        assert len(records) == 2
        assert groups == []

    def test_format_match_off_allows_cross_container_match(self, tmp_path):
        self._same_content_two_containers(tmp_path)

        records, groups = _scan(tmp_path, video_match_format=False)

        assert len(records) == 2
        assert len(groups) == 1
        assert groups[0].is_ambiguous is False


# ── 8. cache correctness across a repeat scan ────────────────────────────────

def test_repeat_scan_uses_the_cache_and_matches_the_first_result(tmp_path):
    from library import Library

    orig = _make_clip(tmp_path / "orig.mp4", "testsrc", duration=2.0)
    shutil.copy2(orig, tmp_path / "copy.mp4")

    lib = Library(tmp_path / "_lib")
    s = _settings()

    first_records = collect_videos(tmp_path, set(), s, library=lib)
    first_groups = find_video_duplicates(first_records, s)

    with pytest.MonkeyPatch.context() as mp:
        calls = []
        mp.setattr(scanner, "_extract_video_multi_frame_hashes",
                  lambda *a, **kw: calls.append(1) or [])
        mp.setattr(scanner, "_extract_video_thumb",
                  lambda *a, **kw: calls.append(1) or None)
        second_records = collect_videos(tmp_path, set(), s, library=lib)

    second_groups = find_video_duplicates(second_records, s)

    assert not calls, "a fully cached second scan must not re-invoke extraction"
    assert len(second_records) == len(first_records)
    assert len(second_groups) == len(first_groups) == 1
    assert _names(second_groups[0].originals + second_groups[0].previews) == \
           _names(first_groups[0].originals + first_groups[0].previews)


# ── 9. very short clips ──────────────────────────────────────────────────────

def test_very_short_same_size_clips_do_not_crash(tmp_path):
    """Sub-0.5s clips get empty frame_hashes (too little material to
    fingerprint reliably) -- padded to the same size, they must still be
    handled without crashing, falling to the ambiguous same-size fallback
    rather than being silently confirmed or raising."""
    a = _make_clip(tmp_path / "a.mp4", "testsrc", duration=0.3)
    b = _make_clip(tmp_path / "b.mp4", "smptebars", duration=0.3)
    target = max(a.stat().st_size, b.stat().st_size)
    _pad_to_size(a, target)
    _pad_to_size(b, target)

    records, groups = _scan(tmp_path)

    assert len(records) == 2
    # Whatever the outcome, it must not crash, and it must not be a
    # confident match (there is too little material to have confirmed one).
    if groups:
        assert groups[0].is_ambiguous is True
