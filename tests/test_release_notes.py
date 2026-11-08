"""
Tests for .github/scripts/release_notes.py, the CI step that builds the
GitHub Release body from docs/CHANGELOG.md.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "release_notes.py"
CHANGELOG = ROOT / "docs" / "CHANGELOG.md"


@pytest.fixture(scope="module")
def rn():
    spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SAMPLE = """# Changelog

Intro paragraph.

## v1.3.0 (2026-11-08)

### Feature A
Text A.

## v1.2.4 (2026-08-02)

Text B.
"""


class TestExtractSection:
    def test_picks_only_the_requested_section(self, rn):
        body = rn.extract_section(SAMPLE, "1.3.0")
        assert body.startswith("### Feature A")
        assert "Text A." in body
        assert "Text B." not in body
        assert "v1.2.4" not in body

    def test_last_section_runs_to_end_of_file(self, rn):
        assert rn.extract_section(SAMPLE, "1.2.4") == "Text B."

    def test_missing_version_returns_none(self, rn):
        assert rn.extract_section(SAMPLE, "1.2.5") is None

    def test_version_match_is_exact_not_prefix(self, rn):
        # "1.3" must not match "## v1.3.0"
        assert rn.extract_section(SAMPLE, "1.3") is None


class TestBuildBody:
    def test_tag_prefix_and_prerelease_suffix(self, rn):
        body, found = rn.build_body(SAMPLE, "v1.3.0-rc1")
        assert found
        assert body.startswith("## What's new in 1.3.0-rc1")
        assert "Text A." in body
        assert "ImageDeduper-Setup-1.3.0-rc1.exe" in body

    def test_fallback_when_section_missing(self, rn):
        body, found = rn.build_body(SAMPLE, "v9.9.9")
        assert not found
        assert "No changelog section" in body
        assert "ImageDeduper-Setup-9.9.9.exe" in body


class TestCli:
    def test_writes_output_file(self, rn, tmp_path):
        changelog = tmp_path / "CHANGELOG.md"
        changelog.write_text(SAMPLE, encoding="utf-8")
        out = tmp_path / "notes.md"
        rc = rn.main(["release_notes.py", "v1.3.0", str(changelog), str(out)])
        assert rc == 0
        text = out.read_text(encoding="utf-8")
        assert "Feature A" in text and "Text B." not in text

    def test_missing_changelog_file_still_writes_fallback(self, rn, tmp_path, capsys):
        out = tmp_path / "notes.md"
        rc = rn.main(["release_notes.py", "v1.3.0", str(tmp_path / "nope.md"), str(out)])
        assert rc == 0
        assert out.exists()
        assert "::warning::" in capsys.readouterr().out

    def test_bad_arg_count(self, rn):
        assert rn.main(["release_notes.py"]) == 2


class TestRealChangelog:
    """The shipped docs/CHANGELOG.md must carry the version the app reports."""

    def test_current_app_version_has_a_section(self, rn):
        sys.path.insert(0, str(ROOT))
        try:
            from about_tab import APP_VERSION
        finally:
            sys.path.pop(0)
        changelog = CHANGELOG.read_text(encoding="utf-8")
        section = rn.extract_section(changelog, APP_VERSION)
        assert section, f"docs/CHANGELOG.md has no '## v{APP_VERSION}' section"
        assert len(section) > 200
