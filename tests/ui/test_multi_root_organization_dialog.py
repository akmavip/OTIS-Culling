"""The saved-session organization preview can be inspected and discarded."""
from hashlib import sha256

from PySide6.QtCore import Qt

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.organization_dialog import MultiRootOrganizationDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.sources.multi_root import OrganizationMode
from otis_culling.storage.session_catalog import SessionCatalog


def test_user_previews_splits_and_discards_saved_session_plan(qtbot, tmp_path):
    catalog = SessionCatalog(tmp_path / "app" / "sessions.db")
    originals = {}
    entries = []
    for index in range(2):
        source = tmp_path / f"shoot-{index}"
        source.mkdir()
        photo = source / "same.jpg"
        photo.write_bytes(bytes([10 + index]))
        originals[photo] = sha256(photo.read_bytes()).digest()
        asset = PhotoAsset(f"asset-{index}", photo, source, photo.name)
        record = PhotoAnalysis(asset, PhotoDecision(asset.asset_id, override=True, revision=2),
                               source_fingerprints=capture_source_fingerprints([photo]))
        entries.append(catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=[record]))
    before = catalog.list_runs()
    dialog = MultiRootOrganizationDialog(catalog)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.sessions.selectAll()
    qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dialog.plan is not None)
    assert dialog.plan.blocked
    assert dialog.table.model().rowCount() == 2
    assert "xung đột" in dialog.summary.text().casefold()
    dialog.mode.setCurrentIndex(dialog.mode.findData(OrganizationMode.SPLIT_SESSIONS))
    qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dialog.plan is not None)
    assert not dialog.plan.blocked
    assert dialog.plan.run_ids == tuple(sorted(entry.run_id for entry in entries))
    qtbot.mouseClick(dialog.discard_button, Qt.MouseButton.LeftButton)
    assert dialog.plan is None
    assert dialog.table.model().rowCount() == 0

    # Cancel after the native thread is done, before its queued UI publication.
    dialog.preview()
    assert dialog._worker is not None and dialog._worker.wait(5000)
    dialog.discard()
    qtbot.waitUntil(lambda: dialog._worker is None)
    assert dialog.plan is None
    assert dialog.table.model().rowCount() == 0

    assert catalog.list_runs() == before
    for entry in entries:
        assert catalog.load_run(entry.run_id)[0].decision.revision == 2
    assert {p: sha256(p.read_bytes()).digest() for p in originals} == originals
    assert len(list(tmp_path.glob("shoot-*/*"))) == 2
    dialog.close()
    catalog.close()


def test_mixed_same_basename_families_keep_all_identities_after_preview_cancel(qtbot, tmp_path):
    """T-C29 prepares and cancels two mixed families without physical organization."""
    from dataclasses import asdict

    catalog = SessionCatalog(tmp_path / "app" / "sessions.db")
    originals = {}
    entries = []
    try:
        for index in range(2):
            jpg, raw = tmp_path / f"jpg-{index}", tmp_path / f"raw-{index}"
            jpg.mkdir()
            raw.mkdir()
            primary, companion, sidecar = jpg / "same.jpg", raw / "same.CR3", raw / "same.xmp"
            for kind, path in enumerate((primary, companion, sidecar)):
                path.write_bytes(bytes((index + 1, kind + 10)))
                originals[path] = sha256(path.read_bytes()).hexdigest()
            asset = PhotoAsset(f"mixed-{index}", primary, jpg, primary.name,
                               companions=(companion, sidecar))
            record = PhotoAnalysis(
                asset, PhotoDecision(asset.asset_id, override=True, revision=3,
                                     machine_rank=index + 1, group_id=f"group-{index}"),
                source_fingerprints=capture_source_fingerprints((primary, companion, sidecar)),
            )
            entries.append(catalog.record_run(jpg, raw, source_mode="JPG_PLUS_RAW", records=[record]))

        before_entries = catalog.list_runs()
        before = {
            entry.run_id: [(asdict(row.asset), asdict(row.decision), row.source_fingerprints)
                           for row in catalog.load_run(entry.run_id)]
            for entry in entries
        }
        dialog = MultiRootOrganizationDialog(catalog)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.sessions.selectAll()
        qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: dialog.plan is not None, timeout=10000)
        assert dialog.plan.blocked
        assert len(dialog.plan.members) == 6
        assert {member.source_path for member in dialog.plan.members} == set(originals)
        for index, entry in enumerate(entries):
            family = [member for member in dialog.plan.members if member.run_id == entry.run_id]
            assert len(family) == 3
            assert {member.asset_id for member in family} == {f"mixed-{index}"}
            assert {member.root_id for member in family} == {entry.run_id + ":JPG", entry.run_id + ":RAW"}
            assert len({member.family_id for member in family}) == 1
            assert all(member.sha256 == originals[member.source_path] for member in family)
        dialog.mode.setCurrentIndex(dialog.mode.findData(OrganizationMode.SPLIT_SESSIONS))
        qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: dialog.plan is not None, timeout=10000)
        assert not dialog.plan.blocked
        assert len({member.destination_relative for member in dialog.plan.members}) == 6
        qtbot.mouseClick(dialog.discard_button, Qt.MouseButton.LeftButton)
        assert dialog.plan is None and dialog.table.model().rowCount() == 0
        assert catalog.list_runs() == before_entries
        after = {
            entry.run_id: [(asdict(row.asset), asdict(row.decision), row.source_fingerprints)
                           for row in catalog.load_run(entry.run_id)]
            for entry in entries
        }
        assert after == before
        assert {path: sha256(path.read_bytes()).hexdigest() for path in originals} == originals
        assert sum(len(list(folder.iterdir())) for folder in [tmp_path / f"{kind}-{index}"
                   for kind in ("jpg", "raw") for index in range(2)]) == 6
        dialog.close()
    finally:
        catalog.close()
