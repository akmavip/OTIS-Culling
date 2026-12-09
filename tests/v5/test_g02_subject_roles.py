from types import SimpleNamespace
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
from v3_records import face, photo, settings
from otis_culling.models.scene_subjects import analyze_scene_subjects, assign_auto_roles
from otis_culling.models.variant_landmarks import VariantAnalyzer


def scene(tmp_path, faces, people=(), name="a.jpg"):
    r = photo(tmp_path, name)
    r.face_evidence["face_observations"] = faces
    r.quality_evidence["variant_observation"] = {"people": list(people), "status": "MEASURED"}
    return r


def roles(r):
    return r.quality_evidence["subject_roles_v5"]


def test_blurred_body_link_wins_over_sharp_print_candidate(tmp_path):
    r = scene(tmp_path, [
        face(face_id="bride", face_region=[.40,.25,.12,.16], normalized_face_blur=.002),
        face(face_id="poster", face_region=[.78,.03,.18,.23], normalized_face_blur=.7)
    ], [{"face_index":0, "region":[.32,.22,.33,.70]}])
    analyze_scene_subjects([r], settings())
    assert roles(r)["bride"]["role"] == "PRIMARY"
    assert roles(r)["poster"]["role"] != "PICTURED"
    assert r.quality_evidence["subject_context"]["face_ids"] == ["bride"]
    assert "BLUR" in r.decision.issues


def test_row_and_unknown_landmarks_preserve_participants(tmp_path):
    faces = [face(face_id=str(i), face_region=[.05+i*.18,.25,.08,.14],
                  normalized_face_blur=.002 if i==2 else .2,
                  validity="UNKNOWN" if i==2 else "VALID") for i in range(5)]
    r = scene(tmp_path, faces)
    analyze_scene_subjects([r], settings())
    assert set(r.quality_evidence["subject_context"]["face_ids"]) == set(str(i) for i in range(5))
    assert roles(r)["2"]["role"] in {"PRIMARY","SECONDARY"}


def test_stationary_face_is_not_picture_or_background(tmp_path):
    r = scene(tmp_path, [face(attendance=[4,4], track_center_spread=.001)])
    assign_auto_roles(r)
    assert roles(r)["face-0"]["role"] == "PRIMARY"
    assert r.face_evidence["face_observations"][0]["significance"] == "SUBJECT"


def test_small_or_blurred_face_without_independent_context_is_not_demoted(tmp_path):
    r = scene(tmp_path, [face(face_id="a"), face(face_id="b", face_region=[.53,.22,.045,.065],
            normalized_face_blur=.001)])
    assign_auto_roles(r)
    assert roles(r)["b"]["role"] in {"PRIMARY","SECONDARY","UNKNOWN"}


def test_manual_face_and_body_roles_win(tmp_path):
    r = scene(tmp_path, [face(face_id="a"), face(face_id="b", face_region=[.7,.3,.12,.14])],
              [{"face_index":1,"region":[.6,.28,.35,.6]}])
    r.quality_evidence["subject_policy"] = {"roles":{"a":"BACKGROUND","body-0":"PINNED"}}
    analyze_scene_subjects([r], settings())
    assert roles(r)["a"]["role"] == "BACKGROUND"
    assert roles(r)["body-0"]["role"] == "PRIMARY"
    assert roles(r)["b"]["role"] == "PRIMARY"
    assert r.quality_evidence["subject_context"]["face_ids"] == ["b"]


def test_peripheral_attendance_and_distance_are_independent_background_evidence(tmp_path):
    r = scene(tmp_path, [face(face_id="a"), face(face_id="b", face_region=[.92,.2,.045,.06], attendance=[1,4])])
    assign_auto_roles(r)
    assert roles(r)["b"]["role"] == "BACKGROUND"
    assert len(roles(r)["b"]["supporting_signals"]) >= 2


def test_pose_absence_is_unknown_and_detection_only_head_can_link():
    pts = {0:(.52,.30),7:(.47,.29),8:(.57,.29),11:(.40,.45),12:(.62,.45)}
    def landmarks(points):
        return [SimpleNamespace(x=points.get(i,(.5,.9))[0], y=points.get(i,(.5,.9))[1],
                visibility=.9 if i in points else 0.,presence=.9 if i in points else 0.) for i in range(33)]
    analyzer = VariantAnalyzer.__new__(VariantAnalyzer)
    absent = analyzer._person(landmarks({11:pts[11],12:pts[12]}),1600,1067,[])
    assert absent["orientation"] == "UNKNOWN"
    present = analyzer._person(landmarks(pts),1600,1067,[{"face_region":[.48,.25,.08,.08],"validity":"UNKNOWN"}])
    assert present["face_index"] == 0


def test_workflow2_unchanged(tmp_path):
    from otis_culling.core import CullingSettings
    r = scene(tmp_path, [face()])
    analyze_scene_subjects([r], CullingSettings(workflow_version=2))
    assert "subject_roles_v5" not in r.quality_evidence


def test_global_landmark_fallback_finds_second_person_and_deduplicates(monkeypatch):
    from otis_culling.face import LocalFaceAnalyzer
    import mediapipe as mp
    class Locator:
        def locate(self, rgb):
            return [[.20,.20,.20,.20]]
    def lm(x,y,w,h):
        return [SimpleNamespace(x=x,y=y), SimpleNamespace(x=x+w,y=y+h)]
    class Detector:
        calls=0
        def detect(self, image):
            self.calls += 1
            if self.calls == 1:
                # A crop-local box near the center of a YuNet crop.
                faces=[lm(.28,.28,.44,.44)]
            else:
                faces=[lm(.20,.20,.20,.20),lm(.65,.20,.15,.18)]
            return SimpleNamespace(face_landmarks=faces,face_blendshapes=[],facial_transformation_matrixes=[])
    analyzer=LocalFaceAnalyzer.__new__(LocalFaceAnalyzer)
    analyzer._locator=Locator()
    analyzer._detector=Detector()
    hits, missing=analyzer._face_hits(np.zeros((1000,1000,3), dtype=np.uint8))
    assert len(hits)==2 and not missing
    assert analyzer._detector.calls==2


def test_explicit_picture_exclusion_and_no_face_object_quality(tmp_path):
    from otis_culling.models.face_observations import selected_subjects
    faces=[face(face_id="real"),face(face_id="print",significance="PICTURED"),
           face(face_id="manual-background",significance="BACKGROUND")]
    assert [f["face_id"] for f in selected_subjects(faces,"all")]==["real"]
    r=scene(tmp_path,[])
    r.decision.issues.add("MOTION_BLUR")
    analyze_scene_subjects([r],settings())
    assert "MOTION_BLUR" in r.decision.issues


def test_role_evidence_independent_of_blur(tmp_path):
    r=scene(tmp_path,[face(face_id="a"),face(face_id="b",face_region=[.57,.20,.10,.14])])
    assign_auto_roles(r)
    before=roles(r).copy()
    for f in r.face_evidence["face_observations"]:
        f["normalized_face_blur"]=.0001
    assign_auto_roles(r)
    assert before==roles(r)
