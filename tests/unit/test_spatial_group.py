from types import SimpleNamespace

import pytest

from otis_culling.models.spatial_group import spatial_group


def scene(xs, *, size=(1000, 500), linked=True):
    people = []
    faces = []
    for i, x in enumerate(xs):
        # Upright normalized body box plus independently linked face at the top.
        people.append(dict(region=[x, .2, .08, .58], shoulder_px=.06 * size[0],
                           face_index=i if linked else None))
        if linked:
            faces.append(dict(face_id=f"face-{i}", face_region=[x+.02,.22,.04,.10], validity="VALID"))
    return SimpleNamespace(asset=SimpleNamespace(width=size[0], height=size[1]),
                           face_evidence={"face_observations": faces},
                           quality_evidence={"variant_observation": dict(size=size, status="MEASURED", people=people)})


def measure(frame, **params):
    return spatial_group(frame, SimpleNamespace(decision_policy={"params": params}))


@pytest.mark.parametrize("xs", [[.8], [.1,.8], [.1,.2,.3]])
def test_small_or_contiguous_group_is_clear(xs):
    assert measure(scene(xs))["status"] == "CLEAR"


@pytest.mark.parametrize("size", [(1000,500), (2000,1000)])
@pytest.mark.parametrize("linked", [True,False])
def test_two_subjects_and_passerby_have_resolution_independent_distance(size, linked):
    result = measure(scene([.10,.22,.72], size=size, linked=linked))
    prefix = "face-" if linked else "body-"
    assert result["members"] == [prefix+"0", prefix+"1"]
    assert result["outsiders"] == [prefix+"2"]
    assert result["status"] == "CONFIRMED"
    assert result["distances"][prefix+"2"] == pytest.approx(7)
    assert result["unit"] == "bề ngang vai"
    assert result["boxes"][prefix+"2"] == [.72,.2,.08,.58]


def test_separation_threshold_and_minimum_bind_independently():
    frame = scene([.10,.22,.72])
    assert measure(frame, cluster_gap=7)["status"] == "CLEAR"
    assert measure(frame, cluster_gap=6.99)["status"] == "CONFIRMED"
    assert measure(frame, cluster_min=3)["status"] == "CLEAR"


def test_tied_clusters_need_manual_choice_and_distant_member_is_protected():
    frame = scene([.10,.21,.70,.81])
    assert measure(frame)["status"] == "UNCERTAIN"
    frame.quality_evidence["subject_policy"] = {"roles":{"face-2":"PINNED"}}
    assert measure(frame)["outsiders"] == ["face-0","face-1"]
    frame = scene([.10,.21,.80])
    for role in ("SUBJECT", "PINNED"):
        frame.quality_evidence["subject_policy"] = {"roles":{"face-2":role}}
        assert measure(frame)["outsiders"] == []
    frame.quality_evidence["subject_policy"] = {"roles":{"face-2":"BACKGROUND"}}
    assert measure(frame)["outsiders"] == ["face-2"]


@pytest.mark.parametrize("change", ["duplicate_link","unlinked_face","missing_box","same_box","incomplete"])
def test_ambiguous_observations_never_claim_an_outsider(change):
    frame = scene([.10,.22,.72])
    obs = frame.quality_evidence["variant_observation"]
    if change == "duplicate_link":
        obs["people"][1]["face_index"] = 0
    elif change == "unlinked_face":
        obs["people"][1]["face_index"] = None
    elif change == "missing_box":
        obs["people"][1]["region"] = None
    elif change == "same_box":
        obs["people"][1]["region"] = obs["people"][0]["region"]
    else:
        obs["status"] = "UNKNOWN"
    assert measure(frame)["status"] == "UNCERTAIN"


def test_one_frame_pipeline_recalculates_after_pinning_and_persists_geometry(tmp_path):
    from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.models.scene_subjects import analyze_scene_subjects, update_policy

    target = tmp_path / "portrait.jpg"
    observation = scene([.1,.22,.72], linked=False).quality_evidence
    record = PhotoAnalysis(PhotoAsset("p", target, tmp_path, target.name), PhotoDecision("p"),
                           quality_evidence=observation)
    cfg = CullingSettings(workflow_version=3)
    analyze_scene_subjects([record], cfg)
    assert "POSSIBLE_OUTSIDER" in record.decision.issues
    assert record.quality_evidence["outsider_group"]["outsiders"] == ["body-2"]
    update_policy([record], "p", {"body-2":"PINNED"}, {}, "GROUP", False)
    analyze_scene_subjects([record], cfg)
    assert "POSSIBLE_OUTSIDER" not in record.decision.issues
    assert record.quality_evidence["unlocated_faces"][2]["significance"] == "PINNED"


def test_upright_aspect_ratio_controls_vertical_distance():
    frame = scene([.1,.22,.22])
    obs = frame.quality_evidence["variant_observation"]
    for body in obs["people"]:
        body["region"][3] = .12
    obs["people"][2]["region"][1] = .8
    result = measure(frame)
    assert result["distances"]["face-2"] == pytest.approx(4)
    assert result["outsiders"] == ["face-2"]


def test_face_only_frame_uses_typical_face_width():
    frame = scene([.1,.2,.7])
    frame.quality_evidence.pop("variant_observation")
    boxes = [[.10,.2,.06,.12],[.2,.2,.06,.12],[.7,.2,.06,.12]]
    for face, box in zip(frame.face_evidence["face_observations"], boxes):
        face["face_region"] = box
    assert measure(frame)["unit"] == "bề ngang mặt"
    assert measure(frame)["outsiders"] == ["face-2"]
