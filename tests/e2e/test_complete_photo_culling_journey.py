"""CM19 E2E: two source roots -> live analysis -> review -> confirmed COPY -> reopen."""
from hashlib import sha256
import os
from pathlib import Path

import numpy as np
from PIL import Image
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def _snapshot(*folders):
    return {
        str(path):sha256(path.read_bytes()).hexdigest()
        for folder in folders for path in folder.rglob("*") if path.is_file()
    }


def test_complete_safe_photo_culling_journey(qtbot,monkeypatch,tmp_path):
    jpg=tmp_path/"JPG"
    raw=tmp_path/"RAW"
    jpg.mkdir()
    raw.mkdir()
    for index in range(3):
        frame=np.zeros((150,220,3),dtype=np.uint8)
        frame[:]=[60+index*50,40+index*35,90]
        frame[::9]=[255,210,220]
        Image.fromarray(frame,"RGB").save(jpg/f"DSC{index:03}.JPG")
    (raw/"DSC000.CR3").write_bytes(b"camera RAW backup")
    (raw/"DSC000.XMP").write_bytes(b"<metadata />")
    earlier=(jpg/"DSC000.JPG").stat().st_mtime
    for source in (raw/"DSC000.CR3",raw/"DSC000.XMP"):
        os.utime(source,(earlier,earlier))
    before=_snapshot(jpg,raw)

    window=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(window)
    window.set_source_folder(jpg)
    qtbot.waitUntil(lambda:window.preview_complete,timeout=30000)
    window.set_raw_folder(raw)
    qtbot.waitUntil(lambda:window.preview_complete and len(window._preview_assets)==3,
                    timeout=30000)
    assert window.model.rowCount()==3
    assert any(asset.companions for asset in window._preview_assets)
    window.start_analysis()
    qtbot.waitUntil(lambda:window.analysis_finished,timeout=60000)
    assert window.progress_bar.value()==100
    assert window.session_catalog.list_runs()
    assert window.grid.model().rowCount()==3
    assert window.live_analyzed_count==3
    assert _snapshot(jpg,raw)==before

    record=window.model.analyses[0]
    was_kept=record.decision.is_kept
    window.toggle_keep(record.asset.asset_id)
    assert window.model.find(record.asset.asset_id).decision.is_kept!=was_kept
    window.undo_review()
    assert window.model.find(record.asset.asset_id).decision.is_kept==was_kept
    assert _snapshot(jpg,raw)==before

    dialog=TransferPlanDialog(
        source_root=jpg,raw_root=raw,
        records=window.model.analyses,app_data_dir=tmp_path/"app"
    )
    qtbot.addWidget(dialog)
    dialog.destination_edit.setText(str(tmp_path/"export"))
    dialog.mode_box.setCurrentText("COPY")
    assert dialog.preview_plan()
    assert len(dialog.plan.members)>=3
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *a:QMessageBox.StandardButton.Yes)
    assert dialog.confirm_copy()
    qtbot.waitUntil(lambda:dialog.transfer_result is not None,timeout=30000)
    assert dialog.transfer_result.status=="COMMITTED"
    assert _snapshot(jpg,raw)==before
    assert (tmp_path/"export"/"RAW"/"DSC000.CR3").exists()
    assert (tmp_path/"export"/"RAW"/"DSC000.XMP").exists()
    dialog.close()
    expected_override=window.session_store.load_override(record.asset.asset_id)
    window.close()

    reopened=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(reopened)
    assert reopened.session_catalog.list_runs()
    assert reopened.session_store.load_override(record.asset.asset_id)==expected_override
    reopened.close()
