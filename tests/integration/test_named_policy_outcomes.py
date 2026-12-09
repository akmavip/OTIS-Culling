import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision, disposition, needs_review, record_outcome
from otis_culling.culling.decision_policy import evaluate
from otis_culling.engine import PhotoAnalysis
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.workflows.reclassify import CachedReclassifier


def photo(root, issues=()):
    path = root / "photo.jpg"
    path.write_bytes(b"fixture")
    return PhotoAnalysis(PhotoAsset("photo", path, root, path.name),
                         PhotoDecision("photo", issues=set(issues)), workflow_version=3, eye_status="UNKNOWN")


def settings(mode="automatic", **params):
    policy = factory_snapshot(mode)
    policy["params"].update(params)
    return snapshot_settings(CullingSettings(workflow_version=3), policy)


def face():
    return dict(significance="SUBJECT", face_region=[.1,.1,.3,.3], face_width_px=120, validity="VALID",
                left_blink_score=4.5, right_blink_score=3.7, left_ear=.021, right_ear=.033,
                normalized_face_blur=.9, head_direction="FRONT", eye_gaze="UNKNOWN",
                visibility={"left_eye":"CLEAR","right_eye":"CLEAR"}, smile=0, squint=.1)


def test_bilateral_reject_requires_valid_subject_and_both_scores(tmp_path):
    record = photo(tmp_path, ["EYES_CLOSED"])
    observed = face()
    record.face_evidence["face_observations"] = [observed]
    opts = settings()
    evaluate(record, opts)
    assert disposition(record) == "reject"
    observed.pop("right_blink_score")
    evaluate(record, opts)
    assert disposition(record) == "keep"
    assert not record.quality_evidence["policy_result"]["rules"][0]["sufficient"]
    observed.update(face(), significance="BACKGROUND")
    evaluate(record, opts)
    assert disposition(record) == "keep"


@pytest.mark.parametrize("schema,expected", [(0,"review"),(1,"reject")])
def test_rule_precedence_and_protections(tmp_path,schema,expected):
    record = photo(tmp_path, ["EYES_CLOSED", "EYE_UNCERTAIN"])
    record.face_evidence["face_observations"] = [face()]
    opts = snapshot_settings(CullingSettings(workflow_version=3),factory_snapshot("automatic",policy_version=schema))
    opts.decision_policy["rules"]["EYE_UNCERTAIN"]["action"] = "review"
    evaluate(record, opts)
    assert disposition(record) == expected
    assert len(record.quality_evidence["policy_result"]["rules"]) == 2
    record.quality_evidence["merge_protected"] = True
    assert disposition(record) == "review"
    record.decision.override = False
    assert disposition(record) == "reject"
    record.decision.issues.add("PAIR_CONFLICT")
    assert disposition(record) == "source"
    assert not needs_review(record) and record_outcome(record) is None


@pytest.mark.parametrize("angle,limit,warning", [(10,10,False),(18,10,True),(18,20,False)])
def test_tilt_replay_and_threshold_equality(tmp_path, angle, limit, warning):
    original = photo(tmp_path)
    original.quality_evidence["frame_tilt"] = {"measured_degrees":angle, "confidence":.9}
    opts = settings(tilt_enabled=True, intentional_tilt_deg=limit)
    replay, = CachedReclassifier().reclassify([original], opts)
    assert ("TILT_WARNING" in replay.decision.issues) is warning
    assert "policy_result" not in original.quality_evidence


def test_dark_histogram_exact_threshold_and_old_missing_data(tmp_path):
    row = photo(tmp_path)
    opts = settings(dark_warning_enabled=True, dark_pixel_level=50, dark_fraction=.85)
    histogram = [0]*256
    histogram[49], histogram[50] = 85, 15
    row.quality_evidence["exposure"] = {"low_luma_fraction":0, "luma_histogram":histogram}
    evaluate(row, opts)
    assert "DARK_IMAGE" in row.decision.issues
    del row.quality_evidence["exposure"]["luma_histogram"]
    evaluate(row, opts)
    assert "DARK_IMAGE" not in row.decision.issues
    assert "DARK_IMAGE" in row.quality_evidence["policy_result"]["needs_reanalysis"]


@pytest.mark.parametrize("schema", [0,1])
def test_storage_keeps_snapshot_and_counts_only_semantic_outcomes(tmp_path,schema):
    row = photo(tmp_path, ["FACE_CHECK_UNAVAILABLE"])
    opts = snapshot_settings(CullingSettings(workflow_version=3),factory_snapshot("automatic",policy_version=schema))
    evaluate(row, opts)
    assert disposition(row) == "technical"
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    run = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[row], settings=opts)
    assert (run.kept, run.rejected, run.review_count) == (0,0,0)
    opts.decision_policy["name"] = "Edited"
    _, (saved,), old = catalog.load_run_snapshot(run.run_id)
    assert disposition(saved) == "technical"
    assert old.decision_policy["name"] != "Edited"
    saved.decision.set_manual(True)
    catalog.update_decisions(run.run_id, [saved], manual_review=True)
    entry, (saved,), _ = catalog.load_run_snapshot(run.run_id)
    assert saved.decision.override is True
    if schema == 0:
        assert entry.kept == 1 and saved.quality_evidence["policy_result"]["final_reason"] == "MANUAL"
    else:
        assert entry.kept == 0 and disposition(saved) == "technical"
    catalog.close()


@pytest.mark.parametrize("limit,expected", [(.08, "keep"), (.13, "reject"), (.16, "reject")])
def test_ear_slider_reclassifies_saved_subject_observations(tmp_path, limit, expected):
    row = photo(tmp_path)
    observed = face()
    observed.update(left_ear=.115, right_ear=.12)
    row.face_evidence.update(schema_version="face-observations-v1", face_observations=[observed])
    opts = settings(minimum_eye_openness=limit)
    result, = CachedReclassifier().reclassify([row], opts)
    assert disposition(result) == expected


def test_review_only_signal_without_local_face_metric_cannot_reject(tmp_path):
    row = photo(tmp_path, ["BLUR"])
    opts = settings()
    observed = face()
    observed["normalized_face_blur"] = None
    row.face_evidence["face_observations"] = [observed]
    evaluate(row, opts)
    assert disposition(row) == "keep"
    assert "BLUR" in row.quality_evidence["policy_result"]["needs_reanalysis"]
    observed["normalized_face_blur"] = .001
    evaluate(row, opts)
    assert disposition(row) == "reject"
    observed["face_width_px"] = 25
    evaluate(row, opts)
    assert disposition(row) == "keep"


def test_abstained_tilt_uses_fallback_without_positive_warning(tmp_path):
    row = photo(tmp_path)
    opts = settings(tilt_enabled=True)
    opts.decision_policy["rules"]["TILT_WARNING"].update(action="keep", fallback="review")
    row.quality_evidence["frame_tilt"] = {"measured_degrees":18, "confidence":.4}
    evaluate(row, opts)
    assert disposition(row) == "review"
    assert "TILT_WARNING" not in row.decision.issues


def test_stale_source_blocks_prior_manual_delivery(tmp_path):
    from otis_culling.workflows.reclassify import EvidenceContext
    row = photo(tmp_path)
    row.decision.set_manual(True)
    replay, = CachedReclassifier().reclassify([row], settings(), contexts={"photo":EvidenceContext(source_valid=False)})
    assert replay.decision.override is True
    assert disposition(replay) == "technical" and record_outcome(replay) is None


@pytest.mark.parametrize("action,label", [("keep", "Giữ"), ("review", "Cần duyệt"), ("reject", "Bỏ")])
def test_duplicate_peer_follows_selected_rule_in_transfer_and_caption(tmp_path, action, label):
    from otis_culling.culling.scenes import relation_label
    row = photo(tmp_path)
    row.decision.auto_keep = False
    row.quality_evidence["burst_v3"] = {"state":"CONFIRMED", "representative_id":"other",
                                       "representative_name":"other.jpg"}
    opts = settings()
    opts.decision_policy["rules"]["CONFIRMED_DUPLICATE"]["action"] = action
    evaluate(row, opts)
    assert disposition(row) == action
    assert relation_label(row) == f"{label} · Trùng với other.jpg"


@pytest.mark.parametrize("local_sharpness", [None, float("nan"), .015])
def test_eye_reject_requires_a_measured_sharp_face(tmp_path, local_sharpness):
    row = photo(tmp_path, ["EYES_CLOSED"])
    observed = face()
    if local_sharpness is None:
        observed.pop("normalized_face_blur")
    else:
        observed["normalized_face_blur"] = local_sharpness
    row.face_evidence["face_observations"] = [observed]
    opts = settings()
    opts.decision_policy["rules"]["EYES_CLOSED"]["fallback"] = "review"
    evaluate(row, opts)
    assert disposition(row) == "review"
    rule, = row.quality_evidence["policy_result"]["rules"]
    assert rule["action"] == "review" and not rule["sufficient"]


@pytest.mark.parametrize("code", ["AWAY_FROM_CAMERA", "HEAD_DOWN_EYE"])
def test_cautious_natural_pose_records_signal_and_honors_custom_fallback(tmp_path, code):
    row = photo(tmp_path, [code])
    opts = settings("cautious")
    evaluate(row, opts)
    assert disposition(row) == "keep" and code in row.decision.issues
    assert row.quality_evidence["policy_result"]["rules"][0]["applies"] is False
    opts.decision_policy["rules"][code]["fallback"] = "review"
    evaluate(row, opts)
    assert disposition(row) == "review"
    row.quality_evidence["subject_policy"] = {"intent":"GROUP"}
    opts.decision_policy["rules"][code]["fallback"] = "keep"
    evaluate(row, opts)
    assert disposition(row) == "review"


@pytest.mark.parametrize("mode", ["cautious", "less_review", "automatic"])
def test_natural_missing_face_does_not_ask_a_question_but_a_real_pair_conflict_does(tmp_path, mode):
    row = photo(tmp_path, ["FACE_NOT_VISIBLE", "FACE_REGION_UNCERTAIN", "EYE_UNCERTAIN"])
    row.quality_evidence.update(subject_context={"face_ids":[], "body_ids":["body-0"]},
                                unlocated_faces=[{"face_id":"body-0"}],
                                outsider_group={"status":"UNCERTAIN"},
                                burst_v3={"state":"REVIEW","reason":"unmeasured"})
    opts = settings(mode)
    evaluate(row, opts)
    result = row.quality_evidence["policy_result"]
    assert disposition(row) == "keep"
    assert result["winning"] == "NO_CONFIRMED_DEFECT"
    assert not any(rule["sufficient"] for rule in result["rules"])
    row.quality_evidence["burst_v3"]["review_conflict"] = "Tay của chủ thể thay đổi."
    evaluate(row, opts)
    assert disposition(row) == "review"
    assert row.quality_evidence["policy_result"]["winning"] == "SIMILAR_REVIEW"
    opts.decision_policy["rules"]["SIMILAR_REVIEW"]["action"] = "keep"
    evaluate(row, opts)
    assert disposition(row) == "keep"


def test_group_missing_tracked_member_uses_only_a_relevant_visible_alternative(tmp_path):
    row = photo(tmp_path, ["FACE_NOT_VISIBLE"])
    row.quality_evidence.update(subject_context={"face_ids":[], "body_ids":["body-0"]},
                                subject_policy={"intent":"GROUP"},
                                unlocated_faces=[{"face_id":"body-1","comparison_asset_id":"peer"}])
    opts = settings("less_review")
    evaluate(row, opts)
    assert disposition(row) == "keep"
    row.quality_evidence["unlocated_faces"][0]["face_id"] = "body-0"
    evaluate(row, opts)
    assert disposition(row) == "review"
    row.decision.set_manual(False)
    evaluate(row, opts)
    assert disposition(row) == "reject"


def test_explicit_abstention_action_can_request_review_for_a_back_view(tmp_path):
    row = photo(tmp_path, ["FACE_NOT_VISIBLE"])
    row.quality_evidence["subject_context"] = {"face_ids":[], "body_ids":["body-0"]}
    opts = settings("automatic")
    opts.decision_policy["rules"]["FACE_NOT_VISIBLE"]["fallback"] = "review"
    evaluate(row, opts)
    assert disposition(row) == "review"


@pytest.mark.parametrize("flag,diagnostics", [(True, []), (False, ["MODEL_REVIEW_ONLY_NO_AUTO_REJECT"])])
def test_review_only_face_provider_cannot_make_a_named_subject_reject(tmp_path, flag, diagnostics):
    r = photo(tmp_path, ["EYES_CLOSED"])
    r.face_evidence.update(face_observations=[face()], review_only=flag)
    r.diagnostics = diagnostics
    evaluate(r, settings())
    assert disposition(r) == "review"


def test_native_source_crop_with_bilateral_agreement_can_resolve_a_group_blink(tmp_path):
    r = photo(tmp_path, ["EYES_CLOSED"])
    measured = dict(face(), face_id="f", facial_measurement_version=3, measurement="SOURCE_CROP", eye_rule=2)
    r.face_evidence.update(face_observations=[measured], model_provider="CPU", review_only=True)
    r.diagnostics = ["MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY", "MODEL_REVIEW_ONLY_NO_AUTO_REJECT"]
    r.quality_evidence["subject_context"] = {"face_ids":["f"], "body_ids":[], "row_ids":["f"]}
    evaluate(r, settings())
    assert disposition(r) == "reject"
    measured["right_blink_score"] = None
    evaluate(r, settings())
    assert disposition(r) == "keep"
