# Image Deduper changelog

User-facing release notes. The CI release workflow (`.github/workflows/build.yml`)
takes the GitHub Release body from this file: when tag `vX.Y.Z` is pushed, the
`## vX.Y.Z` section below becomes the release notes. Keep one section per
version, newest first, and write the section before tagging.

## v1.3.0 (2026-11-08)

### Decide once, and the app remembers
If the app pairs up two photos that are not actually the same shot, untick one
and press **Not a duplicate**. That pair stays separated in every future scan.
The decision is about those two files specifically, so it never hides a genuine
duplicate elsewhere, and it is dropped automatically if either photo is replaced
with a different one. Clear the list any time from Settings; the review screen
asks for confirmation before forgetting anything.

### Sort a whole result set in one click
The new **Keep...** menu in the review screen re-picks which copy to keep across
every group at once: newest, oldest, largest file, highest resolution or
shortest path, plus an option to swap keep and trash. Nothing moves until you
press Move Duplicates, and **Reset to scan result** always brings back what the
scan decided. With Keep all formats on, each rule keeps one copy per file
format, so a RAW is never traded away for its JPEG. Menu items that would
change nothing are disabled, and the menu stays on screen near the right edge.

### Faster on libraries full of literal copies
A folder imported twice, or a backup drive alongside the original, used to cost
a full analysis of every copy. Byte-identical files are now recognised as
identical and analysed once. On a test library that was two-thirds exact
copies, scanning took a third less time, with exactly the same results.
Libraries without copies are unaffected. Stop is honoured mid-file during this
pass, not only between files.

### Recycle Bin, if you prefer it
Removed files can now go to the operating system's Recycle Bin instead of the
app's own `trash/` folder. The folder stays the default because it is what makes
Revert work: the app knows exactly where each file went. Recycle Bin deletions
have to be restored from the Recycle Bin yourself, and the setting says so.
Settings now has a separate "Trash & Memory" section for this and for the
remembered decisions above.

### For scripting
The command-line mode can now write the whole result as JSON, including the
key settings behind it (threshold, RAW handling, keep-all-formats, recursive).
`--json -` sends it to standard output so it pipes straight into other tools.
Remembered "not a duplicate" decisions apply to command-line runs too, so a
script sees what the app sees.

### Fixed: unrelated videos were sometimes flagged as duplicates
Two videos that merely started the same way could be reported as duplicates
even with completely different content afterward. The scan now samples several
points across each video's actual length instead of one fixed moment, and video
matching is scoped to videos that share the same size and format. Groups that
are still ambiguous say why, on hover and in exports. Video matching settings
now live in Settings > Detection.

### Fixed: every scan re-extracted every video
The video hash cache existed but was never wired into the production scan
path, so repeat scans paid the full extraction cost again. Repeat scans of
unchanged videos are now fast.

### About tab
- Open-source credits now list FFmpeg (bundled through imageio-ffmpeg),
  imageio-ffmpeg, send2trash and ttkbootstrap.
- New "Support development" section linking to https://katador.net/support.
- The privacy policy card links to the online policy at
  https://katador.net/privacy/imagededuper.

### Housekeeping
- The LICENSE file ships inside the installed application.
- Release notes are now taken from this file at build time instead of being
  hardcoded in the CI workflow.

## v1.2.4 (2026-08-02)

### Fixed: Compare Scan with overlapping folders
- A file can no longer be shown as a keeper and offered for deletion at the
  same time. If the Check folder was inside the Main folder, every file in the
  inner folder counted as belonging to both, so the same photo could appear as
  the copy to keep and as a duplicate to remove.
- Overlapping folders now warn you before the scan starts and let you pick
  different folders. If you continue, files in the inner folder are treated as
  belonging to that folder only.

## v1.2.3 (2026-07-15)

- Fixed a freeze after very long scans: hashing work is now submitted in
  batches so memory stays flat on libraries of 10,000+ files.
- The review screen's video frame cache is bounded instead of growing for the
  life of the session.

## v1.2.2 (2026-07-09)

- Compare Scan's viewer and Accept now use the output folder chosen at scan
  time, not whatever the field says later.
- Command-line mode: threshold guard, clean Ctrl+C, documented revert.
- Scan progress is accurate when a phase's total changes mid-way.
- Dialogs follow the dark/light theme; long status lines are shortened in the
  middle instead of being cut off.

## v1.2.1 (2026-07-07)

- Fixed the cascade of black console windows that appeared during video scans
  of the installed application.
- Video frame extraction reports progress and honours Stop per file.
- Lower memory use while scanning videos.
- Moved duplicates always go to the output folder that was active when the
  scan ran.
- New command-line mode for scanning and moving duplicates without the UI.

## v1.2.0

### New: Merge tab
Bring photos scattered across multiple folders together in one place. Pick
your source folders and a main folder, then choose how to merge:

- **Move** moves your photos into the main folder, leaving only duplicates
  behind in the sources for easy cleanup.
- **Copy** copies unique photos into the main folder and leaves your source
  folders untouched, flagging only the duplicates within them.

Either way, you see a full preview of what will happen before any file is
touched. Nothing moves without your confirmation.

### Fixes and improvements
- Large collections with bursts of near-identical shots no longer get lumped
  into one giant false-duplicate group.
- RAW files (CR2, NEF, ARW, DNG) are no longer flagged as duplicates of their
  own JPEG exports; they are recognised as paired versions of the same shot.
- Very dark photos, like night sky shots, no longer get falsely matched to
  each other.
- Video scanning is faster on repeat scans and no longer crashes on corrupt or
  very short video files.
- Smoother scan progress display and cleaner empty-state screens.
