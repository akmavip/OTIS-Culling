from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from otis_culling.desktop.brand import application_icon, install_application_icon


def test_windows_brand_contains_small_and_large_icons():
    from otis_culling.desktop.brand import ICON_PATH
    with Image.open(ICON_PATH) as icon:
        for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            pixels = list(icon.ico.getimage((size, size)).convert("RGB").getdata())
            assert any(r > 180 and g > 120 and b < 155 for r, g, b in pixels)
            assert any(max(rgb) < 40 for rgb in pixels)
    spec = (Path(__file__).resolve().parents[2] / "OTIS_CULLING.spec").read_text()
    assert "icon=str(brand_icon)" in spec
    assert 'otis_culling/desktop/assets' in spec


def test_windows_and_child_dialog_inherit_brand():
    app = QApplication.instance() or QApplication([])
    install_application_icon(app)
    owner = QWidget()
    child = QDialog(owner)
    for icon in (owner.windowIcon(), child.windowIcon(), application_icon()):
        assert not icon.pixmap(16).isNull()
        assert not icon.pixmap(128).isNull()
