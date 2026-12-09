from threading import Event

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QScrollArea, QVBoxLayout, QWidget

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import PhotoDetailDialog, _VerifiedDetailWorker
from otis_culling.engine import PhotoAnalysis


LEFT = Qt.MouseButton.LeftButton


def photo(root):
    path = root / "studio.jpg"
    Image.new("RGB", (180, 280), (80, 100, 140)).save(path)
    return PhotoAnalysis(PhotoAsset("a", path, root, path.name), PhotoDecision("a"), status="OK")


def mouse(widget, kind, point, modifiers=Qt.KeyboardModifier.NoModifier):
    local = QPointF(widget.mapFromGlobal(point))
    down = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else LEFT
    event = QMouseEvent(kind, local, QPointF(point), LEFT, down, modifiers)
    QApplication.sendEvent(widget, event)


def test_slow_double_over_underlying_button_preserves_focus_and_scroll(qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(1000, 690)
    outer = QVBoxLayout(owner)
    area = QScrollArea()
    outer.addWidget(area)
    page = QWidget()
    page.setFixedSize(900, 1300)
    area.setWidget(page)
    origin = QPushButton("open A", page)
    origin.setGeometry(350, 415, 110, 40)
    keep_b = QPushButton("keep B", page)
    keep_b.setGeometry(10, 410, 65, 40)
    owner.show()
    owner.activateWindow()
    qtbot.waitUntil(owner.isActiveWindow)
    origin.setFocus()
    area.verticalScrollBar().setValue(310)
    initial_scroll = area.verticalScrollBar().value()
    changed = []
    keep_b.clicked.connect(lambda: changed.append(True))

    dialog = PhotoDetailDialog([photo(tmp_path)], start_asset_id="a", parent=owner)
    qtbot.addWidget(dialog)
    dialog.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is dialog)
    point = keep_b.mapToGlobal(keep_b.rect().center())
    assert dialog.childAt(dialog.mapFromGlobal(point)) is None
    qtbot.mouseClick(dialog.zoom_in_button, LEFT)
    assert dialog.current_zoom == 1.25
    qtbot.mouseClick(dialog.image_label, LEFT)
    assert dialog.isVisible()
    area.verticalScrollBar().setValue(initial_scroll + 10)
    finishes = []
    dialog.finished.connect(finishes.append)
    mouse(dialog, QEvent.Type.MouseButtonPress, point)
    assert finishes == [QDialog.DialogCode.Rejected]
    mouse(keep_b, QEvent.Type.MouseButtonRelease, point)
    qtbot.wait(max(1, QApplication.styleHints().mouseDoubleClickInterval() - 70))
    # Some platforms retarget the second down to the newly active HWND as an
    # ordinary press. Qt may then deliver a double-click before its release.
    mouse(keep_b, QEvent.Type.MouseButtonPress, point)
    mouse(keep_b, QEvent.Type.MouseButtonDblClick, point)
    mouse(keep_b, QEvent.Type.MouseButtonRelease, point)
    assert changed == []
    assert finishes == [QDialog.DialogCode.Rejected]
    assert owner.focusWidget() is origin
    assert area.verticalScrollBar().value() == initial_scroll
    qtbot.mouseClick(keep_b, LEFT)
    assert changed == [True]


def test_only_top_detail_closes_and_new_point_works_immediately(qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(930, 650)
    owner.show()
    record = photo(tmp_path)
    bottom = PhotoDetailDialog([record], start_asset_id="a", parent=owner)
    qtbot.addWidget(bottom)
    bottom.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is bottom)
    top = PhotoDetailDialog([record], start_asset_id="a", parent=owner)
    qtbot.addWidget(top)
    top.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is top)
    point = top.mapToGlobal(QPoint(4, 6))
    mouse(top, QEvent.Type.MouseButtonPress, point)
    mouse(bottom, QEvent.Type.MouseButtonRelease, point)
    mouse(bottom, QEvent.Type.MouseButtonDblClick, point)
    mouse(bottom, QEvent.Type.MouseButtonRelease, point)
    assert bottom.isVisible() and not top.isVisible()
    assert QApplication.activeModalWidget() is bottom
    qtbot.mouseClick(bottom.zoom_in_button, LEFT)
    assert bottom.current_zoom == 1.25
    qtbot.mouseClick(bottom.title_close, LEFT)
    assert not bottom.isVisible()


def test_independent_press_during_interval_and_click_in_preview_letterbox(qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(960, 700)
    button = QPushButton("other", owner)
    owner.show()
    dialog = PhotoDetailDialog([photo(tmp_path)], start_asset_id="a", parent=owner)
    qtbot.addWidget(dialog)
    dialog.open()
    qtbot.waitUntil(lambda: dialog.image_label.width() < dialog.scroll.viewport().width() - 10)
    viewport = dialog.scroll.viewport()
    point = viewport.mapToGlobal(QPoint(2, viewport.height() // 2))
    assert dialog.childAt(dialog.mapFromGlobal(point)) is viewport
    mouse(viewport, QEvent.Type.MouseButtonPress, point)
    mouse(owner, QEvent.Type.MouseButtonRelease, point)
    assert not dialog.isVisible()
    with qtbot.waitSignal(button.clicked):
        qtbot.mouseClick(button, LEFT)


def test_background_closes_immediately_while_source_io_is_finishing(qtbot, monkeypatch, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    record = photo(tmp_path)
    record.source_fingerprints = {"pending": {}}
    window.model.replace([record])
    window.show()
    entered, release = Event(), Event()

    def verify(worker):
        entered.set()
        release.wait(5)

    monkeypatch.setattr(_VerifiedDetailWorker, "run", verify)
    observed = []

    def outside():
        if not entered.is_set():
            QTimer.singleShot(5, outside)
            return
        dialog = QApplication.activeModalWidget()
        mouse(dialog, QEvent.Type.MouseButtonPress, dialog.mapToGlobal(QPoint(2, 2)))
        observed.append(dialog.isVisible())

    QTimer.singleShot(5, outside)
    try:
        window.open_photo("a")
        assert observed == [False]
        assert window._live_detail_dialog is None
        assert not window._active_workers()
        assert any(worker.objectName() == "photoSourceVerification"
                   for worker in window._active_workers(include_source_card=True))
        window.close()
        assert not window._review_history_closed
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._review_history_closed, timeout=5000)


def test_photo_drag_and_ctrl_wheel_zoom_without_dismissing(qtbot, tmp_path):
    from PySide6.QtGui import QWheelEvent

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(1000, 680)
    owner.show()
    dialog = PhotoDetailDialog([photo(tmp_path)], start_asset_id="a", parent=owner)
    qtbot.addWidget(dialog)
    dialog.open()
    qtbot.waitUntil(lambda: dialog.image_label.isVisible() and dialog.image_label.height() > 150)
    image = dialog.image_label
    local = QPointF(image.rect().center())
    global_point = QPointF(image.mapToGlobal(local.toPoint()))
    wheel = QWheelEvent(local, global_point, QPoint(), QPoint(0, 120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(image, wheel)
    assert dialog.current_zoom == 1.25
    bar = dialog.scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 20)
    bar.setValue(0)
    point = image.mapToGlobal(image.rect().center())
    mouse(image, QEvent.Type.MouseButtonPress, point)
    finish = point - QPoint(0, 20)
    motion = QMouseEvent(QEvent.Type.MouseMove, QPointF(image.mapFromGlobal(finish)),
                         QPointF(finish), Qt.MouseButton.NoButton, LEFT, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(image, motion)
    mouse(image, QEvent.Type.MouseButtonRelease, finish)
    assert bar.value() == 20
    assert dialog.isVisible()


def test_detail_from_small_compare_window_covers_full_gallery(qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(980, 670)
    owner.show()
    compare = QDialog(owner)
    qtbot.addWidget(compare)
    compare.resize(360, 270)
    compare.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is compare)
    detail = PhotoDetailDialog([photo(tmp_path)], start_asset_id="a", parent=owner)
    qtbot.addWidget(detail)
    detail.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is detail)
    point = owner.mapToGlobal(QPoint(4, 4))
    assert not compare.rect().contains(compare.mapFromGlobal(point))
    assert detail.rect().contains(detail.mapFromGlobal(point))
    mouse(detail, QEvent.Type.MouseButtonPress, point)
    mouse(owner, QEvent.Type.MouseButtonRelease, point)
    assert not detail.isVisible() and compare.isVisible()
    assert QApplication.activeModalWidget() is compare


def test_detail_follows_workspace_without_filtering_its_native_events(qtbot, tmp_path, monkeypatch):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(1000, 700)
    owner.show()

    def reject_workspace_filter(_observer):
        raise AssertionError("detail must not install a native event filter on the workspace")

    monkeypatch.setattr(owner, "installEventFilter", reject_workspace_filter)
    dialog = PhotoDetailDialog([photo(tmp_path)], start_asset_id="a", parent=owner)
    qtbot.addWidget(dialog)
    dialog.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is dialog)

    def overlays_workspace():
        return (dialog.size() == owner.size()
                and dialog.mapToGlobal(QPoint(0, 0)) == owner.mapToGlobal(QPoint(0, 0)))

    qtbot.waitUntil(overlays_workspace)
    owner.resize(1100, 740)
    owner.move(owner.pos() + QPoint(24, 16))
    qtbot.waitUntil(overlays_workspace)
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.isVisible())
    assert not dialog._workspace_timer.isActive()


def test_return_to_opening_photo_after_scrolling_grid_and_list(qtbot, tmp_path):
    from dataclasses import replace
    from PySide6.QtWidgets import QAbstractItemView

    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    base = photo(tmp_path)
    records = [replace(base, asset=replace(base.asset, asset_id=str(i)), decision=PhotoDecision(str(i)))
               for i in range(60)]
    window.model.replace(records)
    window.resize(1100, 700)
    window.show()
    window.activateWindow()
    grid = window.grid
    for mode in ("GRID", "LIST"):
        grid.set_display_mode(mode)
        grid.setFocus()
        anchor = window.model.visible_index("40")
        grid.setCurrentIndex(anchor)
        grid.scrollTo(anchor, QAbstractItemView.ScrollHint.PositionAtCenter)
        qtbot.waitUntil(lambda: grid.viewport().rect().contains(grid.visualRect(anchor).center()))
        y = grid.verticalScrollBar().value()
        assert y > 0
        selected = {i.row() for i in grid.selectedIndexes()}
        opened = []

        def close_by_background():
            detail = QApplication.activeModalWidget()
            if isinstance(detail, PhotoDetailDialog):
                opened.append(detail.active_asset_id)
                grid.verticalScrollBar().setValue(0)
                mouse(detail, QEvent.Type.MouseButtonPress, detail.mapToGlobal(QPoint(3, 3)))

        QTimer.singleShot(20, close_by_background)
        point = grid.card_delegate.card_action_rects(grid.visualRect(anchor))["expand"].center()
        qtbot.mouseClick(grid.viewport(), LEFT, pos=point)
        assert opened == ["40"]
        assert window.focusWidget() is grid and grid.currentIndex() == anchor
        assert grid.verticalScrollBar().value() == y
        assert {i.row() for i in grid.selectedIndexes()} == selected
