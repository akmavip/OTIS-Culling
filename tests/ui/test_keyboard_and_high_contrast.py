"""CM18: accessible names, focusable controls and high contrast tokens."""
from otis_culling.app import MainWindow
from otis_culling.desktop.accessibility import ThemeTokens


def test_accessible_primary_controls_and_shortcuts(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(window)
    required=(window.analyze_button,window.pause_button,window.resume_button,
              window.cancel_button,window.view_grid_btn,window.view_large_btn,
              window.view_list_btn,window.undo_button,window.redo_button)
    assert all(widget.accessibleName() for widget in required)
    assert all(widget.focusPolicy().value != 0 for widget in required)


def test_high_contrast_colors_have_separate_focus_token():
    theme=ThemeTokens.high_contrast()
    assert theme.background != theme.foreground
    assert theme.focus != theme.background
    assert theme.accent != theme.background

def test_keyboard_card_actions_arrows_escape_and_guarded_delete(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.photo_grid import PhotoGrid, PhotoListModel
    model=PhotoListModel()
    for name in ("one.jpg","two.jpg"):
        asset=PhotoAsset(name,tmp_path/name,tmp_path,name)
        model.append(PhotoAnalysis(asset,PhotoDecision(name)))
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(600,420)
    grid.show()
    grid.setFocus()
    grid.setCurrentIndex(model.index(0,0))
    opened=[]; toggled=[]
    grid.openRequested.connect(opened.append)
    grid.keepRequested.connect(toggled.append)
    qtbot.keyClick(grid,Qt.Key.Key_Right)
    qtbot.keyClick(grid,Qt.Key.Key_Return)
    qtbot.keyClick(grid,Qt.Key.Key_Space)
    qtbot.keyClick(grid,Qt.Key.Key_Delete)
    assert opened==["two.jpg"] and toggled==["two.jpg"]
    assert model.rowCount()==2
    qtbot.keyClick(grid,Qt.Key.Key_Escape)
    assert not grid.selectedIndexes()
    assert model.index(1,0).data(Qt.ItemDataRole.AccessibleTextRole)=="two.jpg"


def test_source_entry_and_key_controls_have_screenreader_names(qtbot,tmp_path):
    from PySide6.QtCore import Qt
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    for widget in (w.tree,w.grid,w.path_entry,w.thumb_slider,w.mode,w.progress_bar):
        assert widget.accessibleName().strip()
    w.show(); w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow)
    w.path_entry.setFocus()
    qtbot.keyClicks(w.path_entry,"abc")
    qtbot.keyClick(w.path_entry,Qt.Key.Key_Z,Qt.KeyboardModifier.ControlModifier)
    assert w.path_entry.text()==""
    qtbot.keyClick(w.path_entry,Qt.Key.Key_Tab)
    assert not w.path_entry.hasFocus()
    qtbot.keyClick(w.focusWidget(),Qt.Key.Key_Tab,Qt.KeyboardModifier.ShiftModifier)
    assert w.path_entry.hasFocus()


def test_compact_review_window_keeps_toolbar_actions_visible(qtbot,tmp_path):
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QAbstractButton
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    w.resize(819,790)
    w.show()
    qtbot.waitUntil(w.isVisible)
    assert w.width()==819
    for button in w.findChildren(QAbstractButton):
        if not button.isVisible() or not button.text():
            continue
        geometry=QRect(button.mapTo(w,QPoint()),button.size())
        assert w.rect().contains(geometry),button.text()
        assert button.width()>=button.fontMetrics().horizontalAdvance(button.text()),button.text()


def test_high_contrast_focus_and_keyboard_review_history(qtbot,tmp_path,monkeypatch):
    from PySide6.QtCore import Qt
    from otis_culling.desktop import accessibility
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    monkeypatch.setattr(accessibility,"windows_high_contrast",lambda:True)
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    w.show();w.activateWindow();qtbot.waitUntil(w.isActiveWindow)
    assert w.grid.property("highContrastReview")
    assert accessibility.ThemeTokens.high_contrast().focus in w.path_entry.styleSheet()
    asset=PhotoAsset("test",tmp_path/"p.jpg",tmp_path,"p.jpg")
    w.model.replace([PhotoAnalysis(asset,PhotoDecision("test"))])
    w.grid.setCurrentIndex(w.model.index(0,0));w.grid.setFocus()
    qtbot.keyClick(w.grid,Qt.Key.Key_Space)
    assert w.model.find("test").decision.override is False
    qtbot.keyClick(w.grid,Qt.Key.Key_Z,Qt.KeyboardModifier.ControlModifier)
    assert w.model.find("test").decision.override is None
    qtbot.keyClick(w.grid,Qt.Key.Key_Y,Qt.KeyboardModifier.ControlModifier)
    assert w.model.find("test").decision.override is False

def test_folder_tree_and_live_lane_activate_from_keyboard(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis

    child = tmp_path / "photos"
    child.mkdir()
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    window.show()
    root = window.folder_model.setRootPath(str(tmp_path))
    window.tree.setRootIndex(root)
    qtbot.waitUntil(lambda: window.folder_model.index(str(child)).isValid())
    folders = []
    monkeypatch.setattr(window, "set_source_folder", folders.append)
    window.tree.setCurrentIndex(window.folder_model.index(str(child)))
    qtbot.keyClick(window.tree, Qt.Key.Key_Return)
    assert folders == [child]

    panel = window.live_lanes
    panel.show()
    panel.start("run", 1)
    asset = PhotoAsset("photo", child / "photo.jpg", child, "photo.jpg")
    panel.push(PhotoAnalysis(asset, PhotoDecision(asset.asset_id)), run_id="run", generation=1)
    opened = []
    panel.openRequested.connect(opened.append)
    panel.photo_list.setCurrentRow(0)
    qtbot.keyClick(panel.photo_list, Qt.Key.Key_Return)
    assert opened == [asset.asset_id]

def test_live_progress_coalesces_intermediate_widget_updates(qtbot, tmp_path):
    from PySide6.QtTest import QSignalSpy
    from otis_culling.workflows.events import RunPhase

    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    window.live_progress.phase(RunPhase.ANALYZING, total=100)
    updates = QSignalSpy(window.progress_bar.valueChanged)
    for completed in range(1, 100):
        window._analysis_progress(completed, 100)

    assert updates.count() == 0
    qtbot.waitUntil(lambda: window.progress_bar.value() == 84)
    assert updates.count() == 1
    assert "99/100" in window.status_label.text()

def test_card_group_and_issue_evidence_actions_are_available_from_keyboard(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMenu
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.photo_grid import PhotoGrid, PhotoListModel

    model = PhotoListModel()
    asset = PhotoAsset("photo", tmp_path / "photo.jpg", tmp_path, "photo.jpg")
    decision = PhotoDecision(asset.asset_id)
    decision.group_id = "group"
    decision.machine_rank = 1
    decision.issues.add("BLUR")
    model.append(PhotoAnalysis(asset, decision))
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.show()
    grid.setCurrentIndex(model.index(0, 0))
    groups = []
    issues = []
    grid.groupRequested.connect(groups.append)
    grid.issueRequested.connect(lambda asset_id, issue: issues.append((asset_id, issue)))

    for key, modifiers, prefix in (
        (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier, "Xem nhóm trùng"),
        (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier, "Xem bằng chứng"),
    ):
        qtbot.keyClick(grid, key, modifiers)
        menu = grid.findChild(QMenu, "photoKeyboardMenu")
        assert menu is not None and menu.isVisible()
        action = next(action for action in menu.actions() if action.text().startswith(prefix))
        menu.setActiveAction(action)
        qtbot.keyClick(menu, Qt.Key.Key_Return)
        assert not menu.isVisible()
    assert groups == ["group"]
    assert issues == [("photo", "BLUR")]
