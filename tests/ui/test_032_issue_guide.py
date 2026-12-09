from pathlib import Path
import sys

from PySide6.QtCore import QRect
from PySide6.QtGui import QFont, QFontInfo, QFontMetrics

from otis_culling.app import ensure_windows_fonts
from otis_culling.core import PhotoAsset, PhotoDecision, _REVIEW_WARNINGS
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.issue_presentation import ISSUE_MEANINGS, record_explanation
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def test_glossary_and_combined_eye_variant_evidence():
    assert len(ISSUE_MEANINGS) == 20
    assert _REVIEW_WARNINGS <= ISSUE_MEANINGS.keys()
    root = Path("test")
    records = [PhotoAnalysis(PhotoAsset(name, root/name, root, name), PhotoDecision(name))
               for name in ("DSC01301.JPG", "DSC01303.JPG")]
    photo, peer = records
    photo.decision.issues.add("EYE_UNCERTAIN")
    photo.face_evidence["face_observations"] = [{"left_ear": .280, "right_blink_score": .309}]
    photo.quality_evidence["burst_v3"] = dict(state="VARIANT", region="left_hand",
        reason="Hình ngón tay trái thay đổi.", peer_id=peer.asset.asset_id)
    result = record_explanation(photo, {p.asset.asset_id:p for p in records}.get)
    for expected in ("Khác tay trái", "0.309", "0.280", "DSC01303.JPG"):
        assert expected in result


def test_status_row_has_padding_and_never_overlaps_image_controls(qtbot):
    ensure_windows_fonts()
    font = QFont("Segoe UI", 8, QFont.Weight.Bold)
    if sys.platform == "win32":
        assert QFontInfo(font).family() == "Segoe UI"
    grid = PhotoGrid(PhotoListModel())
    qtbot.addWidget(grid)
    metrics = QFontMetrics(font, grid)
    for width in (114, 157, 290):
        rect = QRect(0, 0, width, 263)
        controls = grid.card_delegate.card_action_rects(rect)
        for label in ("Cần duyệt", "Giữ tay", "Ảnh đối chiếu", "Máy chọn #123", "Nhóm #123"):
            box = grid.card_delegate.status_rect(rect, label)
            assert rect.contains(box)
            assert box.width() >= 12 + metrics.horizontalAdvance(label)
            assert not any(box.intersects(control) for control in controls.values())


def test_policy_provenance_reports_profile_manual_override_and_suppressed_rule():
    name = "A.JPG"
    asset = PhotoAsset(name, Path(name), Path("."), name)
    record = PhotoAnalysis(asset, PhotoDecision(name, override=True), status="OK")
    record.quality_evidence["policy_result"] = dict(action="reject", winning="EYES_CLOSED",
        profile=dict(name="Sự kiện", mode="automatic", version=2),
        rules=[dict(code="EYES_CLOSED", action="reject", enabled=True, sufficient=True)])
    text = record_explanation(record)
    for expected in ("Giữ tay", "Sự kiện", "Tự động", "v2", "Nhắm mắt", "quy tắc khác được ưu tiên"):
        assert expected in text
