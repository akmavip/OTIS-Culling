"""Synthetic checks for the versioned pair decision authority."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
from v3_records import face, photo, settings


def measured_photo(tmp_path, filename, identity="p1", *, timestamp=1800000000, **face_values):
    row = photo(tmp_path, filename, t=timestamp)
    row.source_fingerprints = {str(row.asset.path): {"sha256": ("a" if filename == "a.jpg" else "b") * 64}}
    row.face_count = 1
    selected = face(face_id="face-0", scene_person_id=identity, match_confidence="HIGH",
                    eye_status="OPEN")
    selected.update(face_values)
    row.face_evidence["face_observations"] = [selected]
    row.quality_evidence.update(subject_context={"face_ids":["face-0"],"body_ids":[]},
        variant_observation={"version":1,"status":"MEASURED","people":[
            {"face_index":0,"region":[.3,.2,.4,.65],
             "pose":{"11":[-.5,0],"12":[.5,0],"13":[-.6,.8],"14":[.6,.8],
                     "15":[-.5,1.1],"16":[.5,1.1]},
             "hands":{"right":{"shape":[[0,0],[0,1]],"region":[.53,.55,.09,.11]}}}]})
    return row


def pair_geometry(**updates):
    details = {region: {"status":"MEASURED","corr":.98,"tail":5.,"exposure_delta":1.}
               for region in ("face","body","right_hand")}
    details.update(updates)
    return {"status":"VERIFIED","regions":{"p1":details}}


def assess(left, right, geometry=None, style="balanced"):
    from otis_culling.culling.variant_policy import assess_meaningful_change
    return assess_meaningful_change(left, right, settings(moment_style=style), geometry=geometry)


def test_matched_small_change_needs_subject_pixels_and_geometry(tmp_path):
    a, b = measured_photo(tmp_path,"a.jpg"), measured_photo(tmp_path,"b.jpg",smile=.18)
    assert assess(a,b).verdict == "AMBIGUOUS"
    assert assess(a,b,{"status":"VERIFIED","regions":{}}).verdict == "AMBIGUOUS"
    assert assess(a,b,pair_geometry()).verdict == "REPLACEABLE"
    b.asset.timestamp_confidence = "FALLBACK"
    b.asset.captured_at = 0
    assert assess(a,b).verdict == "AMBIGUOUS"


def test_correlated_face_changes_need_independent_support(tmp_path):
    a = measured_photo(tmp_path,"a.jpg")
    b = measured_photo(tmp_path,"b.jpg",smile=.71,yaw=32,pitch=32)
    assert assess(a,b,pair_geometry()).verdict == "AMBIGUOUS"
    rgb = {"status":"MEASURED","corr":.74,"tail":39.,"exposure_delta":2.}
    assert assess(a,b,pair_geometry(face=rgb)).verdict == "DISTINCT"
    assert assess(a,b,pair_geometry(face=dict(rgb,exposure_delta=35))).verdict == "AMBIGUOUS"


@pytest.mark.parametrize("style,value,expected",[
    ("strict",.35,"AMBIGUOUS"),("balanced",.35,"REPLACEABLE"),("compact",.35,"REPLACEABLE"),
])
def test_preset_upper_thresholds_for_supported_near_changes(tmp_path,style,value,expected):
    a = measured_photo(tmp_path,"a.jpg",smile=0.)
    b = measured_photo(tmp_path,"b.jpg",smile=value)
    # For balanced, its approved upper boundary is .32, and compact is .40.
    if style == "balanced":
        b.face_evidence["face_observations"][0]["smile"] = .32
    assert assess(a,b,pair_geometry(),style).verdict == expected


@pytest.mark.parametrize("missing",["identity","joint","second_hand","subject_detail"])
def test_missing_evidence_cannot_be_promoted_by_time(tmp_path,missing):
    a,b = measured_photo(tmp_path,"a.jpg"), measured_photo(tmp_path,"b.jpg",timestamp=1800000001)
    geometry = pair_geometry()
    person = b.quality_evidence["variant_observation"]["people"][0]
    if missing == "identity":
        b.face_evidence["face_observations"][0]["scene_person_id"] = "different"
    elif missing == "joint":
        person["pose"].pop("15")
    elif missing == "second_hand":
        person["hands"].clear()
    else:
        geometry["regions"]["p1"].pop("face")
    assert assess(a,b,geometry).verdict == "AMBIGUOUS"


def test_exact_family_precedes_identity_and_time_only_with_complete_fingerprints(tmp_path):
    a,b = measured_photo(tmp_path,"a.jpg"), measured_photo(tmp_path,"b.jpg",identity="p2",timestamp=0)
    b.source_fingerprints[str(b.asset.path)]["sha256"]="a"*64
    assert assess(a,b).verdict == "EXACT"
    raw = tmp_path / "b.raw"
    raw.write_bytes(b"companion")
    b.asset.companions=(raw,)
    b.source_fingerprints[str(raw)]={"sha256":"c"*64}
    result=assess(a,b,pair_geometry())
    assert result.verdict == "AMBIGUOUS" and result.family_status == "SOURCE_CONFLICT"


def test_ordinary_eye_defect_does_not_preserve_an_extra_variant(tmp_path):
    a,b = measured_photo(tmp_path,"a.jpg"), measured_photo(tmp_path,"b.jpg")
    b.face_evidence["face_observations"][0].update(eye_status="CLOSED",left_ear=.04,right_ear=.05)
    b.decision.issues.add("EYES_CLOSED")
    assert assess(a,b,pair_geometry()).verdict == "REPLACEABLE"
    b.face_evidence["face_observations"][0]["posed_closed"] = True
    assert assess(a,b,pair_geometry()).verdict == "AMBIGUOUS"
    local = {"status":"MEASURED","corr":.78,"tail":36.,"exposure_delta":2.}
    assert assess(a,b,pair_geometry(face=local)).verdict == "DISTINCT"



def test_audit_records_which_measurement_could_not_support_pair(tmp_path):
    a,b = measured_photo(tmp_path,"a.jpg"), measured_photo(tmp_path,"b.jpg")
    b.quality_evidence["variant_observation"]["people"][0]["pose"].pop("16")
    measurement = {"status":"UNKNOWN","reason":"insufficient_visible_roi"}
    result = assess(a,b,pair_geometry(face=measurement))
    assert result.verdict == "AMBIGUOUS"
    gaps = {row["region"]:row for row in result.coverage_gaps}
    assert gaps["body"]["missing_joints"] == ["16"]
    assert gaps["face"]["image"] == "UNKNOWN"
    assert gaps["face"]["image_reason"] == "insufficient_visible_roi"


@pytest.mark.parametrize("squint", [.75, None])
def test_ordinary_eye_closure_does_not_create_an_unobserved_variant(tmp_path, squint):
    a, b = measured_photo(tmp_path, "a.jpg"), measured_photo(tmp_path, "b.jpg")
    eyes = b.face_evidence["face_observations"][0]
    eyes.update(eye_status="CLOSED", left_ear=.04, right_ear=.05, squint=squint)
    b.decision.issues.add("EYES_CLOSED")

    assert assess(a, b, pair_geometry()).verdict == "REPLACEABLE"
    changed_roi = {"status": "MEASURED", "corr": .75, "tail": 36., "exposure_delta": 2.}
    assert assess(a, b, pair_geometry(face=changed_roi)).verdict == "AMBIGUOUS"

    for independent_change in ({"smile": .75}, {"pitch": 28.}):
        original = {metric: eyes[metric] for metric in independent_change}
        eyes.update(independent_change)
        assert assess(a, b, pair_geometry(face=changed_roi)).verdict == "DISTINCT"
        eyes.update(original)
    eyes["posed_closed"] = True
    assert assess(a, b, pair_geometry(face=changed_roi)).verdict == "DISTINCT"


def test_observed_body_change_survives_an_unrelated_missing_joint(tmp_path):
    a, b = measured_photo(tmp_path, "a.jpg"), measured_photo(tmp_path, "b.jpg")
    pose = b.quality_evidence["variant_observation"]["people"][0]["pose"]
    pose.pop("16")
    pose["13"] = [-.6, 1.4]
    changed_roi = {"status": "MEASURED", "corr": .75, "tail": 36., "exposure_delta": 2.}

    evidence = assess(a, b, pair_geometry(body=changed_roi))
    assert evidence.verdict == "DISTINCT"
    gap = next(row for row in evidence.coverage_gaps if row["region"] == "body")
    assert gap["missing_joints"] == ["16"]
    assert assess(a, b, pair_geometry()).verdict == "AMBIGUOUS"

    pose["13"] = [-.6, .8]
    assert assess(a, b, pair_geometry()).verdict == "AMBIGUOUS"
