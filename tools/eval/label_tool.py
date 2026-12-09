"""Keyboard labelling tool for the answer set.

Usage: python tools/eval/label_tool.py <labels.csv>

Keys: K keep | 1 eyes closed | 2 blur | 3 duplicate | 4 other | G group with previous
      B best of group | Left/Right previous/next | Ctrl+S save
"""
import csv
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

FIELDS = ["folder", "file", "verdict", "reason", "group", "best"]
REASONS = {Qt.Key_1: "EYES_CLOSED", Qt.Key_2: "BLUR", Qt.Key_3: "DUPLICATE", Qt.Key_4: "OTHER"}


class LabelWindow(QWidget):
    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        with path.open(newline="", encoding="utf-8-sig") as stream:
            self.rows = list(csv.DictReader(stream))
        if not self.rows:
            raise SystemExit("labels.csv has no rows")
        self.index = next((i for i, r in enumerate(self.rows) if not r["verdict"]), 0)
        self.resize(1200, 800)
        self.image = QLabel(alignment=Qt.AlignCenter)
        self.image.setMinimumSize(1, 1)
        self.status = QLabel()
        layout = QVBoxLayout(self)
        layout.addWidget(self.image, 1)
        layout.addWidget(self.status)
        self.setFocusPolicy(Qt.StrongFocus)
        self.show_current()

    def save(self):
        with self.path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(self.rows)

    def current(self) -> dict:
        return self.rows[self.index]

    def show_current(self):
        row = self.current()
        reader = QImageReader(str(Path(row["folder"]) / row["file"]))
        reader.setAutoTransform(True)
        image = reader.read()
        self.pixmap = QPixmap.fromImage(image) if not image.isNull() else QPixmap()
        self.refit()
        label = row["verdict"] + (f"/{row['reason']}" if row["reason"] else "") or "-"
        group = f" group={row['group']}" if row["group"] else ""
        best = " BEST" if row["best"] == "1" else ""
        self.status.setText(f"{row['file']}   {self.index + 1}/{len(self.rows)}   [{label}]{group}{best}")

    def refit(self):
        if not self.pixmap.isNull():
            self.image.setPixmap(self.pixmap.scaled(self.image.size(), Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation))
        else:
            self.image.setText("Không đọc được ảnh")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "pixmap"):
            self.refit()

    def move(self, step: int):
        self.index = max(0, min(len(self.rows) - 1, self.index + step))
        self.show_current()

    def next_group_code(self) -> str:
        numbers = [int(r["group"][1:]) for r in self.rows if r["group"].startswith("g") and r["group"][1:].isdigit()]
        return f"g{max(numbers, default=0) + 1}"

    def keyPressEvent(self, event):
        key, row = event.key(), self.current()
        if key == Qt.Key_S and event.modifiers() & Qt.ControlModifier:
            self.save()
            return
        if key == Qt.Key_K:
            row["verdict"], row["reason"] = "KEEP", ""
            self.save()
            self.move(1)
        elif key in REASONS:
            row["verdict"], row["reason"] = "REJECT", REASONS[key]
            self.save()
            self.move(1)
        elif key == Qt.Key_G and self.index > 0:
            previous = self.rows[self.index - 1]
            if not previous["group"]:
                previous["group"] = self.next_group_code()
            row["group"] = previous["group"]
            self.save()
            self.show_current()
        elif key == Qt.Key_B and row["group"]:
            for other in self.rows:
                if other["group"] == row["group"]:
                    other["best"] = ""
            row["best"] = "1"
            self.save()
            self.show_current()
        elif key == Qt.Key_Left:
            self.move(-1)
        elif key == Qt.Key_Right:
            self.move(1)
        else:
            super().keyPressEvent(event)


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        raise SystemExit("usage: label_tool.py <labels.csv>")
    application = QApplication([])
    window = LabelWindow(Path(args[0]))
    window.show()
    sys.exit(application.exec())


if __name__ == "__main__":
    main()
