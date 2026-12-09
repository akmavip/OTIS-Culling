"""Measure hidden native Windows Qt geometry at process-only DPI and contrast settings."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (
    QApplication, QAbstractButton, QAbstractItemView, QComboBox, QLineEdit,
    QProgressBar, QSlider,
)

from measurement_provenance import capture_provenance
from otis_culling.app import MainWindow
from otis_culling.desktop import accessibility


def measure(scale, high_contrast):
    qt = QApplication(["cm18-layout", "-platform", "windows:dpiawareness=0"])
    accessibility.windows_high_contrast = lambda: high_contrast
    rows = []
    with tempfile.TemporaryDirectory(prefix="cm18-layout-") as temp:
        window = MainWindow(data_dir=Path(temp))
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.show()
        qt.processEvents()
        dpr = window.devicePixelRatioF()
        if abs(dpr - scale) > .02:
            raise RuntimeError(f"Measured DPR {dpr} differs from requested {scale}")
        control_types = (QAbstractButton, QAbstractItemView, QComboBox, QLineEdit, QProgressBar, QSlider)
        widgets = [widget for widget in window.findChildren(QObject)
                   if isinstance(widget, control_types)]
        for physical_width in (1024, 1366, 1600, 1920):
            logical = round(physical_width / dpr)
            window.resize(logical, round(1000 / dpr))
            qt.processEvents()
            window.layout().activate()
            world = window.centralWidget()
            bounds = QRect(world.mapTo(window, QPoint()), world.size())
            controls = []
            for widget in widgets:
                if not widget.isVisible() or (
                    isinstance(widget, QAbstractButton) and not widget.text()
                ):
                    continue
                accessible = QAccessible.queryAccessibleInterface(widget)
                name = accessible.text(QAccessible.Text.Name) if accessible else ""
                rect = QRect(widget.mapTo(window, QPoint()), widget.size())
                text_fits = not isinstance(widget, QAbstractButton) or (
                    widget.fontMetrics().horizontalAdvance(widget.text()) <= widget.width()
                )
                controls.append({
                    "name": name or type(widget).__name__,
                    "visible_bounds": bounds.contains(rect),
                    "keyboard_or_status": isinstance(widget, QProgressBar)
                        or widget.focusPolicy() != Qt.FocusPolicy.NoFocus,
                    "has_accessible_name": bool(name),
                    "fits_label": text_fits,
                })
            pixels = window.grab()
            rows.append({
                "requested_device_pixels": physical_width,
                "requested_logical_width": logical,
                "actual_logical_width": window.width(),
                "actual_device_pixels": pixels.width(),
                "size_hint_width": window.minimumSizeHint().width(),
                "qt_dpr": dpr,
                "high_contrast_forced": high_contrast,
                "semantic_controls": len(controls),
                "clipped": [x["name"] for x in controls if not x["visible_bounds"] or not x["fits_label"]],
                "missing_keyboard_or_name": [
                    x["name"] for x in controls
                    if not x["keyboard_or_status"] or not x["has_accessible_name"]
                ],
            })
        window.close()
        window.deleteLater()
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", type=float)
    parser.add_argument("--high-contrast", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.scale:
        print(json.dumps(measure(args.scale, args.high_contrast)))
        return
    if args.output is None:
        parser.error("--output is required for the full matrix")
    result = {
        "method": "Hidden native Windows Qt windows with process-only QT_SCALE_FACTOR and forced app contrast selection.",
        "coverage": "Initial review screen geometry, rendered pixel width and Qt semantic names/focus policies. Host system DPI and contrast settings stay unchanged.",
        "provenance": capture_provenance(__file__),
        "rows": [],
    }
    for scale in (1.0, 1.25):
        env = dict(os.environ, QT_SCALE_FACTOR=str(scale), QT_QPA_PLATFORM="windows")
        for contrast in (False, True):
            command = [sys.executable, __file__, "--scale", str(scale)]
            if contrast:
                command.append("--high-contrast")
            call = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
            result["rows"].extend(json.loads(call.stdout))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
