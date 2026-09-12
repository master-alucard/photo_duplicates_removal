"""
tests/test_video_cache.py — Tests for video pHash caching in library.py.

Verifies that collect_videos() reuses cached pHashes for unchanged files
and re-extracts when a file's mtime or size changes.
"""
from __future__ import annotations

import sys
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import imagehash
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from library import Library, VideoRecord, _VIDEO_CACHE_VERSION


# ── helpers ───────────────────────────────────────────────────────────────────

def _zero_hash() -> imagehash.ImageHash:
    return imagehash.ImageHash(np.zeros((8, 8), dtype=bool))


def _nonzero_hash() -> imagehash.ImageHash:
    arr = np.zeros((8, 8), dtype=bool)
    arr[0, 0] = True
    return imagehash.ImageHash(arr)


# ── VideoRecord unit tests ────────────────────────────────────────────────────

def test_video_record_from_dict_roundtrip():
    vr = VideoRecord(path="/a/b.mp4", mtime=1234.5, size=999, phash="aabbccdd")
    d = asdict(vr)
    restored = VideoRecord.from_dict(d)
    assert restored.path == vr.path
    assert restored.mtime == vr.mtime
    assert restored.size == vr.size
    assert restored.phash == vr.phash


def test_video_record_is_stale_size_change(tmp_path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"x" * 100)
    st = f.stat()
    vr = VideoRecord(path=str(f), mtime=st.st_mtime, size=999, phash="aa")
    # size mismatch → stale
    assert vr.is_stale(f) is True


def test_video_record_is_stale_unchanged(tmp_path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"x" * 100)
    st = f.stat()
    vr = VideoRecord(path=str(f), mtime=st.st_mtime, size=st.st_size, phash="aa")
    assert vr.is_stale(f) is False


def test_video_record_is_stale_missing_file(tmp_path):
    vr = VideoRecord(path=str(tmp_path / "gone.mp4"), mtime=1.0, size=1, phash="aa")
    assert vr.is_stale(tmp_path / "gone.mp4") is True


# ── Library video cache persistence ──────────────────────────────────────────

def test_library_save_and_load_video_cache(tmp_path):
    lib = Library(tmp_path / "lib")
    folder = str(tmp_path / "videos")

    cache = {
        "/a/b.mp4": VideoRecord("/a/b.mp4", 100.0, 1024, "deadbeef"),
        "/a/c.mp4": VideoRecord("/a/c.mp4", 200.0, 2048, ""),
    }
    lib.save_video_cache(folder, cache)
    loaded = lib.load_video_cache(folder)

    assert set(loaded.keys()) == set(cache.keys())
    assert loaded["/a/b.mp4"].phash == "deadbeef"
    assert loaded["/a/c.mp4"].phash == ""


def test_library_load_video_cache_missing_returns_empty(tmp_path):
    lib = Library(tmp_path / "lib")
    result = lib.load_video_cache(str(tmp_path / "nonexistent"))
    assert result == {}


def test_library_video_cache_corrupt_json_returns_empty(tmp_path):
    lib = Library(tmp_path / "lib")
    folder_str = str(tmp_path / "videos")
    # Save something then corrupt it
    lib.save_video_cache(folder_str, {})
    cache_file = lib._video_cache_path(lib._norm(folder_str))
    cache_file.write_text("NOT JSON", encoding="utf-8")
    result = lib.load_video_cache(folder_str)
    assert result == {}


# ── collect_videos cache integration ─────────────────────────────────────────

def _make_fake_video(tmp_path: Path, name: str, size: int = 100) -> Path:
    """Create a dummy file (not a real video) to stand in for path.stat()."""
    p = tmp_path / name
    p.write_bytes(b"0" * size)
    return p


def test_collect_videos_uses_cache_hit(tmp_path):
    """Cache hit (v2 record with content fields): _extract_video_thumb must NOT be called."""
    from config import Settings
    from scanner import collect_videos

    vid = _make_fake_video(tmp_path, "test.mp4")
    st = vid.stat()
    stored_hash = str(_nonzero_hash())

    lib = Library(tmp_path / "lib")
    # Store a v2 cache entry that already has duration and frame_hashes populated.
    lib.save_video_cache(
        str(tmp_path),
        {str(vid): VideoRecord(
            str(vid), st.st_mtime, st.st_size, stored_hash,
            duration=5.0,
            frame_hashes=["aabbccdd11223344", "aabbccdd11223344"],
        )},
    )

    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)
    with patch("scanner._extract_video_thumb") as mock_extract:
        records = collect_videos(tmp_path, set(), settings, library=lib)

    mock_extract.assert_not_called()
    assert len(records) == 1
    # pHash must match the stored hash, not a zero hash
    assert str(records[0].phash) == stored_hash


def test_collect_videos_v1_cache_triggers_reextraction(tmp_path):
    """A v1 cache entry (no duration/frame_hashes) triggers re-extraction so
    content fields are populated for content-based matching."""
    from config import Settings
    from scanner import collect_videos

    vid = _make_fake_video(tmp_path, "test.mp4")
    st = vid.stat()
    stored_hash = str(_nonzero_hash())

    lib = Library(tmp_path / "lib")
    # v1-style entry: no duration or frame_hashes
    lib.save_video_cache(
        str(tmp_path),
        {str(vid): VideoRecord(str(vid), st.st_mtime, st.st_size, stored_hash)},
    )

    settings = Settings(include_videos=True, video_use_thumb=True,
                        recursive=False)
    with patch("scanner._extract_video_thumb", return_value=None) as mock_extract:
        with patch("scanner._probe_video_duration_ffmpeg", return_value=None):
            records = collect_videos(tmp_path, set(), settings, library=lib)

    # v1 entry lacks content fields → extraction must be triggered
    mock_extract.assert_called_once()
    assert len(records) == 1


def test_collect_videos_cache_miss_calls_extraction(tmp_path):
    """Cache miss (stale mtime): _extract_video_thumb must be called."""
    from config import Settings
    from scanner import collect_videos

    vid = _make_fake_video(tmp_path, "clip.mp4")
    st = vid.stat()

    lib = Library(tmp_path / "lib")
    # Store with wrong mtime to force a miss
    lib.save_video_cache(
        str(tmp_path),
        {str(vid): VideoRecord(str(vid), st.st_mtime - 999, st.st_size, "aabbccdd")},
    )

    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)
    with patch("scanner._extract_video_thumb", return_value=None) as mock_extract:
        records = collect_videos(tmp_path, set(), settings, library=lib)

    mock_extract.assert_called_once_with(vid)
    assert len(records) == 1


def test_collect_videos_no_library_still_works(tmp_path):
    """Without a library argument the function works as before (no crash)."""
    from config import Settings
    from scanner import collect_videos

    vid = _make_fake_video(tmp_path, "movie.mp4")
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)

    with patch("scanner._extract_video_thumb", return_value=None):
        records = collect_videos(tmp_path, set(), settings)  # no library arg

    assert len(records) == 1


def test_collect_videos_cache_persisted_after_scan(tmp_path):
    """After a scan with a library, the video cache file must exist on disk."""
    from config import Settings
    from scanner import collect_videos

    _make_fake_video(tmp_path, "a.mp4")
    lib = Library(tmp_path / "lib")
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)

    with patch("scanner._extract_video_thumb", return_value=None):
        collect_videos(tmp_path, set(), settings, library=lib)

    # Load back and verify entry exists
    loaded = lib.load_video_cache(str(tmp_path))
    assert len(loaded) == 1


# ── 0-byte video guard ────────────────────────────────────────────────────────

def test_collect_videos_skips_zero_byte_files(tmp_path):
    """0-byte video files must be silently skipped, not included in results."""
    from config import Settings
    from scanner import collect_videos

    good = _make_fake_video(tmp_path, "good.mp4", size=100)
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")

    settings = Settings(include_videos=True, video_use_thumb=False, recursive=False)
    records = collect_videos(tmp_path, set(), settings)

    paths = {r.path for r in records}
    assert good in paths
    assert empty not in paths


def test_collect_videos_zero_byte_does_not_call_extractor(tmp_path):
    """_extract_video_thumb must never be called for a 0-byte file."""
    from config import Settings
    from scanner import collect_videos

    (tmp_path / "zero.mp4").write_bytes(b"")
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)

    with patch("scanner._extract_video_thumb") as mock_ex:
        collect_videos(tmp_path, set(), settings)

    mock_ex.assert_not_called()


# ── short video / seek position ──────────────────────────────────────────────

def test_probe_video_duration_returns_none_when_ffmpeg_missing():
    """_probe_video_duration must return None gracefully when the bundled
    ffmpeg binary cannot be spawned.  It used to shell out to a bare
    "ffprobe" command, which is not bundled by this project's ffmpeg
    dependency and silently failed on every machine without a separately
    installed system ffprobe -- it now delegates to
    _probe_video_duration_ffmpeg, which uses the bundled binary."""
    from scanner import _probe_video_duration
    with patch("subprocess.run", side_effect=FileNotFoundError):
        dur = _probe_video_duration(Path("any.mp4"))
    assert dur is None


def test_probe_video_duration_returns_none_on_unparseable_output():
    """_probe_video_duration must return None when ffmpeg's -i output has no
    parseable Duration: line (the format _probe_video_duration_ffmpeg reads,
    from stderr -- not the "key=value" stdout format the old, removed
    ffprobe-based implementation used)."""
    from scanner import _probe_video_duration
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stderr = b"some ffmpeg banner text with no Duration line\n"
    with patch("subprocess.run", return_value=mock_result):
        dur = _probe_video_duration(Path("any.mp4"))
    assert dur is None


def test_probe_video_duration_delegates_to_the_ffmpeg_based_implementation():
    """A working duration must come back correctly through the delegate --
    this is the fix itself: the old ffprobe-based body always returned None
    in this project's actual runtime environment (see the two tests above's
    docstrings), so seek-position logic that depended on a real duration
    (_extract_video_thumb's short-clip branch) was silently dead code."""
    from scanner import _probe_video_duration
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stderr = b"  Duration: 00:00:07.50, start: 0.000000, bitrate: 128 kb/s\n"
    with patch("subprocess.run", return_value=mock_result):
        dur = _probe_video_duration(Path("any.mp4"))
    assert dur == 7.5


def test_extract_video_thumb_uses_midpoint_for_short_video():
    """For a 0.5 s video, ffmpeg must be invoked with seek ~0.25 s."""
    from scanner import _extract_video_thumb
    import subprocess as _sp

    captured_args = []

    def _fake_run(args, **kwargs):
        captured_args.append(args)
        r = MagicMock()
        r.returncode = 1
        r.stdout = b""
        return r

    with patch("scanner._probe_video_duration", return_value=0.5):
        with patch("subprocess.run", side_effect=_fake_run):
            _extract_video_thumb(Path("short.mp4"))

    # Find the ffmpeg call (not ffprobe)
    ffmpeg_calls = [a for a in captured_args if a and "ffmpeg" in a[0]]
    assert ffmpeg_calls, "expected an ffmpeg subprocess call"
    seek_arg = ffmpeg_calls[0][ffmpeg_calls[0].index("-ss") + 1]
    seek_val = float(seek_arg)
    assert abs(seek_val - 0.25) < 0.01, f"expected seek ~0.25 s, got {seek_val}"


# ── graceful degradation (ffmpeg/OpenCV missing) ──────────────────────────────

def test_extract_video_thumb_returns_none_when_both_tools_missing():
    """If both ffmpeg and cv2 are unavailable, return None without crashing."""
    from scanner import _extract_video_thumb

    with patch("scanner._probe_video_duration", return_value=None):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with patch.dict("sys.modules", {"cv2": None}):
                result = _extract_video_thumb(Path("clip.mp4"))

    assert result is None


# ── ffmpeg timeout ─────────────────────────────────────────────────────────────

def test_extract_video_thumb_handles_timeout():
    """A subprocess.TimeoutExpired must not propagate — return None instead."""
    from scanner import _extract_video_thumb
    import subprocess as _sp

    with patch("scanner._probe_video_duration", return_value=None):
        with patch("subprocess.run", side_effect=_sp.TimeoutExpired(cmd="ffmpeg", timeout=10)):
            with patch.dict("sys.modules", {"cv2": None}):
                result = _extract_video_thumb(Path("hanging.mp4"))

    assert result is None


# ── corrupt video / failed_paths_out ─────────────────────────────────────────

def test_collect_videos_corrupt_file_logged_to_failed_paths_out(tmp_path):
    """A file that raises during stat must appear in failed_paths_out."""
    from config import Settings
    from scanner import collect_videos

    # Create a legitimate-looking .mp4 name but make stat() raise
    vid = tmp_path / "corrupt.mp4"
    vid.write_bytes(b"garbage" * 10)
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)

    failed = []
    # Patch path.stat to raise for the specific file
    original_stat = Path.stat

    def _bad_stat(self, *args, **kwargs):
        if self.name == "corrupt.mp4":
            raise OSError("Simulated I/O error")
        return original_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", _bad_stat):
        with patch("scanner._extract_video_thumb", return_value=None):
            records = collect_videos(tmp_path, set(), settings, failed_paths_out=failed)

    assert any(p.name == "corrupt.mp4" for p in failed)
    # The corrupt file must not appear in results
    assert all(r.path.name != "corrupt.mp4" for r in records)


def test_collect_videos_corrupt_file_reported_via_progress_cb(tmp_path):
    """A failed file must trigger a progress_cb message containing 'Failed'."""
    from config import Settings
    from scanner import collect_videos

    vid = tmp_path / "bad.mp4"
    vid.write_bytes(b"x" * 50)
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)
    messages = []

    original_stat = Path.stat

    def _bad_stat(self, *args, **kwargs):
        if self.name == "bad.mp4":
            raise OSError("disk error")
        return original_stat(self, *args, **kwargs)

    def _cb(msg, *args):
        messages.append(msg)

    with patch.object(Path, "stat", _bad_stat):
        collect_videos(tmp_path, set(), settings, progress_cb=_cb)

    assert any("Failed" in m for m in messages)


def test_collect_videos_isfile_raises_during_enumeration(tmp_path):
    """If is_file() raises during non-recursive enumeration (e.g. Python 3.12
    where is_file() re-raises a no-errno OSError from a flaky drive), the scan
    must NOT crash — the file is logged to failed_paths_out instead.

    Regression: on Python 3.12 is_file() calls self.stat() and re-raises
    OSErrors without an errno, while Python 3.13+ swallows them. The
    enumeration loop ran is_file() outside the try/except, so the whole
    video scan crashed on 3.12 but passed on 3.14. This test patches is_file()
    directly so it fails on every Python version if the guard is removed.
    """
    from config import Settings
    from scanner import collect_videos

    (tmp_path / "corrupt.mp4").write_bytes(b"garbage" * 10)
    (tmp_path / "good.mp4").write_bytes(b"x" * 100)
    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)

    failed = []
    original_stat = Path.stat
    original_is_file = Path.is_file

    def _bad_stat(self, *args, **kwargs):
        if self.name == "corrupt.mp4":
            raise OSError("disk error")
        return original_stat(self, *args, **kwargs)

    def _bad_is_file(self, *args, **kwargs):
        # Mimic CPython 3.12: is_file() calls self.stat() and lets a
        # no-errno OSError propagate.
        if self.name == "corrupt.mp4":
            raise OSError("disk error")
        return original_is_file(self, *args, **kwargs)

    with patch.object(Path, "stat", _bad_stat), \
         patch.object(Path, "is_file", _bad_is_file), \
         patch("scanner._extract_video_thumb", return_value=None):
        records = collect_videos(tmp_path, set(), settings, failed_paths_out=failed)

    assert any(p.name == "corrupt.mp4" for p in failed)
    assert all(r.path.name != "corrupt.mp4" for r in records)
    assert any(r.path.name == "good.mp4" for r in records)


# ── progress reporting density ─────────────────────────────────────────────

def test_collect_videos_progress_every_file_for_small_collections(tmp_path):
    """With <= 20 videos, progress_cb must fire for every file."""
    from config import Settings
    from scanner import collect_videos

    n = 5
    for k in range(n):
        _make_fake_video(tmp_path, f"v{k}.mp4")

    settings = Settings(include_videos=True, video_use_thumb=False, recursive=False)
    calls = []

    def _cb(msg, current, total, stage):
        if "Indexing" in msg:
            calls.append(current)

    with patch("scanner._extract_video_thumb", return_value=None):
        collect_videos(tmp_path, set(), settings, progress_cb=_cb)

    # We expect one "Indexing" call per file
    assert len(calls) == n


# ── parallel extraction (bounded workers) ────────────────────────────────────

def test_collect_videos_parallel_extraction_no_shared_state_corruption(tmp_path):
    """Multiple cache-miss files must produce one record each with no state mixing."""
    import threading
    from config import Settings
    from scanner import collect_videos

    n = 6
    for k in range(n):
        _make_fake_video(tmp_path, f"clip{k}.mp4", size=100 + k)

    # Each call to _extract_video_thumb returns a distinct 1-pixel image
    # whose hash we can track.  Use a lock to track call count from threads.
    call_count = {"n": 0}
    lock = threading.Lock()

    def _fake_extract(path):
        with lock:
            call_count["n"] += 1
        from PIL import Image as _PIL
        return _PIL.new("RGB", (8, 8), (call_count["n"] * 10, 0, 0))

    settings = Settings(include_videos=True, video_use_thumb=True, recursive=False)
    with patch("scanner._extract_video_thumb", side_effect=_fake_extract):
        records = collect_videos(tmp_path, set(), settings)

    # All files produced a record
    assert len(records) == n
    # Extractor was called once per file
    assert call_count["n"] == n


# ── ffmpeg binary resolution ──────────────────────────────────────────────────

def test_ffmpeg_exe_prefers_bundled_imageio_binary():
    """_ffmpeg_exe() returns the imageio-ffmpeg static binary when available."""
    import scanner
    scanner._FFMPEG_EXE_CACHE = None  # reset cache
    fake_exe = r"C:\fake\imageio\ffmpeg.exe"
    fake_mod = MagicMock()
    fake_mod.get_ffmpeg_exe.return_value = fake_exe
    with patch.dict(sys.modules, {"imageio_ffmpeg": fake_mod}):
        assert scanner._ffmpeg_exe() == fake_exe
    scanner._FFMPEG_EXE_CACHE = None


def test_ffmpeg_exe_falls_back_to_path_when_package_missing():
    """_ffmpeg_exe() falls back to 'ffmpeg' on PATH if imageio-ffmpeg is absent."""
    import builtins
    import scanner
    scanner._FFMPEG_EXE_CACHE = None
    real_import = builtins.__import__

    def _no_imageio(name, *args, **kwargs):
        if name == "imageio_ffmpeg":
            raise ImportError("not installed")
        return real_import(name, *args, **kwargs)

    with patch.object(builtins, "__import__", _no_imageio):
        assert scanner._ffmpeg_exe() == "ffmpeg"
    scanner._FFMPEG_EXE_CACHE = None


def test_ffmpeg_exe_result_is_cached():
    """_ffmpeg_exe() resolves once and caches for the process lifetime."""
    import scanner
    scanner._FFMPEG_EXE_CACHE = None
    fake_mod = MagicMock()
    fake_mod.get_ffmpeg_exe.return_value = r"C:\x\ffmpeg.exe"
    with patch.dict(sys.modules, {"imageio_ffmpeg": fake_mod}):
        scanner._ffmpeg_exe()
        scanner._ffmpeg_exe()
    # get_ffmpeg_exe called only once despite two _ffmpeg_exe() calls
    assert fake_mod.get_ffmpeg_exe.call_count == 1
    scanner._FFMPEG_EXE_CACHE = None


# ── _probe_video_duration_ffmpeg ──────────────────────────────────────────────

def test_probe_duration_ffmpeg_parses_duration_from_stderr():
    """_probe_video_duration_ffmpeg must parse the Duration line from ffmpeg stderr."""
    from scanner import _probe_video_duration_ffmpeg

    fake_result = MagicMock()
    fake_result.returncode = 1  # ffmpeg -i always returns 1 (no output file)
    fake_result.stderr = b"  Duration: 00:01:23.45, start: 0.000000, bitrate: 1234 kb/s\n"

    with patch("subprocess.run", return_value=fake_result):
        dur = _probe_video_duration_ffmpeg(Path("any.mp4"))

    assert dur is not None
    assert abs(dur - 83.45) < 0.01  # 1 min 23.45 s = 83.45 s


def test_probe_duration_ffmpeg_returns_none_when_no_duration_line():
    """Must return None when ffmpeg output has no Duration field."""
    from scanner import _probe_video_duration_ffmpeg

    fake_result = MagicMock()
    fake_result.returncode = 1
    fake_result.stderr = b"Invalid data found when processing input\n"

    with patch("subprocess.run", return_value=fake_result):
        dur = _probe_video_duration_ffmpeg(Path("bad.mp4"))

    assert dur is None


def test_probe_duration_ffmpeg_returns_none_on_exception():
    """Must return None gracefully when ffmpeg subprocess raises."""
    from scanner import _probe_video_duration_ffmpeg

    with patch("subprocess.run", side_effect=FileNotFoundError):
        dur = _probe_video_duration_ffmpeg(Path("any.mp4"))

    assert dur is None


# ── _extract_video_multi_frame_hashes ────────────────────────────────────────

def test_extract_multi_frame_hashes_short_video_returns_empty():
    """Videos shorter than 0.5 s must return [] (not enough frames to sample)."""
    from scanner import _extract_video_multi_frame_hashes

    result = _extract_video_multi_frame_hashes(Path("clip.mp4"), duration=0.3)
    assert result == []


def test_extract_multi_frame_hashes_returns_correct_count():
    """Returns exactly len(positions) entries, one individual ffmpeg seek per
    position, when every seek succeeds.

    This used to try one batched call first (a single ffmpeg process, a
    `select` filter matching every timestamp in one pass) before falling
    back to individual seeks. That batch path was removed after it was
    measured silently returning fewer frames than requested on a real,
    deterministic test clip (floating-point PTS rounding), which then
    misaligned every later position -- see
    _extract_video_multi_frame_hashes' docstring. Individual seeks are the
    only path now: this test exercises exactly len(positions) subprocess
    calls, one per requested frame."""
    from scanner import _extract_video_multi_frame_hashes, _CONTENT_FRAME_POSITIONS
    from PIL import Image as _PIL

    import io as _io
    img = _PIL.new("RGB", (32, 32), (128, 64, 32))
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    call_count = [0]

    def _fake_run(args, **kwargs):
        call_count[0] += 1
        r = MagicMock()
        r.returncode = 0
        r.stdout = png_bytes
        return r

    with patch("subprocess.run", side_effect=_fake_run):
        result = _extract_video_multi_frame_hashes(Path("clip.mp4"), duration=10.0)

    assert call_count[0] == len(_CONTENT_FRAME_POSITIONS)
    assert len(result) == 5
    assert all(isinstance(h, str) for h in result)
    assert all(h != "" for h in result)


def test_extract_multi_frame_hashes_all_seeks_fail_returns_empty_strings():
    """When every individual seek returns no bytes, the result is 5 empty
    strings, not a crash -- the caller treats this the same as a failed
    extraction (see find_video_duplicates' both-failed ambiguous fallback)."""
    from scanner import _extract_video_multi_frame_hashes, _CONTENT_FRAME_POSITIONS

    call_count = [0]

    def _fake_run(args, **kwargs):
        call_count[0] += 1
        r = MagicMock()
        r.returncode = 0
        r.stdout = b""  # empty stdout -- nothing decodable
        return r

    with patch("subprocess.run", side_effect=_fake_run):
        result = _extract_video_multi_frame_hashes(Path("clip.mp4"), duration=10.0)

    assert call_count[0] == len(_CONTENT_FRAME_POSITIONS)
    assert all(h == "" for h in result)


def test_extract_multi_frame_hashes_stops_between_seeks():
    """Individual per-frame seeks now run on every cache-miss file (not just
    as a rare fallback), so Stop must still be checked between them --
    otherwise pressing Stop mid-scan would have no effect until all 5
    sequential ffmpeg calls finished."""
    from scanner import _extract_video_multi_frame_hashes

    call_count = [0]
    stop_flag = [False]

    def _fake_run(args, **kwargs):
        call_count[0] += 1
        if call_count[0] == 2:
            stop_flag[0] = True  # simulate Stop being pressed mid-extraction
        r = MagicMock()
        r.returncode = 0
        r.stdout = b""
        return r

    with patch("subprocess.run", side_effect=_fake_run):
        result = _extract_video_multi_frame_hashes(
            Path("clip.mp4"), duration=10.0, stop_flag=stop_flag)

    assert call_count[0] == 2, "must not run further seeks once Stop is set"
    assert result == ["", "", "", "", ""], "padded to the requested length regardless"


def test_collect_videos_content_fields_attached_to_records(tmp_path):
    """collect_videos always extracts content fields (duration + frame
    hashes) for a cache-miss file; they are the only signal
    find_video_duplicates uses to confirm a same-size match, so they are no
    longer conditional on a setting."""
    from config import Settings
    from scanner import collect_videos

    vid = _make_fake_video(tmp_path, "clip.mp4")
    settings = Settings(include_videos=True, video_use_thumb=True,
                        recursive=False)

    with patch("scanner._extract_video_thumb", return_value=None):
        with patch("scanner._probe_video_duration_ffmpeg", return_value=5.0):
            with patch("scanner._extract_video_multi_frame_hashes", return_value=["aabb"] * 5):
                records = collect_videos(tmp_path, set(), settings)

    assert len(records) == 1
    rec = records[0]
    assert getattr(rec, "_video_duration", "MISSING") == 5.0
    assert getattr(rec, "_video_frame_hashes", "MISSING") == ["aabb"] * 5


def test_collect_videos_content_fields_extracted_even_with_thumb_off(tmp_path):
    """video_use_thumb=False must skip the cosmetic single-frame thumb call
    but still extract duration + frame hashes -- matching no longer depends
    on the thumbnail at all, so it must never be silently starved of its
    only signal by this setting."""
    from config import Settings
    from scanner import collect_videos

    _make_fake_video(tmp_path, "clip.mp4")
    settings = Settings(include_videos=True, video_use_thumb=False,
                        recursive=False)

    with patch("scanner._extract_video_thumb") as mock_thumb:
        with patch("scanner._probe_video_duration_ffmpeg", return_value=5.0) as mock_dur:
            with patch("scanner._extract_video_multi_frame_hashes",
                      return_value=["aabb"] * 5) as mock_frames:
                records = collect_videos(tmp_path, set(), settings)

    mock_thumb.assert_not_called()
    mock_dur.assert_called_once()
    mock_frames.assert_called_once()
    assert len(records) == 1
    assert getattr(records[0], "_video_frame_hashes", "MISSING") == ["aabb"] * 5
