""" "Keep all formats": one full-size copy of every file type stays."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from config import Settings
from media_formats import format_of
from scan_pipeline import reclassify_compare_groups
from scanner import collect_images, find_groups


def _picture(seed: int = 1, size=(1200, 900)) -> Image.Image:
    small = np.random.default_rng(seed).integers(0, 255, (12, 16, 3), dtype="uint8")
    return Image.fromarray(small).resize(size, Image.BICUBIC)


def _scan(*folders: Path, keep: bool, **settings):
    s = Settings()
    s.keep_all_formats = keep
    for name, value in settings.items():
        setattr(s, name, value)
    kept: list = []
    records = [r for f in folders for r in collect_images(f, set(), s)]
    return find_groups(records, s, kept_formats_out=kept)[0], kept


def _names(records) -> "list[str]":
    return sorted(r.path.name for r in records)


@pytest.mark.parametrize("other", ["a.png", "a.webp", "a.tif", "a.bmp"])
def test_two_formats_of_one_photo_both_stay(tmp_path, other):
    _picture().save(tmp_path / "a.jpg", quality=95)
    _picture().save(tmp_path / other, lossless=True)      # lossless: WebP only
    groups, kept = _scan(tmp_path, keep=True)
    assert groups == []
    assert [_names(k) for k in kept] == [sorted(["a.jpg", other])]


def test_with_the_option_off_only_one_stays(tmp_path):
    _picture().save(tmp_path / "a.jpg", quality=95)
    _picture().save(tmp_path / "a.png")
    groups, kept = _scan(tmp_path, keep=False)
    assert [(len(g.originals), len(g.previews)) for g in groups] == [(1, 1)]
    assert kept == []


@pytest.mark.parametrize("no_series", [False, True])
def test_copies_in_the_same_format_still_go(tmp_path, no_series):
    _picture().save(tmp_path / "a.jpg", quality=95)
    _picture().save(tmp_path / "copy.jpg", quality=80)
    _picture().save(tmp_path / "a.png")
    _picture(size=(300, 225)).save(tmp_path / "thumb.png")
    (group,), _ = _scan(tmp_path, keep=True, disable_series_detection=no_series)
    assert _names(group.originals) == ["a.jpg", "a.png"]
    assert _names(group.previews) == ["copy.jpg", "thumb.png"]


def test_small_previews_go_in_every_format(tmp_path):
    _picture().save(tmp_path / "a.jpg", quality=95)
    small = _picture(size=(300, 225))
    for name in ("t1.jpg", "t2.jpg", "t1.png", "t2.png"):
        small.save(tmp_path / name)
    (group,), _ = _scan(tmp_path, keep=True)
    assert _names(group.originals) == ["a.jpg"]
    assert _names(group.previews) == ["t1.jpg", "t1.png", "t2.jpg", "t2.png"]


def test_jpg_and_jpeg_are_the_same_format(tmp_path):
    _picture().save(tmp_path / "a.jpg", quality=95)
    _picture().save(tmp_path / "b.jpeg", quality=80)
    (group,), _ = _scan(tmp_path, keep=True)
    assert len(group.originals) == len(group.previews) == 1
    assert format_of(Path("x.JPEG")) == format_of(Path("x.jpg"))
    assert format_of(Path("x.tiff")) == format_of(Path("x.tif"))
    assert format_of(Path("x.heif")) == format_of(Path("x.heic"))
    assert format_of(Path("x.png")) != format_of(Path("x.jpg"))


@pytest.mark.parametrize("keep, offered", [(True, ["a.jpg", "b.png"]),
                                           (False, ["a.jpg", "a.png", "b.png"])])
def test_compare_scan_keeps_a_format_that_main_does_not_have(tmp_path, keep, offered):
    main, check = tmp_path / "main", tmp_path / "check"
    main.mkdir(), check.mkdir()
    _picture().save(main / "a.jpg", quality=95)
    _picture().save(check / "a.jpg", quality=80)
    _picture().save(check / "a.png")
    (check / "b.png").write_bytes((check / "a.png").read_bytes())
    groups, _ = _scan(main, check, keep=keep)
    (group,), _ = reclassify_compare_groups(groups, main, check, keep)
    got = _names(group.previews)
    # Either of the two identical PNG files may be the one that stays.
    assert [n.replace("b.png", "a.png") for n in got] == [
        n.replace("b.png", "a.png") for n in offered]


def test_converted_videos_are_still_offered(tmp_path):
    """The option is about photos; a converted clip is a duplicate."""
    from scanner import DuplicateGroup, ImageRecord  # noqa: F401
    from types import SimpleNamespace as NS
    main, check = tmp_path / "main", tmp_path / "check"
    main.mkdir(), check.mkdir()

    def clip(p):
        return NS(path=p, width=1920, height=1080, is_video=True)
    group = NS(originals=[clip(check / "v.mov")], previews=[clip(main / "v.mp4")],
               is_ambiguous=False, ambiguous_reason="")
    (g,), _ = reclassify_compare_groups([group], main, check, True)
    assert _names(g.previews) == ["v.mov"]
