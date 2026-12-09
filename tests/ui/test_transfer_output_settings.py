"""C23/C30 configured outputs and explicit rejected-family COPY."""
from hashlib import sha256
from pathlib import Path
import sqlite3

import pytest
from PySide6.QtWidgets import QMessageBox

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.domain.settings import CullingSettings
from otis_culling.engine import PhotoAnalysis
from otis_culling.transfers import copy_manifest


def make_dialog(qtbot, tmp_path, *, dual=False, reject_template="{tên gốc} loi"):
    source = tmp_path / "Album"
    source.mkdir()
    raw = tmp_path / "RAW" if dual else source
    raw.mkdir(exist_ok=True)
    records = []
    for name, keep in (("selected", True), ("rejected", False)):
        jpg = source / (name + ".jpg")
        companion = raw / (name + ".cr3")
        for path in (jpg, companion):
            path.write_bytes(path.name.encode())
        asset = PhotoAsset(name, jpg, source, jpg.name, companions=(companion,))
        item = PhotoAnalysis(asset, PhotoDecision(name, override=keep, revision=3), status="OK")
        item.source_fingerprints = {
            str(p): {"size_bytes": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns,
                     "sha256": sha256(p.read_bytes()).hexdigest()} for p in (jpg, companion)
        }
        records.append(item)
    settings = CullingSettings(destination_root=tmp_path / "export", transfer_mode="COPY",
                               output_keep_template="{tên gốc} dat", output_reject_template=reject_template)
    dialog = TransferPlanDialog(source_root=source, raw_root=raw if dual else None, records=records,
                                run_id="approved-run", app_data_dir=tmp_path / "app",
                                settings=settings, records_provider=lambda: records)
    qtbot.addWidget(dialog)
    return dialog, records


@pytest.mark.parametrize("dual", [False, True])
def test_confirm_configured_rejected_family(qtbot, tmp_path, monkeypatch, dual):
    dialog, records = make_dialog(qtbot, tmp_path, dual=dual)
    base = tmp_path / "export"
    assert dialog.mode_box.currentText() == "COPY"
    assert Path(dialog.destination_edit.text()) == base
    assert dialog.preview_plan()
    assert dialog.plan.dest_root == base / "Album dat"
    assert dialog.plan.decisions == (("selected", 3, None, True),)
    dialog.selection_box.setCurrentIndex(1)
    assert dialog.plan is None and not dialog.confirm_button.isEnabled()
    assert dialog.preview_plan()
    plan = dialog.plan
    assert plan.dest_root == base / "Album loi"
    assert plan.decisions == (("rejected", 3, None, False),)
    assert plan.run_id == "approved-run"
    assert {p.source_path.name for p in plan.members} == {"rejected.jpg", "rejected.cr3"}
    assert not base.exists()

    def yes(_dialog, _title, message, *_):
        assert "REJECT" in message and "2" in message and str(plan.dest_root) in message
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", yes)
    assert dialog.confirm_copy()
    qtbot.waitUntil(lambda: dialog.transfer_result is not None, timeout=15000)
    assert dialog.transfer_result.status == "COMMITTED"
    assert copy_manifest.load(tmp_path / "app" / "transfer_journals", plan.tx_id) == plan
    assert {p.name for p in base.rglob("*") if p.is_file()} == {"rejected.jpg", "rejected.cr3"}
    for record in records:
        for path in (record.asset.path, *record.asset.companions):
            assert path.read_bytes() == path.name.encode()
    dialog.close()


def test_decision_change_during_reject_confirmation_blocks_copy(qtbot, tmp_path, monkeypatch):
    dialog, records = make_dialog(qtbot, tmp_path, dual=True)
    dialog.selection_box.setCurrentIndex(1)
    assert dialog.preview_plan()

    def changed(*_):
        records[1].decision.set_manual(True)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", changed)
    assert not dialog.confirm_copy()
    assert dialog.copy_worker is None and dialog.plan is None
    assert not (tmp_path / "export").exists()


@pytest.mark.parametrize("template", ["../{tên gốc}", "{tên gốc}/child", "{tên gốc} .",
                                      "{tên gốc}{unknown}", "NUL", "CON.{tên gốc}", "C:{tên gốc}"])
def test_invalid_template_previews_without_writing(qtbot, tmp_path, template):
    dialog, _ = make_dialog(qtbot, tmp_path, reject_template=template)
    dialog.selection_box.setCurrentIndex(1)
    assert not dialog.preview_plan()
    assert dialog.plan is None and not (tmp_path / "export").exists()

def test_unreadable_and_pending_use_the_reviewed_outcome(qtbot, tmp_path):
    dialog, records = make_dialog(qtbot, tmp_path)
    records[0].status = "UNREADABLE"
    records[1].status = "PENDING"
    dialog.selection_box.setCurrentIndex(1)
    assert dialog.preview_plan()
    assert dialog.plan.decisions == (("selected", 3, None, False),)
    records[0].source_fingerprints = {}
    assert not dialog.preview_plan()
    assert "SOURCE_EVIDENCE_MISSING" in dialog.summary_label.text()
    assert not (tmp_path / "export").exists()


def test_catalog_read_failure_blocks_preview_and_postmodal_confirmation(qtbot, tmp_path, monkeypatch):
    dialog, records = make_dialog(qtbot, tmp_path)
    def unavailable():
        raise sqlite3.OperationalError("database is locked")
    dialog.records_provider = unavailable
    assert not dialog.preview_plan()
    assert dialog.plan is None and not dialog.confirm_button.isEnabled()
    dialog.records_provider = lambda: records
    assert dialog.preview_plan()
    def changed(*_):
        dialog.records_provider = unavailable
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", changed)
    assert not dialog.confirm_copy()
    assert dialog.copy_worker is None and dialog.plan is None and not (tmp_path / "export").exists()
