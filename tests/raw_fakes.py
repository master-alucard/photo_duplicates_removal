"""A stand-in for the rawpy module: "RAW files" described by a dict.

``install(monkeypatch, {"a.nef": {...}})`` keys on the file name.  Fields:
``preview`` (PIL image or None), ``size`` (sensor width, height), ``flip``
(LibRaw code), ``sensor`` (PIL image, as postprocess returns it: upright),
``orientation`` (EXIF tag inside the preview), ``date`` (EXIF text),
``error`` (LibRaw cannot open the file).
"""
from __future__ import annotations

import io
import sys
import types
from pathlib import Path

import numpy as np
from PIL import Image


def picture(seed: int, size=(480, 320)) -> Image.Image:
    """A photo-like picture: smooth shapes, different for every seed."""
    rng = np.random.default_rng(seed)
    grid = rng.integers(0, 256, (6, 8, 3), np.uint8)
    return Image.fromarray(grid).resize(size, Image.BICUBIC)


def jpeg_bytes(img: Image.Image, orientation: int = 0, date: str = "") -> bytes:
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    if date:
        exif.get_ifd(0x8769)[36867] = date
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92, exif=exif.tobytes())
    return out.getvalue()


def install(monkeypatch, files: "dict[str, dict]") -> None:
    class _Raw:
        def __init__(self, path):
            self.spec = files[Path(path).name]
            if self.spec.get("error"):
                raise ValueError("Unsupported file format or not RAW file")
            w, h = self.spec.get("size", (6000, 4000))
            self.sizes = types.SimpleNamespace(
                width=w, height=h, flip=self.spec.get("flip", 0))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def extract_thumb(self):
            img = self.spec.get("preview")
            if img is None:
                raise ValueError("no thumbnail")
            return types.SimpleNamespace(
                format="jpeg", data=jpeg_bytes(img, self.spec.get("orientation", 0),
                                               self.spec.get("date", "")))

        def postprocess(self, **_):
            return np.asarray(self.spec["sensor"].convert("RGB"))

    fake = types.ModuleType("rawpy")
    fake.imread = _Raw
    fake.ThumbFormat = types.SimpleNamespace(JPEG="jpeg", BITMAP="bitmap")
    monkeypatch.setitem(sys.modules, "rawpy", fake)
