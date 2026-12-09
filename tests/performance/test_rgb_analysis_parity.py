"""Protect existing culling evidence when optimizing full-frame pixel operations."""
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageOps
import pytest

from otis_culling.analysis import load_rgb
from otis_culling.engine import _signature


def legacy_pixels(path, max_side):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB").copy()
    if max_side > 0 and max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return np.asarray(image)


@pytest.mark.parametrize("mode,extension,rotation", [
    ("RGB", "jpg", 1), ("RGB", "jpg", 6), ("L", "jpg", 3),
    ("CMYK", "jpg", 8), ("RGBA", "png", 2), ("P", "png", 1),
])
def test_decoder_matches_all_upright_pixels(tmp_path, mode, extension, rotation):
    rgb = np.random.default_rng(323).integers(0, 256, (223, 317, 3), dtype=np.uint8)
    image = Image.fromarray(rgb).convert(mode)
    exif = Image.Exif()
    exif[274] = rotation
    path = tmp_path / f"frame.{extension}"
    image.save(path, exif=exif)
    for max_side in (0, 117):
        actual = load_rgb(path, max_side=max_side)
        np.testing.assert_array_equal(actual, legacy_pixels(path, max_side))
        assert actual.flags.c_contiguous and actual.dtype == np.uint8


def test_regular_jpeg_needs_no_full_size_rgb_copies(tmp_path):
    path = tmp_path / "upright.jpg"
    Image.new("RGB", (641, 427)).save(path)
    original = Image.Image.copy
    sizes = []

    def observe(image):
        sizes.append(image.size)
        return original(image)

    with patch.object(Image.Image, "copy", observe):
        load_rgb(path, max_side=320)
    assert (641, 427) not in sizes


@pytest.mark.parametrize("shape", [(1, 1), (17, 1), (833, 654), (1067, 1600)])
def test_color_signature_exactly_matches_saved_float32_measurements(shape):
    rng = np.random.default_rng(773)
    source = rng.integers(0, 256, (*shape, 3), dtype=np.uint8)
    for frame in (source, source[::-1], np.asfortranarray(source), np.full_like(source, 149)):
        pixels = frame.astype(np.float32)
        expected = (*pixels.mean(axis=(0, 1)), *pixels.std(axis=(0, 1)))
        assert _signature(frame) == tuple(map(float, expected))
