"""
tests/test_real_video_duplicates.py -- video duplicate detection on REAL video
files, decoded by the real ffmpeg.

Tests with made-up numbers once stayed green while the app grouped unrelated
videos (September 2026) and, later, while it missed every converted copy.
Everything here builds short clips with ffmpeg's own test sources and runs the
complete collect_videos -> find_video_duplicates path.

Two promises are checked from both sides:
  * copies are found, whatever was done to the file;
  * different recordings are never offered for trash.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import imagehash
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import video_match as vm
import video_scan
from config import Settings
from scanner import ImageRecord
from video_scan import collect_videos, find_video_duplicates

SECONDS = 6

# Moving pictures without any camera footage.
MOVING_A = f"mandelbrot=size=320x240:rate=10:start_scale=1:end_scale=0.05:end_pts=80,trim=duration={SECONDS}"
MOVING_B = f"life=size=80x60:rate=10:seed=7:mold=12:life_color=#ffcc55:death_color=#203060,scale=320:240,trim=duration={SECONDS}"
MOVING_C = f"testsrc2=size=320x240:rate=10:duration={SECONDS}"


def _tune(base: int, wobble: float, beat: float) -> str:
    return (f"aevalsrc='0.5*sin(2*PI*{base}*t+3*sin(2*PI*{wobble}*t))"
            f"*(0.55+0.45*sin(2*PI*{beat}*t))*lt(mod(t*{wobble}*1.7\\,1)\\,0.8)'"
            f":s=22050:d={SECONDS}")


SOUND_A = _tune(330, 0.7, 1.3)
SOUND_B = _tune(700, 1.1, 0.45)


def _ffmpeg(*args) -> None:
    p = subprocess.run([video_scan.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                        "-y", *map(str, args)], capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")


def _make(path: Path, picture: str, sound: "str | None" = None, *extra) -> Path:
    inputs = ["-f", "lavfi", "-i", picture]
    if sound:
        inputs += ["-f", "lavfi", "-i", sound]
    _ffmpeg(*inputs, "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", *extra, path)
    return path


@pytest.fixture(scope="module")
def originals(tmp_path_factory) -> "dict[str, Path]":
    d = tmp_path_factory.mktemp("originals")
    return {
        "a": _make(d / "a.mp4", MOVING_A, SOUND_A),
        "b": _make(d / "b.mp4", MOVING_B, SOUND_B),
        "silent": _make(d / "silent.mp4", MOVING_A),
    }


@pytest.fixture
def folder(tmp_path) -> Path:
    d = tmp_path / "videos"
    d.mkdir()
    return d


def _pad_to(path: Path, size: int) -> None:
    """Give two different files the same byte count; the video stays valid."""
    with open(path, "ab") as fh:
        fh.write(b"\0" * (size - path.stat().st_size))


def _same_size(*paths: Path) -> None:
    size = max(p.stat().st_size for p in paths)
    for p in paths:
        _pad_to(p, size)


def _settings(**kw) -> Settings:
    s = Settings()
    s.recursive = False
    s.scan_threads = 4
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _scan(folder: Path, library=None, **kw):
    s = _settings(**kw)
    return find_video_duplicates(
        collect_videos(folder, set(), s, library=library), s, library=library)


def _names(group) -> "list[str]":
    return [r.path.name for r in group.originals + group.previews]


# ── copies are found ──────────────────────────────────────────────────────────

class TestCopiesAreFound:
    @pytest.mark.parametrize("name,args", [
        ("messenger.mp4", ["-vf", "scale=160:-2", "-c:v", "libx264", "-crf", "34",
                           "-c:a", "aac", "-b:a", "32k", "-ac", "1"]),
        ("converted.mkv", ["-c:v", "libx264", "-crf", "24", "-c:a", "libopus"]),
        ("rewrapped.mov", ["-c", "copy"]),
        ("hevc.mp4", ["-c:v", "libx265", "-crf", "30", "-c:a", "aac",
                      "-x265-params", "log-level=error"]),
    ])
    @pytest.mark.parametrize("source", ["a", "b"])
    def test_with_sound(self, folder, originals, source, name, args):
        shutil.copy2(originals[source], folder / "original.mp4")
        _ffmpeg("-i", originals[source], *args, folder / name)
        (group,) = _scan(folder)
        assert not group.is_ambiguous
        assert set(_names(group)) == {"original.mp4", name}

    def test_lower_frame_rate(self, folder, originals):
        # 30 fps: this test picture zooms all the time, so at 10 fps the
        # neighbouring frame would really be a different crop.
        smooth = MOVING_A.replace("rate=10", "rate=30").replace("end_pts=80", "end_pts=600")
        _make(folder / "original.mp4", smooth, SOUND_A)
        _ffmpeg("-i", folder / "original.mp4", "-r", "15", "-c:a", "aac", folder / "slower.mp4")
        (group,) = _scan(folder)
        assert not group.is_ambiguous and group.originals[0].path.name == "original.mp4"

    def test_the_better_copy_is_kept(self, folder, originals):
        _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "a_small.mp4")
        shutil.copy2(originals["a"], folder / "z_original.mp4")
        (group,) = _scan(folder)
        assert group.originals[0].path.name == "z_original.mp4"

    def test_keep_oldest_is_respected(self, folder, originals):
        import os
        _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "small.mp4")
        os.utime(folder / "small.mp4", (1e9, 1e9))
        shutil.copy2(originals["a"], folder / "original.mp4")
        (group,) = _scan(folder, keep_strategy="oldest")
        assert group.originals[0].path.name == "small.mp4"

    def test_silent_moving_clip(self, folder, originals):
        shutil.copy2(originals["silent"], folder / "original.mp4")
        _ffmpeg("-i", originals["silent"], "-vf", "scale=160:-2", "-crf", "32", folder / "small.mp4")
        (group,) = _scan(folder)
        assert not group.is_ambiguous

    def test_identical_files_need_no_decoding(self, folder, originals):
        shutil.copy2(originals["a"], folder / "a.mp4")
        shutil.copy2(originals["a"], folder / "b.mp4")
        records = collect_videos(folder, set(), _settings())
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(video_scan, "_run", lambda *a: pytest.fail("ffmpeg was started"))
            (group,) = find_video_duplicates(records, _settings())
        assert not group.is_ambiguous

    def test_two_families_stay_apart(self, folder, originals):
        for k in "ab":
            shutil.copy2(originals[k], folder / f"{k}.mp4")
            _ffmpeg("-i", originals[k], "-vf", "scale=160:-2", "-c:a", "aac", folder / f"{k}_small.mp4")
        groups = _scan(folder)
        assert sorted(sorted(_names(g)) for g in groups) == [
            ["a.mp4", "a_small.mp4"], ["b.mp4", "b_small.mp4"]]
        assert len({g.group_id for g in groups}) == 2

    def test_names_in_ukrainian(self, folder, originals):
        shutil.copy2(originals["a"], folder / "відео їжак.mp4")
        _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "копія.mp4")
        assert len(_scan(folder)) == 1


# ── different recordings are left alone ───────────────────────────────────────

class TestDifferentVideosAreNeverGrouped:
    def test_same_size_and_length(self, folder, originals):
        a, b = (Path(shutil.copy2(originals[k], folder)) for k in "ab")
        _same_size(a, b)
        assert _scan(folder) == []

    @pytest.mark.parametrize("content", [True, False])
    def test_shared_intro(self, folder, content):
        """The September 2026 false positive: identical black opening, then
        something completely different, same byte count."""
        out = []
        for name, body in (("a.mp4", "testsrc"), ("b.mp4", "smptebars")):
            _ffmpeg("-f", "lavfi", "-i", "color=c=black:size=320x240:rate=10:duration=1.5",
                    "-f", "lavfi", "-i", f"{body}=size=320x240:rate=10:duration=4.5",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", folder / name)
            out.append(folder / name)
        _same_size(*out)
        assert _scan(folder, video_match_content=content) == []

    def test_same_picture_other_soundtrack(self, folder):
        _make(folder / "ukrainian.mp4", MOVING_A, SOUND_A)
        _make(folder / "english.mp4", MOVING_A, SOUND_B)
        assert _scan(folder) == []

    def test_same_soundtrack_other_picture(self, folder):
        _make(folder / "one.mp4", MOVING_A, SOUND_A)
        _make(folder / "two.mp4", MOVING_C, SOUND_A)
        assert _scan(folder) == []

    def test_shortened_copy(self, folder, originals):
        shutil.copy2(originals["a"], folder / "full.mp4")
        _ffmpeg("-i", originals["a"], "-t", "4", "-c:a", "aac", folder / "cut.mp4")
        assert _scan(folder) == []

    def test_same_scene_filmed_twice_without_sound(self, folder):
        """Tripod or security camera: the frames look alike, the recordings
        are not the same.  A small object moves along different paths."""
        for name, path in (("one.mp4", "x=20+30*t:y=40"), ("two.mp4", "x=280-40*t:y=180")):
            _ffmpeg("-f", "lavfi", "-i", f"smptebars=size=320x240:rate=10:duration={SECONDS}",
                    "-f", "lavfi", "-i", f"color=c=white:size=60x60:rate=10:duration={SECONDS}",
                    "-filter_complex", f"[0][1]overlay={path}", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", folder / name)
        assert _scan(folder) == []

    def test_a_broken_file_of_the_same_size(self, folder, originals):
        a = Path(shutil.copy2(originals["a"], folder / "a.mp4"))
        shutil.copy2(a, folder / "b.mp4")
        (folder / "broken.mp4").write_bytes(b"\0" * a.stat().st_size)
        (group,) = _scan(folder)
        assert sorted(_names(group)) == ["a.mp4", "b.mp4"] and not group.is_ambiguous


# ── doubtful pairs are shown, never confirmed ─────────────────────────────────

class TestDoubtfulPairsNeedADecision:
    @pytest.mark.parametrize("edit", [
        "crop=iw*0.8:ih*0.8", "hue=s=0", "eq=brightness=0.08"],
        ids=["cropped", "black and white", "brighter"])
    def test_edited_picture(self, folder, originals, edit):
        """Somebody's edited version is not a spare copy."""
        shutil.copy2(originals["a"], folder / "original.mp4")
        _ffmpeg("-i", originals["a"], "-vf", edit, "-c:a", "aac", folder / "edited.mp4")
        (group,) = _scan(folder)
        assert group.is_ambiguous and group.ambiguous_reason == vm.REASON_EDITED

    def test_muted_copy(self, folder, originals):
        shutil.copy2(originals["a"], folder / "original.mp4")
        _ffmpeg("-i", originals["a"], "-an", "-c:v", "copy", folder / "muted.mp4")
        (group,) = _scan(folder)
        assert group.is_ambiguous and group.ambiguous_reason == vm.REASON_MUTED
        assert group.originals[0].path.name == "original.mp4", "the one with sound is kept"

    def test_copy_with_a_silent_sound_track(self, folder, originals):
        _ffmpeg("-i", originals["a"], "-af", "volume=0", "-c:v", "libx264", "-crf", "10",
                folder / "silent.mp4")                  # newer codec run, larger file
        shutil.copy2(originals["a"], folder / "original.mp4")
        (group,) = _scan(folder)
        assert group.is_ambiguous and group.ambiguous_reason == vm.REASON_MUTED
        assert group.originals[0].path.name == "original.mp4"

    def test_same_soundtrack_but_the_second_half_is_other_footage(self, folder, originals):
        half = SECONDS / 2
        _ffmpeg("-i", originals["a"], "-i", originals["b"], "-filter_complex",
                f"[1:v]setpts=PTS-STARTPTS[o];[0:v][o]overlay=enable='gte(t,{half + 0.6})'",
                "-map", "0:a", "-c:a", "copy", "-c:v", "libx264", folder / "other_cut.mp4")
        shutil.copy2(originals["a"], folder / "original.mp4")
        assert all(g.is_ambiguous for g in _scan(folder))

    @pytest.mark.parametrize("damage", ["cut", "zeros"])
    @pytest.mark.parametrize("strategy", ["pixels", "oldest"])
    def test_broken_download_never_replaces_the_whole_file(
            self, folder, originals, damage, strategy):
        """It announces the full length and matches as far as it goes."""
        whole = folder / "whole.mp4"
        _ffmpeg("-i", originals["a"], "-c", "copy", "-movflags", "+faststart", whole)
        data = whole.read_bytes()
        keep = len(data) * 6 // 10
        part = folder / "part.mp4"
        part.write_bytes(data[:keep] + (b"\0" * (len(data) - keep) if damage == "zeros" else b""))
        os.utime(part, (1e9, 1e9))                      # the older one, too
        for group in _scan(folder, keep_strategy=strategy):
            assert group.is_ambiguous and group.originals[0].path.name == "whole.mp4"

    def test_motionless_and_silent(self, folder):
        for name, crf in (("one.mp4", "18"), ("two.mp4", "30")):
            _make(folder / name, f"smptebars=size=320x240:rate=10:duration={SECONDS}", None,
                  "-crf", crf)
        (group,) = _scan(folder)
        assert group.is_ambiguous and group.ambiguous_reason == vm.REASON_STILL

    def test_muted_copy_is_not_hidden_by_a_confirmed_group(self, folder, originals):
        """original + identical copy + muted copy: the muted one used to have
        nobody left to be paired with."""
        shutil.copy2(originals["a"], folder / "original.mp4")
        shutil.copy2(originals["a"], folder / "copy.mp4")
        _ffmpeg("-i", originals["a"], "-an", "-c:v", "copy", folder / "muted.mp4")
        sure, unsure = sorted(_scan(folder), key=lambda g: g.is_ambiguous)
        assert sorted(_names(sure)) == ["copy.mp4", "original.mp4"]
        assert "muted.mp4" in _names(unsure) and unsure.is_ambiguous
        assert unsure.originals[0].path == sure.originals[0].path, \
            "the file kept in one group must be the one kept in the other"

    def test_the_better_picture_leads_even_when_the_small_ones_have_copies(self, folder, originals):
        # Two small cropped copies confirm each other.  The original must not
        # be offered as the file to throw away.
        small = ["-vf", "crop=iw*0.92:ih*0.92,scale=160:120", "-c:a", "aac"]
        _ffmpeg("-i", originals["a"], *small, "-crf", "24", folder / "small1.mp4")
        _ffmpeg("-i", originals["a"], *small, "-crf", "30", folder / "small2.mp4")
        shutil.copy2(originals["a"], folder / "phone.mp4")
        groups = _scan(folder)
        unsure = [g for g in groups if g.is_ambiguous]
        assert [g.originals[0].path.name for g in unsure] == ["phone.mp4"]
        assert len(groups) == 2

    def test_two_unreadable_files_of_equal_size(self, folder):
        (folder / "a.mp4").write_bytes(b"\1" * 5000)
        (folder / "b.mp4").write_bytes(b"\2" * 5000)
        (group,) = _scan(folder)
        assert group.is_ambiguous and group.ambiguous_reason == vm.REASON_UNREADABLE

    def test_very_short_clips(self, folder):
        for name, src in (("a.mp4", "testsrc"), ("b.mp4", "smptebars")):
            _make(folder / name, f"{src}=size=320x240:rate=10:duration=0.3")
        _same_size(folder / "a.mp4", folder / "b.mp4")
        assert all(g.is_ambiguous for g in _scan(folder))


# ── switches ──────────────────────────────────────────────────────────────────

class TestStrictMode:
    """"Find converted copies" switched off: the two older conditions decide
    which files are compared at all."""

    @pytest.fixture
    def pair(self, folder, originals):
        shutil.copy2(originals["a"], folder / "clip.mp4")
        _ffmpeg("-i", originals["a"], "-c", "copy", folder / "clip.mkv")
        return folder

    def test_size_and_format(self, pair):
        assert _scan(pair, video_match_content=False) == []
        _same_size(pair / "clip.mp4", pair / "clip.mkv")
        assert _scan(pair, video_match_content=False) == []

    def test_size_only(self, pair):
        _same_size(pair / "clip.mp4", pair / "clip.mkv")
        (group,) = _scan(pair, video_match_content=False, video_match_format=False)
        assert not group.is_ambiguous

    def test_format_only(self, folder, originals):
        shutil.copy2(originals["a"], folder / "a.mp4")
        _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "small.mp4")
        _ffmpeg("-i", originals["a"], "-c", "copy", folder / "a.mkv")
        (group,) = _scan(folder, video_match_content=False, video_match_size=False)
        assert sorted(_names(group)) == ["a.mp4", "small.mp4"]


# ── cache, stop, broken decoding ──────────────────────────────────────────────

def test_second_scan_starts_no_ffmpeg(folder, originals, tmp_path, monkeypatch):
    """Through get_library_or_none(), as the app does it, with a new library
    object each time (Mantis #2748)."""
    import library
    lib_dir = tmp_path / "library"
    lib_dir.mkdir()
    monkeypatch.setattr(library, "get_library_dir", lambda: lib_dir)
    shutil.copy2(originals["a"], folder / "a.mp4")
    _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "small.mp4")
    first = _scan(folder, library.get_library_or_none())
    monkeypatch.setattr(video_scan, "_run", lambda *a: pytest.fail("ffmpeg was started"))
    second = _scan(folder, library.get_library_or_none())
    assert [_names(g) for g in second] == [_names(g) for g in first] and first


def test_broken_library_means_no_cache_not_a_crash(monkeypatch):
    import library

    def broken(_dir=None):
        raise OSError("disk not ready")
    monkeypatch.setattr(library.Library, "load", staticmethod(broken))
    assert library.get_library_or_none() is None


def test_failed_decode_does_not_poison_the_cache(folder, originals, tmp_path, monkeypatch):
    from library import Library
    shutil.copy2(originals["a"], folder / "a.mp4")
    _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "small.mp4")
    lib = Library(tmp_path / "lib")
    with monkeypatch.context() as m:
        m.setattr(video_scan, "read_frame", lambda *a: None)
        m.setattr(video_scan, "read_sound", lambda *a: False)
        assert _scan(folder, lib) == []
    assert len(_scan(folder, lib)) == 1


@pytest.mark.parametrize("tail, expected", [
    (b"", False), (b"\0" * 500, False), (b"\xff\xff\xff\xffsefd" + b"x" * 50, False)],
    ids=["plain", "padding", "notes of the phone"])
def test_whole_files_are_not_called_cut_off(tmp_path, originals, tail, expected):
    p = tmp_path / "a.mp4"
    p.write_bytes(originals["a"].read_bytes() + tail)
    assert video_scan.looks_cut_off(p) == expected


def test_stop_is_noticed_between_pairs(monkeypatch):
    """Hundreds of clips of one length: comparing took minutes without a look
    at the Stop button."""
    rng = np.random.default_rng(1)
    z = imagehash.ImageHash(np.zeros((8, 8), bool))
    records = [ImageRecord(
        path=Path(f"X:/none/{i}.mp4"), width=320, height=240, file_size=1000 + i, phash=z,
        dhash=z, mtime=0.0, brightness=0.0, histogram=[], is_video=True, duration=60.0,
        video=vm.VideoInfo(duration=60.0, has_audio=True, audio_done=True,
                           audio=rng.integers(40, 120, (1199, 4), dtype=np.uint8)))
        for i in range(120)]
    calls, stop, real = [], [False], vm.audio_similarity

    def counted(*a):
        calls.append(1)
        stop[0] = len(calls) == 5
        return real(*a)
    monkeypatch.setattr(vm, "audio_similarity", counted)
    assert find_video_duplicates(records, _settings(), stop_flag=stop) == []
    assert len(calls) == 5


def test_stop_while_comparing(folder, originals):
    shutil.copy2(originals["a"], folder / "a.mp4")
    _ffmpeg("-i", originals["a"], "-vf", "scale=160:-2", "-c:a", "aac", folder / "small.mp4")
    s, stop, seen = _settings(), [False], []
    records = collect_videos(folder, set(), s)

    def progress(msg, *_):
        seen.append(msg)
        if "Comparing pictures" in msg:
            stop[0] = True
    assert find_video_duplicates(records, s, progress_cb=progress, stop_flag=stop) == []
    assert not any("Checking likely copies" in m for m in seen)


# ── thumbnails ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seconds", [0.4, 3])
def test_thumbnail(folder, seconds):
    clip = _make(folder / "c.mp4", f"testsrc=size=640x480:rate=10:duration={seconds}")
    img = video_scan.video_thumbnail(clip, 200)
    assert img is not None and img.mode == "RGB" and img.size == (200, 150)
