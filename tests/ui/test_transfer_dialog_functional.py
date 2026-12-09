"""CM15: native COPY plan preview and two-step consent; MOVE never enabled."""
from pathlib import Path
from hashlib import sha256

from PIL import Image
from PySide6.QtWidgets import QMessageBox
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def _snapshot(item, paths):
    item.source_fingerprints = {
        str(path): {"size_bytes": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns,
                    "sha256": sha256(path.read_bytes()).hexdigest()}
        for path in paths
    }


def _fixture(tmp_path):
    source=tmp_path/"source"
    source.mkdir()
    jpg=source/"wedding.jpg"
    Image.new("RGB",(80,60),(80,120,60)).save(jpg)
    (source/"wedding.CR3").write_bytes(b"sample camera backup")
    (source/"wedding.xmp").write_bytes(b"<xmp>fixture</xmp>")
    item=PhotoAnalysis(PhotoAsset("wedding",jpg,source,jpg.name),
                       PhotoDecision("wedding"),status="OK")
    _snapshot(item, list(source.iterdir()))
    return source,item


def test_native_dialog_requires_explicit_copy_and_preview(qtbot,tmp_path):
    source,item=_fixture(tmp_path)
    dialog=TransferPlanDialog(source_root=source,records=[item],
                              app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    assert dialog.mode_box.currentText()=="MOVE"
    assert not dialog.confirm_button.isEnabled()
    dest=tmp_path/"destination"
    dialog.destination_edit.setText(str(dest))
    dialog.mode_box.setCurrentText("COPY")
    assert dialog.preview_plan()
    assert {m.relative_path for m in dialog.plan.members}=={
        "wedding.jpg","wedding.CR3","wedding.xmp"
    }
    assert not dest.exists()
    assert dialog.confirm_button.isEnabled()
    dialog.reject()


def test_confirm_copy_executes_without_altering_original(qtbot,monkeypatch,tmp_path):
    source,item=_fixture(tmp_path)
    before={p.name:p.read_bytes() for p in source.iterdir()}
    dest=tmp_path/"copy"
    dialog=TransferPlanDialog(source_root=source,records=[item],
                              app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(dest))
    assert dialog.preview_plan()
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *args: QMessageBox.StandardButton.Yes)
    assert dialog.confirm_copy()
    qtbot.waitUntil(lambda: dialog.transfer_result is not None,timeout=15000)
    assert dialog.transfer_result.status=="COMMITTED"
    assert {p.name:p.read_bytes() for p in source.iterdir()}==before
    assert {p.name:p.read_bytes() for p in dest.iterdir()}==before
    dialog.close()


def test_changing_destination_invalidates_plan_and_move_fails_closed(qtbot,tmp_path):
    source,item=_fixture(tmp_path)
    dialog=TransferPlanDialog(source_root=source,records=[item],
                              app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"first"))
    assert dialog.preview_plan()
    dialog.destination_edit.setText(str(tmp_path/"second"))
    assert dialog.plan is None
    assert not dialog.confirm_button.isEnabled()
    dialog.mode_box.setCurrentText("MOVE")
    assert not dialog.preview_plan()
    assert not dialog.confirm_copy()
    assert list(source.iterdir())
    dialog.close()


def test_two_separate_source_roots_keep_family_safe(qtbot,monkeypatch,tmp_path):
    source,item=_fixture(tmp_path)
    raw=tmp_path/"raw"
    raw.mkdir()
    counterpart=raw/"wedding.CR3"
    counterpart.write_bytes(b"separate root RAW")
    item.asset.companions=(counterpart,)
    _snapshot(item, [*source.iterdir(), counterpart])
    dialog=TransferPlanDialog(source_root=source,raw_root=raw,records=[item],
                              app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"dest"))
    assert dialog.preview_plan()
    assert {m.destination_path.relative_to(dialog.plan.dest_root).as_posix()
            for m in dialog.plan.members}=={
        "JPG/wedding.jpg","JPG/wedding.CR3","JPG/wedding.xmp",
        "RAW/wedding.CR3"
    }
    assert dialog.confirm_button.isEnabled()
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *args: QMessageBox.StandardButton.Yes)
    assert dialog.confirm_copy()
    qtbot.waitUntil(lambda: dialog.transfer_result is not None,timeout=15000)
    assert dialog.transfer_result.status=="COMMITTED"
    assert counterpart.read_bytes()==b"separate root RAW"
    dialog.close()
