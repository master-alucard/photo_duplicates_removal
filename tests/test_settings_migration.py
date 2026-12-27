"""tests/test_settings_migration.py -- settings files written by older versions."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Settings, load_settings, save_settings


def _load(tmp_path, **stored) -> Settings:
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(stored), encoding="utf-8")
    return load_settings(p)


def test_defaults_find_raw_and_converted_videos():
    s = Settings()
    assert (s.use_rawpy, s.include_videos, s.video_match_content) == (True, True, True)


def test_old_raw_default_is_turned_on(tmp_path):
    s = _load(tmp_path, settings_version=1, use_rawpy=False, keep_all_formats=True)
    assert s.use_rawpy and s.video_match_content


def test_not_where_it_would_put_camera_jpegs_in_the_trash(tmp_path):
    assert not _load(tmp_path, settings_version=1, use_rawpy=False,
                     keep_all_formats=False).use_rawpy


def test_a_later_choice_is_respected(tmp_path):
    p = tmp_path / "settings.json"
    s = _load(tmp_path, settings_version=1, use_rawpy=False, keep_all_formats=True)
    s.use_rawpy = False
    save_settings(s, p)
    assert not load_settings(p).use_rawpy


@pytest.mark.parametrize("version", [0, 1])
def test_other_values_survive(tmp_path, version):
    s = _load(tmp_path, settings_version=version, threshold=9, src_folder=r"C:\x",
              video_match_size=False, dry_run=False)
    assert (s.threshold, s.src_folder, s.video_match_size, s.dry_run) == (
        9, r"C:\x", False, True)       # no switch for dry_run, see config.py
