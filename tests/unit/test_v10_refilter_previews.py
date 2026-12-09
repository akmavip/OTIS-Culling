"""v11.13 targeted non-Qt witnesses: V10 replays from the run's saved previews on refilter
(plan 2026-12-08-otis-v11-13-refilter-v10-previews). Native identity injected."""
from copy import deepcopy
import sqlite3

import numpy as np
import pytest
from test_v10_lean_culling import rows4 as shared_rows4, settings4, V10Identity
from test_v9_shoot_r21 import png
from otis_culling.core import disposition
from otis_culling.storage.v10_preview_store import TABLE, V10PreviewStore, preview_key


def rows4(root, count):
    """Fixture rows with distinct source bytes (shared fixtures reuse one file digest)."""
    from otis_culling.workflows.reclassification_evidence import capture_source_fingerprints
    rows = shared_rows4(root, count)
    for i, r in enumerate(rows):
        r.asset.path.write_bytes(r.asset.path.read_bytes() + b"distinct-%d" % i)
        r.source_fingerprints = capture_source_fingerprints((r.asset.path, *r.asset.companions))
    assert len({preview_key(r) for r in rows}) == count
    return rows


class StoreIdentity(V10Identity):
    def __init__(self, db, *, cached_only=False, validated=None):
        super().__init__()
        self.connection = db
        self.cached_only = cached_only
        if validated is not None:
            self.validated_ids = set(validated)


def ids(*rows):
    return {r.asset.asset_id for r in rows}


def proofs(e, a, b):
    bg, subject, editorial = e.background_pair(a, b), e.subject_pair(a, b), e.editorial_pair(a, b)
    return ((bg.state, bg.reason, bg.route), (subject.state, subject.reason), (editorial.state, editorial.reason))


def fresh_then_store(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    a, b = rows4(tmp_path, 2)
    db = sqlite3.connect(":memory:")
    e = LeanPairEvidence((a, b), settings4(), StoreIdentity(db), budget=2)
    before = proofs(e, a, b)
    e.flush_previews()
    return a, b, db, before


def test_fresh_run_persists_used_previews(tmp_path):
    from otis_culling.culling.delivery_context import apply_delivery_contexts
    a, b, c = rows4(tmp_path, 3)
    c.quality_evidence["policy_result"].update(action="reject", winning="BLUR")
    c.decision.auto_keep = False
    db = sqlite3.connect(":memory:")
    apply_delivery_contexts([a, b, c], settings4(duo_cap=1), StoreIdentity(db))
    assert [disposition(r) for r in (a, b, c)] == ["reject", "keep", "reject"]
    stored = dict(db.execute(f"SELECT source_key, png FROM {TABLE}").fetchall())
    assert {preview_key(a), preview_key(b)} <= set(stored)
    assert stored[preview_key(a)] == a.thumbnail_png and stored[preview_key(b)] == b.thumbnail_png


def test_cached_refilter_replays_same_proofs(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    a, b, db, before = fresh_then_store(tmp_path)
    assert before[0][0] == "SAME_BACKGROUND" and before[2][0] == "ALTERNATIVE"
    e = LeanPairEvidence((a, b), settings4(), StoreIdentity(db, cached_only=True, validated=ids(a, b)), budget=2)
    assert proofs(e, a, b) == before


def test_cached_without_store_stays_fresh_required(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    a, b = rows4(tmp_path, 2)
    for db in (sqlite3.connect(":memory:"), None):
        e = LeanPairEvidence((a, b), settings4(), StoreIdentity(db, cached_only=True, validated=ids(a, b)), budget=2)
        assert e.background_pair(a, b).reason == "FRESH_REQUIRED"
        assert e.editorial_pair(a, b).state != "ALTERNATIVE"


def test_unvalidated_source_not_replayed(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    a, b, db, _ = fresh_then_store(tmp_path)
    for validated in (ids(a), None):
        e = LeanPairEvidence((a, b), settings4(), StoreIdentity(db, cached_only=True, validated=validated), budget=2)
        assert e.background_pair(a, b).reason == "FRESH_REQUIRED"


def test_replay_ignores_row_thumbnail(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    a, b, db, before = fresh_then_store(tmp_path)
    b.thumbnail_png = png(np.zeros((180, 256, 3), np.uint8))       # a gallery thumbnail on refilter
    e = LeanPairEvidence((a, b), settings4(), StoreIdentity(db, cached_only=True, validated=ids(a, b)), budget=2)
    assert proofs(e, a, b) == before


def test_cached_refilter_never_decodes_source(tmp_path, monkeypatch):
    from otis_culling.culling import lean_pair_v10
    from otis_culling.culling.delivery_context import apply_delivery_contexts
    rows = rows4(tmp_path, 2)
    original = deepcopy(rows)
    db = sqlite3.connect(":memory:")
    apply_delivery_contexts(rows, settings4(duo_cap=1), StoreIdentity(db))
    fresh = [disposition(r) for r in rows]

    def forbidden(*args, **kwargs):
        raise AssertionError("refilter must not read or decode sources")
    monkeypatch.setattr(lean_pair_v10, "source_matches_saved", forbidden)
    monkeypatch.setattr("otis_culling.analysis.load_rgb", forbidden)
    apply_delivery_contexts(original, settings4(duo_cap=1),
                            StoreIdentity(db, cached_only=True, validated=ids(*original)))
    assert [disposition(r) for r in original] == fresh == ["reject", "keep"]


def test_store_write_failure_does_not_fail_selection(tmp_path, monkeypatch):
    from otis_culling.culling import lean_selector_v10
    from otis_culling.culling.delivery_context import apply_delivery_contexts
    marks = []
    real = lean_selector_v10.timing.mark
    monkeypatch.setattr(lean_selector_v10.timing, "mark", lambda event, **v: (marks.append((event, v)), real(event, **v)))
    path = tmp_path / "run.db"
    sqlite3.connect(path).close()
    readonly = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    rows = rows4(tmp_path, 2)
    apply_delivery_contexts(rows, settings4(duo_cap=1), StoreIdentity(readonly))
    assert [disposition(r) for r in rows] == ["reject", "keep"]
    store = [v for e, v in marks if e == "V10_PREVIEW_STORE"]
    assert store and store[0]["mode"] == "write" and store[0]["errors"] == 1 and store[0]["stored"] == 0


def test_selector_v10_same_drops_fresh_vs_refilter(tmp_path):
    from otis_culling.culling.delivery_context import apply_delivery_contexts
    rows = rows4(tmp_path, 3)
    replay = deepcopy(rows)
    db = sqlite3.connect(":memory:")
    apply_delivery_contexts(rows, settings4(duo_cap=1), StoreIdentity(db))
    apply_delivery_contexts(replay, settings4(duo_cap=1), StoreIdentity(db, cached_only=True, validated=ids(*replay)))
    fresh = [(disposition(r), r.quality_evidence.get("delivery_v9", {}).get("replacement_asset_id")) for r in rows]
    again = [(disposition(r), r.quality_evidence.get("delivery_v9", {}).get("replacement_asset_id")) for r in replay]
    assert again == fresh and any(d == "reject" for d, _ in fresh)
    assert V10PreviewStore(db, create=False).get(preview_key(rows[0])) == rows[0].thumbnail_png
