"""Settings must be stored where a normal user may write."""
import sys
from pathlib import Path

import config


def _install(monkeypatch, tmp_path):
    """Pretend to run from the installed app in Program Files."""
    program = tmp_path / "Program Files" / "_internal"
    program.mkdir(parents=True)
    monkeypatch.setattr(config, "__file__", str(program / "config.py"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    return program


def test_from_source_the_files_stay_next_to_the_code():
    assert config.user_data_path("settings.json") == Path(config.__file__).parent / "settings.json"


def test_installed_app_uses_appdata_and_settings_survive_a_restart(monkeypatch, tmp_path):
    program = _install(monkeypatch, tmp_path)
    path = config.user_data_path("settings.json")
    assert path == tmp_path / "Roaming" / "ImageDeduper" / "settings.json"
    s = config.Settings()
    s.threshold = 7
    config.save_settings(s, path)
    assert config.load_settings(config.user_data_path("settings.json")).threshold == 7
    assert not list(program.iterdir())


def test_older_file_next_to_the_program_is_taken_over_once(monkeypatch, tmp_path):
    program = _install(monkeypatch, tmp_path)
    (program / "scan_history.json").write_text("[1]")
    path = config.user_data_path("scan_history.json")
    assert path.read_text() == "[1]"
    path.write_text("[1, 2]")
    assert config.user_data_path("scan_history.json").read_text() == "[1, 2]"


def test_uninstaller_asks_about_the_same_folder():
    iss = (Path(__file__).parent.parent / "installer" / "installer.iss").read_text(encoding="utf-8")
    assert '#define AppDataName  "ImageDeduper"' in iss
    assert "ExpandConstant('{userappdata}\\{#AppDataName}')" in iss
