"""CM19 original ACT028–029 group quota controls call real callbacks."""
from pathlib import Path
from PySide6.QtCore import Qt
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.group_review import GroupReviewDialog


def test_act028_029_group_count_and_percent_apply(qtbot,tmp_path):
    records=[]
    for index in range(5):
        asset=PhotoAsset(str(index),tmp_path/f"a{index}.jpg",tmp_path,f"a{index}.jpg")
        decision=PhotoDecision(str(index),group_id="g",machine_rank=index+1)
        records.append(PhotoAnalysis(asset,decision,status="OK"))
    actual=[]
    dialog=GroupReviewDialog(records,group_id="g",on_quota=lambda *args:actual.append(args))
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.quota_type.setCurrentText("COUNT")
    dialog.keep_count.setValue(4)
    qtbot.mouseClick(dialog.apply_quota_button,Qt.MouseButton.LeftButton)
    assert actual[-1]==("COUNT",4,30)
    dialog.quota_type.setCurrentText("PERCENT")
    dialog.keep_percent.setValue(70)
    qtbot.mouseClick(dialog.apply_quota_button,Qt.MouseButton.LeftButton)
    assert actual[-1]==("PERCENT",4,70)
