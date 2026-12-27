"""tests/test_media_formats.py -- the shared list of file types and the folder count."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import media_formats as mf


def test_kinds_do_not_overlap():
    kinds = (mf.IMAGE_EXTENSIONS, mf.RAW_EXTENSIONS, mf.VIDEO_EXTENSIONS)
    assert sum(map(len, kinds)) == len(frozenset().union(*kinds))


def test_every_module_uses_the_same_lists():
    import scanner
    for name in ("IMAGE_EXTENSIONS", "RAW_EXTENSIONS", "VIDEO_EXTENSIONS"):
        assert getattr(scanner, name) is getattr(mf, name)
    repo = Path(mf.__file__).parent
    for module in ("main", "merger", "mover", "library_tab", "report_viewer", "reporter"):
        assert '".cr2"' not in (repo / f"{module}.py").read_text("utf-8").lower(), module


def test_formats_that_used_to_be_skipped():
    for name in ("a.CR3", "a.raf", "a.IIQ", "a.gpr", "a.FFF"):
        assert mf.is_raw(name), name
    for name in ("a.HEIC", "a.hif"):
        assert mf.is_heif(name) and mf.suffix_of(name) in mf.IMAGE_EXTENSIONS, name
    assert mf.is_video("clip.MP4") and not mf.is_video("clip.mp4.txt")


def _tree(folder: Path) -> Path:
    for name in ("a.jpg", "b.HEIC", "c.NEF", "d.mp4", "notes.txt",
                 "sub/e.png", "sub/f.cr3", "@eaDir/g.jpg"):
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    return folder


def test_count_media(tmp_path):
    folder = _tree(tmp_path)
    assert mf.count_media(folder, True, {"@eaDir"}) == {
        "photos": 3, "raw": 2, "videos": 1}
    assert mf.count_media(folder, False) == {"photos": 2, "raw": 1, "videos": 1}
    assert mf.count_media(folder / "missing", False) == {
        "photos": 0, "raw": 0, "videos": 0}


def test_count_media_leaves_out_the_output_folder(tmp_path):
    """The scan never looks there, so the estimate must not count it either."""
    from scanner import scan_skip_paths
    folder = _tree(tmp_path)
    for name in ("Out/trash/x.jpg", "Out/y.mp4", "sub/out/z.jpg"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x")
    everything = mf.count_media(folder, True, {"@eaDir"})
    assert everything == {"photos": 5, "raw": 2, "videos": 2}
    skip = scan_skip_paths(folder / "Out")
    # "sub/out" only has the same name and is scanned.
    assert mf.count_media(folder, True, {"@eaDir"}, skip_paths=skip) == {
        "photos": 4, "raw": 2, "videos": 1}
    # Output folder = scanned folder: only its trash is left out.
    (folder / "trash").mkdir()
    (folder / "trash" / "t.jpg").write_bytes(b"x")
    assert mf.count_media(folder, True, {"@eaDir"}, skip_paths=scan_skip_paths(folder)) \
        == everything


def test_describe_counts():
    counts = {"photos": 1204, "raw": 56, "videos": 1}
    assert mf.describe_counts(counts) == "1,204 photos, 56 RAW, 1 video"
    # What is switched off is named: "why was this not compared?"
    assert mf.describe_counts(counts, raw_on=False, videos_on=False) == (
        "1,204 photos, 56 RAW (off), 1 video (off)")
    assert mf.describe_counts({"photos": 0, "raw": 0, "videos": 0}) == "0 photos"
    assert mf.describe_counts({"photos": 0, "raw": 0, "videos": 3}) == "3 videos"
