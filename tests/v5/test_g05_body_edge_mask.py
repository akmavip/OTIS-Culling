import copy
from types import SimpleNamespace

import numpy as np
import pytest

from otis_culling.models import face_parsing
from otis_culling.models.edge_evidence import confirmed_intruder
from otis_culling.models.scene_subjects import analyze_scene_subjects
from test_g02_edge_evidence import body, edges, record, settings


def labels():
    frame = np.zeros((256, 256), dtype=np.uint8)
    frame[115:195, 212:256] = 4
    frame[161:180, 212:230] = 2
    return frame


def candidate():
    return body([.83, .42, .152, .42], center=[.971, .53])


def test_body_cut_from_independent_connected_pixels(tmp_path):
    from otis_culling.models.body_edge_mask import match_body_edge_components

    r = record(tmp_path, [candidate()])
    pose = r.quality_evidence["variant_observation"]
    assert not confirmed_intruder(r, settings())
    mask = match_body_edge_components(labels(), pose["people"])
    assert mask["model_sha256"] == face_parsing.MODEL_SHA256
    assert mask["matches"] == [dict(body_index=1, seed_px=[248, 135],
                                  bbox_px=[212, 115, 44, 80], skin_pixels=342,
                                  clothes_pixels=3178, side="RIGHT", border_pixels=80,
                                  border_range_px=[115, 195])]
    pose["body_edge_mask"] = mask
    analyze_scene_subjects([r], settings())
    e = next(e for e in edges(r) if e["object_id"] == "body-1")
    assert e["status"] == "CONFIRMED" and e["region"] == "body"
    assert e["area"] == pytest.approx(.152 * .42)
    assert e["corroboration"]["intrusion"][0]["kind"] == "POSE_ASSOCIATED_EDGE_MASK"
    assert confirmed_intruder(r, settings())

    for configuration in (settings(subject_scope="all"), settings()):
        if configuration.decision_policy["params"]["subject_scope"] != "all":
            r.quality_evidence["merge_protected"] = True
        analyze_scene_subjects([r], configuration)
        assert not confirmed_intruder(r, configuration)


@pytest.mark.parametrize("defect", ["clothes_only", "disconnected", "body_misses_seed", "ambiguous", "does_not_touch"])
def test_mask_abstains_without_torso_association_and_border(defect):
    from otis_culling.models.body_edge_mask import match_body_edge_components

    frame, people = labels(), [candidate()]
    if defect == "clothes_only":
        frame[frame == 2] = 4
    elif defect == "disconnected":
        frame[:, 233] = 0
        people[0]["center"] = [.86, .53]
    elif defect == "body_misses_seed":
        frame[132:140, 246:252] = 0
    elif defect == "ambiguous":
        people += [body([.8, .4, .19, .48], center=[.96, .59])]
    else:
        frame[:, -1] = 0
    assert match_body_edge_components(frame, people)["matches"] == []


@pytest.mark.parametrize("defect", ["forged_model", "forged_counts", "moved_pose", "selected_overlap"])
def test_replay_revalidates_mask_against_current_body_and_subject(tmp_path, defect):
    from otis_culling.models.body_edge_mask import match_body_edge_components

    r = record(tmp_path, [candidate()])
    pose = r.quality_evidence["variant_observation"]
    frame = labels()
    if defect == "selected_overlap":
        frame[150:154, 100:225] = 4
    mask = match_body_edge_components(frame, pose["people"])
    if defect == "forged_model":
        mask["model_sha256"] = "unknown"
    elif defect == "forged_counts":
        mask["matches"][0]["border_pixels"] = 81
    elif defect == "moved_pose":
        pose["people"][1]["center"] = [.85, .53]
    pose["body_edge_mask"] = mask
    analyze_scene_subjects([r], settings())
    assert not confirmed_intruder(r, settings())


def test_measure_variants_calls_one_parser_only_for_ambiguous_near_edge_bodies(tmp_path, monkeypatch):
    from otis_culling.models import variant_landmarks

    stats = []
    frame = np.zeros((256, 256, 3), np.uint8)
    r = record(tmp_path)
    near = candidate()
    far = body([.43, .22, .15, .32], center=[.5,.31])
    observation = {"status":"MEASURED", "people":[far]}
    analyzer = SimpleNamespace(measure=lambda *a: copy.deepcopy(observation))
    monkeypatch.setattr(variant_landmarks, "model_identity", lambda: "same")
    monkeypatch.setattr(variant_landmarks._worker, "identity", "same", raising=False)
    monkeypatch.setattr(variant_landmarks._worker, "analyzer", analyzer, raising=False)

    class Parser:
        def frame_labels(self, rgb):
            stats.append(rgb.shape)
            return labels()

    monkeypatch.setattr(face_parsing, "FaceParser", Parser)
    variant_landmarks.measure_variants(r, frame)
    assert stats == []
    observation["people"] = [near, far]
    variant_landmarks.measure_variants(r, frame)
    assert stats == [frame.shape]
    assert len(r.quality_evidence["variant_observation"]["body_edge_mask"]["matches"]) == 1


def test_production_parser_treats_provider_error_as_missing_evidence():
    class ProviderError(Exception):
        pass

    class FailedSession:
        def get_inputs(self):
            raise ProviderError("provider unavailable")

    parser = face_parsing.FaceParser.__new__(face_parsing.FaceParser)
    parser.status = "READY"
    parser.session = FailedSession()
    assert parser.frame_labels(np.zeros((32, 32, 3), np.uint8)) is None
    assert parser.status == "INFERENCE_ERROR" and parser.session is None



@pytest.mark.parametrize("failure", ["unrelated_border_rows", "single_skin_pixel"])
def test_mask_requires_contact_at_body_rows_and_biological_coverage(failure):
    from otis_culling.models.body_edge_mask import match_body_edge_components

    person = candidate()
    if failure == "unrelated_border_rows":
        frame = np.zeros((256, 256), dtype=np.uint8)
        frame[0:136, 248:252] = 4
        frame[120:136, 248:252] = 2
        frame[0, 248:] = 4
    else:
        frame = labels()
        frame[frame == 2] = 4
        frame[160, 234] = 2
    assert match_body_edge_components(frame, [person])["matches"] == []



def test_parser_session_uses_the_bytes_it_verified(tmp_path, monkeypatch):
    from hashlib import sha256
    import onnxruntime

    approved = b"approved embedded ONNX"
    file = tmp_path / "parser.onnx"
    file.write_bytes(approved)
    monkeypatch.setattr(face_parsing, "MODEL_SIZE", len(approved))
    monkeypatch.setattr(face_parsing, "MODEL_SHA256", sha256(approved).hexdigest())
    sources = []

    def session(source, sess_options, **options):
        file.write_bytes(b"replaced after verification")
        sources.append(source)
        return object()

    monkeypatch.setattr(onnxruntime, "InferenceSession", session)
    parser = face_parsing.FaceParser(file)
    assert parser.status == "READY"
    assert sources == [approved]


def test_cancel_after_pose_skips_extra_parser_pass(tmp_path, monkeypatch):
    from otis_culling.models import variant_landmarks
    from otis_culling.sources.fingerprints import FingerprintCancelled

    analyzer = SimpleNamespace(measure=lambda *a: {"status":"MEASURED", "people":[candidate()]})
    monkeypatch.setattr(variant_landmarks, "model_identity", lambda: "same")
    monkeypatch.setattr(variant_landmarks._worker, "identity", "same", raising=False)
    monkeypatch.setattr(variant_landmarks._worker, "analyzer", analyzer, raising=False)
    monkeypatch.setattr(face_parsing, "FaceParser", lambda: pytest.fail("parser must not start"))
    with pytest.raises(FingerprintCancelled):
        variant_landmarks.measure_variants(record(tmp_path), np.zeros((32,32,3), np.uint8),
                                           should_cancel=lambda: True)
