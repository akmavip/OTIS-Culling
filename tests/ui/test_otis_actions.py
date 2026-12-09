import json
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPushButton

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


@pytest.fixture
def window(qtbot, tmp_path):
    widget = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(widget)
    widget.show()
    return widget


def completed(window, source):
    source.mkdir()
    records = []
    for name, keep in (("one", True), ("two", False)):
        path = source / (name + ".jpg")
        Image.new("RGB", (12, 12), "blue").save(path)
        records.append(PhotoAnalysis(PhotoAsset(name, path, source, path.name),
                                     PhotoDecision(name, auto_keep=keep), status="OK"))
    entry = window.session_catalog.record_run(source, None, source_mode="JPG_PLUS_RAW",
                                              records=records, settings=window.settings)
    window._active_catalog_run_id = entry.run_id
    window.source_folder = source
    window.model.replace(records)
    window.analysis_finished = window.preview_complete = True
    window.analyze_button.setEnabled(True)
    window._refresh_counters()
    return entry


def test_menu_uses_real_folder_and_native_recovery(window, tmp_path, monkeypatch):
    actions = window.otis_actions
    menu = window.settings_button.menu()
    commands = [item for item in menu.actions() if not item.isSeparator()]
    assert [item.text() for item in commands] == [
        "Phân tích lại", "Mở thư mục đang lọc", "Thư mục JPG / RAW…", "Cài đặt lọc…",
        "Kiểm tra lỗi…", "Lưu báo cáo lỗi", "Trả ảnh đạt về chỗ cũ",
    ]
    actions.prepare_menu()
    assert not commands[0].isEnabled()
    assert not commands[1].isEnabled()
    completed(window, tmp_path / "photos")
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)
    monkeypatch.setattr(window, "open_recovery", lambda *, album_only: opened.append("recovery") if album_only else None)
    monkeypatch.setattr(window, "start_analysis", lambda: opened.append("analysis"))
    actions.prepare_menu()
    commands[0].trigger()
    commands[1].trigger()
    commands[-1].trigger()
    assert opened == ["analysis", window.source_folder, "recovery"]
    # State can change while a native popup is open.
    with monkeypatch.context() as busy:
        busy.setattr(window, "_active_workers", lambda: [object()])
        commands[0].trigger()
        commands[-1].trigger()
        assert len(opened) == 3
        actions.prepare_menu()
        assert not commands[0].isEnabled() and not commands[-1].isEnabled()


@pytest.mark.parametrize("kind", ["jpg", "raw"])
def test_source_chooser_opens_native_picker(window, tmp_path, monkeypatch, qtbot, kind):
    source = tmp_path / kind
    source.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(source))
    def choose():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.findChild(QPushButton, "otis-choose-" + kind).click()
    QTimer.singleShot(0, choose)
    window.otis_actions.menu_actions["source-folders"].trigger()
    qtbot.waitUntil(lambda: window.preview_complete)
    assert (window.raw_folder if kind == "raw" else window.source_folder) == source
    assert list(source.iterdir()) == []


def test_transfer_rechecks_busy_zero_and_target(window, tmp_path, monkeypatch):
    actions = window.otis_actions
    assert not window.transfer_button.isEnabled()
    completed(window, tmp_path / "Album")
    assert window.transfer_button.isEnabled()
    assert window.transfer_button.text() == "Chuyển ảnh đạt · 1"
    opened = []
    monkeypatch.setattr(window, "open_transfer", lambda: opened.append(True))
    window.transfer_button.click()
    assert opened == [True]
    window.model.analyses[0].decision.auto_keep = False
    # The model's visible controls may have been rendered before the decision.
    window.transfer_button.click()
    assert opened == [True]
    assert not window.transfer_button.isEnabled()
    window.settings.transfer_target = "REJECT"
    window._refresh_counters()
    assert window.transfer_button.text() == "Chuyển ảnh lỗi · 2"
    assert window.transfer_button.isEnabled()
    with monkeypatch.context() as busy:
        busy.setattr(window, "_active_workers", lambda: [object()])
        window.transfer_button.click()
        assert opened == [True]
        assert not actions.can_transfer()
        assert not window.transfer_button.isEnabled()


def test_pin_search_and_restore_use_real_sources_per_store(window, tmp_path, qtbot, monkeypatch):
    source = tmp_path / "Project Sông"
    completed(window, source)
    before = {p.name: p.read_bytes() for p in source.iterdir()}
    folders = window.otis_actions.folders
    folders.pin.click()
    assert folders.pinned.isChecked() and folders.results.count() == 1
    folders.search.setText("SÔNG")
    assert folders.results.item(0).toolTip() == str(source)
    folders.unpinned.click()
    assert not folders.results.count()

    same = MainWindow(data_dir=tmp_path / "store")
    other = MainWindow(data_dir=tmp_path / "another-store")
    for w in (same, other):
        qtbot.addWidget(w)
        w.otis_actions.folders.set_tab(True)
    saved = same.otis_actions.folders
    assert saved.results.count() == 1
    assert other.otis_actions.folders.results.count() == 0
    restored = []
    monkeypatch.setattr(same, "set_source_folder", restored.append)
    saved.select(saved.results.item(0))
    assert restored == [source]
    saved.results.setCurrentRow(0)
    saved.pin.click()
    assert not saved.pins
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before


def test_direct_report_and_history_use_the_active_catalog(window, tmp_path, monkeypatch):
    entry = completed(window, tmp_path / "saved")
    widget = window.otis_actions
    assert widget.history_title.text() == "saved"
    assert widget.history_counts.text() == "2 ảnh · 1 ảnh đạt\n1 lỗi · 0 cần duyệt"
    reopened = []
    monkeypatch.setattr(window, "reopen_history_entry", reopened.append)
    widget.history_card.click()
    assert reopened == [entry]

    destination = tmp_path / "diagnostic.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), "JSON (*.json)"))
    widget.menu_actions["report"].trigger()
    report = json.loads(destination.read_text(encoding="utf-8"))
    assert report["run_id"] == report["details"]["trace"]["run_id"] == entry.run_id


def test_raw_only_tree_entry_and_browse_keep_jpg_root(window, tmp_path, qtbot, monkeypatch):
    jpg, raw, tree_raw, typed_raw, browsed_raw, new_jpg = [
        tmp_path / label for label in ("JPG", "RAW", "tree", "typed", "browsed", "new-jpg")]
    for path in (jpg, raw, tree_raw, typed_raw, browsed_raw, new_jpg):
        path.mkdir()
    # Empty test roots isolate source routing from optional RAW codec availability.
    window.source_folder = jpg
    window.raw_folder = raw
    window.mode.setCurrentIndex(1)
    def idle():
        qtbot.waitUntil(lambda: window.preview_complete and not window._active_workers())
    idle()
    assert window.path_entry.text() == str(raw)
    window.folder_model.setRootPath(str(tmp_path))
    idx = window.folder_model.index(str(tree_raw))
    window._tree_clicked(idx)
    idle()
    window._tree_activated(idx)
    assert window.raw_folder == tree_raw and window.source_folder == jpg
    assert window.path_entry.text() == str(tree_raw)
    window.path_entry.setText(str(typed_raw))
    window.path_entry.returnPressed.emit()
    idle()
    assert window.raw_folder == typed_raw and window.source_folder == jpg
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(browsed_raw))
    window.browse_button.click()
    idle()
    assert window.raw_folder == browsed_raw and window.source_folder == jpg
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(new_jpg))
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().findChild(
        QPushButton, "otis-choose-jpg").click())
    window.otis_actions.menu_actions["source-folders"].trigger()
    idle()
    assert window.source_folder == new_jpg and window.raw_folder == browsed_raw
    assert window.path_entry.text() == str(browsed_raw)
    window.mode.setCurrentIndex(0)
    idle()
    assert window.path_entry.text() == str(new_jpg)


def test_raw_transfer_uses_current_name_and_verifies_both_family_roots(window, tmp_path, monkeypatch):
    from otis_culling.desktop.transfer_dialog import TransferPlanDialog
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    jpg, raw = tmp_path / "jpg-source", tmp_path / "raw-source"
    jpg.mkdir()
    raw.mkdir()
    photo, companion = raw / "capture.cr3", jpg / "capture.jpg"
    photo.write_bytes(b"original RAW")
    Image.new("RGB", (16, 12)).save(companion)
    window.settings.source_mode = "RAW_ONLY"
    window.settings.transfer_mode = "COPY"
    window.settings.destination_root = tmp_path / "exports"
    window.source_folder, window.raw_folder = jpg, raw
    asset = PhotoAsset("raw", photo, raw, photo.name, media_type="RAW", companions=(companion,))
    record = PhotoAnalysis(asset, PhotoDecision("raw"), status="OK")
    record.source_fingerprints = capture_source_fingerprints((photo, companion))
    entry = window.session_catalog.record_run(jpg, raw, source_mode="RAW_ONLY",
                                              records=[record], settings=window.settings)
    window._active_catalog_run_id = entry.run_id
    window.analysis_finished = True
    window.model.replace([record])
    window._refresh_counters()
    seen = []
    def preview(dialog):
        assert dialog.display_source == raw
        assert raw.name in dialog.folder_name.text()
        assert dialog.preview_plan(), dialog.summary_label.text()
        assert (dialog.plan.source_root, dialog.plan.raw_root) == (jpg, raw)
        seen.extend((m.source_path, m.destination_path.relative_to(dialog.plan.dest_root))
                    for m in dialog.plan.members)
    monkeypatch.setattr(TransferPlanDialog, "exec", preview)
    window.open_transfer()
    assert dict(seen) == {photo: Path("RAW") / photo.name, companion: Path("JPG") / companion.name}
    assert not window.settings.destination_root.exists()


def test_return_only_matches_current_album_verified_keep_and_global_keeps_legacy(
        window, tmp_path, monkeypatch):
    from dataclasses import replace
    from otis_culling.desktop.transfer_dialog import TransferPlanDialog
    from otis_culling.transfers.journal import TransferJournal
    from otis_culling.transfers.move_transaction import MoveService
    from otis_culling.transfers.plan import prepare_copy_plan
    from PySide6.QtWidgets import QMessageBox

    data = window.session_store.root
    source_a, source_b = tmp_path / "A", tmp_path / "B"
    source_a.mkdir()
    source_b.mkdir()
    service = MoveService(data / "transfer_journals", data / "transfer_vault", experimental_enabled=True)
    plans = {}
    for root, name, target in ((source_a, "a-kept", True), (source_a, "a-rejected", False),
                               (source_a, "a-unknown", None), (source_b, "b-kept", True)):
        path = root / (name + ".jpg")
        path.write_bytes(name.encode())
        decisions = ((name, 0, None, target),) if target is not None else ()
        plan = replace(prepare_copy_plan(root, tmp_path / ("export-" + name), [path.name]),
                       mode="MOVE", decisions=decisions)
        outcome = service.commit(plan, confirmation_id=plan.tx_id)
        assert outcome.status == "MOVE_COMMITTED", outcome.diagnostic
        plans[name] = plan
    TransferJournal(data / "transfer_journals", "legacy").append("PREPARED")
    # A separate RAW source overrides the JPG source in this mode.
    window.source_folder, window.raw_folder = source_b, source_a
    window.settings.source_mode = "RAW_ONLY"
    window._refresh_raw_source_label()
    actions = window.otis_actions
    actions.prepare_menu()
    assert window.recovery_button.isVisible()
    observed = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    def inspect(dialog):
        items = [dialog.recovery_selector.itemData(i)[0] for i in range(dialog.recovery_selector.count())]
        observed.append({p.tx_id if p else None for p in items})
        if dialog.return_album:
            assert dialog.return_album == (source_a, None)
            assert dialog.rollback_button.isEnabled()
            assert not dialog._confirm_recovery(False)
    monkeypatch.setattr(TransferPlanDialog, "exec", inspect)
    actions.menu_actions["return"].trigger()
    window.recovery_button.click()
    assert observed == [{plans["a-kept"].tx_id}, {None, *(p.tx_id for p in plans.values())}]
    for name, plan in plans.items():
        assert (plan.dest_root / (name + ".jpg")).read_bytes() == name.encode()
        assert not (plan.source_root / (name + ".jpg")).exists()


def test_stale_only_blocks_selected_target_even_when_photo_filtered_out(window, tmp_path):
    completed(window, tmp_path / "saved")
    window.set_filter("REJECT")
    window._history_active = True
    window._history_stale("one")
    assert not window.transfer_button.isEnabled()
    assert "phân tích lại" in window.transfer_button.toolTip()
    window.settings.transfer_target = "REJECT"
    window._refresh_counters()
    assert window.transfer_button.isEnabled() and window.otis_actions.can_transfer()
    # Detect stale diagnostics at invocation even before the next repaint.
    window.model.find("two").diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
    assert not window.otis_actions.can_transfer()
    assert not window.transfer_button.isEnabled()
