"""
video_match.py -- decide whether two videos show the same recording.

Pure logic: arrays and numbers in, a verdict out.  Reading files is
video_scan.py's job.

How a pair is judged
--------------------
1. **Length.**  Copies of a recording have practically the same length.
2. **Sound.**  Loudness over time in four frequency bands, compared with a small
   time shift.  Survives any re-encode, and is nearly free to read.
3. **Picture.**  Small frames taken at the same moments of both videos,
   compared by correlation, so compression and small brightness differences do
   not matter.
4. **Movement.**  How the picture *changes* must agree too.  Two recordings of
   one motionless scene (a tripod, a security camera) look 95 % alike frame by
   frame, but their movement does not agree at all.
5. **Edits.**  A copy that is brighter, recoloured or cropped is somebody's
   edited version, not a duplicate to throw away; those go to review.

Numbers behind the limits (measured 2026-12-27 on 300 real phone clips, 888
pairs of different clips and 84 re-encodes of 14 clips -- messenger quality,
480p, HEVC, MKV, cropped/recoloured):

=====================  ======================  =========================
signal                 re-encoded copies        different recordings
=====================  ======================  =========================
sound correlation      0.81 - 1.00              below 0.60, bar one 1.5 s
                                                clip at 0.94
picture (median)       0.89 - 1.00              up to 0.87 (0.95 for the
                                                same scene, other moment)
movement               0.68 - 1.00              0.17 at most
=====================  ======================  =========================

=====================  ======================  =========================
signal                 re-encoded copies        3 % crop + brighter
=====================  ======================  =========================
brightness shift       2.3 levels at most       4.5 levels at least
colour shift           2.1 levels at most       (not changed)
better when zoomed     0.015 at most            0.021 at least
=====================  ======================  =========================

A verdict is ``SAME`` (offered as a duplicate), ``REVIEW`` (shown for a manual
decision, never moved automatically) or ``DIFFERENT``.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np
from PIL import Image

SAME, REVIEW, DIFFERENT = "same", "review", "different"

FRAME_SIDE = 32                 # frames are compared as 32x32 pictures
FRAME_ROWS = 48                 # 32 rows of brightness, then 16 rows of colour (YUV 4:2:0)
MAX_FRAMES = 15                 # per pair
# One loudness value every 0.05 s, each over 0.1 s.  The overlap matters:
# containers and codecs shift the sound by a few hundredths of a second, and
# without it a shift of half a window made copies look unrelated.
AUDIO_HOP_S = 0.05
AUDIO_WINDOW_S = 0.1
AUDIO_BANDS = ((60, 250), (250, 600), (600, 1100), (1100, 1900))
AUDIO_MAX_SHIFT = 10            # +-0.5 s
_AUDIO_MIN_VALUES = 16          # 0.8 s

_AUDIO_SAME = 0.80
_AUDIO_STRONG = 0.90
_AUDIO_DIFFERENT = 0.50
_PICTURE_SAME = 0.88
_PICTURE_SAME_SILENT = 0.90
_PICTURE_EDITED = 0.60
_PICTURE_HOPELESS = 0.35
_MOVE_SAME = 0.60
_MOVE_DIFFERENT = 0.30
_MOVE_MEASURABLE = 0.06         # below this the picture is standing still
_EDIT_BRIGHTNESS = 3.3
_EDIT_COLOUR = 3.3
_EDIT_ZOOM = 0.018
_ZOOMS = (0.02, 0.04, 0.06, 0.10, 0.14)     # cut off on each side

REASON_EDITED = ("Same recording, but the picture was changed "
                 "(cropped, stabilised or recoloured).")
REASON_MUTED = "Same picture, but one copy has no sound."
REASON_SOUND = "The picture matches, but the sound is not quite the same."
REASON_STILL = ("The picture barely moves and there is no sound to compare, "
                "so these could be two different recordings.")
REASON_DARK = "The sound matches, but the picture is too dark or empty to compare."
REASON_UNREADABLE = ("Same size and format, but neither file could be read "
                     "far enough to compare the contents.")


# ── what is known about one video ─────────────────────────────────────────────

@dataclass
class VideoInfo:
    """Everything read from one video file.  Filled in step by step."""
    duration: Optional[float] = None
    width: int = 0
    height: int = 0
    fps: float = 0.0
    codec: str = ""
    has_audio: bool = False
    created: str = ""
    # Loudness curve, uint8 (T, 4); None until read or when there is none.
    audio: Optional[np.ndarray] = None
    audio_start: float = 0.0
    # True once the sound was looked at, whatever came out of it.
    audio_done: bool = False
    # Which folder cache the entry belongs to, and the file time it is valid for.
    folder: str = ""
    file_mtime: float = 0.0
    # Moment in seconds -> uint8 (48, 32), see FRAME_ROWS.
    frames: "dict[float, np.ndarray]" = field(default_factory=dict)

    @property
    def readable(self) -> bool:
        return bool(self.duration)

    @property
    def usable_audio(self) -> bool:
        return self.audio is not None and len(self.audio) >= _AUDIO_MIN_VALUES


# ── length ────────────────────────────────────────────────────────────────────

def max_length_gap(duration: float) -> float:
    """How far two copies of a *duration*-second recording may differ."""
    return max(0.75, min(2.0, duration * 0.01))


def candidate_pairs(durations: "Sequence[Optional[float]]") -> "list[tuple[int, list[int]]]":
    """For every video, the later ones (by length) close enough to be a copy."""
    order = sorted((i for i, d in enumerate(durations) if d), key=lambda i: durations[i])
    out = []
    for pos, i in enumerate(order):
        limit = durations[i] + max_length_gap(durations[i])
        near = []
        for j in order[pos + 1:]:
            if durations[j] > limit:
                break
            near.append(j)
        if near:
            out.append((i, near))
    return out


# ── sound ─────────────────────────────────────────────────────────────────────

_AUDIO_SCALE = 20.0
_AUDIO_FLOOR = 7.0


def audio_window(duration: float) -> "tuple[float, float]":
    """(start, length) of the part of the sound that is read."""
    return (0.0, 60.0) if duration <= 120 else (30.0, 60.0)


def loudness_curve(samples: np.ndarray, rate: int = 4000) -> Optional[np.ndarray]:
    """Mono int16 *samples* -> uint8 loudness curve, or None when the sound
    carries nothing to compare (too short, silent, or a constant hum)."""
    n, hop = int(rate * AUDIO_WINDOW_S), int(rate * AUDIO_HOP_S)
    if len(samples) < n + hop * (_AUDIO_MIN_VALUES - 1):
        return None
    x = np.lib.stride_tricks.sliding_window_view(samples, n)[::hop]
    x = x.astype(np.float32) / 32768.0
    power = np.abs(np.fft.rfft(x * np.hanning(n).astype(np.float32), axis=1)) ** 2
    freq = np.fft.rfftfreq(n, 1 / rate)
    bands = np.stack([power[:, (freq >= lo) & (freq < hi)].sum(1)
                      for lo, hi in AUDIO_BANDS], 1)
    if np.percentile(bands.sum(1), 95) < 3e-3:      # about -70 dBFS
        return None
    curve = np.log10(bands + 1e-7)
    if curve.std(0).max() < 0.08:
        return None
    return np.clip(np.rint((curve + _AUDIO_FLOOR) * _AUDIO_SCALE), 0, 255).astype(np.uint8)


def audio_similarity(a: VideoInfo, others: "Sequence[VideoInfo]") -> np.ndarray:
    """Best correlation of *a*'s sound with each of *others* (NaN = unknown)."""
    out = np.full(len(others), np.nan, dtype=np.float32)
    if not a.usable_audio:
        return out
    # Only curves that cover the same stretch of time can be stacked together.
    by_start: "dict[float, list[int]]" = {}
    for i, o in enumerate(others):
        if o.usable_audio:
            by_start.setdefault(o.audio_start, []).append(i)
    for start, idx in by_start.items():
        begin = max(a.audio_start, start)
        ca = a.audio[round((begin - a.audio_start) / AUDIO_HOP_S):]
        cut = round((begin - start) / AUDIO_HOP_S)
        n = min([len(ca)] + [len(others[i].audio) - cut for i in idx])
        if n < _AUDIO_MIN_VALUES:
            continue
        A = ca[:n].astype(np.float32)
        B = np.stack([others[i].audio[cut:cut + n] for i in idx]).astype(np.float32)
        best = np.full(len(idx), -1.0, dtype=np.float32)
        shifts = min(AUDIO_MAX_SHIFT, n - _AUDIO_MIN_VALUES)
        for lag in range(-shifts, shifts + 1):
            x = A[max(0, lag):n + min(0, lag)]
            y = B[:, max(0, -lag):n - max(0, lag)]
            x = x - x.mean(0)
            y = y - y.mean(1, keepdims=True)
            norm = np.sqrt((x * x).sum() * (y * y).sum((1, 2))) + 1e-6
            best = np.maximum(best, np.einsum("ij,kij->k", x, y) / norm)
        out[idx] = best
    return out


# ── picture ───────────────────────────────────────────────────────────────────

def frame_step(shorter: float) -> float:
    """Distance between compared moments.  A power of two, so that videos of
    similar length use the same moments and each frame is read only once."""
    return 2.0 ** math.floor(math.log2(max(shorter, 0.05) / 8))


def frame_times(shorter: float) -> "list[float]":
    """All moments to compare for a pair whose shorter video is this long."""
    step = frame_step(shorter)
    last = int((shorter - min(0.15, shorter * 0.1)) / step)
    return [k * step for k in range(1, min(last, MAX_FRAMES) + 1)]


def quick_times(shorter: float) -> "list[float]":
    """The two moments looked at first."""
    step = frame_step(shorter)
    return [3 * step, 6 * step]


_FLAT = 2.0     # grey levels; below this a frame has no visible content


def _normalised(frame: np.ndarray) -> Optional[np.ndarray]:
    f = frame[:FRAME_SIDE].astype(np.float32)
    spread = f.std()
    if spread < _FLAT:
        return None
    return (f - f.mean()) / spread


@dataclass
class PictureMatch:
    samples: int = 0            # moments where both pictures had content
    blank: int = 0              # moments where neither had
    median: float = 0.0
    low: float = 0.0            # 20th percentile
    movement: Optional[float] = None    # None = nothing moves
    edited: bool = False        # recoloured, brightened or cropped


def _zoomed(frame: np.ndarray, cut: float) -> Optional[np.ndarray]:
    """The middle of *frame* enlarged to full size, normalised."""
    n, m = FRAME_SIDE, FRAME_SIDE * cut
    img = Image.fromarray(frame[:n]).resize(
        (n, n), Image.Resampling.BILINEAR, box=(m, m, n - m, n - m))
    return _normalised(np.asarray(img))


def _looks_edited(pairs: "list[tuple[np.ndarray, np.ndarray]]",
                  median: float) -> bool:
    n = FRAME_SIDE

    def middle(values) -> float:
        return float(np.median(list(values)))

    if middle(abs(float(a[:n].mean()) - float(b[:n].mean())) for a, b in pairs) \
            > _EDIT_BRIGHTNESS:
        return True
    colour = [np.abs(a[n:].astype(np.int16) - b[n:]).mean()
              for a, b in pairs if len(a) > n and len(b) > n]
    if colour and middle(colour) > _EDIT_COLOUR:
        return True

    # Cropped: one picture fits better against the enlarged middle of the other.
    def best_zoom(a: np.ndarray, b: np.ndarray) -> float:
        best = -1.0
        for whole, part in ((a, b), (b, a)):
            target = _normalised(part)
            for cut in _ZOOMS:
                z = _zoomed(whole, cut)
                if z is not None and target is not None:
                    best = max(best, float((z * target).mean()))
        return best

    return middle(best_zoom(a, b) for a, b in pairs[::2]) - median > _EDIT_ZOOM


def compare_pictures(a: VideoInfo, b: VideoInfo, times: "Sequence[float]",
                     look_for_edits: bool = False) -> PictureMatch:
    scores, seq_a, seq_b, pairs, blank = [], [], [], [], 0
    for t in times:
        fa, fb = a.frames.get(t), b.frames.get(t)
        if fa is None or fb is None:
            continue
        na, nb = _normalised(fa), _normalised(fb)
        if na is None and nb is None:
            blank += 1
            continue
        if na is None or nb is None:
            scores.append(0.0)
            continue
        scores.append(float((na * nb).mean()))
        seq_a.append(na)
        seq_b.append(nb)
        pairs.append((fa, fb))
    result = PictureMatch(samples=len(scores), blank=blank)
    if not scores:
        return result
    result.median = float(np.median(scores))
    result.low = float(np.percentile(scores, 20))
    if len(seq_a) >= 3:
        A, B = np.stack(seq_a), np.stack(seq_b)
        dA, dB = A - A.mean(0), B - B.mean(0)
        size_a, size_b = float((dA ** 2).mean()) ** 0.5, float((dB ** 2).mean()) ** 0.5
        if max(size_a, size_b) >= _MOVE_MEASURABLE:
            result.movement = float(
                (dA * dB).mean() / max(size_a * size_b, 1e-6))
    if look_for_edits and pairs:
        result.edited = _looks_edited(pairs, result.median)
    return result


# ── verdict ───────────────────────────────────────────────────────────────────

def judge(a: VideoInfo, b: VideoInfo, sound: float,
          picture: PictureMatch) -> "tuple[str, str]":
    """Final verdict for a pair: ``(verdict, reason)``.

    *sound* is NaN when at least one side has no usable sound.
    """
    shorter = min(a.duration or 0.0, b.duration or 0.0)
    gap = abs((a.duration or 0.0) - (b.duration or 0.0))
    p = picture
    known_sound = not math.isnan(sound)

    if known_sound and sound < _AUDIO_DIFFERENT:
        return DIFFERENT, ""

    if p.samples < 3:
        # Lens cap, black screen, a video that is mostly blank.
        if (known_sound and sound >= _AUDIO_STRONG and shorter >= 3
                and p.blank >= 3 and gap <= 0.35):
            return REVIEW, REASON_DARK
        return DIFFERENT, ""

    moves_differently = p.movement is not None and p.movement < _MOVE_DIFFERENT

    if known_sound:
        if sound >= _AUDIO_SAME and p.median >= _PICTURE_SAME and not moves_differently:
            return (REVIEW, REASON_EDITED) if p.edited else (SAME, "")
        if (sound >= _AUDIO_STRONG and p.median >= _PICTURE_EDITED
                and shorter >= 3 and gap <= 0.35):
            return REVIEW, REASON_EDITED
        if (p.median >= 0.93 and p.low >= 0.88
                and p.movement is not None and p.movement >= 0.75):
            return REVIEW, REASON_SOUND
        return DIFFERENT, ""

    # No sound to compare: the picture has to prove it alone.
    if p.median < _PICTURE_SAME_SILENT or p.low < 0.80 or moves_differently:
        return DIFFERENT, ""
    if p.movement is None:
        if gap <= 0.35 and p.median >= 0.97:
            return REVIEW, REASON_STILL
        return DIFFERENT, ""
    if p.movement < _MOVE_SAME:
        return DIFFERENT, ""
    if a.usable_audio != b.usable_audio and a.has_audio != b.has_audio:
        return REVIEW, REASON_MUTED
    return (REVIEW, REASON_EDITED) if p.edited else (SAME, "")


# ── clustering ────────────────────────────────────────────────────────────────

def cluster(n: int, verdicts: "dict[tuple[int, int], tuple[str, str]]",
            strength: "Callable[[int, int], float]",
            ) -> "tuple[list[list[int]], list[tuple[list[int], str]]]":
    """Turn pair verdicts into groups.

    Returns ``(units, review)``.  *units* are the sets of confirmed copies,
    single videos included.  *review* lists units that need a human look at
    each other, as positions in *units*, with the reason.

    Two sets are only merged when *no* pair across them was judged different
    (a pair that was never compared counts as different).  Plain "A matches B,
    B matches C" chaining would otherwise pull unrelated videos into one group
    through a shared neighbour.
    """
    def verdict(i: int, j: int) -> "tuple[str, str]":
        return verdicts.get((i, j) if i < j else (j, i), (DIFFERENT, ""))

    def merge(sets: "list[list[int]]", edges: "list[tuple[int, int]]",
              fits: "Callable[[int, int], bool]") -> "list[list[int]]":
        home = {x: s for s in sets for x in s}
        for i, j in edges:
            a, b = home[i], home[j]
            if a is b or not all(fits(x, y) for x in a for y in b):
                continue
            a += b
            for x in b:
                home[x] = a
            b.clear()
        return [sorted(s) for s in sets if s]

    def edges_of(kind: str) -> "list[tuple[int, int]]":
        return sorted((e for e, (v, _r) in verdicts.items() if v == kind),
                      key=lambda e: -strength(*e))

    units = merge([[i] for i in range(n)], edges_of(SAME),
                  lambda x, y: verdict(x, y)[0] != DIFFERENT)

    # One "please check" pair is enough to link two units: a cropped copy may
    # resemble the original but no longer its heavily compressed messenger
    # version.
    unit_of = {x: u for u, members in enumerate(units) for x in members}
    links: "dict[tuple[int, int], str]" = {}
    for i, j in edges_of(REVIEW):
        u, v = sorted((unit_of[i], unit_of[j]))
        if u != v:
            links.setdefault((u, v), verdict(i, j)[1])
    # Each review group is one unit plus everything that has to be checked
    # against it.  An edited and a muted copy both resemble the original but
    # not each other, so asking for a match between all of them lost one.
    review = []
    open_links = dict(links)
    while open_links:
        degree = Counter(u for link in open_links for u in link)
        hub = max(degree, key=lambda u: (degree[u], -u))
        members = {hub}.union(*(link for link in open_links if hub in link))
        reason = next(r for link, r in open_links.items() if hub in link)
        review.append((sorted(members), reason))
        open_links = {link: r for link, r in open_links.items()
                      if not members.issuperset(link)}
    return units, review
