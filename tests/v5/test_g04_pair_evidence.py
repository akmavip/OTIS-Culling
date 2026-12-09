from test_g04_relations import measured_photo, settings


def test_audit_cap_evicts_both_endpoints_and_never_decides_grouping(tmp_path):
    from otis_culling.culling.variant_policy import PairEvidence
    from otis_culling.culling.variant_pair import PairAudit

    audit = PairAudit()
    evidence = PairEvidence("AMBIGUOUS", "unknown", "MATCHABLE")
    for n in reversed(range(12)):
        audit.add("central", f"peer-{n:02}", evidence)
    assert set(audit.by_asset["central"]) == {f"peer-{n:02}" for n in range(8)}
    for n in range(12):
        peer = f"peer-{n:02}"
        assert ("central" in audit.by_asset.get(peer, {})) is (n < 8)
    assert audit.by_asset["central"]["peer-00"]["verdict"] == "AMBIGUOUS"


def test_versioned_pairs_use_complete_link_and_do_not_fall_back_to_burst(tmp_path, monkeypatch):
    from otis_culling.culling import scenes, variant_pair
    from otis_culling.culling.variant_policy import PairEvidence

    photos = [measured_photo(tmp_path, f"{k}.jpg", timestamp=1800000000 + i) for i,k in enumerate("abc")]
    for i, row in enumerate(photos):
        row.source_fingerprints[str(row.asset.path)]["sha256"] = f"{i:064x}"
        row.quality_evidence["burst_v3"] = dict(state="SCENE", original_auto_keep=True, scene_id="scene", display_name=row.asset.relative_path)
    opts = settings(moment_style="balanced")
    opts.decision_policy["variant_policy_version"] = 1
    assessed = []
    def measure(a,b,settings,*,budget,should_cancel=None):
        ids = frozenset((a.asset.asset_id,b.asset.asset_id))
        assessed.append(ids)
        verdict = "DISTINCT" if ids == {"a.jpg", "c.jpg"} else "REPLACEABLE"
        return PairEvidence(verdict,"fixture", "MATCHABLE")
    monkeypatch.setattr(variant_pair, "measure_variant_pair", measure)
    monkeypatch.setattr(scenes, "compare_variants", lambda *_: (_ for _ in ()).throw(
        AssertionError("versioned path must use a single policy")))
    [group] = scenes.refresh_scene_variants(photos, opts)
    assert set(group.member_ids) == {"a.jpg", "b.jpg"}
    assert photos[2].quality_evidence["burst_v3"]["set_id"] is None
    assert frozenset(("a.jpg","c.jpg")) in assessed
    maps = {r.asset.asset_id:r.quality_evidence["burst_v3"]["pair_evidence"] for r in photos}
    assert maps["a.jpg"]["c.jpg"]["verdict"] == "DISTINCT"
    assert maps["a.jpg"]["c.jpg"] == maps["c.jpg"]["a.jpg"]
    assert maps["a.jpg"]["c.jpg"]["frame_order"] == ["c.jpg", "a.jpg"]
    assert maps["a.jpg"]["b.jpg"]["verdict"] == "REPLACEABLE"


def test_policy_marker_is_explicit_and_off_preserves_legacy():
    from otis_culling.culling.variant_pair import variant_policy_enabled

    options = settings(moment_style="balanced")
    assert not variant_policy_enabled(options)
    options.decision_policy["variant_policy_version"] = 1
    assert variant_policy_enabled(options)
    options.decision_policy["params"]["moment_style"] = "off"
    assert not variant_policy_enabled(options)



def test_versioned_measurement_uses_real_source_pixels_and_fresh_family(tmp_path):
    import numpy as np
    from PIL import Image
    from otis_culling.culling.variant_pair import GeometryBudget, measure_variant_pair
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    a, b = measured_photo(tmp_path, "a.jpg"), measured_photo(tmp_path, "b.jpg", timestamp=1800000003)
    original = np.random.default_rng(41).integers(10, 245, size=(340, 440, 3), dtype=np.uint8)
    for row,pixels in ((a,original),(b,original+2)):
        Image.fromarray(pixels).save(row.asset.path, quality=97)
        row.source_fingerprints = capture_source_fingerprints((row.asset.path,))
    opts = settings(moment_style="balanced", burst_gap_s=3.0)
    result = measure_variant_pair(a,b,opts,budget=GeometryBudget())
    assert result.verdict == "REPLACEABLE"
    assert result.candidate_basis == "burst_verified_geometry" and result.subject_match == "VERIFIED"
    b.asset.captured_at += .01
    assert measure_variant_pair(a,b,opts,budget=GeometryBudget()).candidate_basis == "verified_image_geometry"
    original_bytes = b.asset.path.read_bytes()
    b.asset.path.write_bytes(bytes([0]) + original_bytes[1:])
    stale = measure_variant_pair(a,b,opts,budget=GeometryBudget())
    assert stale.verdict == "AMBIGUOUS"



def test_versioned_factory_and_user_profile_keep_the_selected_contract(tmp_path):
    import sqlite3
    from otis_culling.otis_profiles import ProfileStore, factory_snapshot

    old = factory_snapshot("automatic")
    current = factory_snapshot("automatic", variant_policy_version=1)
    assert old.get("variant_policy_version", 0) == 0
    assert old["params"]["burst_gap_s"] == 2.0
    assert current["variant_policy_version"] == 1 and current["params"]["burst_gap_s"] == 3.0
    with sqlite3.connect(tmp_path / "profile.db") as db:
        store = ProfileStore(db, None)
        old_id = store.save(old, "legacy", copy=True)
        current_id = store.save(current, "new preset", copy=True)
        assert store.snapshot(old_id, "automatic").get("variant_policy_version", 0) == 0
        assert store.snapshot(current_id, "cautious")["variant_policy_version"] == 1
        assert store.snapshot(current_id, "cautious")["params"]["burst_gap_s"] == 3.0
