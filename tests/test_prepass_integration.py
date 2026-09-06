"""
tests/test_prepass_integration.py — the pre-pass against the real scanner.

tests/test_exact_dupes.py covers the clustering in isolation. This file checks
the only claim that actually matters once it is wired in: turning the pre-pass
on changes how long a scan takes and nothing else.

Both code paths are exercised, because they materialise clones differently --
the threaded branch fills them in after the pool drains, the sequential branch
in place as it reaches them.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from PIL import Image, ImageDraw

import scanner
from config import Settings
from scanner import collect_images, find_groups


def _make_photo(path: Path, seed: int, size=(320, 240)) -> Path:
    """A structured image, so pHash is stable and distinct seeds are far apart."""
    img = Image.new("RGB", size, (seed * 37 % 256, seed * 83 % 256, 200))
    draw = ImageDraw.Draw(img)
    for i in range(12):
        x = (seed * 13 + i * 29) % (size[0] - 20)
        y = (seed * 7 + i * 17) % (size[1] - 20)
        color = ((seed + i * 31) % 256, (seed * 5 + i * 47) % 256, (i * 21) % 256)
        draw.rectangle([x, y, x + 40 + (i % 3) * 15, y + 25 + (i % 4) * 10], fill=color)
        draw.ellipse([x // 2, y // 2, x // 2 + 30, y // 2 + 30], fill=color)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=92)
    return path


@pytest.fixture
def library(tmp_path):
    """A folder with exact copies, a near-duplicate and unrelated images."""
    src = tmp_path / "src"
    original = _make_photo(src / "photo_a.jpg", seed=3)
    shutil.copy2(original, src / "photo_a copy.jpg")
    (src / "sub").mkdir(parents=True, exist_ok=True)
    shutil.copy2(original, src / "sub" / "photo_a again.jpg")
    # Near-duplicate: same subject, smaller. Must still be found by hashing.
    Image.open(original).resize((160, 120)).save(src / "photo_a_small.jpg",
                                                 "JPEG", quality=92)
    _make_photo(src / "photo_b.jpg", seed=44)
    _make_photo(src / "photo_c.jpg", seed=91)
    return src


def _settings(threads: int, prepass: bool) -> Settings:
    s = Settings()
    s.recursive = True
    s.scan_threads = threads
    s.exact_duplicate_prepass = prepass
    return s


def _collect(folder: Path, threads: int, prepass: bool):
    return collect_images(folder, set(), _settings(threads, prepass))


def _by_path(records):
    return {str(r.path): r for r in records}


def _comparable(rec):
    """Everything about a record except its identity and timestamp."""
    return (rec.width, rec.height, rec.file_size, str(rec.phash), str(rec.dhash),
            round(rec.brightness, 6), rec.metadata_count, rec.histogram)


@pytest.mark.parametrize("threads", [1, 4], ids=["sequential", "threaded"])
class TestResultsAreUnchanged:

    def test_the_same_files_are_collected(self, library, threads):
        off = _collect(library, threads, prepass=False)
        on = _collect(library, threads, prepass=True)

        assert sorted(_by_path(off)) == sorted(_by_path(on))
        assert len(on) == 6

    def test_every_record_matches_the_freshly_hashed_one(self, library, threads):
        off = _by_path(_collect(library, threads, prepass=False))
        on = _by_path(_collect(library, threads, prepass=True))

        for path, rec in on.items():
            assert _comparable(rec) == _comparable(off[path]), path

    def test_each_copy_keeps_its_own_path_and_mtime(self, library, threads):
        on = _by_path(_collect(library, threads, prepass=True))

        for path, rec in on.items():
            st = Path(path).stat()
            assert str(rec.path) == path
            # min(mtime, ctime) is the scanner's rule for every record; a clone
            # computed any other way would rank differently under keep-oldest.
            assert rec.mtime == min(st.st_mtime, st.st_ctime)

    def test_grouping_is_identical(self, library, threads):
        def _shape(records):
            groups, _ = find_groups(records, _settings(threads, False))
            return sorted(
                (tuple(sorted(str(r.path) for r in g.originals)),
                 tuple(sorted(str(r.path) for r in g.previews)))
                for g in groups
            )

        assert _shape(_collect(library, threads, prepass=True)) == \
               _shape(_collect(library, threads, prepass=False))

    def test_the_near_duplicate_is_still_found(self, library, threads):
        """The pre-pass must not swallow matches it cannot see itself."""
        records = _collect(library, threads, prepass=True)
        groups, _ = find_groups(records, _settings(threads, False))

        all_paths = {str(r.path)
                     for g in groups for r in list(g.originals) + list(g.previews)}
        assert any("photo_a_small" in p for p in all_paths), (
            "a resized copy is not byte-identical and must still be hashed"
        )


@pytest.mark.parametrize("threads", [1, 4], ids=["sequential", "threaded"])
class TestItActuallySavesWork:

    def test_fewer_files_are_decoded(self, library, threads):
        with patch.object(scanner, "_hash_image",
                          wraps=scanner._hash_image) as hashed:
            _collect(library, threads, prepass=False)
            without = hashed.call_count

        with patch.object(scanner, "_hash_image",
                          wraps=scanner._hash_image) as hashed:
            _collect(library, threads, prepass=True)
            with_prepass = hashed.call_count

        assert without == 6
        assert with_prepass == 4, "the two exact copies are not decoded again"

    def test_disabled_by_setting_decodes_everything(self, library, threads):
        with patch.object(scanner, "_hash_image",
                          wraps=scanner._hash_image) as hashed:
            _collect(library, threads, prepass=False)

        assert hashed.call_count == 6


class TestEdgeCases:

    def test_a_broken_copy_set_is_reported_not_dropped(self, tmp_path, ):
        """If the representative cannot be decoded, its copies must be too."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "broken.jpg").write_bytes(b"not an image at all")
        (src / "broken copy.jpg").write_bytes(b"not an image at all")
        _make_photo(src / "fine.jpg", seed=5)

        failed: list = []
        records = collect_images(src, set(), _settings(4, True),
                                 failed_paths=failed)

        assert len(records) == 1
        assert sorted(p.name for p in failed) == ["broken copy.jpg", "broken.jpg"]

    def test_raw_companions_are_not_shared_between_copies(self, tmp_path):
        """companions is appended to in place; a shared list would leak."""
        src = tmp_path / "src"
        original = _make_photo(src / "shot.jpg", seed=7)
        (src / "other").mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, src / "other" / "shot.jpg")
        (src / "shot.CR2").write_bytes(b"raw-placeholder")

        s = _settings(4, True)
        s.use_rawpy = False
        records = collect_images(src, set(), s)

        by_parent = {r.path.parent.name: r for r in records}
        assert len(by_parent["src"].companions) == 1
        assert by_parent["other"].companions == [], (
            "the copy has no RAW sibling of its own"
        )

    def test_a_warm_cache_skips_the_prepass_for_cached_files(self, library):
        """Reading a file the cache already answers for is a pure loss."""
        from library import FileRecord

        records = _collect(library, 4, prepass=False)
        cache = {
            str(r.path.resolve()): FileRecord.from_image_record(
                r, st_mtime=r.path.stat().st_mtime, hash_mode="")
            for r in records
        }

        opened: list = []
        real_open = open

        def _record(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=_record):
            warm = collect_images(library, set(), _settings(4, True),
                                  library_cache=cache)

        assert len(warm) == 6
        assert not any("photo_a" in p for p in opened), (
            "every file was a cache hit, so the pre-pass had nothing to save"
        )
