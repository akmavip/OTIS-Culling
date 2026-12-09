"""CM19 direct Qt selection, double-click and detail keyboard evidence."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel
from otis_culling.desktop.detail_dialog import PhotoDetailDialog


def _records(root,count=4):
    records=[]
    for i in range(count):
        image=root/(f"portrait{i}.jpg")
        Image.new("RGB",(80,90),(10*i,100,130)).save(image)
        asset=PhotoAsset(str(i),image,root,image.name)
        records.append(PhotoAnalysis(asset,PhotoDecision(str(i)),status="OK"))
    return records


def test_act020_021_022_023_mouse_selection_and_detail_double_click(qtbot,tmp_path):
    model=PhotoListModel()
    model.replace(_records(tmp_path))
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(1100,520)
    grid.show()
    qtbot.wait(40)
    def point(row):
        rect=grid.visualRect(model.index(row,0))
        return rect.center()
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point(0))
    assert [index.row() for index in grid.selectedIndexes()]==[0]
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ShiftModifier,pos=point(2))
    assert {index.row() for index in grid.selectedIndexes()}=={0,1,2}
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ControlModifier,pos=point(1))
    assert {index.row() for index in grid.selectedIndexes()}=={0,2}
    opened=[]
    grid.openRequested.connect(opened.append)
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point(3))
    qtbot.mouseDClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point(3))
    assert opened==["3"]


def test_act024_025_detail_arrow_keys_and_esc(qtbot,tmp_path):
    records=_records(tmp_path,2)
    dialog=PhotoDetailDialog(records,start_asset_id="0")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.keyClick(dialog,Qt.Key.Key_Right)
    assert dialog.active_asset_id=="1"
    qtbot.keyClick(dialog,Qt.Key.Key_Left)
    assert dialog.active_asset_id=="0"
    qtbot.keyClick(dialog,Qt.Key.Key_Escape)
    assert not dialog.isVisible()
