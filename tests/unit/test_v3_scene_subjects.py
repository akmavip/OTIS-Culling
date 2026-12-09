from pathlib import Path

import numpy as np
import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.models.face_observations import scene_eye_status
from otis_culling.models.scene_subjects import analyze_scene_subjects, update_policy


def face(index=0, *, ear=.24, blink=.10, x=.18, signature=11):
    rng = np.random.default_rng(signature)
    return dict(face_id=f"face-{index}", validity="VALID", significance="SUBJECT",
                facial_measurement_version=3, face_region=[x,.2,.14,.24],
                face_width_px=110, normalized_face_blur=.12,
                left_ear=ear, right_ear=ear, ear=ear,
                left_blink_score=blink, right_blink_score=blink, blink_score=blink,
                squint=.01, smile=.05, pitch=0, yaw=0, head_direction="FRONT", eye_gaze="CAMERA",
                visibility_measured={k:"CLEAR" for k in ("left_eye","right_eye","mouth","nose")},
                visibility={k:"CLEAR" for k in ("left_eye","right_eye","mouth","nose")},
                face_signature=rng.integers(15,230,108).tolist())


def row(name, faces, t=0):
    asset = PhotoAsset(name, Path("/studio") / name, Path("/studio"), name, captured_at=t)
    return PhotoAnalysis(asset, PhotoDecision(name), face_count=len(faces),
                         face_evidence={"face_observations":faces}, quality_evidence={"frame_tilt":{"measured_degrees":10}})


def test_threshold_sensitivity_cues_and_disagreement_are_independent():
    a = face(ear=.15, blink=.45)
    assert scene_eye_status(a,67,.13) == "UNKNOWN"
    assert scene_eye_status(dict(a, left_blink_score=.1, right_blink_score=.1, blink_score=.1),67,.13) == "OPEN"
    assert scene_eye_status(a,67,.17) == "CLOSED"
    assert scene_eye_status(a,33,.17) == "UNKNOWN"
    assert scene_eye_status(dict(a, squint=.90, smile=.8, left_blink_score=.1),67,.17) == "SQUINT_SMILE"
    assert scene_eye_status(dict(a, eye_gaze="DOWN"),67,.17) == "HEAD_DOWN"
    assert scene_eye_status(dict(a, right_ear=.04),67,.17) == "UNKNOWN"
    assert scene_eye_status(dict(a, visibility={"right_eye":"UNCERTAIN","left_eye":"CLEAR"}),67,.17) == "UNKNOWN"
    assert scene_eye_status(a,0,.17) == "UNKNOWN"


@pytest.mark.parametrize("changes", [
    {"head_direction": "SIDE"}, {"head_direction": "UNKNOWN"}, {"eye_gaze": "SIDE"},
    {"face_width_px": 52}, {"face_width_px": None}, {"normalized_face_blur": None},
    {"manual_obstruction": "FLOWERS"}, {"smile": None}, {"squint": None},
    {"smile": .85, "squint": .9},
])
def test_v3_conflicted_or_incomplete_observations_cannot_confirm_closure(changes):
    item = face(ear=.035, blink=.8)
    assert scene_eye_status(item, 67, .13) == "CLOSED"
    assert scene_eye_status(dict(item, **changes), 67, .13) == "UNKNOWN"


@pytest.mark.parametrize("ear", [.035, .24])
@pytest.mark.parametrize("bad_score", [float("nan"), float("inf"), "0.95", True, None])
def test_v3_malformed_or_partial_blink_scores_abstain_on_both_geometries(ear, bad_score):
    item = dict(face(ear=ear, blink=.99), left_blink_score=bad_score)
    assert scene_eye_status(item, 67, .13) == "UNKNOWN"


def test_v3_geometry_and_raw_blink_scores_must_agree():
    # BlinkCNN emits a raw signed score. Both signs can cross unit magnitude.
    assert scene_eye_status(face(ear=.24, blink=.99), 67, .13) == "UNKNOWN"
    assert scene_eye_status(face(ear=.24, blink=1.8857), 67, .13) == "UNKNOWN"
    assert scene_eye_status(face(ear=.035, blink=1.8857), 67, .13) == "CLOSED"
    assert scene_eye_status(face(ear=.24, blink=-1.5584), 100, .13) == "OPEN"
    assert scene_eye_status(face(ear=.035, blink=-1.5584), 100, .13) == "UNKNOWN"
    assert scene_eye_status(dict(face(ear=.035, blink=.99), blink_score=float("nan")), 67, .13) == "UNKNOWN"
    assert scene_eye_status(dict(face(ear=.24, blink=.1), blink_score=.99), 67, .13) == "UNKNOWN"


def test_v3_open_reference_only_confirms_without_partial_or_conflicting_blink_measurements():
    item = dict(face(ear=.035), open_ear_baseline=.25, match_confidence="HIGH",
                left_blink_score=None, right_blink_score=None, blink_score=None)
    assert scene_eye_status(item, 67, .13) == "CLOSED"
    assert scene_eye_status(dict(item, blink_score=.1), 67, .13) == "UNKNOWN"
    for score in (.1, .8, float("nan")):
        assert scene_eye_status(dict(item, right_blink_score=score), 67, .13) == "UNKNOWN"
    assert scene_eye_status(dict(item, match_confidence="UNKNOWN"), 67, .13) == "UNKNOWN"


def test_v3_unconfirmed_guest_eyes_do_not_become_a_photo_level_defect():
    from otis_culling.models.face_observations import classify_face_observations

    item = dict(face(ear=.035, blink=.8), significance="POSSIBLE_OUTSIDER")
    result = classify_face_observations([face(), item], CullingSettings(workflow_version=3))
    assert item["eye_status"] == "CLOSED"
    assert result["eye_status"] == "UNKNOWN"
    assert "EYE_UNCERTAIN" in result["issues"]
    assert "EYES_CLOSED" not in result["issues"]


def test_order_independent_burst_reference_roles_tilt_and_reference_frame():
    cfg = CullingSettings(workflow_version=3, tilt_enabled=True, intentional_tilt_deg=5)
    rows = [row(str(i), [face(ear=.16), face(1, x=.65, signature=81)], i) for i in range(5)]
    rows[2].face_evidence["face_observations"][0].update(eye_gaze="SIDE", head_direction="FRONT")
    rows[-1].face_evidence["face_observations"].reverse()
    analyze_scene_subjects(rows[::-1], cfg)
    for r in rows:
        p = next(f for f in r.face_evidence["face_observations"] if f["face_id"] == "face-0")
        assert p["open_ear_baseline"] == .16 and p["match_confidence"] == "HIGH"
        assert "TILT_WARNING" in r.decision.issues
    update_policy(rows, "2", {"face-1":"BACKGROUND", "face-0":"PINNED"}, {"face-0":"FOREHEAD_HAIR"}, "GROUP", True)
    analyze_scene_subjects(rows, cfg)
    assert rows[2].face_evidence["face_observations"][0]["comparison_asset_id"] == "1"
    assert "AWAY_FROM_CAMERA" not in rows[2].decision.issues  # gaze is judged only for groups of 3+
    assert all("TILT_WARNING" not in r.decision.issues for r in rows)
    assert all(next(f for f in r.face_evidence["face_observations"] if f["face_id"] == "face-1")["significance"] == "BACKGROUND" for r in rows)
    assert all("annotations" not in r.quality_evidence["subject_policy"] for r in rows if r is not rows[2])
    assert rows[2].quality_evidence["subject_policy"]["annotations"]["face-0"] == "FOREHEAD_HAIR"
    assert next(f for f in rows[-1].face_evidence["face_observations"] if f["face_id"] == "face-0")["significance"] == "PINNED"


def test_swapped_or_ambiguous_faces_never_inherit_a_background_mark():
    first = row("a",[face(),face(1,x=.6,signature=81)])
    second = row("b",[face(x=.6),face(1,x=.18,signature=81)])
    settings = CullingSettings(workflow_version=3)
    analyze_scene_subjects([first,second], settings)
    assert all(f["match_confidence"] == "UNKNOWN" for f in second.face_evidence["face_observations"])
    update_policy([first,second], "a", {"face-0":"BACKGROUND"}, {}, "PORTRAIT", False)
    assert second.quality_evidence["subject_policy"]["roles"] == {}


def test_body_without_face_gets_review_even_when_another_face_is_detected():
    a = row("a",[face()])
    a.quality_evidence["variant_observation"] = {"people":[{"face_index":0, "region":[.1,.2,.2,.7]},
                                                          {"face_index":None, "region":[.55,.2,.25,.7]}]}
    cfg = CullingSettings(workflow_version=3)
    analyze_scene_subjects([a], cfg)
    assert a.quality_evidence["unlocated_faces"][0]["body_region"] == [.55,.2,.25,.7]
    assert "FACE_NOT_VISIBLE" not in a.decision.issues  # body without face is no longer tagged
    update_policy([a], "a", {"body-1":"BACKGROUND"}, {}, "GROUP", False)
    analyze_scene_subjects([a], cfg)
    assert "FACE_NOT_VISIBLE" not in a.decision.issues


def test_rare_person_in_two_person_frame_is_not_an_outsider():
    cfg = CullingSettings(workflow_version=3)
    rows = [row(n, [face()]) for n in ("a","b","c")]
    guest = face(1,x=.84,signature=48)
    guest["face_region"] = [.91,.3,.06,.10]
    rows[-1].face_evidence["face_observations"].append(guest)
    analyze_scene_subjects(rows, cfg)
    assert guest["significance"] == "BACKGROUND"  # small face is background (S1)
    assert "POSSIBLE_OUTSIDER" not in rows[-1].decision.issues
    update_policy(rows, "c", {"face-1":"SUBJECT"}, {}, "GROUP", False)
    analyze_scene_subjects(rows, cfg)
    assert "POSSIBLE_OUTSIDER" not in rows[-1].decision.issues


def test_source_crop_maps_roi_back_to_upright_coordinates(tmp_path):
    from PIL import Image
    from otis_culling.models.face_detail import refine_face_detail
    source = tmp_path / "test.jpg"
    Image.new("RGB",(1200,900),"gray").save(source)
    coarse = face()
    coarse.update(face_width_px=60, face_region=[.38,.38,.20,.20])
    detailed = face()
    detailed.update(face_region=[2/9,2/9,5/9,5/9], eye_regions={"left":[.45,.35,.12,.03]})
    class Analyzer:
        def analyze(self, rgb):
            assert max(rgb.shape[:2]) <= 512
            return {"face_observations":[detailed]}
    evidence = {"face_observations":[coarse]}
    refine_face_detail(evidence,source,np.zeros((300,400,3),dtype=np.uint8),Analyzer(),CullingSettings(workflow_version=3))
    assert coarse["measurement"] == "SOURCE_CROP"
    assert coarse["face_region"] == pytest.approx([.38,.38,.20,.20], abs=.002)
    assert coarse["eye_regions"]["left"] == pytest.approx([.462,.426,.0432,.0108], abs=.002)


def test_face_role_reclassifies_the_transfer_snapshot_and_preserves_explicit_choices(tmp_path):
    from dataclasses import replace
    from otis_culling.culling.groups import DuplicateService
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    from otis_culling.transfers.multi_root_copy import prepare_dual_root_copy
    from otis_culling.transfers.preflight import TransferPreflightError

    jpg, raw = tmp_path / "jpg", tmp_path / "raw"
    jpg.mkdir()
    raw.mkdir()
    record = row("A.jpg", [face(), face(1, ear=.07, blink=.8, x=.6, signature=333)])
    path = jpg / record.asset.asset_id
    path.write_bytes(b"test")
    record.asset = replace(record.asset, path=path, root=jpg)
    record.source_fingerprints = capture_source_fingerprints([path])
    record.phash = bytes(32)
    record.color_signature = (75.,) * 6
    record.decision.issues = {"EYES_CLOSED"}
    record.decision.auto_keep = False
    cfg = CullingSettings(workflow_version=3)
    service = DuplicateService()
    service.apply_groups([record], cfg)
    assert not record.decision.is_kept
    update_policy([record], "A.jpg", {"face-1":"BACKGROUND"}, {}, "GROUP", False)
    service.apply_groups([record], cfg)
    assert record.quality_evidence["burst_v3"]["original_auto_keep"] is True
    assert "EYES_CLOSED" not in record.decision.issues
    assert prepare_dual_root_copy(jpg, raw, tmp_path / "out", [record], expected_keep=True).members
    with pytest.raises(TransferPreflightError, match="EMPTY_TRANSFER_SELECTION"):
        prepare_dual_root_copy(jpg, raw, tmp_path / "out", [record], expected_keep=False)
    update_policy([record], "A.jpg", {"face-1":"PINNED"}, {}, "GROUP", False)
    record.decision.set_manual(True)
    service.apply_groups([record], cfg)
    assert "EYES_CLOSED" in record.decision.issues
    assert not record.decision.auto_keep and record.decision.is_kept
    record.face_evidence["review_only"] = True
    record.decision.auto_keep = record.quality_evidence["burst_v3"]["original_auto_keep"] = True
    service.apply_groups([record], cfg)
    assert record.decision.auto_keep and record.decision.is_kept


def test_forward_head_downward_iris_differs_from_camera_and_one_eye_abstains():
    from otis_culling.models.subject_measurements import estimate_eye_gaze
    lids = [(0,10), (5,6), (15,6), (20,10), (15,14), (5,14)]
    other = [(x+28, y+1) for x,y in lids]
    camera = ((lids, (10,10)), (other, (38,11)))
    down = ((lids, (10,12.6)), (other, (38,13.6)))
    assert estimate_eye_gaze(camera, "FRONT") == "CAMERA"
    assert estimate_eye_gaze(down, "FRONT") == "DOWN"
    assert estimate_eye_gaze((camera[0], down[1]), "FRONT") == "UNKNOWN"
    assert estimate_eye_gaze(down, "SIDE") == "UNKNOWN"
    tiny = [[(x*.3,y*.3) for x,y in points] for points in (lids,other)]
    assert estimate_eye_gaze(((tiny[0], (3,3)), (tiny[1], (11.4,3.3))), "FRONT") == "UNKNOWN"
    # Head roll changes image Y while the iris is still directed at the camera.
    angle = np.deg2rad(25)
    def roll(p):
        x,y = p
        return (x*np.cos(angle)-y*np.sin(angle),x*np.sin(angle)+y*np.cos(angle))
    assert estimate_eye_gaze([([roll(p) for p in eye],roll(iris)) for eye,iris in camera], "FRONT") == "CAMERA"


@pytest.mark.parametrize("mode,override,expected", [
    ("less_review", None, "keep"),
    ("automatic", None, "keep"),
    ("automatic", "review", "review"),
])
@pytest.mark.parametrize("signal", ["HEAD_DOWN", "SQUINT_SMILE"])
def test_named_profile_natural_scene_retains_measured_eye_rule(mode, override, expected, signal):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    snapshot = factory_snapshot(mode)
    if override:
        snapshot["rules"]["HEAD_DOWN_EYE"]["action"] = override
    cfg = snapshot_settings(CullingSettings(workflow_version=3), snapshot)
    person = face(ear=.08, blink=.1)
    if signal == "HEAD_DOWN":
        person["head_direction"] = "DOWN"
    else:
        person.update(smile=.9, squint=.9)
    record = row("natural", [person])
    analyze_scene_subjects([record], cfg)
    evaluate(record, cfg)
    assert person["eye_status"] == signal
    assert "HEAD_DOWN_EYE" in record.decision.issues
    assert record.quality_evidence["policy_result"]["action"] == expected


def test_pinned_primary_limits_named_warnings_while_preserving_measurements():
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    snapshot = factory_snapshot()
    record = row("family", [face(), dict(face(1), head_direction="DOWN")])
    record.quality_evidence["subject_policy"] = {"roles":{"face-0":"PINNED"}}
    cfg = CullingSettings(workflow_version=3)
    analyze_scene_subjects([record], snapshot_settings(cfg, snapshot))
    assert record.face_evidence["face_observations"][1]["eye_status"] == "HEAD_DOWN"
    assert not record.decision.issues & {"AWAY_FROM_CAMERA", "HEAD_DOWN_EYE"}
    snapshot["params"]["subject_scope"] = "all"
    analyze_scene_subjects([record], snapshot_settings(cfg, snapshot))
    assert record.decision.issues >= {"HEAD_DOWN_EYE"} and "AWAY_FROM_CAMERA" not in record.decision.issues
    record.quality_evidence["subject_policy"]["roles"]["face-1"] = "BACKGROUND"
    analyze_scene_subjects([record], snapshot_settings(cfg, snapshot))
    assert not record.decision.issues & {"AWAY_FROM_CAMERA", "HEAD_DOWN_EYE"}


def test_legacy_natural_scene_preserves_original_eye_rule_suppression():
    record = row("natural", [dict(face(), head_direction="DOWN")])
    analyze_scene_subjects([record], CullingSettings(workflow_version=3))
    assert record.eye_status == "HEAD_DOWN"
    assert not record.decision.issues & {"AWAY_FROM_CAMERA", "HEAD_DOWN_EYE"}


@pytest.mark.parametrize("guest_x", [.015, .90])
def test_missing_landmarks_on_actor_cannot_substitute_a_peripheral_guests_blur(guest_x):
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings

    guest = dict(face(x=guest_x), face_region=[guest_x,.50,.075,.09], face_width_px=170,
                 normalized_face_blur=.009)
    actor = dict(face(1), validity="UNKNOWN", face_region=[.42,.38,.12,.14],
                 face_width_px=65, normalized_face_blur=None)
    record = row("interaction", [guest, actor])
    record.quality_evidence["variant_observation"] = {"people":[
        {"face_index":None,"head":[.48,.46],"region":[.30,.42,.40,.54],"center":[.39,.56]}]}
    cfg = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("automatic"))
    analyze_scene_subjects([record], cfg)
    evaluate(record, cfg)
    assert disposition(record) == "keep"
    assert record.quality_evidence["subject_context"]["face_ids"] == ["face-1"]
    assert record.quality_evidence["subject_context"]["body_ids"] == ["body-0"]
    assert "BLUR" not in record.decision.issues


def test_group_row_includes_the_end_member_and_tracks_coordinated_motion_separately():
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    straight, changed = [], []
    for i in range(5):
        flags = {"ear":.03,"blink":1.20} if i == 4 else {}
        f = dict(face(i, signature=i, **flags), face_region=[.08+i*.18,.30,.05,.08])
        straight.append(f)
        changed.append(dict(f, pitch=-30.0))
    upright = row("line", straight)
    gesture = row("gesture", changed, 1)
    cfg = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("automatic"))
    analyze_scene_subjects([upright, gesture], cfg)
    for record in (upright, gesture):
        evaluate(record, cfg)
    assert disposition(upright) == "reject"
    assert disposition(gesture) == "keep"
    assert upright.quality_evidence["policy_result"]["subject_regions"] == [
        {"code":"EYES_CLOSED", "face_id":"face-4", "box":straight[-1]["face_region"]}]


def test_legacy_v0_unmeasured_member_preserves_original_blur_suppression():
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    portrait = dict(face(), normalized_face_blur=.005)
    record = row("pair", [portrait])
    record.quality_evidence["variant_observation"] = {"people":[
        {"face_index":0,"region":[.1,.2,.3,.65]},
        {"face_index":None,"region":[.52,.3,.32,.55]}]}
    profile = factory_snapshot("automatic")
    profile["version"] = 0
    profile["params"]["subject_scope"] = "all"
    cfg = snapshot_settings(CullingSettings(workflow_version=3), profile)
    analyze_scene_subjects([record], cfg)
    evaluate(record, cfg)
    assert disposition(record) == "keep"
    assert not record.quality_evidence["policy_result"]["subject_regions"]


def test_smiling_eye_conflict_requires_an_independently_matched_open_view():
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    cfg = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("automatic"))
    def group(name, guest, t):
        primary = face(x=.33, signature=101)
        return row(name, [primary, dict(guest, face_id="guest", smile=.91, squint=.83, eye_rule=2)], t)
    candidate = group("contracted", face(x=.57, ear=.055, blink=1.9, signature=52), 102)
    open_frame = group("clear", face(x=.58, ear=.25, blink=-1.5, signature=52), 103)
    other = group("different", face(x=.58, ear=.25, blink=-1.5, signature=85), 101)
    analyze_scene_subjects([candidate, other], cfg)
    evaluate(candidate, cfg)
    assert disposition(candidate) == "keep"
    analyze_scene_subjects([candidate, other, open_frame], cfg)
    evaluate(candidate, cfg)
    assert candidate.face_evidence["face_observations"][1]["eye_status"] == "UNKNOWN"
    assert disposition(candidate) == "review"
    assert candidate.quality_evidence["subject_context"]["eye_alternative"]["asset_id"] == "clear"
    cfg.decision_policy["rules"]["SIMILAR_REVIEW"]["action"] = "keep"
    evaluate(candidate, cfg)
    assert disposition(candidate) == "keep"


def test_excluded_guests_body_does_not_mask_a_measured_defect_on_the_remaining_subject():
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    cfg = factory_snapshot("automatic")
    cfg["params"]["subject_scope"] = "all"
    settings = snapshot_settings(CullingSettings(workflow_version=3), cfg)
    r = row("one-participant", [dict(face(), normalized_face_blur=.001), face(1, x=.73)])
    r.quality_evidence.update(subject_policy={"roles":{"face-1":"BACKGROUND"}},
        variant_observation={"people":[{"face_index":0, "region":[.12,.22,.32,.64]},
                                       {"face_index":1, "region":[.66,.22,.32,.64]}]})
    analyze_scene_subjects([r], settings)
    evaluate(r, settings)
    assert r.quality_evidence["subject_context"]["body_ids"] == ["body-0"]
    assert disposition(r) == "reject"


@pytest.mark.parametrize("pitches,blink_index,expected", [
    ([-34, -8, -32, -28, -29], 2, "keep"),   # Peak gesture, no upright reference in the folder.
    ([-34, -3, -32, -28, -29], 1, "reject"), # This person's head remained upright.
    ([2, -4, -31, 1, 2], 2, "reject"),      # One inclined head is not collective motion.
])
def test_isolated_row_pose_only_protects_participants_in_the_collective_gesture(pitches, blink_index, expected):
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    members = []
    for i, pitch in enumerate(pitches):
        blink = {"ear":.04,"blink":1.2} if i == blink_index else {}
        members.append(dict(face(i, signature=i, **blink), face_region=[.04+i*.2,.34,.05,.08],
                            eye_gaze="UNKNOWN" if i != 0 else "CAMERA", pitch=pitch))
    r = row("isolated-row", members, 1234)
    cfg = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("automatic"))
    analyze_scene_subjects([r], cfg)
    evaluate(r, cfg)
    assert disposition(r) == expected
    if expected == "keep":
        assert r.quality_evidence["subject_context"]["pose_basis"] == "row_inclination"
        assert r.quality_evidence["policy_result"]["final_reason"] == "COORDINATED_POSE"
