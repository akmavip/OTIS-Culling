"""Shared Windows executable, application and gallery identity."""
from pathlib import Path

from PySide6.QtGui import QIcon

ICON_PATH = Path(__file__).parent / "assets" / "otis.ico"


def application_icon():
    return QIcon(str(ICON_PATH))


def install_application_icon(app):
    app.setWindowIcon(application_icon())
