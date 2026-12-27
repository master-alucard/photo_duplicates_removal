"""
media_decode.py -- turn RAW and HEIF files into ordinary Pillow images.

Three jobs:

* ``load_raw(path)``      -- an upright picture of a RAW file plus its real size.
* ``register_heif()``     -- teach Pillow to open .heic / .heif / .hif.
* ``open_for_display()``  -- a small upright RGB picture of any photo, for
                             thumbnails in the review screen and the report.

HEIF: Pillow ships no decoder.  ``pi_heif`` is used when it is installed;
otherwise, on Windows, the system's own imaging component (WIC) decodes the
file through the HEIF / HEVC extensions that come with Windows or its Store.
When neither is there, opening the file raises ``CodecMissingError`` with a
message a user can act on, and the file is reported as unsupported -- never as
damaged.
"""
from __future__ import annotations

import io
import mmap
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageFile, ImageOps

from media_formats import HEIF_EXTENSIONS, RAW_EXTENSIONS, is_heif, is_raw


class CodecMissingError(OSError):
    """The file is probably fine, but nothing on this PC can decode it."""


# ── RAW ───────────────────────────────────────────────────────────────────────

# How a RAW file's picture was obtained.  Stored with the hash (library cache
# and ImageRecord) because the two sources need different match thresholds,
# and because the values double as the cache-format version: entries written
# before this scheme ("embedded" / "") were hashed without the camera's
# orientation and must be hashed again.
RAW_EMBEDDED = "raw2:embedded"   # the camera's own JPEG preview
RAW_FALLBACK = "raw2:fallback"   # preview wanted, none usable -> developed
RAW_DEVELOPED = "raw2:demosaic"  # the user turned previews off

# A preview narrower than this carries too little detail for a stable hash.
_MIN_PREVIEW_PX = 256

# Preview and sensor may differ slightly in shape (border pixels).
_PREVIEW_ASPECT_TOL = 0.04


@dataclass
class RawPicture:
    image: Image.Image      # upright
    width: int              # upright, full resolution
    height: int
    source: str             # one of the RAW_* constants


def accepted_raw_modes(use_embedded: bool) -> "frozenset[str]":
    """Cache modes that are valid under the current RAW setting."""
    if use_embedded:
        return frozenset({RAW_EMBEDDED, RAW_FALLBACK})
    return frozenset({RAW_DEVELOPED})


def _apply_flip(img: Image.Image, flip: int) -> Image.Image:
    """LibRaw flip codes: 3 = 180, 5 = 90 left, 6 = 90 right."""
    if flip == 3:
        return img.transpose(Image.Transpose.ROTATE_180)
    if flip == 5:
        return img.transpose(Image.Transpose.ROTATE_90)
    if flip == 6:
        return img.transpose(Image.Transpose.ROTATE_270)
    return img


def _is_landscape(w: int, h: int) -> bool:
    return w >= h


def _upright_preview(img: Image.Image, flip: int, sensor_w: int,
                     sensor_h: int) -> Image.Image:
    """Rotate a camera preview the way the photo was taken.

    Cameras store the preview exactly as the sensor saw it, so a portrait shot
    comes out lying on its side.  The JPEG next to it is shown upright (its
    orientation tag is honoured), and the two never matched.
    """
    try:
        orientation = int(img.getexif().get(274, 1) or 1)
    except Exception:
        orientation = 1
    if orientation in (2, 3, 4, 5, 6, 7, 8):
        return ImageOps.exif_transpose(img)
    if not flip:
        return img
    # No tag in the preview: use the RAW file's own orientation, unless the
    # preview was already turned (its shape no longer matches the sensor's).
    if flip in (5, 6) and sensor_w and sensor_h:
        if _is_landscape(*img.size) != _is_landscape(sensor_w, sensor_h):
            return img
    return _apply_flip(img, flip)


def _crop_letterbox(img: Image.Image, want_w: int, want_h: int) -> Image.Image:
    """Cut black bars off a preview padded to another shape.

    Several cameras store a 3:2 picture inside a 4:3 preview.  The bars are
    only removed when they really are black; a preview with a different but
    fully exposed shape (16:9 shooting mode) is left alone.
    """
    w, h = img.size
    if not (w and h and want_w and want_h):
        return img
    have, want = w / h, want_w / want_h
    if abs(have - want) / max(have, want) <= _PREVIEW_ASPECT_TOL:
        return img
    if have < want:                                   # bars above and below
        inner = round(w / want)
        bar = (h - inner) // 2
        boxes = [(0, 0, w, bar), (0, h - bar, w, h)]
        keep = (0, bar, w, bar + inner)
    else:                                             # bars left and right
        inner = round(h * want)
        bar = (w - inner) // 2
        boxes = [(0, 0, bar, h), (w - bar, 0, w, h)]
        keep = (bar, 0, bar + inner, h)
    if bar < 1:
        return img
    grey = img.convert("L")
    for box in boxes:
        if grey.crop(box).getextrema()[1] > 40:
            return img
    return img.crop(keep)


def largest_embedded_jpeg(path: "Path | str") -> "Optional[Image.Image]":
    """Find the biggest JPEG stored inside *path* by looking for JPEG headers.

    Used when LibRaw does not know the camera at all.  Practically every RAW
    format carries at least one ready-made JPEG, and that is all a comparison
    needs.
    """
    best: "Optional[tuple[int, int]]" = None          # (pixels, offset)
    try:
        with open(path, "rb") as fh, \
                mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            pos, tried = mm.find(b"\xff\xd8\xff"), 0
            while pos != -1 and tried < 64:
                tried += 1
                try:
                    with Image.open(io.BytesIO(mm[pos:pos + 262144])) as probe:
                        px = probe.width * probe.height
                        if probe.format == "JPEG" and (best is None or px > best[0]):
                            best = (px, pos)
                except Exception:
                    pass
                pos = mm.find(b"\xff\xd8\xff", pos + 3)
            if best is None:
                return None
            data = mm[best[1]:]
        img = Image.open(io.BytesIO(data))
        if max(img.size) < _MIN_PREVIEW_PX:
            return None
        img.load()
        return img
    except Exception:
        return None


def load_raw(path: "Path | str", use_embedded: bool = True) -> RawPicture:
    """Decode a RAW file to an upright picture.

    Order: the camera's own preview (fast, and it looks like the camera JPEG),
    then a half-size development of the sensor data, then any JPEG found
    inside the file.  Raises the original LibRaw error when all three fail.
    """
    import rawpy  # type: ignore

    first_error: "Optional[Exception]" = None
    try:
        with rawpy.imread(str(path)) as raw:
            try:
                sizes = raw.sizes
                sw, sh = int(sizes.width), int(sizes.height)
                flip = int(getattr(sizes, "flip", 0) or 0)
            except Exception:
                sw = sh = flip = 0

            img: "Optional[Image.Image]" = None
            if use_embedded:
                try:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        img = Image.open(io.BytesIO(thumb.data))
                        img.load()
                    elif thumb.format == rawpy.ThumbFormat.BITMAP:
                        img = Image.fromarray(thumb.data)
                except Exception:
                    img = None
                if img is not None:
                    exif = img.info.get("exif")
                    img = _crop_letterbox(img, sw, sh)
                    if exif and "exif" not in img.info:
                        img.info["exif"] = exif
                    if max(img.size) < _MIN_PREVIEW_PX:
                        img = None

            if img is not None:
                source = RAW_EMBEDDED
                upright = _upright_preview(img, flip, sw, sh)
                # exif_transpose returns a new image; keep the EXIF block so
                # the capture date can still be read from it.
                if "exif" in img.info and "exif" not in upright.info:
                    upright.info["exif"] = img.info["exif"]
                img = upright
            else:
                source = RAW_FALLBACK if use_embedded else RAW_DEVELOPED
                # postprocess() already applies the orientation.
                rgb = raw.postprocess(use_camera_wb=True, output_bps=8,
                                      half_size=True)
                img = Image.fromarray(rgb)

            if flip in (5, 6):
                sw, sh = sh, sw
            if not (sw and sh):
                sw, sh = img.size
            return RawPicture(img, sw, sh, source)
    except Exception as exc:
        first_error = exc

    found = largest_embedded_jpeg(path)
    if found is not None:
        upright = ImageOps.exif_transpose(found)
        if "exif" in found.info and "exif" not in upright.info:
            upright.info["exif"] = found.info["exif"]
        return RawPicture(upright, upright.width, upright.height, RAW_EMBEDDED)
    raise first_error


# ── HEIF through Windows (WIC) ────────────────────────────────────────────────

_WIC_BAD_CODEC = {
    0x88982F50 - (1 << 32),   # WINCODEC_ERR_COMPONENTNOTFOUND
    0x88982F07 - (1 << 32),   # WINCODEC_ERR_UNKNOWNIMAGEFORMAT
    0xC00D5212 - (1 << 32),   # MF_E_TOPO_CODEC_NOT_FOUND (HEVC extension missing)
}


class _Wic:
    """Just enough of the Windows Imaging Component, via ctypes."""

    def __init__(self) -> None:
        import ctypes as C
        self.C = C
        self.ole = C.WinDLL("ole32")

        class GUID(C.Structure):
            _fields_ = [("a", C.c_uint32), ("b", C.c_uint16),
                        ("c", C.c_uint16), ("d", C.c_uint8 * 8)]

        def guid(text: str) -> "GUID":
            g = GUID()
            self.ole.CLSIDFromString(C.c_wchar_p(text), C.byref(g))
            return g

        self._clsid = guid("{cacaf262-9370-4615-a13b-9f5539da4c0a}")
        self._iid = guid("{ec5ec8a9-c395-4314-9c77-54d7a935ff70}")
        self._bgr = guid("{6fddc324-4e03-4bfe-b185-3d77768dc90c}")   # 24bppBGR

    def _call(self, obj, index: int, types: tuple, *args) -> None:
        C = self.C
        vtable = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
        fn = C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(vtable[index])
        hr = fn(obj, *args)
        if hr < 0:
            if hr in _WIC_BAD_CODEC:
                raise CodecMissingError(
                    "Windows needs the free \"HEIF Image Extensions\" and "
                    "\"HEVC Video Extensions\" from the Microsoft Store to "
                    "open this photo.")
            raise OSError(f"Windows could not decode the photo "
                          f"(0x{hr & 0xFFFFFFFF:08X})")

    def _release(self, obj) -> None:
        C = self.C
        if obj:
            vtable = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
            C.WINFUNCTYPE(C.c_ulong, C.c_void_p)(vtable[2])(obj)

    def read(self, path: str, max_side: "Optional[int]",
             size_only: bool = False):
        """Return ``((full_w, full_h), (w, h, rgb_bytes) or None)``."""
        C = self.C
        P, U, I, D = C.c_void_p, C.c_uint, C.c_int, C.c_double
        hr = self.ole.CoInitializeEx(None, 0)
        objs: list = []

        def new() -> "C.c_void_p":
            p = C.c_void_p()
            objs.append(p)
            return p

        try:
            factory = new()
            hr2 = self.ole.CoCreateInstance(
                C.byref(self._clsid), None, 1, C.byref(self._iid), C.byref(factory))
            if hr2 & 0x80000000:
                raise CodecMissingError("Windows Imaging Component is not available")
            decoder, frame = new(), new()
            self._call(factory, 3, (C.c_wchar_p, P, C.c_uint32, I, P),
                       path, None, 0x80000000, 0, C.byref(decoder))
            self._call(decoder, 13, (U, P), 0, C.byref(frame))
            w, h = U(), U()
            self._call(frame, 3, (P, P), C.byref(w), C.byref(h))
            full = (w.value, h.value)
            if size_only:
                return full, None
            source, out_w, out_h = frame, *full
            if max_side and max(full) > max_side:
                k = max_side / max(full)
                out_w, out_h = max(1, round(out_w * k)), max(1, round(out_h * k))
                scaler = new()
                self._call(factory, 11, (P,), C.byref(scaler))
                self._call(scaler, 8, (P, U, U, I), frame, out_w, out_h, 3)
                source = scaler
            conv = new()
            self._call(factory, 10, (P,), C.byref(conv))
            self._call(conv, 8, (P, P, I, P, D, I),
                       source, C.byref(self._bgr), 0, None, 0.0, 0)
            stride = (out_w * 3 + 3) & ~3
            buf = (C.c_ubyte * (stride * out_h))()
            self._call(conv, 7, (P, U, U, P), None, stride, stride * out_h, buf)
            img = Image.frombuffer("RGB", (out_w, out_h), bytes(buf),
                                   "raw", "BGR", stride, 1)
            return full, (out_w, out_h, img.tobytes())
        finally:
            for obj in reversed(objs):
                self._release(obj)
            if hr in (0, 1):
                self.ole.CoUninitialize()


_wic_lock = threading.Lock()
_wic: "Optional[_Wic]" = None


def _get_wic() -> _Wic:
    global _wic
    if sys.platform != "win32":
        raise CodecMissingError(
            "This system has no decoder for HEIC photos.")
    with _wic_lock:
        if _wic is None:
            _wic = _Wic()
        return _wic


def embedded_exif(path: "Path | str") -> bytes:
    """The first EXIF block inside any file as ``b"Exif\\0\\0" + TIFF``, or ``b""``.

    HEIF files store the block once; RAW formats Pillow cannot parse carry it
    in their JPEG preview.  The orientation is reset to 1 because callers get
    pictures that are already upright.
    """
    try:
        with open(path, "rb") as fh, \
                mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            pos = mm.find(b"Exif\x00\x00")
            while pos != -1:
                if mm[pos + 6:pos + 10] in (b"II*\x00", b"MM\x00*"):
                    exif = Image.Exif()
                    exif.load(mm[pos:pos + 65536])
                    if exif.get(274, 1) != 1:
                        exif[274] = 1
                    return exif.tobytes()
                pos = mm.find(b"Exif\x00\x00", pos + 6)
    except Exception:
        pass
    return b""


class HeifImageFile(ImageFile.ImageFile):
    """Pillow plugin backed by Windows' own HEIF decoder."""

    format = "HEIF"
    format_description = "HEIF image (Windows codec)"

    def _open(self) -> None:
        name = self.filename
        if isinstance(name, bytes):
            name = os.fsdecode(name)
        if not name or not os.path.isfile(name):
            raise SyntaxError("HEIF needs a file on disk")
        self._heif_path = os.path.abspath(name)
        size, _ = _get_wic().read(self._heif_path, None, size_only=True)
        self._size = size
        self._mode = "RGB"
        self.tile = []
        self._pending = True
        exif = embedded_exif(self._heif_path)
        if exif:
            self.info["exif"] = exif

    def draft(self, mode, size):
        """Decode small when the caller only needs a small picture."""
        if not self._pending or not size:
            return None
        w, h = self._size
        k = max(size) / max(w, h)
        if k < 1:
            self._size = (max(1, round(w * k)), max(1, round(h * k)))
        return self._mode, (0, 0, *self._size)

    def load(self):
        if getattr(self, "_pending", False):
            self._pending = False
            _, data = _get_wic().read(self._heif_path, max(self._size))
            w, h, rgb = data
            self._size = (w, h)
            self.load_prepare()
            self.frombytes(rgb)
        return super().load()


def _heif_accept(prefix: bytes) -> bool:
    return (prefix[4:8] == b"ftyp"
            and prefix[8:12] in (b"heic", b"heix", b"heim", b"heis",
                                 b"hevc", b"hevx", b"mif1", b"msf1"))


_heif_registered = False


def register_heif() -> str:
    """Make ``Image.open`` understand HEIF.  Safe to call repeatedly.

    Returns which decoder is in use: ``"pi_heif"``, ``"windows"`` or ``""``.
    """
    global _heif_registered
    try:
        import pi_heif  # type: ignore
        if not _heif_registered:
            pi_heif.register_heif_opener()
            _heif_registered = True
        return "pi_heif"
    except Exception:
        pass
    if sys.platform != "win32":
        return ""
    if not _heif_registered:
        Image.init()
        Image.register_open(HeifImageFile.format, HeifImageFile, _heif_accept)
        for ext in sorted(HEIF_EXTENSIONS):
            Image.register_extension(HeifImageFile.format, ext)
        _heif_registered = True
    return "windows"


# ── thumbnails ────────────────────────────────────────────────────────────────

def open_for_display(path: "Path | str", max_px: int = 400) -> Image.Image:
    """A small upright RGB picture of any supported photo.

    RAW files need this: Pillow opens most of them as TIFF and hands back
    either an error or a tiny sideways preview.
    """
    if is_raw(path):
        img = load_raw(path).image
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_px, max_px), Image.LANCZOS)
        return img
    if is_heif(path):
        register_heif()
    with Image.open(path) as src:
        if src.format in ("JPEG", "MPO", "HEIF"):
            src.draft("RGB", (max_px * 2, max_px * 2))
        img = ImageOps.exif_transpose(src)
        img.load()
        if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
            img = img.convert("RGBA")
            img.thumbnail((max_px, max_px), Image.LANCZOS)
            back = Image.new("RGB", img.size, "white")
            back.paste(img, mask=img.getchannel("A"))
            return back
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_px, max_px), Image.LANCZOS)
        return img


# ── is a file really damaged? ─────────────────────────────────────────────────

def is_confirmed_damaged(path: "Path | str") -> bool:
    """True only when *path* is a common photo format whose data is corrupt.

    A scan that is allowed to move files puts unreadable photos in
    ``trash/broken``.  "Could not be decoded" is not proof of damage: a RAW
    from a brand-new camera, a HEIC on a PC without the codec, a locked file
    or a very large panorama all fail to open while being perfectly healthy.
    Those must stay exactly where they are.
    """
    from media_formats import _PILLOW_EXTENSIONS, suffix_of
    ext = suffix_of(path)
    if ext in RAW_EXTENSIONS or ext in HEIF_EXTENSIONS:
        return False
    if ext not in _PILLOW_EXTENSIONS or ext in (".avif", ".jp2"):
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False                              # locked, missing, no access
    if not head.strip(b"\0"):
        return True                               # empty, or nothing but zeros
    if not head.startswith(_SIGNATURES.get(ext, ())):
        # Something else under this name: an iPhone HEIC or a video renamed to
        # .jpg is healthy, this program just cannot show it.
        return False
    try:
        with Image.open(path) as img:
            img.load()
        return False
    except (MemoryError, Image.DecompressionBombError, CodecMissingError):
        return False
    except OSError as exc:
        # An error number comes from Windows (the drive or the network went
        # away while reading); Pillow's own "file is truncated" has none.
        if exc.errno is not None or getattr(exc, "winerror", None):
            return False
        return ext not in _JPEG or _much_is_missing(path)
    except Exception:
        return True


_JPEG = (".jpg", ".jpeg", ".jpe", ".jfif")
_PNG, _TIFF = (b"\x89PNG",), (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
_SIGNATURES = {
    **dict.fromkeys(_JPEG, (b"\xff\xd8",)),
    ".png": _PNG, ".apng": _PNG, ".gif": (b"GIF8",), ".bmp": (b"BM",),
    ".webp": (b"RIFF",), ".tif": _TIFF, ".tiff": _TIFF,
}


def _much_is_missing(path: "Path | str") -> bool:
    """False for a JPEG that lost only its last few bytes: the whole picture
    is there, it just has no proper end.

    With an end mark added the decoder fills what is missing with copies of
    the last line, so the missing part shows as identical rows at the bottom.
    """
    import numpy as np
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return False
    try:
        with Image.open(io.BytesIO(data + b"\xff\xd9")) as img:
            img.load()
            rows = np.asarray(img.convert("L"), dtype=np.int16)
    except MemoryError:
        return False
    except Exception:
        return True
    differs = np.flatnonzero(np.abs(np.diff(rows, axis=0)).max(1) > 0)
    last = int(differs[-1]) + 2 if len(differs) else 0
    return last < len(rows) * 0.95
