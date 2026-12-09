"""Full-resolution display frames for the detail viewer (V11.4, tier T2).

Tier model: T0 thumbnail <=450px (grid), T1 fit preview <=1600px
(ThumbnailService disk cache), T2 full-res frame decoded only on real
zoom. T2 frames live in RAM only: never written to the thumbnail disk
cache and never encoded to PNG. Decoding runs on a worker thread and
the finished QImage is published through a worker attribute, following
the _VerifiedDetailWorker pattern in desktop/detail_dialog.py.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from PIL import Image, ImageOps
from PySide6.QtCore import QThread
from PySide6.QtGui import QImage

MAX_PIXELS = 80_000_000  # aligned with analysis.load_raw_sensor_rgb


# ---------------------------------------------------------------- pure logic

def cap_dimensions(width, height, max_pixels=MAX_PIXELS):
    """Downscale (w, h) proportionally so w*h <= max_pixels; never upscale."""
    width, height = int(width), int(height)
    if width <= 0 or height <= 0 or max_pixels <= 0:
        return width, height
    if width * height <= max_pixels:
        return width, height
    scale = (max_pixels / (width * height)) ** 0.5
    return max(1, int(width * scale)), max(1, int(height * scale))


def required_side(original, max_pixels=MAX_PIXELS):
    """Long side a T2 decode must reach for original size (w, h), after cap."""
    w, h = cap_dimensions(original[0], original[1], max_pixels)
    return max(w, h)


def needs_full_frame(frame_long, original, rendered_long):
    """True when the on-screen render already upscales the current frame
    and a T2 decode would add real pixels."""
    if frame_long <= 0 or rendered_long <= 0:
        return False
    return frame_long < required_side(original) and rendered_long > frame_long


def true_zoom_percent(rendered_w, original_w):
    """Display scale relative to the original file, or None when the
    original width is unknown (never invent a percentage)."""
    if not original_w or original_w <= 0 or rendered_w <= 0:
        return None
    return round(100 * rendered_w / original_w)


def choose_raw_source(embedded_size, original_size):
    """RAW T2 source: embedded JPEG preview first; sensor postprocess only
    when the embedded preview is smaller than the recorded original."""
    if original_size and max(original_size) > 0 and max(embedded_size) < max(original_size):
        return "sensor"
    return "embedded"


# ------------------------------------------------------------------- decode

def _cancelled(cancel):
    return cancel is not None and cancel.is_cancelled()


def _qimage_from_rgb_bytes(data, width, height):
    return QImage(data, width, height, width * 3, QImage.Format.Format_RGB888).copy()


def _decode_raster(path):
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGB")
        w, h = cap_dimensions(*image.size)
        if (w, h) != image.size:
            image = image.resize((w, h), Image.Resampling.LANCZOS)
        return _qimage_from_rgb_bytes(image.tobytes(), image.width, image.height)


def _decode_raw(path, asset):
    from ..analysis import load_raw_sensor_rgb, load_rgb

    frame = load_rgb(path, max_side=0)
    height, width = frame.shape[0], frame.shape[1]
    original = (int(getattr(asset, "width", 0) or 0), int(getattr(asset, "height", 0) or 0))
    if choose_raw_source((width, height), original) == "sensor":
        sensor = load_raw_sensor_rgb(path)
        if sensor is not None and sensor.shape[0] * sensor.shape[1] > width * height:
            frame = sensor
            height, width = frame.shape[0], frame.shape[1]
    w, h = cap_dimensions(width, height)
    if (w, h) != (width, height):
        image = Image.fromarray(frame, "RGB").resize((w, h), Image.Resampling.LANCZOS)
        return _qimage_from_rgb_bytes(image.tobytes(), w, h)
    import numpy as np

    frame = np.ascontiguousarray(frame, dtype=np.uint8)
    return _qimage_from_rgb_bytes(frame.tobytes(), width, height)


def decode_full_frame(asset, cancel=None):
    """Decode the source at full resolution (capped at MAX_PIXELS).

    Returns (QImage, diagnostic). The image is null when decoding failed,
    was cancelled, or the source changed during decode. Read-only: the
    source file is never written.
    """
    from ..analysis import RAW_EXTENSIONS

    source = Path(asset.path)
    started = perf_counter()
    try:
        before = source.stat()
    except OSError as exc:
        return QImage(), "FULL_PREVIEW_UNAVAILABLE:" + type(exc).__name__
    if _cancelled(cancel):
        return QImage(), "CANCELLED"
    try:
        if source.suffix.lower() in RAW_EXTENSIONS:
            frame = _decode_raw(source, asset)
        else:
            frame = _decode_raster(source)
    except Exception as exc:  # decoder boundary: report, never raise into UI
        return QImage(), "FULL_PREVIEW_UNAVAILABLE:" + type(exc).__name__
    if _cancelled(cancel):
        return QImage(), "CANCELLED"
    try:
        after = source.stat()
    except OSError as exc:
        return QImage(), "FULL_PREVIEW_UNAVAILABLE:" + type(exc).__name__
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        return QImage(), "SOURCE_CHANGED_DURING_DECODE"
    if frame.isNull():
        return frame, "FULL_PREVIEW_UNAVAILABLE:EmptyFrame"
    try:
        from ..diagnostics import timing

        timing.mark("FULL_PREVIEW_DECODE", elapsed_ms=(perf_counter() - started) * 1000,
                    pixels=frame.width() * frame.height(), tier="T2",
                    format=source.suffix.lower().lstrip("."))
    except Exception:
        pass  # timing is opt-in observability, never a decode dependency
    return frame, None


class FullPreviewWorker(QThread):
    """Decode one T2 frame off the GUI thread; read .frame/.diagnostic
    only after the finished signal, as with _VerifiedDetailWorker."""

    def __init__(self, record, generation, parent=None):
        super().__init__(parent)
        self.setObjectName("photoFullPreview")
        self.record = replace(
            record, asset=replace(record.asset),
            source_fingerprints=deepcopy(record.source_fingerprints),
        )
        self.generation = generation
        self.frame = QImage()
        self.diagnostic = None

    def is_cancelled(self):
        return self.isInterruptionRequested()

    def run(self):
        if self.is_cancelled():
            return
        self.frame, self.diagnostic = decode_full_frame(self.record.asset, cancel=self)
