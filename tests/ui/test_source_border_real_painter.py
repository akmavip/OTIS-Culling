"""C39 source border states must NOT be silently replaced by issue badge color."""
from pathlib import Path
from PySide6.QtCore import QRect
from PySide6.QtGui import QPainter,QImage,QColor
from PySide6.QtWidgets import QStyleOptionViewItem
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoListModel,PhotoGrid


def _render(qtbot,issues,*,manual=None,kept=False,rank=None,active_issue="ANY",active_filter="ALL"):
    record=PhotoAnalysis(
        PhotoAsset("p",Path("photo.jpg"),Path("."),"photo.jpg"),
        PhotoDecision("p",auto_keep=kept,override=manual,
                      issues=set(issues),machine_rank=rank,
                      group_id="g" if rank is not None else None),
        status="OK"
    )
    model=PhotoListModel()
    model.replace([record])
    model.set_filter(active_filter)
    if active_issue!="ANY":
        model.set_issue(active_issue)
    assert model.rowCount() == 1
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    option=QStyleOptionViewItem()
    option.rect=QRect(0,0,194,231)
    image=QImage(194,231,QImage.Format.Format_ARGB32)
    image.fill(QColor("#111111"))
    painter=QPainter(image)
    try:
        grid.card_delegate.paint(painter,option,model.index(0))
    finally:
        painter.end()
    return image


def _color_visible(image,hex_color):
    target=QColor(hex_color)
    for y in range(3,8):
        for x in range(20,180):
            pixel=image.pixelColor(x,y)
            if max(abs(pixel.red()-target.red()),
                   abs(pixel.green()-target.green()),
                   abs(pixel.blue()-target.blue()))<=9:
                return True
    return False


def test_rejected_duplicate_border_is_source_gray_not_duplicate_yellow(qtbot):
    image=_render(qtbot,{"DUPLICATE"},kept=False)
    assert _color_visible(image,"#526070")
    assert not _color_visible(image,"#F2C94C")


def test_manual_keep_border_is_source_green_even_when_multiple_issues(qtbot):
    image=_render(qtbot,{"DUPLICATE","BLUR","EYES_CLOSED"},
                  kept=False,manual=True)
    assert _color_visible(image,"#2cc692")


def test_unreviewed_head_down_border_is_source_warning(qtbot):
    image=_render(qtbot,{"HEAD_DOWN_EYE"},kept=True)
    assert _color_visible(image,"#e39f4c")


def test_machine_pick_border_requires_error_tab_and_duplicate_filter(qtbot):
    for tab in ("ALL", "KEEP"):
        image = _render(qtbot, {"DUPLICATE"}, kept=True, rank=1,
                        active_issue="DUPLICATE", active_filter=tab)
        assert not _color_visible(image, "#2cc692"), tab

    # A user-rejected machine pick still has independent machine provenance.
    retained = _render(qtbot, {"DUPLICATE"}, kept=True, manual=False, rank=1,
                       active_issue="DUPLICATE", active_filter="REJECT")
    assert _color_visible(retained, "#2cc692")


def test_nonblocking_warning_is_not_an_original_hard_error(qtbot):
    image = _render(qtbot, {"DUPLICATE", "DARK_IMAGE"}, kept=True, manual=False,
                    rank=1, active_issue="DUPLICATE", active_filter="REJECT")
    assert _color_visible(image, "#2cc692")
