"""
tests/test_video_match.py -- the rules that decide whether two videos are
copies (video_match.py), on made-up numbers.  No ffmpeg, no files.

Real decoded clips are covered by tests/test_real_video_duplicates.py.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

import video_match as vm
from video_match import DIFFERENT, REVIEW, SAME, PictureMatch, VideoInfo

NAN = float("nan")


def _info(duration=20.0, audio=True, **kw) -> VideoInfo:
    curve = np.zeros((200, 4), np.uint8) if audio else None
    return VideoInfo(duration=duration, has_audio=audio, audio=curve, **kw)


def _pic(median=1.0, low=None, movement=1.0, samples=10, blank=0) -> PictureMatch:
    return PictureMatch(samples=samples, blank=blank, median=median,
                        low=median if low is None else low, movement=movement)


def _judge(sound=0.95, picture=None, a=None, b=None) -> str:
    return vm.judge(a or _info(), b or _info(), sound, picture or _pic())[0]


# ── verdicts ──────────────────────────────────────────────────────────────────

class TestJudgeWithSound:
    def test_everything_agrees(self):
        assert _judge() == SAME

    @pytest.mark.parametrize("sound,median,movement", [
        (0.81, 0.89, 0.71),     # worst real messenger copy
        (0.99, 0.90, 0.68),
    ])
    def test_worst_measured_copies_still_match(self, sound, median, movement):
        assert _judge(sound, _pic(median, movement=movement)) == SAME

    @pytest.mark.parametrize("low, worst", [(0.3, 0.1), (0.98, 0.2)],
                             ids=["half replaced", "one scene replaced"])
    def test_same_soundtrack_partly_other_footage(self, low, worst):
        picture = _pic(0.99, low=low)
        picture.worst = worst
        assert vm.judge(_info(), _info(), 0.99, picture) == (REVIEW, vm.REASON_PART)

    @pytest.mark.parametrize("sign", ["ends too early", "moment missing", "sound stops"])
    def test_damaged_copy_goes_to_review(self, sign):
        good, bad, picture = _info(), _info(), _pic(0.99)
        if sign == "ends too early":
            bad.cut_off = True
        elif sign == "moment missing":
            picture.missing_b = 1
        else:
            bad.audio = bad.audio[:100]
        assert vm.judge(good, bad, 0.99, picture) == (REVIEW, vm.REASON_DAMAGED)
        assert vm.weaker_side(good, bad, picture) == 1

    def test_other_sound_means_other_video(self):
        assert _judge(0.45, _pic(0.99)) == DIFFERENT

    def test_same_sound_other_picture(self):
        # An unrelated 1.5 s pair measured 0.94 on sound alone.
        assert _judge(0.94, _pic(0.55, movement=0.1)) == DIFFERENT

    def test_edited_picture_goes_to_review(self):
        verdict, reason = vm.judge(_info(), _info(), 0.99, _pic(0.68, movement=0.55))
        assert (verdict, reason) == (REVIEW, vm.REASON_EDITED)

    def test_edited_rule_needs_equal_length(self):
        assert _judge(0.99, _pic(0.68), b=_info(20.6)) == DIFFERENT

    def test_edited_rule_needs_more_than_a_moment(self):
        assert _judge(0.99, _pic(0.68), a=_info(1.5), b=_info(1.5)) == DIFFERENT

    def test_slightly_different_sound_goes_to_review(self):
        verdict, reason = vm.judge(_info(), _info(), 0.65, _pic(0.97, movement=0.95))
        assert (verdict, reason) == (REVIEW, vm.REASON_SOUND)

    def test_same_sound_but_contradicting_movement_is_not_confirmed(self):
        assert _judge(0.85, _pic(0.95, movement=0.05)) != SAME

    def test_black_picture_goes_to_review(self):
        blank = PictureMatch(samples=0, blank=8)
        verdict, reason = vm.judge(_info(), _info(), 0.97, blank)
        assert (verdict, reason) == (REVIEW, vm.REASON_DARK)


class TestJudgeWithoutSound:
    def _j(self, picture, a=None, b=None):
        return vm.judge(a or _info(audio=False), b or _info(audio=False), NAN, picture)

    def test_picture_and_movement_agree(self):
        assert self._j(_pic(0.95, movement=0.85))[0] == SAME

    def test_same_scene_at_another_moment(self):
        # Measured: 0.95 picture match, 0.05 movement match.
        assert self._j(_pic(0.95, movement=0.05))[0] == DIFFERENT

    def test_doubtful_movement_is_not_enough(self):
        assert self._j(_pic(0.95, movement=0.45))[0] == DIFFERENT

    def test_motionless_silent_pair_is_never_confirmed(self):
        verdict, reason = self._j(_pic(0.99, movement=None))
        assert (verdict, reason) == (REVIEW, vm.REASON_STILL)

    def test_motionless_pair_of_other_length(self):
        assert self._j(_pic(0.99, movement=None),
                       b=_info(20.6, audio=False))[0] == DIFFERENT

    def test_muted_copy_goes_to_review(self):
        verdict, reason = self._j(_pic(0.98, movement=0.95), a=_info(audio=True))
        assert (verdict, reason) == (REVIEW, vm.REASON_MUTED)

    def test_a_silent_sound_track_counts_as_muted(self):
        silent = _info(audio=False)
        silent.has_audio = True
        verdict, reason = vm.judge(_info(), silent, NAN, _pic(0.98, movement=0.95))
        assert (verdict, reason) == (REVIEW, vm.REASON_MUTED)

    def test_too_few_frames(self):
        assert self._j(_pic(1.0, samples=2))[0] == DIFFERENT

    def test_one_bad_stretch_blocks_the_match(self):
        # Shared beginning, different ending.
        assert self._j(_pic(0.96, low=0.4, movement=0.9))[0] == DIFFERENT


# ── picture comparison ────────────────────────────────────────────────────────

def _frames(seed: int, times, noise=0.0) -> dict:
    rng = np.random.default_rng(seed)
    out = {}
    for t in times:
        coarse = rng.integers(0, 255, (8, 8)).astype(np.float32)
        out[t] = np.kron(coarse, np.ones((4, 4), np.float32))
    extra = np.random.default_rng(99)
    return {t: np.clip(f + extra.normal(0, noise, f.shape), 0, 255).astype(np.uint8)
            for t, f in out.items()}


class TestComparePictures:
    TIMES = vm.frame_times(20.0)

    def test_noise_and_exposure_do_not_matter(self):
        a = _info(frames=_frames(1, self.TIMES))
        brighter = {t: (f * 0.6 + 60).astype(np.uint8)
                    for t, f in _frames(1, self.TIMES, noise=8).items()}
        got = vm.compare_pictures(a, _info(frames=brighter), self.TIMES)
        assert got.median > 0.95 and got.movement > 0.95

    def test_unrelated(self):
        got = vm.compare_pictures(_info(frames=_frames(1, self.TIMES)),
                                  _info(frames=_frames(2, self.TIMES)), self.TIMES)
        assert got.median < 0.35

    def test_one_frame_missing_is_skipped(self):
        frames = _frames(1, self.TIMES)
        fewer = dict(list(frames.items())[1:])
        got = vm.compare_pictures(_info(frames=frames), _info(frames=fewer), self.TIMES)
        assert got.samples == len(self.TIMES) - 1 and got.median == pytest.approx(1)

    def test_flat_against_content_counts_as_mismatch(self):
        flat = {t: np.full((32, 32), 16, np.uint8) for t in self.TIMES}
        got = vm.compare_pictures(_info(frames=_frames(1, self.TIMES)),
                                  _info(frames=flat), self.TIMES)
        assert got.median == 0

    def test_two_black_videos_prove_nothing(self):
        flat = {t: np.full((32, 32), 16, np.uint8) for t in self.TIMES}
        got = vm.compare_pictures(_info(frames=flat), _info(frames=flat), self.TIMES)
        assert got.samples == 0 and got.blank == len(self.TIMES)

    def test_motionless_scene_has_no_movement(self):
        still = _frames(1, [1.0])[1.0]
        frames = {t: still for t in self.TIMES}
        got = vm.compare_pictures(_info(frames=frames), _info(frames=frames), self.TIMES)
        assert got.movement is None


def test_quick_scores_equal_the_full_comparison():
    times = [1.0, 2.0]
    rng = np.random.default_rng(5)

    def video(*frames):
        return VideoInfo(duration=9, frames={t: f for t, f in zip(times, frames) if f is not None})
    full = lambda: rng.integers(0, 255, (48, 32)).astype(np.uint8)
    blank = np.full((48, 32), 16, np.uint8)
    f = [full() for _ in range(4)]
    videos = [video(f[0], f[1]), video(f[0], f[2]), video(blank, f[1]), video(None, f[3]),
              video(blank, blank), video(None, None)]
    for a in videos:
        quick = vm.quick_scores(a, videos, times, {})
        for b, score in zip(videos, quick):
            slow = vm.compare_pictures(a, b, times)
            assert (np.isnan(score) if not slow.samples
                    else score == pytest.approx(slow.median, abs=1e-4))


class TestEdits:
    TIMES = vm.frame_times(20.0)

    def _compare(self, change):
        rng = np.random.default_rng(5)
        frames = {}
        for t in self.TIMES:
            smooth = np.asarray(Image.fromarray(
                rng.integers(40, 200, (6, 6)).astype(np.uint8)).resize((64, 64), Image.BICUBIC))
            frames[t] = smooth
        colour = np.full((16, 32), 120, np.uint8)

        def video(edit):
            return _info(frames={t: np.vstack([*edit(f, colour)]).astype(np.uint8)
                                 for t, f in frames.items()})
        return vm.compare_pictures(video(lambda f, c: (f[::2, ::2], c)), video(change),
                                   self.TIMES, look_for_edits=True)

    def test_plain_copy(self):
        got = self._compare(lambda f, c: (f[::2, ::2] + 1, c + 1))
        assert got.median > 0.99 and not got.edited

    @pytest.mark.parametrize("change", [
        lambda f, c: (np.clip(f[::2, ::2].astype(int) + 9, 0, 255), c),
        lambda f, c: (f[::2, ::2], c + 9),
        lambda f, c: (np.asarray(Image.fromarray(f).resize(
            (32, 32), Image.BILINEAR, box=(4, 4, 60, 60))), c),
    ], ids=["brighter", "recoloured", "cropped"])
    def test_changed_picture(self, change):
        assert self._compare(change).edited

    def test_edited_is_never_confirmed(self):
        p = PictureMatch(samples=10, median=0.95, low=0.95, movement=0.95, edited=True)
        assert _judge(0.99, p) == REVIEW
        silent = _info(audio=False)
        assert vm.judge(silent, silent, NAN, p) == (REVIEW, vm.REASON_EDITED)


class TestSampleMoments:
    @pytest.mark.parametrize("d", [0.3, 0.9, 2.0, 9.7, 31.0, 600.0, 9000.0])
    def test_inside_the_video_and_enough(self, d):
        times = vm.frame_times(d)
        assert 3 <= len(times) <= vm.MAX_FRAMES
        assert 0 < times[0] and times[-1] < d
        assert set(vm.quick_times(d)) <= set(times)

    def test_covers_most_of_the_video(self):
        for d in np.linspace(1, 400, 80):
            assert vm.frame_times(d)[-1] >= d * 0.75

    def test_similar_lengths_share_moments(self):
        assert set(vm.frame_times(20.1)) >= set(vm.frame_times(19.9))


# ── sound comparison ──────────────────────────────────────────────────────────

def _sound(seed: int, seconds=20.0, rate=4000, knots=3) -> np.ndarray:
    """Noise whose loudness wanders, like a real recording."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    level = rng.uniform(0.05, 1.0, int(seconds * knots) + 2)
    envelope = np.interp(np.linspace(0, len(level) - 1, n), np.arange(len(level)), level)
    return (rng.normal(0, 0.15, n) * envelope * 32767).clip(-32768, 32767).astype(np.int16)


class TestSound:
    def _with(self, samples, start=0.0):
        i = VideoInfo(duration=20, has_audio=True, audio=vm.loudness_curve(samples))
        i.audio_start = start
        return i

    def test_quieter_and_shifted_copy(self):
        s = _sound(1)
        copy = (np.concatenate([np.zeros(1200, np.int16), s]) * 0.4).astype(np.int16)
        got = vm.audio_similarity(self._with(s), [self._with(copy), self._with(_sound(2))])
        assert got[0] > 0.9 > 0.5 > got[1]

    @pytest.mark.parametrize("shift_ms", [10, 25, 50, 75, 240])
    def test_any_small_shift(self, shift_ms):
        """Re-wrapping a file moves the sound by a fraction of a window."""
        s = _sound(4, knots=9)
        moved = np.concatenate([np.zeros(shift_ms * 4, np.int16), s])
        assert vm.audio_similarity(self._with(s), [self._with(moved)])[0] > 0.85

    def test_a_short_third_video_does_not_change_the_answer(self):
        """All curves used to be cut to the shortest one in the row."""
        chime = _sound(9, 1.2)
        a, b = (self._with(np.concatenate([chime, _sound(seed)])) for seed in (1, 2))
        alone = vm.audio_similarity(a, [b])[0]
        got = vm.audio_similarity(a, [b, self._with(chime)])
        assert got[0] == alone < 0.5 and got[1] > 0.95

    def test_silence_and_hum_are_not_evidence(self):
        assert vm.loudness_curve(np.zeros(80000, np.int16)) is None
        t = np.arange(80000) / 4000
        hum = (np.sin(2 * np.pi * 100 * t) * 8000).astype(np.int16)
        assert vm.loudness_curve(hum) is None

    def test_too_short(self):
        assert vm.loudness_curve(_sound(1, 0.5)) is None

    def test_unknown_when_one_side_has_none(self):
        got = vm.audio_similarity(self._with(_sound(1)), [_info(audio=False)])
        assert math.isnan(got[0])

    def test_windows_of_long_and_short_videos_line_up(self):
        # 119.9 s is read from 0:00, 120.1 s from 0:30.
        s = _sound(3, 90)
        early = self._with(s[:60 * 4000])
        late = self._with(s[30 * 4000:], start=30.0)
        assert vm.audio_similarity(early, [late])[0] > 0.95
        assert vm.audio_similarity(late, [early])[0] > 0.95


# ── candidates and clusters ───────────────────────────────────────────────────

def test_candidates_by_length():
    pairs = vm.CandidateRows([10.0, 10.6, 11.6, None, 300.0, 301.9, 303.0, 900.0])
    assert {(i, j) for i, near in pairs for j in near} == {
        (0, 1), (4, 5), (5, 6)}
    assert pairs.members() == {0, 1, 4, 5, 6} and len(pairs) == 3


def test_candidate_rows_equal_a_plain_comparison_of_all_pairs():
    rng = np.random.default_rng(5)
    lengths = rng.uniform(1, 400, 300).tolist()
    names = [i + 1000 for i in range(300)]
    rows = list(vm.CandidateRows(lengths, names))
    expected = {frozenset((i + 1000, j + 1000)) for i in range(300) for j in range(i)
                if abs(lengths[i] - lengths[j]) <= vm.max_length_gap(min(lengths[i], lengths[j]))}
    assert {frozenset((i, j)) for i, near in rows for j in near} == expected
    assert vm.CandidateRows(lengths, names).members() == {i for pair in expected for i in pair}


def test_ten_thousand_clips_of_one_length_do_not_fill_the_memory():
    import tracemalloc
    tracemalloc.start()
    rows = vm.CandidateRows([3.0] * 10_000)
    pairs = sum(len(near) for _i, near in rows)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert pairs == 10_000 * 9_999 // 2
    assert peak < 5_000_000         # a list of all pairs needs about 400 MB


class TestCluster:
    @staticmethod
    def _run(n, **edges):
        verdicts = {}
        for key, kind in edges.items():
            i, j = (int(x) for x in key[1:].split("_"))
            verdicts[i, j] = (kind, "why" if kind == REVIEW else "")
        return vm.cluster(n, verdicts, lambda i, j: 0.0)

    def test_three_copies(self):
        units, review = self._run(4, e0_1=SAME, e1_2=SAME, e0_2=SAME)
        assert units == [[0, 1, 2], [3]] and review == []

    def test_no_chaining_through_a_shared_neighbour(self):
        # 0~1 and 1~2 match, 0 and 2 do not: they must not end up together.
        units, _ = self._run(3, e0_1=SAME, e1_2=SAME, e0_2=DIFFERENT)
        assert sorted(map(len, units)) == [1, 2]

    def test_never_compared_counts_as_different(self):
        units, _ = self._run(3, e0_1=SAME, e1_2=SAME)
        assert sorted(map(len, units)) == [1, 2]

    def test_review_does_not_break_up_copies(self):
        units, review = self._run(3, e0_1=SAME, e1_2=SAME, e0_2=REVIEW)
        assert units == [[0, 1, 2]] and review == []

    def test_edited_version_of_a_confirmed_group(self):
        units, review = self._run(3, e0_1=SAME, e0_2=REVIEW, e1_2=DIFFERENT)
        assert units == [[0, 1], [2]] and review == [([0, 1], "why")]

    def test_copies_that_only_resemble_the_original_stay_with_it(self):
        # 1 = original, 0 = cropped copy, 2 = muted copy.
        _, review = self._run(3, e0_1=REVIEW, e1_2=REVIEW)
        assert review == [([0, 1, 2], "why")]

    def test_review_does_not_chain(self):
        _, review = self._run(4, e0_1=REVIEW, e1_2=REVIEW, e2_3=REVIEW)
        assert review == [([0, 1, 2], "why"), ([2, 3], "why")]
