"""Non-Qt logic tests for v11.7 streamed scene finalization (PD-05, G2-1..G2-3).

Compares scenes finalized incrementally by SceneStream + a final
apply_scenes with streamed_scenes against a plain whole-run apply_scenes
on identical fixtures, including out-of-order discovery and undated photos.
"""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.culling.scenes import KEY, SceneStream
from otis_culling.engine import PhotoAnalysis


def _frame(key, name, score, *, captured_at=100., phash=None, confidence="PROVIDED"):
    root = Path('/studio')
    path = root / name
    r = PhotoAnalysis(PhotoAsset(key, path, root, name, captured_at=captured_at,
                                 timestamp_confidence=confidence),
                      PhotoDecision(key), sharpness=score,
                      phash=bytes(32) if phash is None else phash,
                      color_signature=(10., 20., 30.), eye_status='OPEN', face_count=1)
    # Distinct source per record so families never join by digest by accident.
    r.source_fingerprints[str(path)] = {'sha256': sha256(key.encode()).hexdigest()}
    face = dict(face_id='f', face_region=[.42, .2, .12, .15], face_signature=[180, 45, 91, 201, 170, 20],
                validity='VALID', left_ear=.26, right_ear=.26, ear=.26, smile=.2, squint=.15,
                yaw=0., pitch=0., eye_gaze='CAMERA',
                visibility_measured={s: 'CLEAR' for s in ('left_eye', 'right_eye', 'nose', 'mouth')},
                head_direction='FRONT', face_width_px=140, normalized_face_blur=.3)
    r.face_evidence['face_observations'] = [face]
    hands = {s: {'shape': [[0., 0.]] * 20 + [[0., .7]]} for s in ('left', 'right')}
    person = {'face_index': 0, 'pose': {str(i): [.3, .4] for i in range(11, 17)}, 'hands': hands}
    r.quality_evidence['variant_observation'] = {'version': 1, 'status': 'MEASURED', 'people': [person],
                                                 'size': [600, 400], 'frame': b64encode(bytes(4096)).decode()}
    return r


def _settings():
    return CullingSettings(workflow_version=3)


def _service():
    return DuplicateService(verify_ambiguous=None, should_cancel=lambda: False)


def _stream(records):
    stream = SceneStream(_settings(), _service())
    by_id = {}
    for record in records:
        stream.add(record)
        by_id[record.asset.asset_id] = record
        stream.finalize_ready(by_id)
    return stream, by_id


def _assert_same_outcome(streamed_records, whole_records, groups_streamed, groups_whole):
    assert [g.member_ids for g in groups_streamed] == [g.member_ids for g in groups_whole]
    assert [(g.machine_selected_ids, g.ranked_member_ids) for g in groups_streamed] == [
        (g.machine_selected_ids, g.ranked_member_ids) for g in groups_whole]
    by_streamed = {r.asset.asset_id: r for r in streamed_records}
    by_whole = {r.asset.asset_id: r for r in whole_records}
    assert set(by_streamed) == set(by_whole)
    for asset_id in by_streamed:
        left, right = by_streamed[asset_id], by_whole[asset_id]
        assert left.decision.group_id == right.decision.group_id, asset_id
        assert left.decision.machine_rank == right.decision.machine_rank, asset_id
        assert left.decision.auto_keep == right.decision.auto_keep, asset_id
        assert left.decision.issues == right.decision.issues, asset_id
        assert left.decision.reason_codes == right.decision.reason_codes, asset_id
        assert left.quality_evidence.get(KEY) == right.quality_evidence.get(KEY), asset_id


def test_scene_closes_after_max_time_plus_10s():
    stream = SceneStream(_settings(), _service())
    records = {}
    a = _frame("a", "A.JPG", 20, captured_at=100.)
    b = _frame("b", "B.JPG", 80, captured_at=105.)
    for record in (a, b):
        stream.add(record)
        records[record.asset.asset_id] = record
    assert stream.finalize_ready(records) == []
    c = _frame("c", "C.JPG", 70, captured_at=200., phash=bytes([0xFF] * 32))
    stream.add(c)
    records["c"] = c
    closed = stream.finalize_ready(records)
    assert [ids for _, ids in closed] == [("a", "b")]
    assert a.decision.group_id == b.decision.group_id is not None
    # Whole-run apply_scenes ends a confirmed 2-photo scene in CONFIRMED
    # (refresh_scene_variants' SCENE is an intermediate state); streaming
    # must land in the same final state (equivalence is proven in full by
    # test_streamed_scenes_match_whole_run_apply_scenes).
    assert a.quality_evidence[KEY]["state"] == "CONFIRMED"
    assert KEY not in c.quality_evidence


def test_undated_photo_blocks_closure_and_is_held():
    stream = SceneStream(_settings(), _service())
    records = {}
    a = _frame("a", "A.JPG", 20, captured_at=100.)
    b = _frame("b", "B.JPG", 80, captured_at=105.)
    u = _frame("u", "U.JPG", 60, captured_at=0., confidence="NONE")
    c = _frame("c", "C.JPG", 70, captured_at=300., phash=bytes([0xFF] * 32))
    for record in (a, b, u, c):
        stream.add(record)
        records[record.asset.asset_id] = record
    assert stream.finalize_ready(records) == []
    assert stream.closed_snapshot() == {}
    assert KEY not in u.quality_evidence
    groups = DuplicateService().apply_groups([a, b, u, c], _settings())
    assert [g.member_ids for g in groups] == [("a", "b", "u")]
    assert {r.decision.group_id for r in (a, b, u)} == {a.decision.group_id}
    assert c.decision.group_id != a.decision.group_id


def _build_two_scenes():
    # Discovery order is deliberately not time order within each scene.
    return [
        _frame("b", "B.JPG", 80, captured_at=105.),
        _frame("a", "A.JPG", 20, captured_at=100.),
        _frame("s2b", "S2B.JPG", 70, captured_at=505., phash=bytes([0xFF] * 32)),
        _frame("s2a", "S2A.JPG", 60, captured_at=500., phash=bytes([0xFF] * 32)),
        # Undated, shares no phash band with any timed photo: held, joins nothing.
        _frame("v", "V.JPG", 50, captured_at=0., confidence="NONE", phash=bytes([0x11] * 32)),
        _frame("z", "Z.JPG", 40, captured_at=900., phash=bytes([0x77] * 32)),
    ]


def test_streamed_scenes_match_whole_run_apply_scenes():
    streamed_records = _build_two_scenes()
    stream, _ = _stream(streamed_records)
    snapshot = stream.closed_snapshot()
    assert {frozenset(ids) for ids in snapshot} == {frozenset({"a", "b"}), frozenset({"s2a", "s2b"})}
    groups_streamed = DuplicateService().apply_groups(streamed_records, _settings(),
                                                      streamed_scenes=snapshot)
    whole_records = _build_two_scenes()
    groups_whole = DuplicateService().apply_groups(whole_records, _settings())
    _assert_same_outcome(streamed_records, whole_records, groups_streamed, groups_whole)


def test_late_out_of_order_photo_reopens_closed_scene():
    stream = SceneStream(_settings(), _service())
    records = {}
    a = _frame("a", "A.JPG", 20, captured_at=100.)
    b = _frame("b", "B.JPG", 80, captured_at=105.)
    c = _frame("c", "C.JPG", 70, captured_at=300., phash=bytes([0xFF] * 32))
    for record in (a, b, c):
        stream.add(record)
        records[record.asset.asset_id] = record
        stream.finalize_ready(records)
    assert {frozenset(ids) for ids in stream.closed_snapshot()} == {frozenset({"a", "b"})}
    d = _frame("d", "D.JPG", 30, captured_at=101.)
    stream.add(d)
    records["d"] = d
    assert stream.closed_snapshot() == {}, "late join must dirty the closed scene"
    streamed_records = [a, b, c, d]
    groups_streamed = DuplicateService().apply_groups(
        streamed_records, _settings(), streamed_scenes=stream.closed_snapshot())
    whole_records = [
        _frame("a", "A.JPG", 20, captured_at=100.),
        _frame("b", "B.JPG", 80, captured_at=105.),
        _frame("c", "C.JPG", 70, captured_at=300., phash=bytes([0xFF] * 32)),
        _frame("d", "D.JPG", 30, captured_at=101.),
    ]
    groups_whole = DuplicateService().apply_groups(whole_records, _settings())
    _assert_same_outcome(streamed_records, whole_records, groups_streamed, groups_whole)


def test_discard_blocks_closure():
    stream = SceneStream(_settings(), _service())
    records = {}
    a = _frame("a", "A.JPG", 20, captured_at=100.)
    b = _frame("b", "B.JPG", 80, captured_at=105.)
    for record in (a, b):
        stream.add(record)
        records[record.asset.asset_id] = record
    stream.discard("b")
    c = _frame("c", "C.JPG", 70, captured_at=300., phash=bytes([0xFF] * 32))
    stream.add(c)
    records["c"] = c
    assert stream.finalize_ready(records) == []
    assert stream.closed_snapshot() == {}


def test_zoom_seen_initialized_and_dedupes(monkeypatch):
    """Regression: v11.7 G5 attempt-1 FAIL - SceneStream.__init__ never
    created _zoom_seen, so the first AMBIGUOUS zoom pair raised
    AttributeError at scenes.py:779 during the fresh 576 run (99/576).
    The G3 scene tests never drove the zoom branch (verify_ambiguous=None),
    so they could not catch it."""
    calls = []

    def fake_zoom(a, b, cancel):
        calls.append((a.asset.asset_id, b.asset.asset_id))
        return False

    monkeypatch.setattr("otis_culling.culling.v9_source.zoom_scene", fake_zoom)
    # Bare CullingSettings has no delivery recipe, so v9_source.enabled
    # is False; the real run enables zoom via delivery_selector_version 4
    # + shoot_options.enabled. Force the gate open: this test covers the
    # zoom branch itself, not the policy wiring.
    monkeypatch.setattr("otis_culling.culling.v9_source.enabled", lambda settings: True)
    service = DuplicateService(verify_ambiguous=lambda a, b: False,
                               should_cancel=lambda: False)
    stream = SceneStream(_settings(), service)
    assert stream._zoom_seen == set()
    a = _frame("a", "A.JPG", 20, captured_at=100.)
    # Same colors (dist 0 <= 55) but opposite phashes (hamming 256 > limit),
    # 3s apart: classify_pair -> AMBIGUOUS, so the zoom branch must run.
    b = _frame("b", "B.JPG", 80, captured_at=103., phash=bytes([0xFF] * 32))
    stream.add(a)
    stream.add(b)
    assert [tuple(sorted(c)) for c in calls] == [("a", "b")]
    assert stream._zoom_seen == {("a", "b")}
    # Zoom refused and hashes too far apart: no join either way.
    assert stream._find("a") != stream._find("b")
