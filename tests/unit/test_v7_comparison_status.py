from dataclasses import replace
import json

from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.scenes import KEY, resolve_set
from otis_culling.desktop import issue_presentation
from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.storage.analysis_checkpoints import _decode, _encode
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.storage.transactions import atomic_write
from v3_records import face, photo, settings


def test_peer_status_follows_effective_decision_and_provenance(tmp_path):
    status = getattr(issue_presentation, "comparison_status_text", None)
    assert callable(status), "The comparison caption needs the effective status and its source"

    row = photo(tmp_path)
    config = settings("automatic")
    evaluate(row, config)
    assert status(row) == "ĐẠT · Máy chọn"

    row.decision.set_manual(False)
    assert status(row) == "BỎ · Bạn đã bỏ"
    row.decision.set_manual(True)
    assert status(row) == "ĐẠT · Bạn đã giữ"

    row.quality_evidence["raw_evidence_v5"] = {"state": "FAILED"}
    evaluate(row, config)
    assert status(row) == "CHƯA ĐO ĐƯỢC"
    del row.quality_evidence["raw_evidence_v5"]
    row.quality_evidence["source_requires_reanalysis"] = True
    assert status(row) == "VẤN ĐỀ NGUỒN"
    del row.quality_evidence["source_requires_reanalysis"]
    row.asset = replace(row.asset, pair_conflict=True)
    assert status(row) == "VẤN ĐỀ NGUỒN"
    row.asset = replace(row.asset, pair_conflict=False)
    row.status = "PENDING"
    assert status(row) == "CHỜ PHÂN TÍCH"
    row.status = "UNREADABLE"
    assert status(row) == "CHƯA ĐO ĐƯỢC"
    row.status = "OK"
    row.decision = replace(row.decision, override=None)
    evaluate(row, config)
    row.quality_evidence["merge_protected"] = True
    assert status(row) == "DUYỆT · Chưa chốt"

    # Historical clean spares can have an override hidden by the group result.
    legacy = photo(tmp_path, "legacy.jpg")
    legacy.decision.set_manual(True)
    legacy.quality_evidence[KEY] = {"single_clean_pick": True, "representative_id": "other"}
    assert status(legacy) == "BỎ · Máy loại"

    less = settings("less_review")
    group = [photo(tmp_path, f"peer-{index}.jpg", issues={"EYES_CLOSED"}) for index in range(2)]
    for rank, peer in enumerate(group, 1):
        peer.decision.machine_rank = rank
        peer.face_evidence["face_observations"] = [face(
            eye_status="CLOSED", scene_person_id="shared", match_confidence="HIGH",
            left_ear=.06, right_ear=.06, left_blink_score=.9, right_blink_score=.9,
            eye_blink_left=.9, eye_blink_right=.9)]
        peer.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
        peer.quality_evidence[KEY] = {
            "state": "MOMENT", "set_id": "M-unit", "display_name": peer.asset.path.name,
            "original_auto_keep": True, "representative_eligible": False,
        }
        evaluate(peer, less)
    resolve_set(group)
    assert [status(peer) for peer in group] == ["ĐẠT · Máy chọn · Có cảnh báo", "BỎ · Máy loại"]
    group[0].decision.set_manual(True)
    assert status(group[0]) == "ĐẠT · Bạn đã giữ"

    inherited = photo(tmp_path, "inherited.jpg")
    evaluate(inherited, config)
    inherited.decision.set_manual(True)
    catalog = SessionCatalog(tmp_path / "review.sqlite")
    try:
        old = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[inherited], settings=config)
        history = ReviewHistory(catalog.db_path, connection=catalog.connection)
        key = inherited.asset.asset_id
        history.record_many([(key, None, True)], run_id=old.run_id)
        current = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[inherited], settings=config)
        assert status(catalog.load_run(old.run_id)[0]) == "ĐẠT · Bạn đã giữ"
        assert status(catalog.load_run(current.run_id)[0]) == "ĐẠT · Giữ theo lựa chọn đã lưu"
        _, reopened, _ = SessionCatalog.load_run_snapshot_readonly(catalog.db_path, current.run_id)
        assert status(reopened[0]) == "ĐẠT · Giữ theo lựa chọn đã lưu"
        encoded = _encode(reopened[0])
        assert "restored_override" not in json.loads(encoded)["decision"]
        assert _decode(encoded).decision.override is True
        plain, _ = issue_presentation.record_explanation_parts(reopened[0])
        assert plain.startswith("Đạt: Giữ theo lựa chọn đã lưu")

        with atomic_write(catalog.connection):
            history.record_many([(key, True, False)], run_id=current.run_id)
            inherited.decision.set_manual(False)
            catalog.update_decisions(current.run_id, [inherited], manual_review=True)
        assert status(catalog.load_run(current.run_id)[0]) == "BỎ · Bạn đã bỏ"

        with atomic_write(catalog.connection):
            assert history.undo(run_id=current.run_id) == (key, True)
            inherited.decision.set_manual(True)
            catalog.update_decisions(current.run_id, [inherited], manual_review=True)
        assert status(catalog.load_run(current.run_id)[0]) == "ĐẠT · Giữ theo lựa chọn đã lưu"
    finally:
        catalog.close()
