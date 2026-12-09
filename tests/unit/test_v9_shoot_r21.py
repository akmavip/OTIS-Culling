"""R2.1 targeted real-selector witnesses; only native identity inference is stubbed."""
from base64 import b64encode
from io import BytesIO
import numpy as np
import pytest
from PIL import Image

from test_v9_shoot_r2 import row, opts, ids
from otis_culling.core import disposition
from otis_culling.domain.settings import SHOOT_DEFAULTS
from otis_culling.culling import shoot_evidence_v2 as module
from otis_culling.culling.shoot_context_v2 import build_shoot_contexts
from otis_culling.culling.shoot_selector_v2 import apply_shoot_selector, REASON


class Identity:
    cached_only = False

    def __init__(self):
        self.calls = []

    def collect(self, record, *, requested_face_ids):
        self.calls.append(record.asset.asset_id)
        basis = np.eye(128, dtype=np.float32)
        return {fid: basis[i] for i, fid in enumerate(requested_face_ids)}

    def cached_visual_pair(self, *args):
        return False


def png(rgb):
    stream = BytesIO()
    Image.fromarray(rgb).save(stream, format="PNG")
    return stream.getvalue()


def records(tmp_path, count=3):
    texture = np.random.default_rng(21).integers(0,256,(320,450,3),dtype=np.uint8)
    data = png(texture)
    rows = []
    for i in range(count):
        item = row(tmp_path,f"natural-{i}.jpg",i*10,focus=.30+i*.08)
        item.thumbnail_png = data
        item.phash = bytes(32)
        item.color_signature = [0.,0.,0.]
        item.quality_evidence["effective_scene_intent"] = "NATURAL"
        item.quality_evidence["subject_roles_v5"] = {
            "face-0": {"role":"PRIMARY","confidence":"HIGH","supporting_signals":["BODY_HEAD_LINK"]}}
        item.face_evidence["face_observations"][0]["face_region"] = [.10,.15,.08,.10]
        variant = item.quality_evidence["variant_observation"]
        variant.update(size=[450,320],frame=b64encode(bytes(4096)).decode("ascii"))
        variant["people"][0].update(region=[.08,.15,.14,.28],
                                    pose={str(j):[0.,0.] for j in (11,12,13,14,15,16,23,24)})
        rows.append(item)
    return rows, texture


def test_natural_real_adapter_and_export(tmp_path):
    from otis_culling.culling.delivery_context import reconcile_delivery
    from otis_culling.desktop.review_filters import ReviewFilterIndex, eligible_keep_ids, select_export_records, canonical
    rows,_ = records(tmp_path)
    a,b,c = rows
    # Independent nonrigid witness for each stationary row, not a copy of
    # liveness from a matching identity. Synthetic measurements, not album data.
    c.quality_evidence["variant_observation"]["people"][0]["pose"].update(
        {"13":[.30,0.],"14":[.30,0.]})
    c.quality_evidence["policy_result"].update(action="reject",winning="BLUR")
    c.decision.auto_keep = False
    identity = Identity()
    apply_shoot_selector(rows,opts(),identity)
    assert [disposition(r) for r in rows] == ["reject","keep","reject"]
    data = a.quality_evidence["delivery_v9"]
    assert data["reason"] == REASON and data["replacement_asset_id"] == b.asset.asset_id
    assert set(data["proof"]["witness_ids"]) == set(ids(rows))
    assert len(identity.calls) == len(set(identity.calls)) == 3
    assert canonical(REASON) == "COMPACT_SHOOT"
    index = ReviewFilterIndex()
    for r in rows:
        index.update(r)
    assert eligible_keep_ids(index,()) == {b.asset.asset_id}
    assert ids(select_export_records(rows,keep=True,expected_keep_ids={b.asset.asset_id})) == ids([b])
    with pytest.raises(ValueError):
        select_export_records(rows,keep=True,expected_keep_ids={a.asset.asset_id})
    b.decision.override = False
    reconcile_delivery(rows)
    assert disposition(a) == "keep"
    b.decision.override = None
    reconcile_delivery(rows)
    assert disposition(a) == "reject"
    c.quality_evidence["variant_observation"]["people"][0]["pose"]["13"] = [.31,0.]
    reconcile_delivery(rows)
    assert disposition(a) == "keep"
    # Known hand change, unknown crop and different intent cannot authorize
    # replacement even with a directly matched roster.
    roster = module.RosterEvidence("DIRECT","VERIFIED",(("face-0","face-0"),))
    geometry = module.background_geometry(a,b)
    assert geometry.state == "DIRECT"
    assert module._content_proof(a,b,roster,geometry,"LIVE") == "SAME_SETUP_ALTERNATIVE"
    assert module._content_proof(a,b,roster,module.BackgroundEvidence("DIRECT",False),"LIVE") == "UNKNOWN"
    a.quality_evidence["edge_regions"] = [{"status":"SUSPECT"}]
    assert module._content_proof(a,b,roster,geometry,"LIVE") == "UNKNOWN"
    a.quality_evidence.pop("edge_regions")
    pose = b.quality_evidence["variant_observation"]["people"][0]["pose"]
    elbow = pose.pop("13")
    assert module._content_proof(a,b,roster,geometry,"LIVE") == "UNKNOWN"
    pose["13"] = elbow
    a.quality_evidence["variant_observation"]["people"][0]["hands"] = {"left":{"shape":[0.,0.]}}
    b.quality_evidence["variant_observation"]["people"][0]["hands"] = {"left":{"shape":[1.,0.]}}
    assert module._content_proof(a,b,roster,geometry,"LIVE") != "SAME_SETUP_ALTERNATIVE"
    b.quality_evidence["effective_scene_intent"] = "REPORTAGE"
    assert module._content_proof(a,b,roster,geometry,"LIVE") == "PROTECTED_DISTINCT"
    # A liveness witness on the other side of an action boundary is not a
    # valid final replacement dependency for this context.
    sub = tmp_path/"outside"
    sub.mkdir()
    outside,_ = records(sub)
    outside[2].quality_evidence["variant_observation"]["people"][0]["pose"].update(
        {"13":[.30,0.],"14":[.30,0.],"15":[1.5,0.]})
    outside[2].quality_evidence["policy_result"].update(action="reject",winning="BLUR")
    outside[2].decision.auto_keep = False
    apply_shoot_selector(outside,opts(),Identity())
    assert [disposition(r) for r in outside] == ["keep","keep","reject"]


def test_partial_membership_and_cheap_budget(tmp_path,monkeypatch):
    rows,texture = records(tmp_path,8)
    a,b,*rest = rows
    identity = Identity()
    evidence = module.ShootEpisodeEvidence(rows,opts(),identity,ids(rows))
    p = evidence.pair(a,b)
    assert p.context == "DIRECT" and p.roster.state == "PARTIAL"
    assert p.roster.count_status == "UNKNOWN" and not p.cap_key and p.replacement == "NONE"
    assert evidence.pair(b,a) == p
    contexts = list(build_shoot_contexts([a,b],evidence,SHOOT_DEFAULTS))
    assert len(contexts) == 1 and not contexts[0].cap_key
    # Two direct identity competitors with equal counts can be different people.
    class DifferentIdentity(Identity):
        def collect(self, record, *, requested_face_ids):
            vectors=super().collect(record,requested_face_ids=requested_face_ids)
            if record is b:
                vectors["face-0"]=np.eye(128,dtype=np.float32)[1]
            return vectors
    different=module.ShootEpisodeEvidence(rows,opts(),DifferentIdentity(),ids(rows))
    assert different.pair(a,b).reason=="ROSTER_UNRESOLVED"
    # Real changed framing: regardless of whether masked overlap is sufficient,
    # missing original pixels cannot establish replacement coverage.
    b.thumbnail_png = png(np.roll(texture,24,axis=1))
    shifted = module.background_geometry(a,b)
    assert not shifted.full_coverage and not shifted.content_coverage
    b.thumbnail_png = a.thumbnail_png
    calls = []
    def unknown(x,y):
        calls.append(ids((x,y)))
        return module.BackgroundEvidence(reason="NO_GEOMETRY")
    monkeypatch.setattr(module,"background_geometry",unknown)
    identity = Identity()
    evidence = module.ShootEpisodeEvidence(rows,opts(),identity,ids(rows))
    rest[0].quality_evidence["effective_scene_intent"] = "REPORTAGE"
    assert evidence.pair(a,rest[0]).context == "UNKNOWN"
    rest[1].face_count += 1
    assert evidence.pair(a,rest[1]).context == "UNKNOWN"
    assert not calls and not identity.calls
    evidence.prepare()
    assert len(calls) <= 3
    for r in rest:
        evidence.pair(a,r)
        evidence.pair(b,r)
    assert len(calls) <= 6 and not identity.calls and not evidence.source_checks
    assert evidence.stats["orb_attempts"] == len(calls)
    assert not any(p.reason=="ORB_BUDGET" for p in evidence.cache.entries.values())
    identity.cached_only = True
    cached = module.ShootEpisodeEvidence(rows,opts(),identity,ids(rows))
    cached.prepare()
    assert cached.pair(a,b).reason == "CACHED_BACKGROUND_PROOF_UNAVAILABLE"
    assert not identity.calls
