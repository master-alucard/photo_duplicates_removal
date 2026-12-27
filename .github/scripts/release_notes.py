"""
release_notes.py -- build the GitHub Release body from docs/CHANGELOG.md.

Usage:
    python .github/scripts/release_notes.py <version> <changelog> <output>

<version> is the tag with or without a leading "v" (v1.3.0, 1.3.0,
v1.3.0-rc1). Pre-release suffixes are ignored when looking up the section, so
v1.3.0-rc1 uses the "## v1.3.0" section.

The matching "## vX.Y.Z ..." section is copied verbatim and an installation
footer is appended. If the section is missing the release still ships, with a
generic body and a GitHub Actions warning, so a forgotten changelog entry does
not block a build that already passed tests.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


def normalise_version(tag: str) -> tuple[str, str]:
    """Return (display_version, lookup_version) for a tag string."""
    display = tag.strip().lstrip("vV")
    lookup = display.split("-", 1)[0].split("+", 1)[0]
    return display, lookup


def extract_section(changelog: str, version: str) -> str | None:
    """Return the body of the "## v<version>" section, or None if absent."""
    heading = re.compile(r"^##\s+v?" + re.escape(version) + r"(?=\s|$)", re.MULTILINE)
    match = heading.search(changelog)
    if match is None:
        return None
    # Skip the rest of the heading line (date, labels) so only the body is kept.
    eol = changelog.find("\n", match.end())
    start = len(changelog) if eol == -1 else eol + 1
    next_heading = re.compile(r"^## ", re.MULTILINE)
    nxt = next_heading.search(changelog, start)
    end = nxt.start() if nxt else len(changelog)
    return changelog[start:end].strip("\r\n").strip()


def installation_footer(version: str) -> str:
    return (
        "---\n\n"
        "## Installation\n"
        f"Download **ImageDeduper-Setup-{version}.exe** below and run it. "
        "Windows asks for administrator permission during installation.\n\n"
        "**Includes:** Python runtime and all dependencies (Pillow, imagehash, "
        "rawpy + LibRaw, piexif, PyWavelets, NumPy, SciPy, ttkbootstrap, "
        "send2trash, FFmpeg via imageio-ffmpeg). No separate Python installation "
        "needed."
    )


def build_body(changelog: str, tag: str) -> tuple[str, bool]:
    """Return (release_body, found). found is False when the fallback was used."""
    display, lookup = normalise_version(tag)
    section = extract_section(changelog, lookup)
    header = f"## What's new in {display}\n\n"
    if section:
        return header + section + "\n\n" + installation_footer(display), True
    fallback = (
        header
        + "See the commit history for this release. "
        + "(No changelog section was found for this version.)"
        + "\n\n"
        + installation_footer(display)
    )
    return fallback, False


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    tag, changelog_path, output_path = argv[1], Path(argv[2]), Path(argv[3])
    changelog = changelog_path.read_text(encoding="utf-8") if changelog_path.exists() else ""
    body, found = build_body(changelog, tag)
    output_path.write_text(body, encoding="utf-8")
    if not found:
        print(
            f"::warning::No '## v{normalise_version(tag)[1]}' section in "
            f"{changelog_path}; release published with generic notes."
        )
    else:
        print(f"Release notes for {tag} written to {output_path} ({len(body)} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
