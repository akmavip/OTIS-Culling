"""C19/ACT-029: measured group evidence, manual precedence and percent validation."""
from hashlib import sha256
from math import nan

import numpy as np
import pytest
from PIL import Image

from otis_culling.analysis import global_sharpness
from otis_culling.app import MainWindow
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.desktop.group_review import GroupReviewDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def measured_group(tmp_path, *, percent=30):
    source = tmp_path / "photos"
    source.mkdir()
    records = []
    for index, contrast in enumerate((8, 16, 24, 32, 40, 48, 56)):
        rgb = np.empty((48, 64, 3), dtype=np.uint8)
        rgb[:, :32] = 128 - contrast
        rgb[:, 32:] = 128 + contrast
        path = source / f"{index}.png"
        Image.fromarray(rgb).save(path)
        asset = PhotoAsset(str(index), path, source, path.name)
        asset.captured_at = 100.0
        record = PhotoAnalysis(
            asset, PhotoDecision(asset.asset_id), thumbnail_png=path.read_bytes(),
            sharpness=global_sharpness(rgb), phash=bytes(32),
            color_signature=(128.0, 128.0, 128.0, 32.0, 32.0, 32.0),
            eye_status="UNKNOWN", source_fingerprints=capture_source_fingerprints((path,)),
        )
        records.append(record)
    settings = CullingSettings(keep_policy="PERCENT", keep_percent=percent)
    group, = DuplicateService().apply_groups(records, settings)
    return source, records, group.group_id


def source_hashes(source):
    return {path.name: sha256(path.read_bytes()).hexdigest() for path in source.iterdir()}


def test_group_review_exposes_measured_score_cached_photo_and_manual_reason(qtbot, tmp_path):
    source, records, group_id = measured_group(tmp_path)
    before = source_hashes(source)
    # A vertical edge has two nonzero Laplacian columns: variance = contrast**2 / 8.
    assert records[-1].sharpness == 392.0 and records[0].sharpness == 8.0
    dialog = GroupReviewDialog(records, group_id=group_id)
    qtbot.addWidget(dialog)
    try:
        first = dialog.members_list.item(0)
        assert "Laplacian" in first.text() and "392" in first.text()
        assert "hạn mức" in first.text().casefold()
        assert not first.icon().isNull()
        dialog.members_list.setCurrentRow(6)
        dialog.keep_button.click()
        kept = dialog.members_list.item(6)
        assert records[0].decision.override is True
        assert "thủ công" in kept.text().casefold()
        assert "8" in kept.text() and kept.text().endswith("Giữ")
        assert source_hashes(source) == before
    finally:
        dialog.close()


@pytest.mark.parametrize("score", [None, nan, -1.0], ids=["absent", "not-finite", "invalid-negative"])
def test_group_unknown_score_has_no_fabricated_number_or_picture(qtbot, tmp_path, score):
    record = PhotoAnalysis(
        PhotoAsset("pending", tmp_path / "missing.png", tmp_path, "missing.png"),
        PhotoDecision("pending", group_id="pending-group"), sharpness=score,
    )
    dialog = GroupReviewDialog([record], group_id="pending-group")
    qtbot.addWidget(dialog)
    try:
        item = dialog.members_list.item(0)
        text = item.text().casefold()
        assert "chưa xếp hạng" in text
        assert "laplacian" in text and "chưa có số đo" in text
        assert "chưa có ảnh xem trước" in text
        assert item.icon().isNull()
        assert "nan" not in text and "-1" not in text
    finally:
        dialog.close()


@pytest.fixture
def persisted_group(qtbot, tmp_path):
    source, records, group_id = measured_group(tmp_path, percent=100)
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.settings.keep_policy = "PERCENT"
    window.settings.keep_percent = 100
    window.source_folder = source
    window.preview_complete = True
    window._analysis_done(records)
    assert window.analysis_finished and window._active_catalog_run_id
    dialog = GroupReviewDialog(
        window.model.analyses, group_id=group_id, keep_percent=100,
        current_records=lambda: window.model.analyses,
        on_quota=window.apply_group_quota,
        on_set_decision=window.set_manual_choice,
        on_undo=window.undo_review, on_redo=window.redo_review,
    )
    qtbot.addWidget(dialog)
    try:
        yield window, dialog, source
    finally:
        dialog.close()
        qtbot.waitUntil(lambda: not window._active_workers(), timeout=10000)
        window.close()


def test_percent_quota_commits_three_of_seven_and_preserves_manual_keep(persisted_group):
    window, dialog, source = persisted_group
    before = source_hashes(source)
    window.set_manual_choice("0", True)
    run_id = window._active_catalog_run_id
    manual_revision = window.model.find("0").decision.revision
    dialog.quota_type.setCurrentText("PERCENT")
    dialog.keep_percent.setValue(30)
    dialog.apply_quota_button.click()
    current = window.model.analyses
    assert {r.asset.asset_id for r in current if r.decision.auto_keep} == {"4", "5", "6"}
    assert sum(r.decision.is_kept for r in current) == 4
    assert window.model.find("0").decision.override is True
    assert window.model.find("0").decision.revision >= manual_revision
    saved = window.session_catalog.load_run(run_id)
    assert next(r for r in saved if r.asset.asset_id == "0").decision.override is True
    assert window.session_catalog.load_run_snapshot(run_id)[2].keep_percent == 30
    assert dialog.records[0].asset.asset_id == "6"
    first_text = dialog.members_list.item(0).text()
    assert first_text.startswith("Máy chọn #1") and "392" in first_text
    assert "hạn mức" in first_text.casefold()
    manual_text = dialog.members_list.item(6).text()
    assert "thủ công" in manual_text.casefold() and manual_text.endswith("Giữ")
    assert source_hashes(source) == before


def test_nonnumeric_percent_cannot_commit_settings_or_review_revisions(persisted_group):
    window, dialog, source = persisted_group
    before = source_hashes(source)
    run_id = window._active_catalog_run_id
    prior_settings = window.session_catalog.load_run_snapshot(run_id)[2]
    prior_revisions = {r.asset.asset_id: r.decision.revision for r in window.model.analyses}
    dialog.keep_percent.lineEdit().setText("not-a-number")
    dialog.apply_quota_button.click()
    assert window.session_catalog.load_run_snapshot(run_id)[2] == prior_settings
    assert {r.asset.asset_id: r.decision.revision for r in window.model.analyses} == prior_revisions
    assert dialog.validation_label.text()
    assert source_hashes(source) == before
