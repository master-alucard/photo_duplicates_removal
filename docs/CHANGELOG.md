# Image Deduper changelog

User-facing release notes. The CI release workflow (`.github/workflows/build.yml`)
takes the GitHub Release body from this file: when tag `vX.Y.Z` is pushed, the
`## vX.Y.Z` section below becomes the release notes. Keep one section per
version, newest first, and write the section before tagging.

## v1.4.6 (not released yet)

- **Review:** clicking a unique photo no longer draws a red outline. The outline did
  nothing: the button it belonged to was taken out in an earlier version. The ticks
  for **Calibrate from Review** work as before.
- **About tab:** it now names the licence, MIT, and no longer says "All rights
  reserved". The privacy link opens the new address,
  https://katador.net/imagededuper/privacy/.
- Questions about the app and about privacy now go to one address,
  support@katador.net.

## v1.4.5 (2026-12-28)

This version fixes a case in which Merge could move a photo out of your main
folder. Please update.

### Fixed: photos of the main folder in Merge
- **Move Duplicates** in the report of a merge could move a photo of the main folder
  to the trash, and **Revert Merge** did not find it. The report now only offers the
  duplicates in the source folders. They go to the same trash folder as with **Move
  Duplicates to Trash**, and **Revert Merge** brings them back.
- **Change Folder** is therefore greyed out in the report of a merge. In the reports
  of a scan it works as before.

### Undo
- **Revert All** still works after you close and reopen the app: the result comes
  back together with its undo list.
- **Compare Scan** has its own **Revert All** button.
- **Merge** has a **Revert Merge** button. It moves the files of the last merge
  back to where they were. Files that were copied stay in both places. Click it again
  for the merge before, for example when you stopped a merge and started it again.
- **Revert Last Run** in Organize by Date can go back further in the same way.
- **Revert All** also knows the files of a move that was cut short, for example
  because the app was closed or a drive was disconnected.
- What you have unticked in the review stays unticked after you reopen the app, so
  **Move Duplicates** does not take it.
- After **Revert Last Run** in Organize by Date, the scan result on screen is up to
  date and its files can be moved again.
- When files were edited or replaced since a merge or an Organize run, the question
  before the revert says how many.
- When a photo comes back under another name because its own is taken, its XMP or
  AAE edit file gets the same name.
- The result of a move or a revert is shown at once, before the HTML report is
  written again.

### Merge
- The two modes are now called **Move** and **Copy**. They were "Destructive" and
  "Non-destructive" and do the same as before.
- The help text says what Copy mode does with duplicates: they go to the trash
  folder in this mode too.
- After a merge, saved scan results are updated in one step, which is faster with
  many files.
- **Stop** during the merge scan ends it. Before, the tab was blocked until the app was
  started again. **Pause** has no effect during that scan and is greyed out.
- A stopped merge says how far it came, for example "Stopped: 3 of 6 files moved".
- When a drive is missing, the app asks for it while it is missing, also when it moves
  duplicates to the trash. **Resume** alone no longer skips the files on it.
- After a merge you see what is left in the source folders: videos, RAW photos when
  they are switched off, and small or unreadable photos.
- The question before a merge shows the real size, and **Move Duplicates to Trash** is
  only active when there are duplicates.
- Moving to the trash and **Revert Merge** show their progress.
- **Move Duplicates to Trash** leaves out what you have unticked or marked as "not a
  duplicate" in the report, and says how many files that are.
- It also leaves out a photo that was changed after the scan, or another photo that has
  the name by now. A duplicate that is not there any more is named instead of skipped.
- When you have a folder of your own called "trash" in a source folder, duplicates go to
  "trash_1" next to it. Before, later scans left your own photos in it out.
- With subfolders switched off, the subfolders that were not opened are named.
- Write-protected files can be moved to another drive.

### Organize by Date
- With all three date sources switched off, a run inside the source folder put every
  photo into "unknown_date". Now the app asks for a date source first.
- A stopped run says "Stopped" and how many files were moved.
- Files that could not be moved are listed with the reason.
- **Revert Last Run** no longer freezes the window. After a run that copied, it says
  where the copies are, because there is nothing to move back.
- The summary shows the whole folder of a date, also when a date is several folders.

### The app
- Closing the window during a merge or an Organize run asks first and finishes the
  file it is working on.
- The Settings tab is closed while files are moved. Night Mode would otherwise build
  the window again, and **Stop** would no longer reach the work.
- On some starts, switching Night Mode did not change the window.
- **Quick mode** no longer switches off Dark Image Protection and the other guards of
  Advanced mode. If that happened to you, they are on again after this update.
- **Change Folder** and the values set by **Apply Best** or **Apply & Close** in a
  calibration are kept. They were lost at the next change in the window.
- The mouse wheel over a drop-down scrolls the page and does not change the value.
- With the Tab key, the page follows to the selected control.
- A paused scan that you discard is not offered again at the next start.
- When a part of the app is missing at the start, a message names it.

### Review
- No duplicate is cut off at the right edge: a row has as many pictures as fit.
- Unique photos have pages with the same "Per page" as the groups. With many hundreds of
  them, the last ones could not be reached and the page took long to open.
- The page stays where it was after a move, a revert or **Back to Review**.
- **HTML Report** says so when the report file was deleted.

### Calibration and Library
- **Apply Best** applies the best result, also after you sorted the table.
- Buttons that were outside the window are visible: **Apply Selected**, **Apply Best** and
  **Next** in the calibration, **Select** and **Cancel** when you pick a Library folder, and
  the progress line of the Library.
- **Update** and **Update All** in the Library count in the background and have a **Stop**
  button. What was read before you stop is kept.
- Updating a Library folder on a drive that is not connected no longer empties its saved
  results.

### Results and look
- Videos that could not be read are named, in the result and in the review.
- Choices next to each other, such as the scan mode, have a visible outline and
  show which one the keyboard is on.
- **Organize by Date** scrolls to its progress when it starts. **Start** is green and
  **Stop** is on the left, as on the other tabs.
- All undo buttons have the same arrow and colour.
- The result of **Compare Scan** names both folders.
- Outlines, sliders and disabled buttons are easier to see in light and dark mode.
- Help windows are larger and close with Escape.
- **Show Advanced Settings** opens its cards in place, above Appearance.
- "Series Grouping Leniency" goes back to its real default, 1.0.
- Several texts are corrected, for example which files a merge moves and what the
  ticks in the review are for.

## v1.4.4 (2026-12-27)

This version fixes cases in which a photo could be lost. Please update.

### Fixed: photos taken for copies
- Photos in the Recycle Bin of a drive or a network storage counted as copies, so
  the real photo could be offered for the trash. They are left out now, in every
  scan, in Merge and in Organize by Date.
- The same goes for trash folders this app has filled. A folder of your own that
  is called "trash" is still scanned.
- **Compare Scan** with one folder under two names, such as a drive letter and its
  network path, listed every photo as a duplicate of itself.
- A link to a photo counted as a second copy of it.

### Fixed: moves that could not be undone
- A file is moved only after the undo record for it is written. Before, files
  were moved without one when the disk was full.
- A duplicate stays where it is when the photo it is a copy of was deleted or
  changed after the scan. The result names these files.
- **Send to Recycle Bin**: Windows deletes files for good on network folders, USB
  sticks, and when a file is too large for the bin. Those files go to the trash
  folder instead, and the result says so.
- A scan resumed after a pause checks whether files were changed in between.
- A setting from version 1.0 without a switch in the app could make a scan move
  files at once, without a question. It is turned off once with this update. You
  still move files with **Move Duplicates**.

### Undo
- **Revert All** brings back every file of the result on screen, also when
  another scan used the same output folder, when you left the review during the
  move, or when you chose several folders. Files that could not be brought back
  stay on its list, so you can try again.
- Moving and reverting at the same time no longer loses the undo record.
- After a failed move, **Move Duplicates** can be pressed again.
- An undo list that was damaged by a power cut no longer blocks new scans and
  **Revert**.

### Results and history
- The HTML report counts and marks the files that were really moved.
- A paused and resumed scan still names the files that could not be read.
- **Compare Scan** results no longer come back after their files were moved, and
  restored ones show their own date and numbers.
- History marks the right scan as "Applied".
- The result of a scan is kept when a damaged file cannot be moved.
- One file name with characters Windows allows but other programs cannot store
  (half an emoji) made the whole scan fail.
- A scan says so when a paused merge uses the same folder, instead of waiting
  without a word.

### Smaller improvements
- Comparing thousands of video clips of similar length needs far less memory.
- Folder paths stay readable while a scan runs.
- The estimate before a scan no longer counts files in the output folder.
- One name per action on all tabs: **View Report**, **HTML Report** and
  **Move Duplicates**. The buttons "Review In-App", "Browser Report" and "Accept
  & Move" have these names now; nothing else about them changed. "Delete" on the
  Library tab is **Remove**, because it only takes the folder off the list.
- After a move or **Revert All**, the results screen says what happened.
- Sliders in Settings can be moved with the arrow keys, and the Y and N keys
  answer Yes/No questions again.
- **Clear History** is visible at every window size.
- The review tells sure duplicates and possible copies apart in its counts.
- When only some files could be moved, the title of the result says so.
- Merge names every photo that could not be read, and Organize by Date every edit
  file (XMP, AAE) that could not be moved.
- Clearer messages for an unplugged drive and for folders with nothing to compare,
  and corrected help texts for "Keep all formats" and the date options.
- Boxes, buttons and headings are easier to see in light and dark mode.

## v1.4.3 (2026-12-27)

Also includes everything from 1.4.2, which was not published on its own: "Keep
all formats" for photos, a Merge fix for linked folders, and safer moves. See
the [changelog](https://github.com/master-alucard/photo_duplicates_removal/blob/develop/docs/CHANGELOG.md).

### Problems are named instead of hidden
- "Your collection looks clean" appears only when every file could be read.
  Otherwise the result names the photos, videos and folders that could not be
  read, and says what HEIC photos need.
- A folder or drive that cannot be opened is reported. Before, it looked empty.
- **Merge** lists every file and folder that could not be read or moved, and
  "Scan source subfolders recursively" now works.
- **Compare Scan** always shows its result, also when nothing matches.
- The HTML report counts the groups you have to check yourself separately. They
  were counted as removed before.

### Undo
- **Revert All** uses the folder of the scan on screen, also when the output
  folder was changed since. It also brings back files you moved to another folder
  from the review.
- Nothing is moved while the undo log cannot be written.

### Settings that now work everywhere
- **Send to Recycle Bin** also applies to Accept & Move and to scans that move
  files at once. The app cannot revert those moves; restore the files from the
  Recycle Bin.
- **Prefer rich metadata** had no effect. Of two equally good copies, the one
  that still has its camera data is now kept.

### Review screen
- The mouse wheel and the arrow, Page Up, Page Down, Home and End keys scroll.
  Left and Right turn pages, and the button with the keyboard focus has a frame.
- The result after a move can be scrolled and lists every file.
- Questions and messages follow dark mode.
- Checking videos has its own step number instead of "Phase ?/6".

### Other fixes
- Stopping a scan no longer throws away saved results, so the next scan is
  faster. Quick scans no longer leave incomplete values for full scans.
- An XMP edit file shared by a RAW and a JPEG goes with the RAW, and stays when
  the RAW stays.
- Organize by Date names a replaced file that could not be deleted.
- Calibration from the review removes its temporary files.
- A setting changed right before the app is closed is saved.
- The app asks for updates once at the start instead of twice.

## v1.4.2 (2026-12-27, not published on its own)

### Fixed: files offered for the trash that should stay
- **Keep all formats** now also covers photos. When the same photo is there as
  JPG and PNG (or HEIC, TIFF, WebP) in the same size, the best file of each type
  stays. Before, this worked only for RAW files. Smaller previews and extra
  copies of the same type are still offered.
- **Compare Scan** with one folder inside the other listed a photo that exists
  only once as a duplicate of itself.
- **Merge** did the same when the main folder was opened through a folder link
  and a source folder was inside it. Files that are already in the main folder
  are now left alone.

### Safer moves and undo
- When a move or copy fails (file in use, disk full), the file that was at the
  target before is put back, and no half-copied file stays behind.
- **Organize by Date** with "Overwrite": two photos of the same run are also
  kept when a subfolder is a link to another folder, or when Windows changes the
  name of a new date folder.
- Edit files (XMP, AAE) come back with Revert after a merge.

### Other fixes
- The app could stay closed at start, or stop at the video step, while Windows
  was very busy.
- Videos are given more time when the PC is busy. Before, some were reported as
  unreadable and their copies were not found.
- Options and buttons that are switched off are readable in light and dark mode.
- The privacy text and several help texts now say exactly what the app does.

## v1.4.1 (2026-12-27)

A safety update. Please install it if you use Merge or Organize by Date.

### Fixed: photos could be lost
- **Merge** never replaces a file in the main folder. When a file that the scan
  did not record (damaged, very small, or added later) has the same name, the
  merged photo now gets a number, like `IMG_1_1.jpg`. Before, it silently
  replaced that file.
- **Organize by Date** with "Overwrite" keeps both photos when two of them have
  the same name and go to the same date folder. Before, only the last one stayed.
- The preview of Organize by Date no longer deletes anything. Before, with
  "Overwrite" selected, it removed the existing files.
- "Overwrite" deletes the old file only after the new one is in place.
- An edit file (XMP, AAE) keeps the same name as its photo after a merge.

### Security
- The library that reads photos (Pillow) is updated to version 13. It fixes
  memory errors that a specially made JPEG or TIFF file could trigger.

### Easier to read
- Stronger text contrast on buttons, headers and the review screen, in light and
  dark mode. The chosen scan mode stays readable while a scan runs.
- The calibration window follows dark mode.
- Help for "Protection Strength" was missing; the help for the similarity
  threshold now matches the default.

## v1.4.0 (2026-12-27)

Also includes everything from 1.3.0, which was not published on its own:
remembered "not a duplicate" decisions, one-click keep rules, faster scans of
exact copies, optional Recycle Bin and JSON export. Details are in the
[changelog](https://github.com/master-alucard/photo_duplicates_removal/blob/develop/docs/CHANGELOG.md).

### Finds converted and compressed videos
Videos are now compared by what they show and how they sound. A clip sent
through WhatsApp or Telegram, converted from MOV to MP4, or saved at a smaller
size is found next to its original even though its size and file type differ.
Some pairs are shown as "possible copies": one has no sound, the picture was
changed (cropped, stabilised, recoloured), the sound is not quite the same, the
sound is the same but part of the picture is different, or one file is damaged.
They start un-ticked, the card says what is different, and nothing moves until
you tick it. Videos with clearly different sound or a different length count as
different videos. Pause and Stop work during this step too.

The first scan of a folder reads the videos once, up to about half a second per
clip on an SSD. After that the results are remembered. To go back to the old,
quicker rule (same format and same file size only), switch off "Compare picture
and sound".

### Reads far more RAW and HEIC photos
- CR3 and many other RAW formats are now scanned next to CR2, NEF, ARW and DNG,
  and the RAW option is available in Quick mode too.
- HEIC and HEIF photos are read through the codec that Windows provides. If
  Windows does not have it, they are listed as unreadable with a hint which two
  free Microsoft Store extensions to install.
- A RAW file and its JPEG are matched even when the camera saved them with
  slightly different framing.
- With "Keep all formats" on, RAW and JPEG both stay, and the result now says
  how many photos that applies to.
- A file that this PC has no decoder for is no longer treated as broken, and it
  is never moved.

### Easier to review
- The picture of the original and of the copy have the same size, so they can be
  compared. Videos show resolution and length.
- The full trash folder is written in the header.
- Clearer colours in light and dark mode, readable captions, proper icons, and
  a visible mark on the chosen mode.
- Select All ticks the clear groups first. A second click also ticks the groups
  that need a decision.
- No option was removed. "Use rawpy for RAW files" is now called "Scan RAW
  photos".

### Safer moves and undo
- Accept & Move follows the ticks you set in the review. Before, it moved every
  suggested file, also the ones you had un-ticked.
- Compare Scan never moves a file out of your main folder.
- Revert All brings back everything from the scan, including files moved in
  several steps. Before, a second move replaced the list of the first one.
- Merging no longer skips a file that is only similar to one already there.

### Fixed
- The installed app now remembers your settings and the scan history. It tried to
  save them in the program folder, where Windows does not let it write.
- Portrait photos were shown lying on their side in the review.
- Groups that need a decision are no longer counted as duplicates or as space
  to free.
- Merging folders no longer treats unsure matches as duplicates.
- Very large groups of similar photos are split up to eight times faster.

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
