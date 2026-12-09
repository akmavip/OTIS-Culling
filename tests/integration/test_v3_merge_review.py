import json
from zipfile import ZipFile

import pytest
from PIL import Image

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.culling import merge_review as merge
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.session_catalog import SessionCatalog


def photo(folder, key, closed=0, offset=0.):
    path = folder / (key + ".jpg")
    Image.new("RGB", (800, 600), "#c7a799").save(path)
    raw = folder / (key + ".xmp")
    raw.write_bytes(key.encode())
    asset = PhotoAsset(key, path, folder, path.name, companions=(raw,))
    faces = []
    for i in range(3):
        faces.append(dict(face_id=f"local-{i}", scene_person_id=f"P{i}", match_confidence="HIGH",
                          validity="VALID", significance="SUBJECT", face_width_px=90, pitch=2, yaw=0,
                          normalized_face_blur=.3, luma=.6, merge_edge_rgb=[[.5]*3 for _ in range(4)],
                          face_region=[.05+.3*i+offset, .2, .15, .2],
                          eye_status="CLOSED" if i == closed else "OPEN",
                          visibility=dict.fromkeys(("left_eye", "right_eye", "nose", "mouth"), "CLEAR")))
    return PhotoAnalysis(asset, PhotoDecision(key, group_id="S"), sharpness=50 if key=="a" else 40,
                         face_evidence={"face_observations": faces},
                         source_fingerprints=capture_source_fingerprints((path, raw)))


def test_cross_frame_identity_and_seam_abstention(tmp_path):
    a, b = photo(tmp_path, "a"), photo(tmp_path, "b", 1)
    # Within-frame face order and local IDs can change with no effect on identity.
    for f in b.face_evidence["face_observations"]:
        f["face_id"] += "-other"
    b.face_evidence["face_observations"].reverse()
    merge.protect_complementary_sources([a, b])
    assert all(r.quality_evidence["merge_protected"] for r in (a,b))
    plan = merge.current_plan([a,b])
    assert plan["base"] == "a"
    assert plan["assignments"][0]["donor_face"] == "local-0-other"
    face = merge.faces(b)["local-0-other"]
    for key, value in (("match_confidence","UNKNOWN"), ("yaw",35), ("luma",.1), ("face_width_px",20),
                       ("normalized_face_blur",.01), ("visibility",{}), ("merge_edge_rgb",[[0.]*3]*4)):
        original = face[key]
        face[key] = value
        assert merge.propose([a,b]) is None, key
        face[key] = original
    af, bf = b.face_evidence["face_observations"][:2]
    af["face_region"], bf["face_region"] = bf["face_region"], af["face_region"]
    assert merge.propose([a,b]) is None


def test_legacy_session_pin_reopen_undo_export_stale(tmp_path):
    a, b = photo(tmp_path, "a"), photo(tmp_path, "b", 1)
    b.decision.auto_keep = False
    a.decision.override = True
    cat = SessionCatalog(tmp_path/"app.db")
    settings = CullingSettings()
    run = cat.record_run(tmp_path,None,source_mode=settings.source_mode,records=[a,b],settings=settings)
    plan = merge.propose([a,b])
    changed = merge.save_plan(cat,run.run_id,[a,b],settings,plan)
    with pytest.raises(ValueError):
        merge.save_plan(cat,run.run_id,[a,b],settings,None)
    cat.connection.close()
    cat = SessionCatalog(tmp_path/"app.db")
    _, records, _ = cat.load_run_snapshot(run.run_id)
    assert all(r.decision.is_kept and r.quality_evidence["merge_protected"] for r in records)
    assert records[0].decision.override is True and records[1].decision.override is None
    path = tmp_path/"retouch.zip"
    merge.export_plan(path,records)
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("retouch.json"))
        assert len(manifest["files"]["a"]) == 2
        assert archive.read(manifest["assignments"][0]["donor_file"])[:2] == b"\xff\xd8"
    before = path.read_bytes()
    records[1].asset.companions[0].write_bytes(b"changed")
    with pytest.raises(ValueError):
        merge.export_plan(path,records)
    assert path.read_bytes() == before
    restored = merge.save_plan(cat,run.run_id,records,settings,undo=True)
    assert not any(r.quality_evidence.get("merge_protected") for r in restored)
    assert not restored[1].decision.is_kept and restored[0].decision.override is True
    changed[1].decision.override = False
    with pytest.raises(ValueError):
        merge.apply_plan(changed,plan,manual=True)


def scene_rows(tmp_path, count=2):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = [photo(tmp_path, chr(ord("a")+i), 0 if i == 0 else 1) for i in range(count)]
    settings = CullingSettings(workflow_version=3)
    for r in rows:
        r.quality_evidence["burst_v3"] = dict(scene_id="S", display_name=r.asset.relative_path,
                                               state="SCENE", original_auto_keep=True)
    merge.protect_complementary_sources(rows)
    refresh_scene_variants(rows, settings)
    return rows, settings


def test_completion_reselects_unlocked_donor_before_saving_export(tmp_path, qtbot):
    from copy import deepcopy
    from otis_culling.app import MainWindow
    source = tmp_path / "album"
    source.mkdir()
    rows, settings = scene_rows(source, 3)
    w = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(w)
    w.source_folder = source
    w.settings = settings
    rejected = merge.current_plan(rows)["assignments"][0]["donor"]
    w.model.replace(deepcopy(rows))
    assert w._record_review([w.model.find(rejected)], False) == 1  # single-record path keeps a spare donor to reselect
    w._analysis_done(rows)
    assert w.analysis_finished
    records = w._current_transfer_records(w._active_catalog_run_id)
    plan = merge.current_plan(records)
    assert plan is not None and rejected not in merge.plan_ids(plan)
    old = next(r for r in records if r.asset.asset_id == rejected)
    assert old.decision.override is False and not old.quality_evidence.get(merge.PROTECT)
    assert old.quality_evidence["burst_v3"]["state"] != "PROTECTED"
    archive = tmp_path / "current.zip"
    merge.export_plan(archive, records)
    with ZipFile(archive) as bundle:
        assert rejected not in json.loads(bundle.read("retouch.json"))["files"]


@pytest.mark.parametrize("rejected", ["a", "b"])
def test_manual_retoucher_pin_reject_undo_and_redo_are_atomic(tmp_path, qtbot, rejected, monkeypatch):
    from otis_culling.app import MainWindow
    from otis_culling.desktop.transfer_dialog import TransferPlanDialog
    import sqlite3
    source = tmp_path / "album"
    source.mkdir()
    rows, settings = scene_rows(source)
    w = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(w)
    w.source_folder = source
    w.settings = settings
    cat = w.session_catalog
    entry = cat.record_run(source, None, source_mode=settings.source_mode, records=rows, settings=settings)
    plan = merge.current_plan(rows)
    pinned = merge.save_plan(cat, entry.run_id, rows, settings, plan)
    w._active_catalog_run_id = entry.run_id
    w.analysis_finished = w.preview_complete = True
    w.model.replace(pinned)
    def saved():
        return w._current_transfer_records(entry.run_id)
    original = cat.update_decisions
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("forced rollback")
    with monkeypatch.context() as patch:
        patch.setattr(cat, "update_decisions", fail)
        assert w.set_manual_choice(rejected, False) == 0
    assert merge.current_plan(saved()) == plan and merge.current_plan(w.model.analyses) == plan
    # A manual transaction can revise the retouch plan, never the source measurements.
    w.model.find(rejected).quality_evidence["unsaved_measurement"] = "transient"
    assert w.set_manual_choice(rejected, False) == 2
    after = saved()
    assert all("unsaved_measurement" not in r.quality_evidence for r in after)
    assert merge.current_plan(after) is None and not any(r.quality_evidence.get(merge.PROTECT) for r in after)
    assert all(r.quality_evidence["burst_v3"]["state"] != "PROTECTED" for r in after)
    transfer = TransferPlanDialog(source_root=source, records=after, app_data_dir=tmp_path / "state",
                                  records_provider=saved, settings=settings)
    qtbot.addWidget(transfer)
    assert rejected not in {r.asset.asset_id for r in transfer._selection()}
    archive = tmp_path / "pin.zip"
    with pytest.raises(ValueError):
        merge.export_plan(archive, after)
    assert not archive.exists()
    w.show()
    w.reopen_history_entry(cat._entry(entry.run_id))
    qtbot.waitUntil(lambda: not w._history_loading and not w._active_workers(), timeout=10000)
    w.undo_review()
    restored = saved()
    assert merge.current_plan(restored) == plan
    assert all(r.quality_evidence.get(merge.PROTECT) and r.decision.is_kept for r in restored)
    assert rejected in {r.asset.asset_id for r in transfer._selection()}
    merge.export_plan(archive, restored)
    w.redo_review()
    assert merge.current_plan(saved()) is None


def test_persisted_and_selected_pairs_across_new_singleton_scenes(tmp_path):
    from otis_culling.desktop.merge_review import scene_groups
    from types import SimpleNamespace
    rows, settings = scene_rows(tmp_path)
    cat = SessionCatalog(tmp_path/"sessions.db")
    try:
        run = cat.record_run(tmp_path, None, source_mode=settings.source_mode, records=rows, settings=settings)
        plan = merge.current_plan(rows)
        pins = merge.save_plan(cat, run.run_id, rows, settings, plan)
        from otis_culling.culling.groups import DuplicateService
        settings.duplicate_sensitivity = 0
        old_revisions = {r.asset.asset_id: r.decision.revision for r in pins}
        DuplicateService().apply_groups(pins, settings)
        for r in pins:
            r.decision.revision += 1
        cat.update_decisions(run.run_id, pins, expected_revisions=old_revisions, persist_analysis=True)
        pins = list(cat.load_run_snapshot(run.run_id)[1])
        assert all(r.decision.group_id is None for r in pins)
        def groups(selected):
            view = SimpleNamespace(model=SimpleNamespace(analyses=pins, get=lambda i:pins[i]),
                                   grid=SimpleNamespace(selectedIndexes=lambda: selected))
            return [set(r.asset.asset_id for r in group) for _, group in scene_groups(view)]
        assert {"a", "b"} in groups([]) and {"a", "b"} in groups([0, 1])
        merge.export_plan(tmp_path/"separated.zip", pins)
        changed = merge.save_plan(cat, run.run_id, pins, settings, None)
        assert merge.current_plan(changed) is None
        restored = merge.save_plan(cat, run.run_id, changed, settings, undo=True)
        assert merge.current_plan(restored) == plan
        for r in pins:
            for key in merge.KEYS:
                r.quality_evidence.pop(key, None)
        assert {"a", "b"} in groups([0, 1])
    finally:
        cat.close()


def test_active_queue_counts_only_openable_plans_and_restores_pair_crops(tmp_path, qtbot):
    from PySide6.QtWidgets import QWidget
    from types import SimpleNamespace
    from otis_culling.desktop.merge_review import active_groups, MergeDialog
    a, b = photo(tmp_path, "a"), photo(tmp_path, "b", 1)
    rows = [b, a]
    assert active_groups(rows) == []
    plan = merge.propose(rows)
    merge.apply_plan(rows, plan, manual=False)
    groups = active_groups(rows)
    assert groups == [("a", [a, b])]
    host = QWidget()
    qtbot.addWidget(host)
    host._active_catalog_run_id = "test"
    host.model = SimpleNamespace(find={"a": a, "b": b}.get)
    dialog = MergeDialog(host, groups)
    qtbot.addWidget(dialog)
    assert dialog.note.text().startswith("Đề xuất")
    assert dialog.base.currentData() == "a" and dialog.donor.currentData() == "b"
    assert dialog.target.currentData() == plan["assignments"][0]["target_face"]
    assert dialog.source.currentData() == plan["assignments"][0]["donor_face"]
    assert all(not label.pixmap().isNull() for label in dialog.crops)
    merge.apply_plan(rows, plan, manual=True)
    dialog.reload()
    assert dialog.note.text().startswith("Đã ghim")
    b.decision.override = False
    assert active_groups(rows) == []

    b.decision.override = None
    merge.faces(b)[plan["assignments"][0]["donor_face"]]["face_region"] = [.1, .1, .2, .2]
    assert active_groups(rows) == []


def test_empty_merge_entry_opens_manual_pair_without_a_scene(tmp_path, qtbot, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QDialog, QComboBox, QWidget
    from otis_culling.desktop import merge_review as review
    a, b = photo(tmp_path, "a"), photo(tmp_path, "b")
    host = QWidget()
    qtbot.addWidget(host)
    host._active_catalog_run_id = "saved"
    host.model = SimpleNamespace(analyses=[a, b], find={"a": a, "b": b}.get)
    host.grid = SimpleNamespace(selectedIndexes=lambda: [])
    dialogs = []
    def inspect(dialog):
        dialogs.append(dialog.windowTitle())
        if isinstance(dialog, review.MergeDialog):
            assert dialog.base.currentData() == "b" and dialog.donor.currentData() == "a"
            return QDialog.DialogCode.Rejected
        base, donor = dialog.findChildren(QComboBox)
        base.setCurrentIndex(base.findData("b"))
        assert donor.currentData() == "a"
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog, "exec", inspect)
    review.open_active_merge_review(host)
    assert dialogs == ["Nhóm cần ghép (0)", "Nhóm cần ghép"]
