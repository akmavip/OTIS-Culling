"""Retest real Qt end-to-end workflows on isolated synthetic files only.

Does not claim packaged EXE coverage; those checks are separately recorded.
"""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox
from otis_culling.app import MainWindow
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def _folder(tmp_path):
    jpg=tmp_path/"source-jpg"
    raw=tmp_path/"source-raw"
    jpg.mkdir()
    raw.mkdir()
    for i,color in enumerate(((40,95,165),(90,50,120),(180,135,40)),start=1):
        Image.new("RGB",(145,100),color).save(jpg/f"DSC{i:03d}.jpg")
    jpeg=jpg/"DSC001.jpg"
    timestamp=jpeg.stat().st_mtime
    companion=raw/"DSC001.cr3"
    companion.write_bytes(b"synthetic RAW, intentionally not decoded")
    xmp=raw/"DSC001.xmp"
    xmp.write_bytes(b"<xmp>unit-test-only</xmp>")
    for member in (companion,xmp):
        os.utime(member,(timestamp,timestamp))
    return jpg,raw


def _sha(*roots):
    return {
        path.as_posix():sha256(path.read_bytes()).hexdigest()
        for root in roots for path in root.rglob("*") if path.is_file()
    }


def _prepare_window(qtbot,tmp_path):
    jpg,raw=_folder(tmp_path)
    before=_sha(jpg,raw)
    window=MainWindow(data_dir=tmp_path/"app-private")
    qtbot.addWidget(window)
    window.resize(1366,768)
    window.show()
    window.set_source_folder(jpg)
    qtbot.waitUntil(lambda:window.preview_complete,timeout=15000)
    window.set_raw_folder(raw)
    qtbot.waitUntil(lambda:window.preview_complete and
                    window._preview_worker is not None and
                    not window._preview_worker.isRunning(),timeout=15000)
    assert window.model.rowCount()==3
    assert not window.analysis_finished
    target=next(x for x in window.model.analyses
                if x.asset.path.name=="DSC001.jpg")
    assert {p.name for p in target.asset.companions}=={"DSC001.cr3","DSC001.xmp"}
    return window,jpg,raw,before


def test_e2e_two_roots_analyze_review_undo_restart_history(qtbot,monkeypatch,tmp_path):
    win,jpg,raw,before=_prepare_window(qtbot,tmp_path)
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=30000)
    qtbot.waitUntil(lambda:not win._analysis_worker.isRunning(),timeout=5000)
    assert win.progress_bar.value()==100
    assert win.phase_label.text()=="Hoàn tất ba giai đoạn"
    assert len(win.model.analyses)==3
    entry=win.session_catalog.list_runs()[0]
    record=next(x for x in win.model.analyses if x.asset.path.name=="DSC001.jpg")
    asset_id=record.asset.asset_id
    # Effective manual choice is not overwritten by filter, undo, redo or restart.
    win.set_manual_choice(asset_id,False)
    assert not win.model.find(asset_id).decision.is_kept
    assert next(x for x in win.session_catalog.load_run(entry.run_id)
                if x.asset.asset_id==asset_id).decision.override is False
    win.undo_review()
    assert win.model.find(asset_id).decision.override is None
    win.redo_review()
    assert win.model.find(asset_id).decision.override is False
    assert win.set_filter("REJECT") is None
    win.set_filter("ALL")
    assert win.model.find(asset_id).decision.override is False
    assert win.back_to_home()
    assert win.model.rowCount()==0
    monkeypatch.setattr(
        HistoryDialog,"exec",
        lambda self: (setattr(self,"selected_entry",entry) or self.DialogCode.Accepted)
    )
    win.open_history()
    qtbot.waitUntil(lambda:win.analysis_finished and
                    win.model.rowCount()==3,timeout=10000)
    assert win.model.find(asset_id).decision.override is False
    assert _sha(jpg,raw)==before
    win.close()
    qtbot.waitUntil(lambda:not win.isVisible(),timeout=10000)


def test_e2e_verified_cross_root_copy_and_blocked_move(qtbot,monkeypatch,tmp_path):
    win,jpg,raw,before=_prepare_window(qtbot,tmp_path)
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=30000)
    target=next(x for x in win.model.analyses if x.asset.path.name=="DSC001.jpg")
    win.set_manual_choice(target.asset.asset_id,True)
    destination=tmp_path/"output"
    dialog=TransferPlanDialog(
        source_root=jpg,raw_root=raw,
        records=list(win.model.analyses),
        app_data_dir=tmp_path/"app-private"
    )
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.destination_edit.setText(str(destination))
    assert dialog.mode_box.currentText()=="MOVE"
    assert not dialog.preview_plan()
    assert not destination.exists()
    dialog.mode_box.setCurrentText("COPY")
    assert dialog.preview_plan()
    assert dialog.plan is not None
    expected={(m.source_path,m.destination_path,m.sha256_hex)
              for m in dialog.plan.members}
    assert (jpg/"DSC001.jpg",
            destination/"JPG"/"DSC001.jpg",
            before[(jpg/"DSC001.jpg").as_posix()]) in expected
    assert (raw/"DSC001.cr3",
            destination/"RAW"/"DSC001.cr3",
            before[(raw/"DSC001.cr3").as_posix()]) in expected
    assert (raw/"DSC001.xmp",
            destination/"RAW"/"DSC001.xmp",
            before[(raw/"DSC001.xmp").as_posix()]) in expected
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *args:QMessageBox.StandardButton.Yes)
    qtbot.mouseClick(dialog.confirm_button,Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:dialog.transfer_result is not None,timeout=30000)
    assert dialog.transfer_result.status=="COMMITTED",dialog.transfer_result.diagnostic
    for source,target,expected_hash in expected:
        assert sha256(source.read_bytes()).hexdigest()==expected_hash
        assert sha256(target.read_bytes()).hexdigest()==expected_hash
    assert dialog.open_folder_button.isEnabled()
    assert _sha(jpg,raw)==before
    dialog.close()
    win.close()
    qtbot.waitUntil(lambda:not win.isVisible(),timeout=10000)


def test_e2e_copy_collision_aborts_without_writes(qtbot,tmp_path):
    win,jpg,raw,before=_prepare_window(qtbot,tmp_path)
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=30000)
    dest=tmp_path/"out"
    (dest/"JPG").mkdir(parents=True)
    collision=dest/"JPG"/"DSC001.jpg"
    collision.write_bytes(b"user-original-destination")
    dialog=TransferPlanDialog(
        source_root=jpg,raw_root=raw,records=list(win.model.analyses),
        app_data_dir=tmp_path/"app-private"
    )
    qtbot.addWidget(dialog)
    dialog.destination_edit.setText(str(dest))
    dialog.mode_box.setCurrentText("COPY")
    assert not dialog.preview_plan()
    assert dialog.plan is None
    assert not dialog.confirm_button.isEnabled()
    assert collision.read_bytes()==b"user-original-destination"
    assert _sha(jpg,raw)==before
    dialog.close()
    win.close()
    qtbot.waitUntil(lambda:not win.isVisible(),timeout=10000)
