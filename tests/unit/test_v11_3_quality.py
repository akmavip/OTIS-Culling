"""Scoped V11.3 RAW quality contracts using isolated images and candidate rows."""
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

import cv2
import numpy as np
from PIL import Image

from otis_culling.core import disposition
from test_v10_lean_culling import rows4, settings4
from v3_records import photo


def _png(frame):
    data = BytesIO()
    Image.fromarray(frame).save(data, format="PNG")
    return data.getvalue()


def test_severe_raw_motion_requires_corroborated_regions(tmp_path):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.media.motion_blur import confirm_severe_raw_motion, measure_severe_raw_motion
    from otis_culling.otis_profiles import enable_raw_quality_revision

    direction = np.tile(np.array([44, 44, 62, 116, 169, 190, 190, 161, 105, 59], dtype=np.uint8), 45)
    frame = np.broadcast_to(direction[:, None], (450, 330)).copy()
    global_focus = {"laplacian_variance": 14.4474, "gray_std": 55.5, "local_structure_std": 12.55}
    motion = {"ratio": 1.1312, "angle": 90, "laplacian": 11.189}
    evidence = measure_severe_raw_motion(_png(frame), global_focus, motion)
    assert evidence is not None and evidence["supporting_regions"] >= 4
    rng = np.random.default_rng(231)
    isotropic = cv2.GaussianBlur(rng.integers(0, 255, (450, 330), np.uint8), (0, 0), 4)
    assert measure_severe_raw_motion(_png(isotropic), global_focus, motion) is None
    assert measure_severe_raw_motion(_png(frame), dict(global_focus, laplacian_variance=84), motion) is None
    assert measure_severe_raw_motion(_png(frame), global_focus, dict(motion, angle=0)) is None
    source = cv2.cvtColor(cv2.resize(frame, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST),
                          cv2.COLOR_GRAY2RGB)
    assert confirm_severe_raw_motion(source, 90)["supporting_regions"] >= 4
    assert confirm_severe_raw_motion(source, 0) is None

    old = replace(settings4(), source_mode="RAW_ONLY")
    active = enable_raw_quality_revision(old)
    record = photo(tmp_path, "fixture.arw")
    record.asset.media_type = "RAW"
    record.eye_status = "NO_FACE"
    record.face_count = 0
    record.face_evidence = {"face_observations": []}
    record.quality_evidence.update(
        severe_raw_motion=confirm_severe_raw_motion(source, 90), variant_observation={"status": "MEASURED", "people": []},
    )
    evaluate(record, old)
    assert disposition(record) == "keep"
    evaluate(record, active)
    assert disposition(record) == "reject"
    assert record.quality_evidence["policy_result"]["winning"] == "MOTION_BLUR"
    record.decision.override = True
    assert disposition(record) == "keep"
    record.decision.override = None
    record.quality_evidence["variant_observation"]["people"] = [{"region": [0, 0, .5, .5]}]
    evaluate(record, active)
    assert disposition(record) == "keep"
    record.quality_evidence["variant_observation"]["people"] = []
    # v11.19 T4: revision 3 applies to every source mode; a revision 2 run stays RAW-only.
    assert active.decision_policy["raw_quality_version"] == 3
    evaluate(record, replace(active, source_mode="JPG_PLUS_RAW"))
    assert disposition(record) == "reject"
    v2 = replace(active, decision_policy=dict(active.decision_policy, raw_quality_version=2))
    evaluate(record, replace(v2, source_mode="JPG_PLUS_RAW"))
    assert disposition(record) == "keep"
    evaluate(record, v2)
    assert disposition(record) == "reject"
    record.asset.media_type = "JPG"                       # JPG primary: revision 3 only
    evaluate(record, replace(active, source_mode="JPG_PLUS_RAW"))
    assert disposition(record) == "reject"
    evaluate(record, replace(v2, source_mode="JPG_PLUS_RAW"))
    assert disposition(record) == "keep"


def test_direct_replacement_preserves_last_table_photo_and_legacy_dependencies(tmp_path):
    from otis_culling.culling.lean_pair_v10 import _table_surface_agrees
    from otis_culling.culling.lean_selector_v10 import _portrait_replacements, _improves_focus, _prioritize_nearby_groups
    from otis_culling.culling.lean_retrieval_v10 import canonical

    portrait_a, portrait_b, admitted_a, admitted_b, fallback, table = rows4(tmp_path, 6)
    fallback.quality_evidence.setdefault("burst_v3", {})["representative_fallback"] = {"version": 1}
    portrait_a.face_count = portrait_b.face_count = 1
    table.face_count = 5

    def pair(a, b):
        return canonical(a.asset.asset_id, b.asset.asset_id)

    original = (pair(admitted_a, admitted_b), pair(fallback, admitted_a))
    table_pair = pair(table, portrait_a)
    portrait_pair = pair(portrait_a, portrait_b)
    retrieval = SimpleNamespace(
        deep_pairs=original, pairs=(*original, table_pair, portrait_pair),
        local_pairs={table_pair, portrait_pair},
    )
    rows = (portrait_a, portrait_b, admitted_a, admitted_b, fallback, table)
    by_id = {row.asset.asset_id: row for row in rows}
    evidence = SimpleNamespace(subject_view=lambda row: SimpleNamespace(
        complete=True, static=False, intended_ids=("face-0",),
    ))
    replacements = _portrait_replacements(retrieval, by_id, evidence, lambda: False)
    assert replacements == {portrait_pair}
    assert table_pair not in replacements and original[1] not in replacements
    assert not _improves_focus({"focus": [.32, .25]})
    assert not _improves_focus({"focus": [.32, .32]})
    assert not _improves_focus({})
    assert _improves_focus({"focus": [.25, .32]})
    for i, row in enumerate(rows):
        row.asset.capture_clock = {"version": 1, "stream": "a"*64, "kind": "UTC", "seconds": 1800000000 + i}
    priority, added = _prioritize_nearby_groups(retrieval, by_id, evidence, lambda: False)
    assert added == {portrait_pair} and len(priority) == len(original)
    rng = np.random.default_rng(41)
    pixels = cv2.resize(rng.integers(0, 255, (100, 150, 3), np.uint8), (450, 300))
    mask = np.full(pixels.shape[:2], 255, np.uint8)
    src = SimpleNamespace(preview=pixels, mask=mask)
    transform = np.eye(2, 3, dtype=np.float32)
    assert _table_surface_agrees(src, src, transform)
    changed = pixels.copy()
    changed[150:270] = np.roll(changed[150:270], 80, axis=1)
    assert not _table_surface_agrees(src, SimpleNamespace(preview=changed, mask=mask), transform)
