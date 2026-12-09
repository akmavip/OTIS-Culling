"""Live preview renders bounded cached thumbnail bytes, not original photos."""
from io import BytesIO
from pathlib import Path
from PIL import Image
from PySide6.QtGui import QPixmap
from otis_culling.desktop.live_lanes import LiveLanePanel
from otis_culling.engine import PhotoAnalysis
from otis_culling.core import PhotoAsset,PhotoDecision


def test_hover_thumbnail_displays_stored_png_without_opening_original(qtbot,tmp_path):
    png=BytesIO()
    Image.new("RGB",(210,140),(150,70,30)).save(png,format="PNG")
    source=tmp_path/"original.jpg"
    # Deliberately nonexistent photo path to prove preview uses existing bytes.
    item=PhotoAnalysis(
        PhotoAsset("img1",source,tmp_path,source.name),
        PhotoDecision("img1",issues={"BLUR"}),status="OK",
        thumbnail_png=png.getvalue()
    )
    panel=LiveLanePanel()
    qtbot.addWidget(panel)
    panel.start("run1",2)
    assert panel.push(item,run_id="run1",generation=2)
    assert panel.hover_photo("img1")
    preview=panel.preview_label.pixmap()
    assert isinstance(preview,QPixmap) and not preview.isNull()
    assert max(preview.width(),preview.height())<=512
    assert not source.exists()
