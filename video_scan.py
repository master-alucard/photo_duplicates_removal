"""
video_scan.py -- find video files, read what is needed from them, group copies.

The expensive part of comparing videos is decoding, so work is done in steps
and only for files that still have a possible partner:

1. every file is probed once (length, size, codec): ~0.05 s each;
2. files whose length is close to another file's get their sound read: ~0.1 s;
3. pairs whose sound agrees get two small frames compared, then more.

Everything read is kept in the library cache, so a second scan of an unchanged
folder starts no ffmpeg process at all.  Failed reads are never cached: an
unreadable moment today (drive asleep, file still being copied) must not make
a video unmatchable for good.

video_match.py holds the rules; this module does the reading.
"""
from __future__ import annotations

import io
import math
import os
import re
import subprocess
import sys
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np

import video_match as vm
from media_formats import VIDEO_EXTENSIONS, skip_name_set, walk_files, without_links

ProgressCb = Callable[[str, int, int, str], None]

# The app ships as a windowed (console=False) build.  Without CREATE_NO_WINDOW
# Windows opens a visible console window for every ffmpeg child -- hundreds of
# them during a scan (v1.2.0 field bug).  Below-normal priority keeps the PC
# usable while several decoders run.
if sys.platform == "win32":
    NO_WINDOW = subprocess.CREATE_NO_WINDOW
    _FLAGS = NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
else:
    NO_WINDOW = _FLAGS = 0

# Seconds.  Generous on purpose: on a fully loaded PC ffmpeg alone was measured to
# need 35 to start, and a video that is given up on is a missed duplicate.
_PROBE_TIMEOUT = 60
_READ_TIMEOUT = 120             # first seek into a long 4K file on a slow drive
_MAX_WORKERS = 4                # each ffmpeg already uses several threads
_AUDIO_RATE = 4000

_ffmpeg_path: "Optional[str]" = None


# ── ffmpeg ────────────────────────────────────────────────────────────────────

def ffmpeg_exe() -> str:
    """The bundled ffmpeg (imageio-ffmpeg), or ``ffmpeg`` from PATH."""
    global _ffmpeg_path
    if _ffmpeg_path is None:
        exe = "ffmpeg"
        try:
            import imageio_ffmpeg  # type: ignore
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            pass
        _ffmpeg_path = exe
    return _ffmpeg_path


def _run(args: "list[str]", timeout: float) -> "subprocess.CompletedProcess":
    return subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-nostdin", *args],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
        creationflags=_FLAGS,
    )


def ffmpeg_works() -> bool:
    try:
        return _run(["-version"], _PROBE_TIMEOUT).returncode == 0
    except Exception:
        return False


_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_LINE = re.compile(r"^\s*Stream #.*?: Video: (\w+)(.*)$", re.M)
_SIZE = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")
_FPS = re.compile(r"([\d.]+) fps")
_ROTATION = re.compile(r"rotation of (-?\d+(?:\.\d+)?) degrees")
_CREATED = re.compile(r"creation_time\s*:\s*(\S+)")


def parse_probe(text: str) -> vm.VideoInfo:
    """Read length, size, codec ... from ``ffmpeg -i`` output."""
    info = vm.VideoInfo()
    m = _DURATION.search(text)
    if m:
        info.duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    for m in _VIDEO_LINE.finditer(text):
        if "attached pic" in m[2]:
            continue                            # cover art, not the video
        info.codec = m[1]
        size, fps = _SIZE.search(m[2]), _FPS.search(m[2])
        if size:
            info.width, info.height = int(size[1]), int(size[2])
        if fps:
            info.fps = float(fps[1])
        break
    turn = _ROTATION.search(text)
    if turn and round(abs(float(turn[1]))) % 180 == 90:
        info.width, info.height = info.height, info.width
    created = _CREATED.search(text)
    # Converters write an empty date; only a real one says "camera file".
    if created and not created[1].startswith(("1970", "1904", "0000")):
        info.created = created[1]
    info.has_audio = bool(re.search(r"Stream #.*?: Audio:", text))
    if not info.codec:
        info.duration = None                    # sound only: nothing to show
    return info


def probe(path: Path) -> vm.VideoInfo:
    """Probe *path*; ``readable`` is False when it is not a usable video."""
    try:
        # "-i" without an output always exits with an error after printing.
        result = _run(["-i", str(path)], _PROBE_TIMEOUT)
        return parse_probe(result.stderr.decode("utf-8", errors="replace"))
    except Exception:
        return vm.VideoInfo()


def read_sound(path: Path, info: vm.VideoInfo) -> bool:
    """Fill ``info.audio``.  Returns False when reading failed (try again next
    time) as opposed to "read fine, nothing to compare in it"."""
    start, length = vm.audio_window(info.duration or 0.0)
    try:
        result = _run(
            ["-loglevel", "error",
             *(["-ss", f"{start:.3f}"] if start else []), "-t", f"{length:.3f}",
             "-i", str(path), "-vn", "-sn", "-dn", "-ac", "1",
             "-ar", str(_AUDIO_RATE), "-f", "s16le", "-"], _READ_TIMEOUT)
    except Exception:
        return False
    data = result.stdout
    if not data and result.returncode != 0:
        return False
    samples = np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2")
    info.audio = vm.loudness_curve(samples, _AUDIO_RATE)
    info.audio_start = start
    info.audio_done = True
    return True


def read_frame(path: Path, moment: float) -> Optional[np.ndarray]:
    """One 32x32 frame: brightness at full, colour at half resolution.

    ffmpeg scales inside its own process, so a 4K frame costs a kilobyte of
    pipe traffic instead of a 45 MB PNG; skipping the deblocking filter saves
    another third and is invisible at this size.
    """
    n, size = vm.FRAME_SIDE, vm.FRAME_SIDE * vm.FRAME_ROWS
    try:
        result = _run(
            ["-loglevel", "error", "-skip_loop_filter", "all",
             "-ss", f"{moment:.4f}", "-i", str(path), "-frames:v", "1",
             "-an", "-sn", "-dn", "-vf",
             f"scale={n}:{n}:flags=area:out_range=tv,format=yuv420p",
             "-f", "rawvideo", "-"], _READ_TIMEOUT)
    except Exception:
        return None
    if len(result.stdout) < size:
        return None
    return np.frombuffer(result.stdout[:size], np.uint8).reshape(vm.FRAME_ROWS, n)


_MP4_FAMILY = {".mp4", ".mov", ".m4v", ".3gp", ".3g2"}


def looks_cut_off(path: Path) -> bool:
    """True when an MP4 / MOV file ends before the data its header announces.

    Reads a few bytes per section, no decoding.  Only the picture data and the
    index count: some phones add their own notes at the end of the file, and
    those are not always well formed.
    """
    if path.suffix.lower() not in _MP4_FAMILY:
        return False
    try:
        total = path.stat().st_size
        with open(path, "rb") as fh:
            pos = 0
            for _ in range(10_000):
                fh.seek(pos)
                head = fh.read(16)
                if len(head) < 8:
                    return False
                size, kind = int.from_bytes(head[:4], "big"), head[4:8]
                if size == 1 and len(head) == 16:
                    size = int.from_bytes(head[8:], "big")
                if size < 8:
                    return False                # 0 = "until the end of the file"
                if pos + size > total:
                    return kind in (b"mdat", b"moov", b"moof")
                pos += size
    except OSError:
        pass
    return False


def video_thumbnail(path: Path, max_px: int = 480):
    """A picture of the video for the review screen and the report, or None.

    Only for display: matching never looks at it.
    """
    from PIL import Image
    fit = (f"scale='min({max_px},iw)':'min({max_px},ih)'"
           ":force_original_aspect_ratio=decrease")
    for moment in ("1", "0"):                   # shorter than a second: frame 0
        try:
            result = _run(["-loglevel", "error", "-ss", moment, "-i", str(path),
                           "-frames:v", "1", "-an", "-sn", "-dn", "-vf", fit,
                           "-f", "image2pipe", "-c:v", "png", "-"], _READ_TIMEOUT)
        except FileNotFoundError:
            break
        except Exception:
            return None                         # hangs once, will hang again
        if result.returncode == 0 and result.stdout:
            img = Image.open(io.BytesIO(result.stdout))
            img.load()
            return img.convert("RGB")
    try:
        import cv2  # type: ignore              # optional, not bundled
        cap = cv2.VideoCapture(str(path))
        cap.set(cv2.CAP_PROP_POS_MSEC, 1000.0)
        ok, frame = cap.read()
        cap.release()
        if ok and frame is not None:
            img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            img.thumbnail((max_px, max_px))
            return img
    except Exception:
        pass
    return None


# ── finding files ─────────────────────────────────────────────────────────────

def _walk(folder: Path, skip_paths: "set[Path]", settings,
          lost: "Optional[list]" = None) -> "list[Path]":
    found = [path for _folder, path in walk_files(
        folder, VIDEO_EXTENSIONS, settings.recursive, skip_paths,
        skip_name_set(settings), lost)]
    return without_links(found, [str(p.resolve()) for p in found])[0]


def _workers(settings, folder: Path) -> int:
    from scanner import _resolve_thread_count
    return max(1, min(_MAX_WORKERS, _resolve_thread_count(settings, folder)))


def _stopped(stop_flag) -> bool:
    return bool(stop_flag and stop_flag[0])


def _in_parallel(jobs: list, work: Callable, workers: int, stop_flag,
                 on_done: "Optional[Callable[[object, int, int], None]]" = None) -> None:
    """Run *work* over *jobs*; Stop takes effect after the running ones."""
    if not jobs:
        return
    done, lock, total = [0], threading.Lock(), len(jobs)

    def _one(job) -> None:
        if _stopped(stop_flag):
            return
        work(job)
        # Counting and reporting under one lock keeps the counter from ever
        # going backwards on screen.
        with lock:
            done[0] += 1
            if on_done:
                on_done(job, done[0], total)

    with ThreadPoolExecutor(max_workers=min(workers, total)) as pool:
        list(pool.map(_one, jobs))


def collect_videos(
    folder: Path,
    skip_paths: "set[Path]",
    settings,
    progress_cb: "Optional[ProgressCb]" = None,
    stop_flag: "Optional[list]" = None,
    library=None,
    failed_paths_out: "Optional[list[Path]]" = None,
) -> list:
    """One ``ImageRecord`` (``is_video=True``) per video below *folder*.

    Each record carries ``video``, a :class:`video_match.VideoInfo`, plus the
    picture size and length for display.  Files that cannot be read at all, or
    that are not usable videos, are listed in *failed_paths_out*; the latter
    still get a record, because a byte-identical copy can be recognised without
    decoding anything.
    """
    import imagehash
    from library import VideoRecord
    from scanner import ImageRecord

    folder = Path(folder)
    lost: "list[Path]" = []
    paths = _walk(folder, skip_paths, settings, lost)
    total = len(paths)
    old = library.load_video_cache(str(folder)) if library is not None else {}

    entries: "list[tuple[Path, os.stat_result, Optional[vm.VideoInfo]]]" = []
    for i, path in enumerate(paths):
        if _stopped(stop_flag):
            break
        try:
            stat = path.stat()
        except Exception as exc:
            if failed_paths_out is not None:
                failed_paths_out.append(path)
            if progress_cb:
                progress_cb(f"Failed (skipped): {path.name} — {exc}",
                            i + 1, total, "Videos")
            continue
        if stat.st_size == 0:
            if progress_cb:
                progress_cb(f"Skipped (0-byte): {path.name}", i + 1, total, "Videos")
            continue
        cached = old.get(str(path))
        info = None
        if cached is not None and cached.mtime == stat.st_mtime \
                and cached.size == stat.st_size:
            info = cached.to_info()
        entries.append((path, stat, info))

    results: "dict[int, vm.VideoInfo]" = {}
    todo = [i for i, e in enumerate(entries) if e[2] is None]
    every = 1 if len(todo) <= 20 else 5

    def _probe_one(i: int) -> None:
        results[i] = probe(entries[i][0])

    def _report(i: int, done: int, count: int) -> None:
        if progress_cb and (done == 1 or done % every == 0 or done == count):
            progress_cb(f"Reading video {done}/{count}: {entries[i][0].name}",
                        done, count, "Videos")

    _in_parallel(todo, _probe_one, _workers(settings, folder), stop_flag, _report)

    zero = imagehash.ImageHash(np.zeros((8, 8), dtype=bool))
    records, fresh = [], {}
    for i, (path, stat, info) in enumerate(entries):
        if info is None:
            info = results.get(i)
            if info is None:
                continue                        # stopped before its turn
            if info.readable:
                fresh[str(path)] = VideoRecord.from_info(
                    path, stat.st_mtime, stat.st_size, info)
        if not info.readable and failed_paths_out is not None:
            failed_paths_out.append(path)
        record = ImageRecord(
            path=path, width=info.width, height=info.height,
            file_size=stat.st_size, phash=zero, dhash=zero,
            mtime=min(stat.st_mtime, stat.st_ctime), written=stat.st_mtime,
            brightness=128.0, histogram=[], is_video=True,
            duration=info.duration, video=info,
        )
        info.folder, info.file_mtime = str(folder), stat.st_mtime
        records.append(record)

    if library is not None:
        # Entries of files that are gone are dropped, but only after a scan
        # that has seen everything.
        seen = {str(p) for p in paths}
        partly = _stopped(stop_flag) or bool(lost)
        kept = {k: v for k, v in old.items()
                if k in seen or partly or os.path.exists(k)}
        if fresh or len(kept) != len(old):
            library.save_video_cache(str(folder), {**kept, **fresh})
    return records


# ── finding copies ────────────────────────────────────────────────────────────

def _quality_key(settings, same_codec: bool) -> Callable:
    """Sort key that puts the copy worth keeping first."""
    if getattr(settings, "keep_strategy", "pixels") == "oldest":
        return lambda r: (_suspect(r), r.mtime, -r.file_size)

    def key(r):
        v = r.video or vm.VideoInfo()
        # For one codec more bytes means better quality.  Across codecs it does
        # not (a converted H.264 copy is often larger than the HEVC original),
        # so there the older file goes first.
        tail = (-r.file_size, r.mtime) if same_codec else (r.mtime, -r.file_size)
        # usable_audio: a silent sound track is worth no more than none.
        return (v.suspect, -r.width * r.height, not v.usable_audio,
                not v.has_audio, -round(v.fps / 5),
                not v.created, *tail)
    return key


def _suspect(r) -> bool:
    return bool(r.video is not None and r.video.suspect)


def _ranked(members: list, settings) -> list:
    codecs = {r.video.codec for r in members if r.video is not None}
    return sorted(members, key=_quality_key(settings, len(codecs) <= 1))


class _Reader:
    """Reads sound and frames for many files, remembering what is new."""

    def __init__(self, records, settings, progress_cb, stop_flag) -> None:
        self.records = records
        self.stop_flag = stop_flag
        self.progress_cb = progress_cb
        first = Path(records[0].path).parent
        self.workers = _workers(settings, first)
        self.changed: "set[int]" = set()
        self._failed: "set[tuple[int, float]]" = set()

    def _report(self, what: str):
        def report(job, done: int, total: int) -> None:
            if self.progress_cb and (total <= 20 or done % 5 == 0 or done in (1, total)):
                i = job[0] if isinstance(job, tuple) else job
                self.progress_cb(
                    f"{what} {done}/{total}: {self.records[i].path.name}",
                    done, total, "Videos")
        return report

    def sound(self, indices) -> None:
        jobs = [i for i in sorted(indices)
                if self.records[i].video.has_audio
                and not self.records[i].video.audio_done]

        def work(i: int) -> None:
            if read_sound(self.records[i].path, self.records[i].video):
                self.changed.add(i)
        _in_parallel(jobs, work, self.workers, self.stop_flag,
                     self._report("Comparing sound"))

    def frames(self, wanted: "set[tuple[int, float]]", what: str) -> None:
        jobs = sorted(w for w in wanted
                      if w[1] not in self.records[w[0]].video.frames
                      and w not in self._failed)

        def work(job) -> None:
            i, moment = job
            frame = read_frame(self.records[i].path, moment)
            if frame is None:
                self._failed.add(job)
            else:
                self.records[i].video.frames[moment] = frame
                self.changed.add(i)
        _in_parallel(jobs, work, self.workers, self.stop_flag, self._report(what))


def _judge_pairs(records: list, pairs: "vm.CandidateRows",
                 reader: _Reader) -> "dict[tuple[int, int], tuple[str, str]]":
    """Compare the candidate pairs, cheapest evidence first."""
    infos = [r.video for r in records]
    stop = reader.stop_flag

    reader.sound(pairs.members())
    if _stopped(stop):
        return {}

    def step(what: str, done: int, total: int) -> bool:
        """Report progress; False when the user pressed Stop."""
        if reader.progress_cb and total > 50 and done % 25 == 0:
            reader.progress_cb(f"{what} {done}/{total}", done, total, "Videos")
        return not _stopped(stop)

    # Per row: one bit for each candidate that is still possible, and how well
    # the sound agrees where there is any.  Clips without sound all stay
    # possible here, so nothing bigger than a bit is kept for them.
    kept: "list[tuple[np.ndarray, dict[int, float]]]" = []
    for n, (i, near) in enumerate(pairs):
        if not step("Matching sound", n, len(pairs)):
            return {}
        sound = vm.audio_similarity(infos[i], [infos[j] for j in near])
        agrees = sound >= vm._AUDIO_DIFFERENT       # False for NaN: no sound
        kept.append((np.packbits(agrees | np.isnan(sound)),
                     {int(k): float(sound[k]) for k in np.flatnonzero(agrees)}))

    def alive() -> "Iterator[tuple[int, list[tuple[int, float]]]]":
        for (i, near), (possible, sounds) in zip(pairs, kept):
            picks = np.flatnonzero(np.unpackbits(possible, count=len(near)))
            if len(picks):
                yield i, [(near[k], sounds.get(k, math.nan)) for k in picks.tolist()]

    # The first video of a row is its shortest, so one set of moments serves
    # the whole row.
    wanted: "set[tuple[int, float]]" = set()
    for i, others in alive():
        for t in vm.quick_times(infos[i].duration):
            wanted.add((i, t))
            wanted.update((j, t) for j, _s in others)
    reader.frames(wanted, "Comparing pictures")
    if _stopped(stop):
        return {}

    likely, times = [], {}
    prepared: dict = {}
    for n, (i, others) in enumerate(alive()):
        if not step("Matching pictures", n, len(pairs)):
            return {}
        quick = vm.quick_scores(infos[i], [infos[j] for j, _s in others],
                                vm.quick_times(infos[i].duration), prepared)
        for (j, s), score in zip(others, quick):
            if score < vm._PICTURE_HOPELESS:    # False for NaN: nothing known
                continue
            moments = vm.frame_times(infos[i].duration)
            if s >= vm._AUDIO_STRONG and len(moments) > 8:
                moments = moments[::2]          # the sound already vouches
            likely.append((i, j, s))
            times[i, j] = moments
    prepared.clear()
    reader.frames({(x, t) for i, j, _s in likely for t in times[i, j] for x in (i, j)},
                  "Checking likely copies")
    if _stopped(stop):
        return {}

    for x in {x for i, j, _s in likely for x in (i, j)}:
        infos[x].cut_off = looks_cut_off(records[x].path)
    verdicts = {}
    for n, (i, j, s) in enumerate(likely):
        if not step("Judging likely copies", n, len(likely)):
            return {}
        picture = vm.compare_pictures(infos[i], infos[j], times[i, j],
                                      look_for_edits=True)
        verdict = vm.judge(infos[i], infos[j], s, picture)
        verdicts[min(i, j), max(i, j)] = verdict
        if verdict[0] != vm.DIFFERENT:
            side = vm.weaker_side(infos[i], infos[j], picture)
            if side:
                infos[i if side < 0 else j].suspect = True
    return verdicts


def _save_new_details(records: list, changed: "set[int]", library) -> None:
    """Write newly read sound and frames back to each folder's cache."""
    if library is None or not changed:
        return
    from library import VideoRecord
    by_folder: "dict[str, list]" = defaultdict(list)
    for i in changed:
        if records[i].video.folder:
            by_folder[records[i].video.folder].append(records[i])
    for folder, items in by_folder.items():
        try:
            cache = library.load_video_cache(folder)
            for record in items:
                cache[str(record.path)] = VideoRecord.from_info(
                    record.path, record.video.file_mtime, record.file_size,
                    record.video)
            library.save_video_cache(folder, cache)
        except Exception:
            pass        # a cache that cannot be written only costs time


def find_video_duplicates(
    video_records: list,
    settings,
    progress_cb: "Optional[ProgressCb]" = None,
    stop_flag: "Optional[list]" = None,
    library=None,
) -> list:
    """Group videos that are copies of each other.

    Byte-identical files are always grouped.  Beyond that:

    * ``video_match_content`` on (default): every pair of similar length is
      compared by sound and picture, so converted, compressed and resized
      copies are found whatever their format and size.
    * off: only files that share the format and / or the exact size
      (``video_match_format`` / ``video_match_size``) are compared, with the
      same checks.

    Groups that need a human decision come back with ``is_ambiguous=True`` and
    a reason; those are never moved automatically.
    """
    if not video_records:
        return []
    from exact_dupes import find_clone_map
    from scanner import DuplicateGroup

    content = bool(getattr(settings, "video_match_content", True))
    match_format = bool(getattr(settings, "video_match_format", True))
    match_size = bool(getattr(settings, "video_match_size", True))
    if not content and not match_format and not match_size:
        return []

    def bucket_of(r) -> tuple:
        if content:
            return ()
        return (r.path.suffix.lower() if match_format else "",
                r.file_size if match_size else 0)

    # ── 1. byte-identical files ───────────────────────────────────────────
    if progress_cb:
        progress_cb("Looking for identical videos…", 0, 1, "Videos")
    by_format: "dict[str, list[int]]" = defaultdict(list)
    for i, r in enumerate(video_records):
        by_format[r.path.suffix.lower() if match_format and not content else ""].append(i)
    clones: "dict[int, int]" = {}
    for indices in by_format.values():
        clones.update(find_clone_map(
            [r.path for r in video_records], candidates=indices,
            sizes=[r.file_size for r in video_records], stop_flag=stop_flag))
    if _stopped(stop_flag):
        return []
    copies: "dict[int, list[int]]" = {
        i: [i] for i in range(len(video_records)) if i not in clones}
    for i, rep in clones.items():
        copies[rep].append(i)
    reps = sorted(copies)

    # ── 2. compare the rest ───────────────────────────────────────────────
    buckets: "dict[tuple, list[int]]" = defaultdict(list)
    for i in reps:
        buckets[bucket_of(video_records[i])].append(i)

    groups: list = []

    def add(members: list, reason: "Optional[str]" = None) -> None:
        groups.append(DuplicateGroup(
            originals=members[:1], previews=members[1:], is_series=False,
            is_ambiguous=reason is not None,
            group_id=f"v{len(groups) + 1:04d}", ambiguous_reason=reason or ""))

    reader = _Reader(video_records, settings, progress_cb, stop_flag)
    review: "list[tuple[list, str]]" = []
    for members in buckets.values():
        units: "list[list[int]]" = []
        links: "list[tuple[list[int], str]]" = []
        readable = [i for i in members
                    if video_records[i].video is not None
                    and video_records[i].video.readable]
        pairs = vm.CandidateRows(
            [video_records[i].video.duration for i in readable], readable)
        if pairs:
            verdicts = _judge_pairs(video_records, pairs, reader)
            if _stopped(stop_flag):
                _save_new_details(video_records, reader.changed, library)
                return []
            for i in readable:      # exact copies share what was found out
                known = video_records[i].video
                for c in copies[i][1:]:
                    if video_records[c].video is not None:
                        video_records[c].video.audio = known.audio
                        video_records[c].video.audio_start = known.audio_start
                        video_records[c].video.suspect = known.suspect
            index = {i: n for n, i in enumerate(readable)}
            local = {tuple(sorted((index[i], index[j]))): v
                     for (i, j), v in verdicts.items()}
            infos = [video_records[i].video for i in readable]

            def closeness(x: int, y: int) -> float:
                return -abs(infos[x].duration - infos[y].duration)

            local_units, links = vm.cluster(len(readable), local, closeness)
            units = [[readable[n] for n in u] for u in local_units]
        paired = {i for u in units for i in u}
        units += [[i] for i in members if i not in paired]

        ranked = [_ranked([video_records[c] for i in u for c in copies[i]], settings)
                  for u in units]
        for files in ranked:
            if len(files) > 1:
                add(files)
        for unit_indices, reason in links:
            # One file stands for each set of confirmed copies.  Those come
            # first, so a file that is kept there is kept here as well.
            first = _ranked([ranked[u][0] for u in unit_indices if len(ranked[u]) > 1],
                            settings)
            rest = _ranked([ranked[u][0] for u in unit_indices if len(ranked[u]) == 1],
                           settings)
            # Except when a file without confirmed copies has the better
            # picture: the phone's own 4K clip is never "the copy" of what a
            # messenger made of it.
            if (first and rest and getattr(settings, "keep_strategy", "pixels") != "oldest"
                    and rest[0].width * rest[0].height > first[0].width * first[0].height):
                files = _ranked(first + rest, settings)
            else:
                files = first + rest
            # Nor is keeping a damaged or silent one ever suggested.
            sound = any(r.video.usable_audio for r in files)
            files.sort(key=lambda r: (_suspect(r), sound and not r.video.usable_audio))
            review.append((files, reason))

        # Neither file could be read, but format and size agree to the byte.
        broken: "dict[tuple, list]" = defaultdict(list)
        for files in ranked:
            r = files[0]
            if len(files) == 1 and not (r.video and r.video.readable):
                broken[(r.path.suffix.lower() if match_format else "",
                        r.file_size)].append(r)
        review += [(_ranked(b, settings), vm.REASON_UNREADABLE)
                   for b in broken.values() if len(b) > 1]

    for files, reason in review:
        add(files, reason)
    _save_new_details(video_records, reader.changed, library)
    return groups
