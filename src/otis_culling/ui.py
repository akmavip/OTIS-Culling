"""Source-fidelity Qt painter primitives, deterministic and non-destructive."""
from __future__ import annotations

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter


SOURCE_REJECT_OVERLAY_ALPHA = 0.35
SOURCE_REJECT_GRAY_MIX = 1.0 - 0.5 / (1.0 - SOURCE_REJECT_OVERLAY_ALPHA)


def read_bounded_preview(png: bytes | None) -> QImage:
    """Check saved PNG size and dimensions before allocating its pixels."""
    if not png or len(png) > 8 * 1024 * 1024:
        return QImage()
    buffer = QBuffer()
    buffer.setData(png)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"png")
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > 1600:
        return QImage()
    return reader.read()


def original_removed_image(image: QImage, background: QColor) -> QImage:
    """Source-style rejected preview: gray blend followed by theme-color overlay.

    Does not mutate the original QImage or file on disk.
    """
    result = image.convertToFormat(QImage.Format.Format_RGB32)
    gray_weight = min(1.0, max(0.0, SOURCE_REJECT_GRAY_MIX))
    alpha = min(1.0, max(0.0, SOURCE_REJECT_OVERLAY_ALPHA))
    if gray_weight <= 0 and alpha <= 0:
        return result.copy()
    painter = QPainter(result)
    try:
        if gray_weight > 0:
            grayscale = (
                image.convertToFormat(QImage.Format.Format_Grayscale8)
                .convertToFormat(QImage.Format.Format_RGB32)
            )
            painter.setOpacity(gray_weight)
            painter.drawImage(0, 0, grayscale)
            painter.setOpacity(1.0)
        if alpha > 0:
            color = QColor(background)
            color.setAlphaF(alpha)
            painter.fillRect(result.rect(), color)
    finally:
        painter.end()
    return result


def source_border_kind(
    *,
    manual_kept: bool = False,
    head_down_unreviewed: bool = False,
    duplicate_tab: bool = False,
    machine_selected: bool = False,
    originally_error: bool = False,
    rejected: bool = False,
) -> str:
    """Original LocAnhPage._loai_vien branch priority, independent of issue badges."""
    if manual_kept:
        return "giu"
    if head_down_unreviewed:
        return "canh_bao"
    if duplicate_tab and machine_selected and not originally_error:
        return "giu"
    if rejected:
        return "xam"
    return ""
