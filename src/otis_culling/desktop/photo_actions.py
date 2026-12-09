"""Shared colors and accessible controls for inspecting photographs."""
from PySide6.QtWidgets import QPushButton


def style_decision(button, keep):
    background, border = ("#174632", "#48b982") if keep else ("#49232a", "#dc737d")
    button.setStyleSheet(f"QPushButton {{color:white; background:{background}; border:1px solid {border};"
                         "border-radius:4px; padding:4px 8px;} QPushButton:focus {border:2px solid white;}")


def label_choices(keep_button, reject_button, name, *, comparing=False, pair=False, shortcuts=False):
    if pair:
        for button, label in ((keep_button, "Giữ cả 2"), (reject_button, "Bỏ cả 2")):
            title = f"{label} · {name}"
            button.setText(label)
            button.setAccessibleName(title)
            button.setToolTip(title)
        return
    for button, verb in ((keep_button, "Giữ"), (reject_button, "Bỏ")):
        label = f"{verb} ảnh bên trái" if comparing else verb
        title = f"{label} · {name}" if comparing else f"{verb} {name}"
        key = ("Space" if verb == "Giữ" else "Del") if shortcuts else ""
        button.setText(f"{verb} · {key}" if key else label)
        button.setAccessibleName(f"{title} · {key}" if key else title)
        button.setToolTip(f"{button.accessibleName()} trong phiên lọc.")


def close_photo(callback):
    button = QPushButton("×")
    button.setAutoDefault(False)
    button.setFixedSize(32, 30)
    button.setAccessibleName("Đóng ảnh")
    button.setToolTip("Đóng ảnh (Esc)")
    style_decision(button, False)
    button.clicked.connect(callback)
    return button
