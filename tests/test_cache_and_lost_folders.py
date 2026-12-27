"""What the photo cache keeps, and folders that cannot be opened."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import library
import scan_pipeline
import scanner
from config import Settings
from media_formats import IMAGE_EXTENSIONS, walk_files
from scan_pipeline import collect_folder_records, find_video_groups


@pytest.fixture(autouse=True)
def _own_library(tmp_path, monkeypatch):
    folder = tmp_path / "library"
    monkeypatch.setattr(library, "get_library_dir", lambda: folder)


def _photos(folder: Path, n: int, size=(320, 240)) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        small = np.random.default_rng(i).integers(0, 255, (9, 12, 3), dtype="uint8")
        Image.fromarray(small).resize(size, Image.BICUBIC).save(folder / f"p{i}.jpg")
    return folder


def _settings(**values) -> Settings:
    s = Settings()
    s.scan_threads = 1
    for k, v in values.items():
        setattr(s, k, v)
    return s


QUICK = dict(use_dual_hash=False, use_histogram=False, dark_protection=False)


def _cached(folder: Path) -> dict:
    return library.Library.load(library.get_library_dir()).load_cache(str(folder))


@pytest.fixture
def decoded(monkeypatch):
    """Names of the photos that were really opened."""
    names: "list[str]" = []
    real = scanner._hash_image

    def spy(path, settings):
        names.append(path.name)
        return real(path, settings)
    monkeypatch.setattr(scanner, "_hash_image", spy)
    return names


# ── cache ────────────────────────────────────────────────────────────────────

def test_stop_keeps_what_the_cache_knew(tmp_path):
    folder = _photos(tmp_path / "pics", 12)
    collect_folder_records(folder, set(), _settings())
    stop = [False]

    def progress(_msg, done, _total, _phase):
        if done >= 3:
            stop[0] = True
    collect_folder_records(folder, set(), _settings(), progress_cb=progress, stop_flag=stop)
    assert stop[0] and len(_cached(folder)) == 12


def test_photos_that_are_gone_leave_the_cache(tmp_path):
    folder = _photos(tmp_path / "pics", 4)
    collect_folder_records(folder, set(), _settings())
    (folder / "p0.jpg").unlink()
    collect_folder_records(folder, set(), _settings())
    assert len(_cached(folder)) == 3


def test_a_scan_without_subfolders_keeps_their_values(tmp_path, decoded):
    folder = _photos(tmp_path / "pics", 2)
    _photos(folder / "sub", 3)
    collect_folder_records(folder, set(), _settings())
    collect_folder_records(folder, set(), _settings(recursive=False))
    del decoded[:]
    assert len(collect_folder_records(folder, set(), _settings())) == 5
    assert decoded == []


def test_a_full_scan_does_not_use_the_stand_ins_of_a_quick_scan(tmp_path):
    folder = _photos(tmp_path / "pics", 3)
    fresh = scanner.collect_images(folder, set(), _settings())
    collect_folder_records(folder, set(), _settings(**QUICK))
    full = collect_folder_records(folder, set(), _settings())
    assert [(str(r.dhash), r.brightness, r.histogram) for r in full] == [
        (str(r.dhash), r.brightness, r.histogram) for r in fresh]


def test_entries_of_older_versions_are_read_again_where_values_are_missing(tmp_path, decoded):
    folder = _photos(tmp_path / "pics", 1)
    Image.new("RGB", (64, 48), (200, 100, 50)).save(folder / "plain.jpg")
    collect_folder_records(folder, set(), _settings(**QUICK))
    lib = library.Library.load(library.get_library_dir())
    old = lib.load_cache(str(folder))
    for entry in old.values():
        entry.measured = ""
    lib.save_cache(str(folder), old)
    del decoded[:]
    collect_folder_records(folder, set(), _settings())
    assert sorted(decoded) == ["p0.jpg", "plain.jpg"]
    # A picture of one colour has a dHash of zero; that is a value, too.
    del decoded[:]
    collect_folder_records(folder, set(), _settings())
    assert decoded == []


def test_a_quick_scan_does_not_spoil_a_full_cache(tmp_path, decoded):
    folder = _photos(tmp_path / "pics", 3)
    collect_folder_records(folder, set(), _settings())
    del decoded[:]
    quick = collect_folder_records(folder, set(), _settings(**QUICK))
    assert {r.brightness for r in quick} == {scanner._NO_BRIGHTNESS}
    collect_folder_records(folder, set(), _settings())
    assert decoded == []


def test_the_size_limit_also_holds_for_cached_photos(tmp_path):
    folder = _photos(tmp_path / "pics", 2)
    _photos(folder / "small", 2, size=(100, 75))
    assert len(collect_folder_records(folder, set(), _settings())) == 4
    assert len(collect_folder_records(folder, set(), _settings(min_dimension=200))) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="junctions")
def test_a_linked_folder_uses_the_cache(tmp_path, decoded):
    import _winapi
    folder, link = _photos(tmp_path / "pics", 3), tmp_path / "link"
    _winapi.CreateJunction(str(folder), str(link))
    collect_folder_records(link, set(), _settings())
    del decoded[:]
    again = collect_folder_records(link, set(), _settings())
    assert decoded == []
    assert {r.path.parent for r in again} == {link}
    collect_folder_records(folder, set(), _settings())
    assert decoded == []


# ── folders that cannot be opened ────────────────────────────────────────────

@pytest.fixture
def locked(monkeypatch):
    """Paths in this set cannot be listed."""
    names: "set[Path]" = set()
    real = os.scandir

    def scandir(path="."):
        if Path(path) in names:
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    return names


def test_a_closed_subfolder_is_reported_and_stays_in_the_cache(tmp_path, locked):
    folder = _photos(tmp_path / "pics", 2)
    _photos(folder / "private", 3)
    collect_folder_records(folder, set(), _settings())
    locked.add(folder / "private")
    lost: list = []
    records = collect_folder_records(folder, set(), _settings(), lost_folders=lost)
    assert (len(records), lost) == (2, [folder / "private"])
    assert len(_cached(folder)) == 5


def test_windows_own_closed_folders_are_no_news(tmp_path, locked):
    folder = _photos(tmp_path / "pics", 1)
    for name in ("System Volume Information", "$RECYCLE.BIN"):
        (folder / name).mkdir()
        locked.add(folder / name)
    lost: list = []
    assert len(walk_files(folder, IMAGE_EXTENSIONS, lost=lost)) == 1 and lost == []


def test_a_folder_that_cannot_be_read_is_an_error(tmp_path, locked):
    folder = _photos(tmp_path / "pics", 1)
    locked.add(folder)
    with pytest.raises(OSError):
        scanner.collect_images(folder, set(), _settings())
    with pytest.raises(OSError):
        scanner.collect_images(tmp_path / "nowhere", set(), _settings())


def test_a_lost_drive_is_told_and_the_video_cache_survives(tmp_path, monkeypatch):
    folder = tmp_path / "clips"
    folder.mkdir()
    lib = library.Library.load(library.get_library_dir())
    record = library.VideoRecord(path=str(folder / "a.mp4"), mtime=1.0, size=5)
    lib.save_video_cache(str(folder), {record.path: record})
    folder.rmdir()
    result = find_video_groups([folder], set(), _settings())
    assert "could not be compared" in result.note
    assert list(lib.load_video_cache(str(folder))) == [record.path]


def test_stop_keeps_the_videos_read_so_far(tmp_path, monkeypatch):
    import video_match
    import video_scan
    folder = tmp_path / "clips"
    folder.mkdir()
    for i in range(6):
        (folder / f"v{i}.mp4").write_bytes(b"x" * (i + 1))
    stop = [False]

    def probe(_path):
        return video_match.VideoInfo(duration=5.0, width=640, height=480, codec="h264")
    monkeypatch.setattr(video_scan, "probe", probe)
    monkeypatch.setattr(video_scan, "_workers", lambda *_a: 1)

    def progress(msg, done, _total, _phase):
        if "Reading" in msg and done >= 2:
            stop[0] = True
    lib = library.Library.load(library.get_library_dir())
    video_scan.collect_videos(folder, set(), _settings(), progress_cb=progress,
                              stop_flag=stop, library=lib)
    assert len(lib.load_video_cache(str(folder))) >= 2


def test_every_scan_uses_the_one_walker():
    here = Path(scan_pipeline.__file__).parent
    for name in ("scanner.py", "video_scan.py"):
        assert "os.walk(" not in (here / name).read_text(encoding="utf-8")
