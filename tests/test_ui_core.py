from PySide6.QtGui import QImage, QColor

from otis_culling.ui import original_removed_image, source_border_kind


def test_original_rejected_photo_has_grayscale_then_35_percent_background():
    src = QImage(8, 8, QImage.Format.Format_RGB32)
    src.fill(QColor(230, 40, 20))
    before = src.pixelColor(1, 1)
    bg = QColor(10, 11, 15)
    rejected = original_removed_image(src, bg)
    output = rejected.pixelColor(1, 1)
    assert before.red() == 230
    assert rejected is not src
    assert output.red() < before.red()
    assert output.green() > 11
    assert 90 <= output.red() <= 170
    assert src.pixelColor(1, 1) == before  # source preview not mutated


def test_original_photo_border_kind_precedence():
    assert source_border_kind(manual_kept=True, rejected=True) == "giu"
    assert source_border_kind(head_down_unreviewed=True, rejected=True) == "canh_bao"
    assert source_border_kind(
        duplicate_tab=True, machine_selected=True, originally_error=False, rejected=True
    ) == "giu"
    assert source_border_kind(rejected=True) == "xam"
    assert source_border_kind() == ""
