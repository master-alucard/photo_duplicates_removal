"""
tests/test_exact_dupes.py — the byte-identical pre-pass.

The pre-pass is a pure speed optimisation, so the tests are written around the
two ways it could stop being one:

  * correctness -- it must never call two different files identical, including
    the cases designed to fool a cheap digest (same size, same first 64 KB,
    same last 64 KB, differing only in the middle);
  * cost -- it must not open a file whose size is unique, because a wasted
    read on a warm cache makes the scan slower rather than faster.

The clone record's field handling is tested here too: mtime and companions are
per-file and copying them from the representative would be a silent data bug
in keep-newest and in RAW companion matching.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import exact_dupes
from exact_dupes import CHUNK, clone_record, find_clone_map


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _big(marker: bytes, size: int = 3 * CHUNK) -> bytes:
    body = bytearray(b"A" * size)
    body[size // 2:size // 2 + len(marker)] = marker
    return bytes(body)


# ── clustering ────────────────────────────────────────────────────────────────

class TestFindCloneMap:

    def test_identical_small_files_cluster(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"same content")
        b = _write(tmp_path / "b.jpg", b"same content")

        assert find_clone_map([a, b]) == {1: 0}

    def test_different_content_of_the_same_size_does_not_cluster(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"aaaa")
        b = _write(tmp_path / "b.jpg", b"bbbb")

        assert find_clone_map([a, b]) == {}

    def test_different_sizes_never_cluster(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"aaaa")
        b = _write(tmp_path / "b.jpg", b"aaaaa")

        assert find_clone_map([a, b]) == {}

    def test_files_differing_only_in_the_middle_are_not_clustered(self, tmp_path):
        """The case a head+tail digest alone would get wrong."""
        a = _write(tmp_path / "a.jpg", _big(b"MARKER-A"))
        b = _write(tmp_path / "b.jpg", _big(b"MARKER-B"))

        assert find_clone_map([a, b]) == {}, (
            "same size, same head, same tail, different content"
        )

    def test_large_identical_files_cluster(self, tmp_path):
        data = _big(b"MARKER")
        a = _write(tmp_path / "a.jpg", data)
        b = _write(tmp_path / "b.jpg", data)

        assert find_clone_map([a, b]) == {1: 0}

    def test_the_representative_is_the_lowest_index(self, tmp_path):
        """A sequential caller relies on the original coming first."""
        files = [_write(tmp_path / f"f{i}.jpg", b"same") for i in range(4)]

        assert find_clone_map(files) == {1: 0, 2: 0, 3: 0}

    def test_several_clusters_are_kept_apart(self, tmp_path):
        files = [
            _write(tmp_path / "x1.jpg", b"xxxx"),
            _write(tmp_path / "y1.jpg", b"yyyy"),
            _write(tmp_path / "x2.jpg", b"xxxx"),
            _write(tmp_path / "y2.jpg", b"yyyy"),
        ]

        assert find_clone_map(files) == {2: 0, 3: 1}

    def test_empty_files_are_ignored(self, tmp_path):
        """Zero-byte files are reported as broken elsewhere; not our business."""
        a = _write(tmp_path / "a.jpg", b"")
        b = _write(tmp_path / "b.jpg", b"")

        assert find_clone_map([a, b]) == {}

    def test_a_missing_file_does_not_raise(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"same")
        missing = tmp_path / "gone.jpg"

        assert find_clone_map([a, missing]) == {}

    def test_an_unreadable_file_is_skipped_not_fatal(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"same content")
        b = _write(tmp_path / "b.jpg", b"same content")

        real_open = open

        def _deny(path, *args, **kwargs):
            if str(path).endswith("b.jpg"):
                raise OSError("locked")
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=_deny):
            assert find_clone_map([a, b]) == {}

    def test_fewer_than_two_candidates_short_circuits(self, tmp_path):
        a = _write(tmp_path / "a.jpg", b"same")
        assert find_clone_map([a]) == {}
        assert find_clone_map([]) == {}


class TestCandidateFiltering:

    def test_only_listed_candidates_are_considered(self, tmp_path):
        files = [_write(tmp_path / f"f{i}.jpg", b"same") for i in range(3)]

        assert find_clone_map(files, candidates=[1, 2]) == {2: 1}

    def test_excluded_files_are_never_opened(self, tmp_path):
        """Excluded files are ones with nothing to save; reading them is a loss."""
        files = [_write(tmp_path / f"f{i}.jpg", b"same") for i in range(3)]
        opened: "list[str]" = []
        real_open = open

        def _record(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=_record):
            find_clone_map(files, candidates=[1, 2])

        assert not any("f0.jpg" in p for p in opened)


class TestCostControl:

    def test_a_unique_size_is_never_opened(self, tmp_path):
        lonely = _write(tmp_path / "lonely.jpg", b"unique length here")
        pair_a = _write(tmp_path / "a.jpg", b"pair")
        pair_b = _write(tmp_path / "b.jpg", b"pair")
        opened: "list[str]" = []
        real_open = open

        def _record(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=_record):
            find_clone_map([lonely, pair_a, pair_b])

        assert not any("lonely.jpg" in p for p in opened)

    def test_a_small_file_is_read_once_not_twice(self, tmp_path):
        """At or under 2*CHUNK the partial digest already covered everything."""
        a = _write(tmp_path / "a.jpg", b"z" * CHUNK)
        b = _write(tmp_path / "b.jpg", b"z" * CHUNK)

        with patch.object(exact_dupes, "full_digest",
                          side_effect=AssertionError("second read")) as full:
            assert find_clone_map([a, b]) == {1: 0}
            full.assert_not_called()

    def test_a_large_file_falls_through_to_the_full_read(self, tmp_path):
        data = _big(b"MARKER")
        a = _write(tmp_path / "a.jpg", data)
        b = _write(tmp_path / "b.jpg", data)

        with patch.object(exact_dupes, "full_digest",
                          wraps=exact_dupes.full_digest) as full:
            find_clone_map([a, b])

        assert full.call_count == 2


class TestStopFlag:

    def test_a_raised_stop_flag_returns_early(self, tmp_path):
        files = [_write(tmp_path / f"f{i}.jpg", b"same") for i in range(4)]

        assert find_clone_map(files, stop_flag=[True]) == {}

    def test_full_digest_stops_mid_read(self, tmp_path):
        """A large file's own read loop must check stop_flag, not just the
        per-file check between files -- otherwise Stop can block for as long
        as one full read takes, which for a multi-GB video pair (the case
        that motivated this) is a real, user-visible hang."""
        big = _write(tmp_path / "big.bin", b"x" * (3 * exact_dupes.CHUNK))

        with pytest.raises(InterruptedError):
            exact_dupes.full_digest(big, stop_flag=[True])

    def test_full_digest_without_a_stop_flag_is_unaffected(self, tmp_path):
        """Existing callers that never pass stop_flag keep working exactly
        as before -- this must stay a pure addition."""
        data = b"y" * (3 * exact_dupes.CHUNK)
        big = _write(tmp_path / "big.bin", data)

        assert exact_dupes.full_digest(big) == exact_dupes.full_digest(big, stop_flag=None)
        assert exact_dupes.full_digest(big) == exact_dupes.full_digest(big, stop_flag=[False])

    def test_find_clone_map_treats_a_mid_read_interruption_like_an_unreadable_file(self, tmp_path):
        """InterruptedError (raised by full_digest when stopped mid-read) is
        an OSError subclass, so find_clone_map's existing
        ``except OSError: continue`` around the full_digest call already
        handles it correctly with no change needed there: the interrupted
        file is excluded from its cluster, same as any file it could not
        read, and the call does not crash."""
        big_a = _write(tmp_path / "a.bin", b"z" * (3 * exact_dupes.CHUNK))
        big_b = _write(tmp_path / "b.bin", b"z" * (3 * exact_dupes.CHUNK))

        with patch.object(exact_dupes, "full_digest",
                          side_effect=InterruptedError("stopped")):
            result = find_clone_map([big_a, big_b])

        assert result == {}


# ── clone records ─────────────────────────────────────────────────────────────

def _record(path, mtime=100.0):
    from scanner import ImageRecord
    return ImageRecord(
        path=Path(path), width=1920, height=1080, file_size=4242,
        phash="ph", dhash="dh", mtime=mtime, brightness=128.0,
        histogram=[0.1, 0.2], companions=[], metadata_count=7,
    )


class TestCloneRecord:

    def test_content_derived_fields_are_copied(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg")
        copy_path = _write(tmp_path / "copy.jpg", b"x")

        clone = clone_record(rep, copy_path)

        assert clone.phash == rep.phash
        assert clone.dhash == rep.dhash
        assert (clone.width, clone.height) == (rep.width, rep.height)
        assert clone.file_size == rep.file_size
        assert clone.metadata_count == rep.metadata_count

    def test_the_path_is_the_clones_own(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg")
        copy_path = _write(tmp_path / "copy.jpg", b"x")

        assert clone_record(rep, copy_path).path == copy_path

    def test_mtime_comes_from_the_clone_not_the_representative(self, tmp_path):
        """keep-newest / keep-oldest read mtime; copying it would misrank."""
        rep = _record(tmp_path / "orig.jpg", mtime=100.0)
        copy_path = _write(tmp_path / "copy.jpg", b"x")

        clone = clone_record(rep, copy_path)

        st = copy_path.stat()
        assert clone.mtime != 100.0
        # Same rule the scanner uses for a hashed record (_hash_image), so a
        # clone and a freshly hashed file rank the same under keep-oldest.
        assert clone.mtime == min(st.st_mtime, st.st_ctime)

    def test_an_explicit_mtime_is_used_when_given(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg")
        clone = clone_record(rep, tmp_path / "copy.jpg", mtime=555.0)
        assert clone.mtime == 555.0

    def test_a_missing_file_falls_back_to_the_representatives_mtime(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg", mtime=123.0)
        clone = clone_record(rep, tmp_path / "never_written.jpg")
        assert clone.mtime == 123.0

    def test_companions_are_not_shared(self, tmp_path):
        """The scanner appends RAW siblings in place; a shared list leaks."""
        rep = _record(tmp_path / "orig.jpg")
        clone = clone_record(rep, _write(tmp_path / "copy.jpg", b"x"))

        clone.companions.append(Path("/raw/copy.CR2"))

        assert rep.companions == []

    def test_the_histogram_is_not_shared(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg")
        clone = clone_record(rep, _write(tmp_path / "copy.jpg", b"x"))

        assert clone.histogram == rep.histogram
        assert clone.histogram is not rep.histogram

    def test_the_representative_is_not_mutated(self, tmp_path):
        rep = _record(tmp_path / "orig.jpg", mtime=100.0)
        clone_record(rep, _write(tmp_path / "copy.jpg", b"x"))

        assert rep.path == tmp_path / "orig.jpg"
        assert rep.mtime == 100.0


def test_a_cloned_record_is_indistinguishable_to_the_grouper(tmp_path):
    """The claim the whole optimisation rests on.

    If a cloned record differed from a freshly hashed one in any field the
    comparison reads, the pre-pass would change results instead of only
    speeding them up.
    """
    import dataclasses

    rep = _record(tmp_path / "orig.jpg")
    clone = clone_record(rep, _write(tmp_path / "copy.jpg", b"x"))

    # Enumerated from the dataclass rather than listed by hand, so a field
    # added to ImageRecord later cannot quietly escape this check.
    per_file = {"path", "mtime", "written", "companions"}
    for field in dataclasses.fields(rep):
        if field.name in per_file:
            continue
        assert getattr(clone, field.name) == getattr(rep, field.name), field.name


def test_clone_record_handles_exactly_the_known_imagerecord_fields():
    """Mantis #2665: clone_record() uses dataclasses.replace(), which copies
    every field NOT explicitly overridden by REFERENCE, not by value. Safe
    today because every field besides companions/histogram (both handled
    explicitly) is immutable -- but a future mutable field added to
    ImageRecord without updating clone_record would be silently ALIASED
    across every byte-identical clone, and the test above would not catch
    it: value equality passes even for a shared, aliased object.

    This pins the exact field set clone_record was written against. Adding
    a field to scanner.ImageRecord makes this assertion fail here, by name,
    forcing a conscious decision (does clone_record need to handle the new
    field specially?) instead of a silent gap.
    """
    import dataclasses

    from scanner import ImageRecord

    known_fields = {
        "path", "width", "height", "file_size", "phash", "dhash", "mtime",
        "brightness", "histogram", "companions", "metadata_count",
        "phash_r90", "phash_r180", "phash_r270", "is_video", "exif_date",
        # str and float; "video" is None for photos, and videos are never
        # cloned (video_scan keeps one record per file).
        "hash_source", "duration", "video",
        # str: which optional values were read (immutable, same for a copy).
        "measured",
        # float: set from the copy's own file time in clone_record.
        "written",
    }
    actual_fields = {f.name for f in dataclasses.fields(ImageRecord)}

    assert actual_fields == known_fields, (
        "ImageRecord's fields changed since exact_dupes.clone_record() was "
        "written against them (see clone_record's docstring). Decide "
        "whether the new/removed field needs explicit handling there "
        "(a mutable type must never be left to dataclasses.replace()'s "
        "default reference copy -- see test_a_cloned_record_is_"
        "indistinguishable_to_the_grouper's per_file set), then update "
        "known_fields in this test."
    )
