"""tests/test_raw_matching.py -- RAW files in a whole scan (collect + compare)."""
import datetime
import sys
from pathlib import Path

import imagehash
import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import media_decode as md
import scanner
from config import Settings
from raw_fakes import install, jpeg_bytes, picture


def _settings(**kw) -> Settings:
    base = dict(use_rawpy=True, recursive=True, scan_threads=2, keep_all_formats=True)
    return Settings(**{**base, **kw})


def _scan(folder: Path, settings: Settings) -> "tuple[list, list]":
    records = scanner.collect_images(folder, set(), settings, {})
    groups, _ = scanner.find_groups(records, settings)
    return records, groups


def _names(records) -> "list[str]":
    return sorted(r.path.name for r in records)


def _write(folder: Path, monkeypatch, raws: "dict[str, dict]", jpegs: "dict[str, bytes]"):
    folder.mkdir(exist_ok=True)
    for i, name in enumerate(raws):
        (folder / name).write_bytes(b"raw" + bytes([i]) * 50)
    for name, data in jpegs.items():
        (folder / name).write_bytes(data)
    install(monkeypatch, raws)
    return folder


def test_two_raw_files_with_the_same_name_are_both_scanned(tmp_path, monkeypatch):
    f = _write(tmp_path / "p", monkeypatch, {
        "IMG_1.CR2": {"preview": picture(1)}, "IMG_1.DNG": {"preview": picture(2)}}, {})
    records, _ = _scan(f, _settings())
    assert _names(records) == ["IMG_1.CR2", "IMG_1.DNG"]


def test_raw_pairs_with_a_jpeg_of_another_name(tmp_path, monkeypatch):
    big = picture(1, (1500, 1000))
    f = _write(tmp_path / "p", monkeypatch,
               {"DSC_1.NEF": {"preview": big, "size": (1500, 1000)},
                "DSC_2.NEF": {"preview": picture(2, (1500, 1000)), "size": (1500, 1000)}},
               {"holiday.jpg": jpeg_bytes(big)})
    _, groups = _scan(f, _settings(keep_all_formats=False))
    assert [(_names(g.originals), _names(g.previews)) for g in groups] == [
        (["DSC_1.NEF"], ["holiday.jpg"])]
    # With both formats kept there is nothing to decide about the pair.
    assert _scan(f, _settings())[1] == []


def test_portrait_raw_matches_its_upright_jpeg(tmp_path, monkeypatch):
    lying = picture(1, (1500, 1000))
    f = _write(tmp_path / "p", monkeypatch,
               {"a.NEF": {"preview": lying, "size": (1500, 1000), "flip": 6}},
               {"b.jpg": jpeg_bytes(lying, orientation=6)})
    _, groups = _scan(f, _settings(keep_all_formats=False))
    assert [_names(g.previews) for g in groups] == [["b.jpg"]]


def test_portrait_raw_matches_a_jpeg_that_lost_its_orientation(tmp_path, monkeypatch):
    lying = picture(1, (1500, 1000))
    f = _write(tmp_path / "p", monkeypatch,
               {"a.NEF": {"preview": lying, "size": (1500, 1000), "flip": 6}},
               {"b.jpg": jpeg_bytes(lying)})
    _, groups = _scan(f, _settings(keep_all_formats=False))
    assert [_names(g.previews) for g in groups] == [["b.jpg"]]


@pytest.mark.parametrize("keep_all, trashed", [(True, 0), (False, 1)])
def test_one_shot_as_two_raw_formats(tmp_path, monkeypatch, keep_all, trashed):
    shot = picture(1, (1500, 1000))
    f = _write(tmp_path / "p", monkeypatch, {
        "a.CR2": {"preview": shot, "size": (1500, 1000)},
        "a.DNG": {"preview": shot, "size": (1500, 1000)}}, {})
    _, groups = _scan(f, _settings(keep_all_formats=keep_all))
    assert sum(len(g.previews) for g in groups) == trashed


class TestBursts:
    """RAW files without a preview are developed, which leaves them as far from
    their own JPEG as from the one of the next shot."""

    @staticmethod
    def _record(name: str, turned_bits: "set[int]", second: "int | None" = 0):
        bits = np.random.default_rng(3).integers(0, 2, 64).astype(bool)
        bits[list(turned_bits)] ^= True
        h = imagehash.ImageHash(bits.reshape(8, 8))
        return scanner.ImageRecord(
            path=Path("X:/burst") / name, width=6000, height=4000, file_size=1000,
            phash=h, dhash=h, mtime=1.0, brightness=120.0,
            histogram=list(np.linspace(1, 3, 48) / 32),
            hash_source=md.RAW_FALLBACK if name.endswith(".dng") else "",
            exif_date=None if second is None else datetime.datetime(2026, 5, 1, 12, 0, second))

    def _burst(self, names, **kw):
        # JPEG one -- 8 bits -- RAW one -- 4 bits -- JPEG two -- 8 bits -- RAW two
        first, second = names
        return [self._record(f"{first}.jpg", set(), **kw),
                self._record(f"{first}.dng", set(range(8)), **kw),
                self._record(f"{second}.jpg", set(range(12)), **kw),
                self._record(f"{second}.dng", set(range(4, 12)), **kw)]

    @pytest.mark.parametrize("keep_all, trashed", [
        (True, []), (False, ["one.jpg", "two.jpg"])])
    def test_two_shots_in_one_second_stay_two_shots(self, keep_all, trashed):
        groups, _ = scanner.find_groups(self._burst(["one", "two"]),
                                        _settings(keep_all_formats=keep_all))
        gone = sorted(n for g in groups if not g.is_ambiguous for n in _names(g.previews))
        assert gone == trashed

    def test_photo_whose_own_raw_is_missing_stays(self):
        records = self._burst(["one", "two"])[:3]
        groups, _ = scanner.find_groups(records, _settings(keep_all_formats=False))
        gone = [n for g in groups if not g.is_ambiguous for n in _names(g.previews)]
        assert gone == ["one.jpg"]

    @pytest.mark.parametrize("a, b, together", [
        (("x.dng", 1), ("y.jpg", 1), True), (("x.dng", 1), ("y.jpg", 2), False),
        (("x.dng", None), ("x.jpg", 1), True), (("x.dng", None), ("y.jpg", 1), False),
        (("IMG_0041.dng", 1), ("IMG_0042.jpg", 1), False),
        (("IMG_0041.dng", 1), ("IMG_0041.jpg", 1), True)])
    def test_signs_of_one_shot(self, a, b, together):
        a, b = (self._record(name, set(), second) for name, second in (a, b))
        assert scanner._shot_together(a, b) == together

    def test_a_real_copy_in_a_burst_is_still_found(self):
        records = [*self._burst(["one", "two"]), self._record("one copy.jpg", {0})]
        groups, _ = scanner.find_groups(records, _settings())
        assert [_names(g.previews) for g in groups] in ([["one copy.jpg"]], [["one.jpg"]])


class TestEditedAfterTheRaw:
    DATE = "2025:03:04 05:06:07"

    def _folder(self, tmp_path, monkeypatch, date):
        shot = picture(1, (1500, 1000))
        edited = shot.crop((45, 30, 1455, 970))          # 8 bits away
        return _write(tmp_path / "p", monkeypatch,
                      {"a.NEF": {"preview": shot, "size": (1500, 1000), "date": self.DATE}},
                      {"a_edit.jpg": jpeg_bytes(edited, date=date)})

    def test_same_second_is_shown_but_never_confirmed(self, tmp_path, monkeypatch):
        _, groups = _scan(self._folder(tmp_path, monkeypatch, self.DATE),
                          _settings(keep_all_formats=False))
        assert [(g.is_ambiguous, _names(g.originals), _names(g.previews))
                for g in groups] == [(True, ["a.NEF"], ["a_edit.jpg"])]
        assert "same second" in groups[0].ambiguous_reason

    def test_other_time_is_another_photo(self, tmp_path, monkeypatch):
        _, groups = _scan(self._folder(tmp_path, monkeypatch, "2025:03:04 05:06:09"),
                          _settings(keep_all_formats=False))
        assert not any(_names(g.originals + g.previews) == ["a.NEF", "a_edit.jpg"]
                       for g in groups)

    def test_nothing_to_ask_when_all_formats_are_kept(self, tmp_path, monkeypatch):
        _, groups = _scan(self._folder(tmp_path, monkeypatch, self.DATE), _settings())
        assert groups == []


class TestCache:
    @pytest.fixture
    def lib_dir(self, tmp_path, monkeypatch):
        import library
        d = tmp_path / "_library"
        d.mkdir()
        monkeypatch.setattr(library, "get_library_dir", lambda: d)
        return d

    def test_raw_is_decoded_once(self, tmp_path, monkeypatch, lib_dir):
        """A scan's own write-back used to drop the RAW mode, so every RAW file
        was decoded again on every scan."""
        from scan_pipeline import collect_folder_records
        f = _write(tmp_path / "p", monkeypatch, {
            "a.NEF": {"preview": picture(1)},
            "b.NEF": {"preview": None, "sensor": picture(2)}}, {})
        first = collect_folder_records(f, set(), _settings())
        assert sorted(r.hash_source for r in first) == [md.RAW_EMBEDDED, md.RAW_FALLBACK]

        def _no(*_a, **_k):
            raise AssertionError("decoded again")
        monkeypatch.setattr(md, "load_raw", _no)
        second = collect_folder_records(f, set(), _settings())
        assert sorted((r.path.name, r.hash_source, str(r.phash)) for r in second) == \
            sorted((r.path.name, r.hash_source, str(r.phash)) for r in first)

    def test_changing_the_preview_setting_decodes_again(self, tmp_path, monkeypatch, lib_dir):
        from scan_pipeline import collect_folder_records
        f = _write(tmp_path / "p", monkeypatch, {
            "a.NEF": {"preview": picture(1), "sensor": picture(2)}}, {})
        collect_folder_records(f, set(), _settings())
        [r] = collect_folder_records(f, set(), _settings(raw_use_embedded_thumb=False))
        assert r.hash_source == md.RAW_DEVELOPED


def test_paused_scan_keeps_the_new_fields(tmp_path, monkeypatch):
    from scan_state import deserialize_record, serialize_record
    f = _write(tmp_path / "p", monkeypatch, {"a.NEF": {
        "preview": picture(1), "date": "2025:03:04 05:06:07"}}, {})
    [r] = scanner.collect_images(f, set(), _settings(), {})
    back = deserialize_record(serialize_record(r))
    assert (back.hash_source, back.exif_date, back.duration) == (
        md.RAW_EMBEDDED, r.exif_date, None)
    assert r.exif_date is not None
