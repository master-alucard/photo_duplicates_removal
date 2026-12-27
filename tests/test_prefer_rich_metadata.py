""""Prefer rich metadata" decides between equally good copies (#3996)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Settings
from scanner import collect_images, find_groups


def _photo(path: Path, tags: int, quality: int) -> Path:
    small = np.random.default_rng(1).integers(0, 255, (12, 16, 3), dtype="uint8")
    exif = Image.Exif()
    # Make, Model, Software, DateTime, Artist, Copyright ...
    for tag in [0x010F, 0x0110, 0x0131, 0x0132, 0x013B, 0x8298, 0x010E, 0x013C][:tags]:
        exif[tag] = "2020:01:01 10:00:00" if tag == 0x0132 else "text"
    Image.fromarray(small).resize((1200, 900), Image.BICUBIC).save(
        path, quality=quality, exif=exif)
    return path


def _kept(folder: Path, forget: bool = False, **settings) -> str:
    s = Settings()
    for name, value in settings.items():
        setattr(s, name, value)
    records = collect_images(folder, set(), s)
    if forget:                  # entries saved while nothing was counted
        for r in records:
            r.metadata_count = 0
    (group,), _ = find_groups(records, s)
    assert len(group.originals) == len(group.previews) == 1
    return group.originals[0].path.name


@pytest.mark.parametrize("forget", [False, True])
def test_the_copy_with_metadata_stays(tmp_path, forget):
    _photo(tmp_path / "camera.jpg", 8, 88)
    _photo(tmp_path / "messenger.jpg", 0, 95)       # larger, but stripped
    assert _kept(tmp_path, forget) == "camera.jpg"
    assert _kept(tmp_path, forget, collect_metadata=False) == "camera.jpg"
    assert _kept(tmp_path, forget, prefer_rich_metadata=False) == "messenger.jpg"


def test_a_tag_more_does_not_beat_the_better_file(tmp_path):
    _photo(tmp_path / "camera.jpg", 7, 95)
    _photo(tmp_path / "compressed.jpg", 8, 70)
    assert _kept(tmp_path) == "camera.jpg"


def test_resolution_still_comes_first(tmp_path):
    _photo(tmp_path / "small.jpg", 8, 95)
    with Image.open(tmp_path / "small.jpg") as img:
        exif = img.getexif()
        img.resize((600, 450)).save(tmp_path / "small.jpg", quality=95, exif=exif)
    _photo(tmp_path / "large.jpg", 0, 90)
    assert _kept(tmp_path) == "large.jpg"
