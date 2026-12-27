"""tests/test_media_decode.py -- reading RAW and HEIC photos."""
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import media_decode as md
from raw_fakes import install, jpeg_bytes, picture


def _alike(a: Image.Image, b: Image.Image) -> bool:
    a, b = a.convert("RGB"), b.convert("RGB")
    if a.size != b.size:
        return False
    return max(ImageStat.Stat(ImageChops.difference(a, b)).mean) < 6


class TestLoadRaw:
    def test_preview_is_preferred_and_the_real_size_reported(self, monkeypatch):
        install(monkeypatch, {"a.nef": {"preview": picture(1)}})
        got = md.load_raw("a.nef")
        assert got.source == md.RAW_EMBEDDED
        assert (got.width, got.height) == (6000, 4000)
        assert _alike(got.image, picture(1))

    @pytest.mark.parametrize("flip, turn", [
        (3, Image.Transpose.ROTATE_180),
        (5, Image.Transpose.ROTATE_90),
        (6, Image.Transpose.ROTATE_270),
    ])
    def test_portrait_shots_come_out_upright(self, monkeypatch, flip, turn):
        # The preview lies the way the sensor saw it; only LibRaw knows better.
        install(monkeypatch, {"a.nef": {"preview": picture(1), "flip": flip}})
        got = md.load_raw("a.nef")
        assert _alike(got.image, picture(1).transpose(turn))
        assert (got.width, got.height) == (
            (6000, 4000) if flip == 3 else (4000, 6000))

    def test_orientation_tag_is_not_applied_twice(self, monkeypatch):
        install(monkeypatch, {"a.nef": {
            "preview": picture(1), "flip": 6, "orientation": 6}})
        got = md.load_raw("a.nef")
        assert _alike(got.image, picture(1).transpose(Image.Transpose.ROTATE_270))

    def test_preview_that_is_already_upright_stays(self, monkeypatch):
        upright = picture(1, (320, 480))
        install(monkeypatch, {"a.nef": {"preview": upright, "flip": 6}})
        assert _alike(md.load_raw("a.nef").image, upright)

    def test_black_bars_are_cut_off(self, monkeypatch):
        padded = Image.new("RGB", (480, 360))
        padded.paste(picture(1), (0, 20))
        install(monkeypatch, {"a.nef": {"preview": padded}})
        assert _alike(md.load_raw("a.nef").image, picture(1))

    def test_other_shape_without_bars_is_left_alone(self, monkeypatch):
        square = picture(1, (400, 400))
        install(monkeypatch, {"a.nef": {"preview": square}})
        assert md.load_raw("a.nef").image.size == (400, 400)

    @pytest.mark.parametrize("preview", [None, picture(1, (160, 107))])
    def test_no_usable_preview_develops_the_sensor_data(self, monkeypatch, preview):
        install(monkeypatch, {"a.nef": {"preview": preview, "sensor": picture(2)}})
        got = md.load_raw("a.nef")
        assert got.source == md.RAW_FALLBACK and _alike(got.image, picture(2))

    def test_previews_switched_off(self, monkeypatch):
        install(monkeypatch, {"a.nef": {"preview": picture(1), "sensor": picture(2)}})
        got = md.load_raw("a.nef", use_embedded=False)
        assert got.source == md.RAW_DEVELOPED and _alike(got.image, picture(2))

    def test_camera_unknown_to_libraw(self, monkeypatch, tmp_path):
        """Every RAW format carries ready-made JPEGs; the largest is used."""
        raw = tmp_path / "new.cr3"
        raw.write_bytes(b"\x00" * 500 + jpeg_bytes(picture(3, (160, 120)))
                        + b"\x00" * 300 + jpeg_bytes(picture(1, (900, 600)))
                        + b"\xff\xd8\xff" + b"\x00" * 200)
        install(monkeypatch, {"new.cr3": {"error": True}})
        got = md.load_raw(raw)
        assert (got.width, got.height) == (900, 600)
        assert _alike(got.image, picture(1, (900, 600)))

    def test_truly_unreadable_raises_the_original_error(self, monkeypatch, tmp_path):
        raw = tmp_path / "bad.nef"
        raw.write_bytes(b"\x00" * 5000)
        install(monkeypatch, {"bad.nef": {"error": True}})
        with pytest.raises(ValueError, match="not RAW file"):
            md.load_raw(raw)

    def test_capture_date_survives_turning(self, monkeypatch):
        install(monkeypatch, {"a.nef": {
            "preview": picture(1), "flip": 6, "orientation": 6,
            "date": "2025:03:04 05:06:07"}})
        exif = md.load_raw("a.nef").image.getexif()
        assert exif.get_ifd(0x8769)[36867] == "2025:03:04 05:06:07"


class TestDisplay:
    def test_portrait_jpeg_is_shown_upright(self, tmp_path):
        p = tmp_path / "a.jpg"
        p.write_bytes(jpeg_bytes(picture(1), orientation=6))
        assert md.open_for_display(p, 300).size == (200, 300)

    def test_raw_thumbnail(self, monkeypatch, tmp_path):
        p = tmp_path / "a.nef"
        p.write_bytes(b"x")
        install(monkeypatch, {"a.nef": {"preview": picture(1), "flip": 6}})
        got = md.open_for_display(p, 300)
        assert got.mode == "RGB" and got.size == (200, 300)

    def test_transparent_picture_on_white(self, tmp_path):
        p = tmp_path / "a.png"
        Image.new("RGBA", (50, 50), (255, 0, 0, 0)).save(p)
        assert md.open_for_display(p).getpixel((5, 5)) == (255, 255, 255)


class TestDamaged:
    """Only files proven corrupt may be moved to trash/broken."""

    def test_cut_off_jpeg_and_empty_file(self, tmp_path):
        cut = tmp_path / "cut.jpg"
        cut.write_bytes(jpeg_bytes(picture(1))[:3000])
        empty = tmp_path / "empty.png"
        empty.write_bytes(b"")
        assert md.is_confirmed_damaged(cut) and md.is_confirmed_damaged(empty)

    @pytest.mark.parametrize("name", ["a.nef", "a.cr3", "a.heic", "a.avif", "a.mp4"])
    def test_no_verdict_on_formats_that_may_only_lack_a_decoder(self, tmp_path, name):
        p = tmp_path / name
        p.write_bytes(b"\x00" * 100)
        assert not md.is_confirmed_damaged(p)

    def test_nothing_but_zeros(self, tmp_path):
        p = tmp_path / "a.jpg"
        p.write_bytes(bytes(9000))
        assert md.is_confirmed_damaged(p)

    @pytest.mark.parametrize("head", [b"\0\0\0\x18ftypheic", b"\0\0\0\x20ftypisom", b"%PDF-1.7"],
                             ids=["HEIC", "MP4", "PDF"])
    def test_another_format_under_a_photo_name(self, tmp_path, head):
        p = tmp_path / "a.jpg"
        p.write_bytes(head + b"x" * 5000)
        assert not md.is_confirmed_damaged(p)

    @pytest.mark.parametrize("missing, damaged", [(64, False), (0.3, True)])
    def test_only_a_real_loss_counts(self, tmp_path, missing, damaged):
        data = jpeg_bytes(picture(1, (1500, 1000)))
        cut = missing if missing > 1 else int(len(data) * missing)
        p = tmp_path / "a.jpg"
        p.write_bytes(data[:-cut])
        with pytest.raises(OSError), Image.open(p) as img:
            img.load()                          # Pillow refuses both
        assert md.is_confirmed_damaged(p) == damaged

    def test_drive_goes_away_while_reading(self, tmp_path, monkeypatch):
        p = tmp_path / "a.jpg"
        p.write_bytes(jpeg_bytes(picture(1)))

        def _gone(*_a, **_k):
            raise OSError(22, "The specified network name is no longer available")
        monkeypatch.setattr(md.ImageFile.ImageFile, "load", _gone)
        assert not md.is_confirmed_damaged(p)

    def test_healthy_missing_and_huge_files(self, tmp_path, monkeypatch):
        good = tmp_path / "good.jpg"
        good.write_bytes(jpeg_bytes(picture(1)))
        assert not md.is_confirmed_damaged(good)
        assert not md.is_confirmed_damaged(tmp_path / "gone.jpg")
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
        assert not md.is_confirmed_damaged(good)

    def test_locked_file(self, tmp_path, monkeypatch):
        p = tmp_path / "a.jpg"
        p.write_bytes(b"junk")

        def _denied(*_a, **_k):
            raise PermissionError("in use")
        monkeypatch.setattr("builtins.open", _denied)
        assert not md.is_confirmed_damaged(p)


class TestHeif:
    @staticmethod
    def _heic(path: Path, exif: bytes = b"") -> Path:
        path.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40 + exif + b"\x00" * 40)
        return path

    @pytest.fixture
    def windows_codec(self, monkeypatch):
        if md.register_heif() != "windows":
            pytest.skip("another HEIF decoder is in use")

        class _Codec:
            sizes: list = []

            def read(self, path, max_side, size_only=False):
                full = (600, 400)
                if size_only:
                    return full, None
                k = min(1.0, max_side / 600)
                w, h = round(600 * k), round(400 * k)
                self.sizes.append((w, h))
                return full, (w, h, picture(1, (w, h)).tobytes())
        codec = _Codec()
        codec.sizes = []
        monkeypatch.setattr(md, "_get_wic", lambda: codec)
        return codec

    def test_opens_like_any_other_photo(self, tmp_path, windows_codec):
        with Image.open(self._heic(tmp_path / "a.heic")) as img:
            assert img.format == "HEIF" and img.size == (600, 400)
            assert _alike(img, picture(1, (600, 400)))

    def test_thumbnail_is_decoded_small(self, tmp_path, windows_codec):
        got = md.open_for_display(self._heic(tmp_path / "a.heic"), 100)
        assert max(got.size) == 100
        assert max(windows_codec.sizes[0]) == 200

    def test_orientation_is_not_applied_again(self, tmp_path, windows_codec):
        exif = Image.Exif()
        exif[274] = 6
        p = self._heic(tmp_path / "a.heic", exif.tobytes())
        assert md.embedded_exif(p)
        assert md.open_for_display(p, 300).size == (300, 200)

    def test_missing_codec_says_what_to_install(self, tmp_path, monkeypatch, windows_codec):
        def _none():
            raise md.CodecMissingError("Windows needs the free HEIF Image Extensions")
        monkeypatch.setattr(md, "_get_wic", _none)
        with pytest.raises(OSError, match="HEIF Image Extensions"):
            with Image.open(self._heic(tmp_path / "a.heic")) as img:
                img.load()
