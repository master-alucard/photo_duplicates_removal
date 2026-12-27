"""
tests/test_video_scan.py -- reading videos: ffmpeg calls, probing, the folder
walk, the cache and progress reporting (video_scan.py, library.VideoRecord).

ffmpeg is replaced by fakes here.  tests/test_real_video_duplicates.py runs the
same code on real files.
"""
from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import video_scan
from config import Settings
from library import _VIDEO_CACHE_VERSION, Library, VideoRecord
from video_match import VideoInfo
from video_scan import collect_videos, parse_probe

PROBE = """
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':
  Metadata:
    creation_time   : 2026-08-13T14:39:12.000000Z
  Duration: 00:01:23.45, start: 0.000000, bitrate: 54321 kb/s
  Stream #0:0[0x1](eng): Video: hevc (Main) (hvc1 / 0x31637668), yuv420p(tv), 3840x2160, 54000 kb/s, 29.98 fps, 90k tbn (default)
      Side data:
        displaymatrix: rotation of -90.00 degrees
  Stream #0:1[0x2](eng): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 192 kb/s (default)
"""


def _settings(**kw) -> Settings:
    s = Settings()
    s.recursive = False
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _file(folder: Path, name: str, size: int = 100) -> Path:
    p = folder / name
    p.write_bytes(bytes([len(name) % 251]) * size)
    return p


def _readable(path=None) -> VideoInfo:
    return VideoInfo(duration=5.0, width=1920, height=1080, codec="h264")


# ── probing ───────────────────────────────────────────────────────────────────

class TestParseProbe:
    def test_phone_clip(self):
        i = parse_probe(PROBE)
        assert i.duration == pytest.approx(83.45)
        assert (i.width, i.height) == (2160, 3840), "stored on its side, shown upright"
        assert (i.codec, i.fps, i.has_audio) == ("hevc", 29.98, True)
        assert i.created.startswith("2026-08-13") and i.readable

    def test_upside_down_keeps_its_shape(self):
        i = parse_probe(PROBE.replace("-90.00", "180.00"))
        assert (i.width, i.height) == (3840, 2160)

    def test_no_sound(self):
        assert not parse_probe(PROBE.split("  Stream #0:1")[0]).has_audio

    def test_music_file_with_cover_is_not_a_video(self):
        i = parse_probe("  Duration: 00:03:00.00, start: 0\n"
                        "  Stream #0:0: Audio: aac, 44100 Hz\n"
                        "  Stream #0:1: Video: mjpeg, 500x500, 90k tbn (attached pic)\n")
        assert not i.readable

    def test_empty_conversion_date_is_ignored(self):
        assert parse_probe(PROBE.replace("2026-08-13", "1970-01-01")).created == ""

    @pytest.mark.parametrize("text", [
        "", "clip.mp4: Invalid data found when processing input\n",
        "  Duration: N/A, start: 0.0\n  Stream #0:0: Video: h264, 10x10\n"])
    def test_unreadable(self, text):
        assert not parse_probe(text).readable


@pytest.mark.parametrize("problem", [
    FileNotFoundError(), subprocess.TimeoutExpired("ffmpeg", 1), OSError("boom")])
def test_no_ffmpeg_or_a_hanging_one_never_raises(problem):
    info = _readable()
    info.has_audio = True
    with patch("subprocess.run", side_effect=problem), \
            patch.dict(sys.modules, {"cv2": None}):
        assert not video_scan.probe(Path("x.mp4")).readable
        assert video_scan.read_sound(Path("x.mp4"), info) is False
        assert video_scan.read_frame(Path("x.mp4"), 1.0) is None
        assert video_scan.video_thumbnail(Path("x.mp4")) is None
        assert video_scan.ffmpeg_works() is False
    assert not info.audio_done, "a failed read has to be tried again next time"


def test_no_call_opens_a_console_window():
    """The app is a windowed build: a child process without CREATE_NO_WINDOW
    flashes a black console window (v1.2.0 field bug)."""
    seen = []

    def fake(args, **kw):
        seen.append(kw)
        return MagicMock(returncode=1, stdout=b"", stderr=b"")

    with patch("subprocess.run", side_effect=fake), \
            patch.dict(sys.modules, {"cv2": None}):
        video_scan.probe(Path("x.mp4"))
        video_scan.read_sound(Path("x.mp4"), _readable())
        video_scan.read_frame(Path("x.mp4"), 1.0)
        video_scan.video_thumbnail(Path("x.mp4"))
    assert len(seen) == 5                           # the thumbnail tries twice
    if sys.platform == "win32":
        assert all(k["creationflags"] & subprocess.CREATE_NO_WINDOW for k in seen)
    assert all(k["timeout"] for k in seen)


class TestFfmpegPath:
    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        monkeypatch.setattr(video_scan, "_ffmpeg_path", None)

    def test_bundled_one_first_and_resolved_once(self):
        mod = MagicMock()
        mod.get_ffmpeg_exe.return_value = r"C:\x\ffmpeg.exe"
        with patch.dict(sys.modules, {"imageio_ffmpeg": mod}):
            assert video_scan.ffmpeg_exe() == r"C:\x\ffmpeg.exe"
            video_scan.ffmpeg_exe()
        assert mod.get_ffmpeg_exe.call_count == 1

    def test_falls_back_to_path(self):
        real = builtins.__import__

        def no_package(name, *a, **kw):
            if name == "imageio_ffmpeg":
                raise ImportError
            return real(name, *a, **kw)
        with patch.object(builtins, "__import__", no_package):
            assert video_scan.ffmpeg_exe() == "ffmpeg"


# ── finding files ─────────────────────────────────────────────────────────────

class TestCollect:
    def test_record_fields(self, tmp_path):
        _file(tmp_path, "a.mp4")
        with patch("video_scan.probe", side_effect=_readable):
            (r,) = collect_videos(tmp_path, set(), _settings())
        assert r.is_video and r.duration == 5.0
        assert r.dim_label() == "1920x1080  0:05"

    def test_other_files_and_empty_files_are_skipped(self, tmp_path):
        good = _file(tmp_path, "good.MP4")
        _file(tmp_path, "photo.jpg")
        (tmp_path / "empty.mp4").write_bytes(b"")
        with patch("video_scan.probe", side_effect=_readable) as probe:
            records = collect_videos(tmp_path, set(), _settings())
        assert [r.path for r in records] == [good] and probe.call_count == 1

    def test_subfolders_skip_paths_and_skip_names(self, tmp_path):
        for d in ("in", "trash", "node_modules"):
            (tmp_path / d).mkdir()
            _file(tmp_path / d, "v.mp4")
        s = _settings(recursive=True, skip_names="node_modules")
        with patch("video_scan.probe", side_effect=_readable):
            records = collect_videos(tmp_path, {(tmp_path / "trash").resolve()}, s)
        assert [r.path.parent.name for r in records] == ["in"]

    @pytest.mark.parametrize("is_file_raises", [False, True])
    def test_file_on_a_failing_drive_is_reported(self, tmp_path, is_file_raises):
        """Python 3.12's is_file() lets some OSErrors through; neither that nor
        a failing stat() may end the scan."""
        _file(tmp_path, "bad.mp4")
        _file(tmp_path, "good.mp4")
        real_stat, real_is_file = Path.stat, Path.is_file

        def stat(self, *a, **kw):
            if self.name == "bad.mp4":
                raise OSError("disk error")
            return real_stat(self, *a, **kw)

        def is_file(self, *a, **kw):
            if is_file_raises and self.name == "bad.mp4":
                raise OSError("disk error")
            return True if self.name == "bad.mp4" else real_is_file(self, *a, **kw)

        failed, messages = [], []
        with patch.object(Path, "stat", stat), patch.object(Path, "is_file", is_file), \
                patch("video_scan.probe", side_effect=_readable):
            records = collect_videos(
                tmp_path, set(), _settings(), failed_paths_out=failed,
                progress_cb=lambda m, *a: messages.append(m))
        assert [p.name for p in failed] == ["bad.mp4"]
        assert [r.path.name for r in records] == ["good.mp4"]
        assert any("Failed" in m and "bad.mp4" in m for m in messages)

    def test_unreadable_video_is_reported_but_keeps_its_record(self, tmp_path):
        _file(tmp_path, "odd.mp4")
        failed = []
        with patch("video_scan.probe", return_value=VideoInfo()):
            records = collect_videos(tmp_path, set(), _settings(), failed_paths_out=failed)
        assert len(records) == 1 and [p.name for p in failed] == ["odd.mp4"]

    def test_many_files_in_parallel_keep_their_own_data(self, tmp_path):
        for k in range(12):
            _file(tmp_path, f"v{k:02d}.mp4", 100 + k)
        with patch("video_scan.probe",
                   side_effect=lambda p: VideoInfo(duration=float(p.stat().st_size))):
            records = collect_videos(tmp_path, set(), _settings(scan_threads=4))
        assert len(records) == 12
        assert all(r.duration == r.file_size for r in records)

    def test_progress_for_every_file_and_never_backwards(self, tmp_path):
        for k in range(7):
            _file(tmp_path, f"v{k}.mp4", 100 + k)
        seen = []
        with patch("video_scan.probe", side_effect=_readable):
            collect_videos(tmp_path, set(), _settings(scan_threads=4),
                           progress_cb=lambda m, done, total, phase: seen.append(done))
        assert seen == list(range(1, 8))

    def test_stop(self, tmp_path):
        for k in range(5):
            _file(tmp_path, f"v{k}.mp4")
        with patch("video_scan.probe", side_effect=_readable) as probe:
            assert collect_videos(tmp_path, set(), _settings(), stop_flag=[True]) == []
        probe.assert_not_called()


# ── cache ─────────────────────────────────────────────────────────────────────

def _full_info() -> VideoInfo:
    rng = np.random.default_rng(1)
    i = VideoInfo(duration=12.5, width=1080, height=1920, fps=29.97, codec="hevc",
                  has_audio=True, created="2026-01-01T00:00:00Z")
    i.audio = rng.integers(0, 255, (125, 4)).astype(np.uint8)
    i.audio_done = True
    i.frames = {1.5: rng.integers(0, 255, (48, 32)).astype(np.uint8)}
    return i


class TestCache:
    def test_everything_survives_the_disk(self, tmp_path):
        info = _full_info()
        Library(tmp_path).save_video_cache(
            r"C:\v", {r"C:\v\a.mp4": VideoRecord.from_info(r"C:\v\a.mp4", 1.0, 2, info)})
        back = Library(tmp_path).load_video_cache(r"C:\v")[r"C:\v\a.mp4"].to_info()
        assert (back.duration, back.width, back.codec, back.created) == (
            12.5, 1080, "hevc", info.created)
        np.testing.assert_array_equal(back.audio, info.audio)
        np.testing.assert_array_equal(back.frames[1.5], info.frames[1.5])

    def test_missing_or_damaged_cache_file(self, tmp_path):
        lib = Library(tmp_path)
        assert lib.load_video_cache(r"C:\none") == {}
        lib.save_video_cache(r"C:\v", {})
        lib._video_cache_path(lib._norm(r"C:\v")).write_text("{oops", encoding="utf-8")
        assert lib.load_video_cache(r"C:\v") == {}

    def test_entry_of_an_older_version_is_read_again(self):
        """v2 kept failed reads (five empty strings) as if they were results,
        so such a video could never match anything again."""
        old = VideoRecord.from_dict({
            "path": "a.mp4", "mtime": 1.0, "size": 5, "phash": "", "duration": 9.0,
            "frame_hashes": ["", "", "", "", ""]})
        assert old.to_info() is None

    def test_damaged_entry_is_read_again(self):
        r = VideoRecord.from_info("a.mp4", 1.0, 5, _full_info())
        r.frames = {"1.5": "AAAA"}
        assert r.to_info() is None

    def test_an_older_app_can_still_read_the_file(self, tmp_path):
        lib = Library(tmp_path)
        lib.save_video_cache(r"C:\v", {"a": VideoRecord.from_info("a", 1.0, 2, _full_info())})
        entry = json.loads(lib._video_cache_path(lib._norm(r"C:\v")).read_text())["files"]["a"]
        assert {"path", "mtime", "size", "duration"} <= entry.keys()     # its required keys
        assert entry["schema"] == _VIDEO_CACHE_VERSION

    def test_is_stale(self, tmp_path):
        p = _file(tmp_path, "a.mp4")
        st = p.stat()
        assert not VideoRecord("a", st.st_mtime, st.st_size).is_stale(p)
        assert VideoRecord("a", st.st_mtime, st.st_size + 1).is_stale(p)
        assert VideoRecord("a", st.st_mtime, st.st_size).is_stale(tmp_path / "gone.mp4")

    def _scan(self, folder, lib, answer=_readable):
        with patch("video_scan.probe", side_effect=answer) as probe:
            records = collect_videos(folder, set(), _settings(), library=lib)
        return records, probe.call_count

    def test_unchanged_files_are_not_read_twice(self, tmp_path):
        v, lib = tmp_path / "v", Library(tmp_path / "lib")
        v.mkdir()
        a = _file(v, "a.mp4")
        _file(v, "b.mp4", 200)
        assert self._scan(v, lib)[1] == 2
        assert self._scan(v, lib)[1] == 0
        a.write_bytes(b"changed and longer" * 20)
        assert self._scan(v, lib)[1] == 1

    def test_failed_read_is_tried_again(self, tmp_path):
        v, lib = tmp_path / "v", Library(tmp_path / "lib")
        v.mkdir()
        _file(v, "a.mp4")
        self._scan(v, lib, lambda p: VideoInfo())
        records, calls = self._scan(v, lib)
        assert calls == 1 and records[0].video.readable

    def test_deleted_files_leave_the_cache(self, tmp_path):
        v, lib = tmp_path / "v", Library(tmp_path / "lib")
        v.mkdir()
        gone = _file(v, "a.mp4")
        _file(v, "b.mp4")
        self._scan(v, lib)
        gone.unlink()
        self._scan(v, lib)
        assert [Path(k).name for k in lib.load_video_cache(str(v))] == ["b.mp4"]
