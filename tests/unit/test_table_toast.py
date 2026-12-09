from dataclasses import replace

import numpy as np

from otis_culling.core import disposition
from otis_culling.desktop.review_filters import ReviewFilterIndex, eligible_keep_ids, select_export_records
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.session_catalog import SessionCatalog
from test_v10_lean_culling import settings4
from v3_records import face, photo


def _settings():
    return replace(settings4(), source_mode="RAW_ONLY")


def _record(root, i, *, reason="EYES_CLOSED", faces=12, row=False):
    record = photo(root, f"fixture-{i:02}.arw")
    record.asset.media_type = "RAW"
    record.asset.capture_clock = {
        "version": 1, "stream": "a" * 64, "kind": "UTC", "seconds": 1800000000 + 30 * i,
    }
    record.workflow_version = 3
    record.face_count = faces
    levels = (.14, .15, .32, .37, .44, .53, .47, .60, .64, .70, .24, .55)
    xs = (.38, .51, .13, .28, .75, .34, .63, .11, .47, .81, .66, .85)
    record.face_evidence["face_observations"] = [
        face(face_id=f"face-{k}", face_region=[x, .26 if row else y, .044, .071])
        for k, (x, y) in enumerate(zip(xs, levels))
    ]
    record.source_fingerprints = capture_source_fingerprints([record.asset.path])
    record.decision.auto_keep = False
    record.quality_evidence.update(
        subject_context={"row_ids": ["face-1"] if row else []},
        policy_result={"action": "reject", "winning": reason, "profile": _settings().decision_policy},
    )
    return record


def test_suggests_only_contiguous_candidates(tmp_path):
    from otis_culling.culling.table_toast import central_upper_faces, looks_like_table_toast, suggest_table_toast

    rows = [_record(tmp_path, i, row=(i == 3)) for i in range(9)]
    rows[7].face_count = 7
    assert set(central_upper_faces(rows[0])[:2]) == {"face-0", "face-1"}
    rows[3].quality_evidence["subject_context"]["row_ids"] = []
    assert not looks_like_table_toast(rows[3])
    for i, f in enumerate(rows[3].face_evidence["face_observations"]):
        f["face_region"][1] = .24 if i % 2 else .38
    assert not looks_like_table_toast(rows[3])
    suggestions = suggest_table_toast(list(reversed(rows)), _settings())
    assert suggestions == [
        tuple(r.asset.asset_id for r in rows[:3]),
        tuple(r.asset.asset_id for r in rows[4:7]),
    ]
    rows[5].quality_evidence["table_toast"] = {"version": 1, "lead_state": "uncertain"}
    assert suggest_table_toast(rows, _settings()) == [suggestions[0]]
    assert suggest_table_toast(rows, replace(_settings(), source_mode="JPG_PLUS_RAW")) == []


def test_role_confirmation_and_guarded_disposition(tmp_path):
    from otis_culling.culling.table_toast import TABLE_TOAST, assess_leads, match_leads, table_toast_marker
    from otis_culling.desktop.review_filters import DISPLAY_GROUPS, LABELS, MEANINGS, primary_reason, tags

    axes = np.eye(128, dtype=np.float32)
    anchors = {"bride": axes[0], "groom": axes[1]}
    assert match_leads(("bride", "groom"), anchors, ("x", "y", "z"),
                       {"x": axes[0], "y": axes[1], "z": axes[2]}) == ("x", "y")
    assert match_leads(("bride", "groom"), anchors, ("x", "y", "z"),
                       {"x": axes[0], "y": axes[1], "z": axes[0]}) == ()
    assert match_leads(("bride", "groom"), anchors, ("x", "y", "z"),
                       {"x": axes[0], "y": axes[1]}) == ()

    record = _record(tmp_path, 0)
    record.face_evidence["face_observations"] = [
        face(face_id="x", eye_status="OPEN", normalized_face_blur=.40),
        face(face_id="y", eye_status="OPEN", normalized_face_blur=.40),
        face(face_id="guest", eye_status="CLOSED", closed_votes=3),
    ]
    assert assess_leads(record, ("x", "y"), _settings()) == "clear"
    record.quality_evidence[TABLE_TOAST] = table_toast_marker("uncertain")
    assert disposition(record) == "keep"
    assert primary_reason(record) == "TABLE_TOAST_UNCERTAIN"
    assert "TABLE_TOAST_UNCERTAIN" in tags(record)
    assert "TABLE_TOAST_UNCERTAIN" in DISPLAY_GROUPS["Cảnh báo"]
    assert LABELS["TABLE_TOAST_UNCERTAIN"] and MEANINGS["TABLE_TOAST_UNCERTAIN"]
    record.face_evidence["face_observations"][1].update(eye_status="CLOSED", closed_votes=3)
    assert assess_leads(record, ("x", "y"), _settings()) == "defect"
    record.quality_evidence[TABLE_TOAST] = table_toast_marker("defect")
    assert disposition(record) == "reject"
    record.quality_evidence["policy_result"].update(action="keep", winning="NO_ISSUE")
    assert disposition(record) == "keep"
    record.quality_evidence[TABLE_TOAST] = table_toast_marker("defect", reject_clear_defect=True)
    assert disposition(record) == "reject"
    record.quality_evidence["burst_v3"] = {"representative_id": record.asset.asset_id}
    assert disposition(record) == "keep"
    del record.quality_evidence["burst_v3"]
    record.quality_evidence["policy_result"].update(action="reject", winning="EYES_CLOSED")
    record.face_evidence["face_observations"][1].update(eye_status="UNKNOWN", head_direction="SIDE", yaw=73)
    assert assess_leads(record, ("x", "y"), _settings()) == "defect"
    record.face_evidence["face_observations"][1].update(eye_status="CLOSED", head_direction="UNKNOWN",
                                                      yaw=18, face_width_px=32)
    assert assess_leads(record, ("x", "y"), _settings()) == "uncertain"
    record.quality_evidence[TABLE_TOAST] = table_toast_marker("clear")
    assert disposition(record) == "keep"
    record.decision.override = False
    assert disposition(record) == "reject"
    record.decision.override = None
    record.quality_evidence["burst_v3"] = {"single_clean_pick": True, "representative_id": "other"}
    assert disposition(record) == "reject"
    del record.quality_evidence["burst_v3"]
    record.quality_evidence["policy_result"]["rules"] = [
        {"code": "MOTION_BLUR", "action": "reject", "enabled": True, "applies": True, "sufficient": True},
    ]
    assert disposition(record) == "reject"
    record.quality_evidence["policy_result"]["rules"][0]["code"] = "DARK_IMAGE"
    assert disposition(record) == "reject"
    record.quality_evidence["source_requires_reanalysis"] = True
    assert disposition(record) == "technical"


def test_persists_confirmation_and_counts_without_rewriting_analysis(tmp_path):
    import pytest
    from otis_culling.culling.table_toast import TABLE_TOAST, table_toast_marker

    catalog = SessionCatalog(tmp_path / "catalog.db")
    try:
        row = _record(tmp_path, 0)
        entry = catalog.record_run(None, tmp_path, records=[row], settings=_settings(), source_mode="RAW_ONLY")
        saved = catalog.load_run(entry.run_id)[0]
        revision = saved.decision.revision
        saved.quality_evidence[TABLE_TOAST] = table_toast_marker("uncertain")
        saved.quality_evidence["do_not_replace"] = "runtime copy only"
        staged = replace(saved, decision=replace(saved.decision, revision=revision + 1))
        catalog.update_decisions(entry.run_id, [staged], expected_revisions={row.asset.asset_id: revision},
                                 persist_table_toast=True)
        reopened = catalog.load_run(entry.run_id)[0]
        assert "do_not_replace" not in reopened.quality_evidence
        assert catalog._entry(entry.run_id).kept == 1
        assert catalog._entry(entry.run_id).review_count == 0
        assert reopened.decision.override is None
        idx = ReviewFilterIndex()
        idx.update(reopened)
        keep = eligible_keep_ids(idx, ())
        assert keep == {row.asset.asset_id}
        assert select_export_records([reopened], keep=True, expected_keep_ids=keep) == [reopened]
        with pytest.raises(ValueError):
            catalog.update_decisions(entry.run_id, [staged], expected_revisions={row.asset.asset_id: revision},
                                     persist_table_toast=True)
        assert catalog._entry(entry.run_id).kept == 1
    finally:
        catalog.close()
