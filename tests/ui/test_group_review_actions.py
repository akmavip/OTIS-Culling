"""CM11 group review: deterministic rank/quota and manual overrides."""
from PIL import Image
from PySide6.QtCore import Qt

from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.app import MainWindow
from otis_culling.desktop.group_review import GroupReviewDialog
from otis_culling.sources.fingerprints import capture_source_fingerprints


def _group(tmp_path):
    records=[]
    for rank in range(1,5):
        name=f"photo{rank}.jpg"
        item=PhotoAnalysis(
            PhotoAsset(str(rank),tmp_path/name,tmp_path,name),
            PhotoDecision(str(rank),auto_keep=rank==1,
                          machine_rank=rank,group_id="group1"),
            status="OK"
        )
        item.decision.issues.add("DUPLICATE")
        records.append(item)
    return records


def test_group_review_displays_all_members_rank_and_quota(qtbot,tmp_path):
    records=_group(tmp_path)
    dialog=GroupReviewDialog(records,group_id="group1",keep_percent=30,keep_count=3)
    qtbot.addWidget(dialog)
    assert dialog.members_list.count()==4
    assert "Máy chọn #1" in dialog.members_list.item(0).text()
    assert dialog.keep_percent.value()==30
    assert dialog.keep_count.value()==3
    assert "4" in dialog.summary_label.text()
    dialog.close()


def test_group_review_changes_are_persisted_and_undoable(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(window)
    items=_group(tmp_path)
    window.model.replace(items)
    dialog=GroupReviewDialog(items,group_id="group1",
                             on_set_decision=window.set_manual_choice,
                             on_undo=window.undo_review,
                             on_redo=window.redo_review)
    qtbot.addWidget(dialog)
    dialog.members_list.setCurrentRow(2)
    dialog.set_keep()
    assert window.model.find("3").decision.is_kept
    dialog.undo()
    assert not window.model.find("3").decision.is_kept
    dialog.redo()
    assert window.model.find("3").decision.is_kept
    dialog.close()
    window.close()


def test_group_toolbar_opens_selected_duplicate_group(qtbot,monkeypatch,tmp_path):
    win=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(win)
    win.model.replace(_group(tmp_path))
    calls=[]
    monkeypatch.setattr(GroupReviewDialog,"exec",
                        lambda self:calls.append(self.group_id))
    qtbot.mouseClick(win.group_button,Qt.MouseButton.LeftButton)
    assert calls==["group1"]
    win.close()


def test_quota_and_review_refresh_open_group_from_current_model(qtbot, monkeypatch, tmp_path):
    from otis_culling.culling.groups import DuplicateService

    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.settings.keep_policy = "COUNT"
    window.settings.keep_count = 1
    source = tmp_path / "photos"
    source.mkdir()
    records = _group(source)[:3]
    for position, record in enumerate(records):
        path = record.asset.path
        Image.new("RGB", (32, 24), (30, 40, 50)).save(path)
        record.source_fingerprints = capture_source_fingerprints((path,))
        record.asset.captured_at = 100
        record.phash = b"\x00" * 32
        record.color_signature = (1, 2, 3, 4, 5, 6)
        record.sharpness = 10 - position
        record.decision.auto_keep = True
    groups = DuplicateService().apply_groups(records, window.settings)
    window.source_folder = source
    window.preview_complete = True
    window._analysis_done(records)
    assert window.analysis_finished and window._active_catalog_run_id
    observations = []

    def exercise(dialog):
        dialog.members_list.setCurrentRow(1)
        dialog.quota_type.setCurrentText("COUNT")
        dialog.keep_count.setValue(2)
        dialog.apply_quota_button.click()
        assert dialog.members_list.count() == 3
        observations.append(dialog.members_list.item(1).text().endswith("Giữ"))
        dialog.reject_button.click()
        observations.append(dialog.members_list.item(1).text().endswith("Bỏ"))
        dialog.undo_button.click()
        observations.append(dialog.members_list.item(1).text().endswith("Giữ"))
        return 0

    monkeypatch.setattr(GroupReviewDialog, "exec", exercise)
    window.open_group_review(groups[0].group_id)
    assert window.model.find("2").decision.is_kept
    assert observations == [True, True, True]
