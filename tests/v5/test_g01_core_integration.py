"""The production grouping entry point consumes raw evidence and preserves exceptions."""
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
from v3_records import face, photo, settings

from otis_culling.core import disposition
from otis_culling.culling import variant_pair
from otis_culling.culling.groups import DuplicateService
from otis_culling.culling.variant_policy import PairEvidence
from otis_culling.domain.evidence_v5 import validate_observation
from otis_culling.media.subject_quality import measure_subject_quality
from otis_culling.sources.fingerprints import capture_source_fingerprints


def test_scene_to_quota_preserves_confirmed_defects_and_protected_sources(tmp_path, monkeypatch):
    rng = np.random.default_rng(19)
    signature = rng.integers(10, 245, 108).tolist()
    rgb = rng.integers(20, 235, size=(160, 200, 3), dtype=np.uint8)
    config = settings("standard")
    config.decision_policy["variant_policy_version"] = 1
    rows = {}
    for index, name in enumerate(("edge", "clean", "blur", "manual", "merge",
                                  "weak-1", "weak-2", "ordinary-1", "ordinary-2", "ordinary-3")):
        created_at = 1_800_000_000 + (index if index < 5 else index * 30)
        row = photo(tmp_path, f"{name}.jpg", t=created_at)
        row.asset.path.write_bytes(name.encode())
        row.source_fingerprints = capture_source_fingerprints((row.asset.path,))
        row.phash = bytes(32) if index < 5 else rng.bytes(32)
        row.color_signature = (40., 70., 100., 25., 25., 25.)
        row.sharpness = 100.
        main = face(face_signature=signature, visibility_measured={
            "left_eye": "CLEAR", "right_eye": "CLEAR", "nose": "CLEAR", "mouth": "CLEAR",
        })
        if name == "blur":
            main["normalized_face_blur"] = .005
        if name.startswith("weak"):
            main.update(left_ear=None, right_ear=None)
        people = [{"region": [.32, .18, .35, .8], "face_index": 0}]
        if name in {"edge", "manual"}:
            people.append({
                "region": [.9, .32, .1, .62], "face_index": None,
                "edge_landmarks": [{"index": 14, "point": [1.02, .55], "visibility": .9, "presence": .9}],
            })
        if name.startswith("weak"):
            people.append({"region": [.9, .32, .1, .62], "face_index": None, "edge_landmarks": []})
        row.face_count = 1
        row.face_evidence.update(eye_status="OPEN", face_observations=[main])
        row.quality_evidence["variant_observation"] = {"status": "MEASURED", "people": people}
        row.quality_evidence["raw_evidence_v5"] = validate_observation(row)
        measure_subject_quality(row, rgb)
        rows[name] = row

    rows["manual"].decision.set_manual(True)
    rows["merge"].decision.set_manual(True)
    for name in ("manual", "merge"):
        rows[name].quality_evidence["merge_manual_pair_v1"] = ["manual.jpg", "merge.jpg"]
        rows[name].quality_evidence["merge_protected"] = True

    observed = set()

    def measure(a, b, settings, *, budget, should_cancel=None):
        # Inject only the established pair verdict. Scene discovery, subject
        # tracks, role/edge re-evaluation, complete-link, rank and quota are real.
        pair = frozenset((a.asset.asset_id, b.asset.asset_id))
        observed.add(pair)
        result = "DISTINCT" if pair == {"edge.jpg", "blur.jpg"} else "REPLACEABLE"
        return PairEvidence(result, "synthetic pair measurement", "MATCHABLE")

    monkeypatch.setattr(variant_pair, "measure_variant_pair", measure)
    [group] = DuplicateService().apply_groups(list(rows.values()), config)
    assert set(group.member_ids) == {"edge.jpg", "clean.jpg"}
    assert group.machine_selected_ids == ("clean.jpg",)
    assert frozenset(("edge.jpg", "blur.jpg")) in observed
    assert rows["blur"].quality_evidence["burst_v3"]["set_id"] is None

    edge = rows["edge"]
    assert edge.quality_evidence["edge_regions"][0]["status"] == "CONFIRMED"
    assert edge.quality_evidence["policy_result"]["final_reason"] == "EDGE_INTRUDER"
    assert disposition(edge) == "reject"
    blurred = rows["blur"]
    assert blurred.quality_evidence["subject_roles_v5"]["face-0"]["role"] == "PRIMARY"
    assert blurred.quality_evidence["policy_result"]["subject_regions"] == [
        {"code": "BLUR", "face_id": "face-0", "box": [.40, .20, .10, .14]},
    ]
    assert blurred.quality_evidence["policy_result"]["final_reason"] == "BLUR"
    assert disposition(blurred) == "reject"
    assert all(disposition(rows[name]) == "keep" for name in ("clean", "manual", "merge"))
    report = edge.quality_evidence["quota_report"]
    assert report["limit"] == report["review_count"] == 1 and not report["conflict"]
    assert {rows[name].quality_evidence["review_quota"]["band"] for name in ("weak-1", "weak-2")} == {
        "REVIEW", "CAPPED",
    }
