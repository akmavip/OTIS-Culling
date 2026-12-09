from otis_culling.core import disposition, policy_disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.merge_review import merge_partners
from otis_culling.desktop.review_filters import tags
from v3_records import photo, settings


def test_merge_sources_go_to_review_as_a_pair(tmp_path):
    base, donor, other = (photo(tmp_path, n) for n in ("base.jpg", "donor.jpg", "x.jpg"))
    for r in (base, donor, other):
        r.quality_evidence["burst_v3"] = {"scene_id": "S-1", "state": "PROTECTED"}
        evaluate(r, settings())
    base.quality_evidence["merge_protected"] = donor.quality_evidence["merge_protected"] = True
    other.quality_evidence["merge_protected"] = True
    base.quality_evidence["merge_plan_v3"] = {
        "base": base.asset.asset_id,
        "assignments": [{"donor": donor.asset.asset_id, "target_face": "L", "donor_face": "R"}],
    }
    assert policy_disposition(base.status, base.decision, base.quality_evidence) == ("review", "MERGE_SOURCE")
    assert merge_partners([base, donor, other], base) == [donor]
    assert merge_partners([other, donor, base], donor) == [base]
    assert merge_partners([base, donor, other], other) == []
    base.decision.set_manual(True)
    assert disposition(base) == "keep" and "MERGE_SOURCE" in tags(base)


def test_unassigned_legacy_protection_never_changes_neighbor_decisions(tmp_path):
    left, right = (photo(tmp_path, name) for name in ("left.jpg", "right.jpg"))
    for row in (left, right):
        row.quality_evidence.update(merge_protected=True, burst_v3={"scene_id": "S"})
    assert merge_partners([left, right], left) == []


def test_v6_merge_entries_include_pending_and_stale_without_duplicates(tmp_path):
    from otis_culling.culling import merge_review as merge
    from otis_culling.desktop.merge_review import merge_review_entries
    from v3_records import face

    rows = [photo(tmp_path, f"{key}.jpg") for key in "abcdefgh"]
    for row in rows:
        row.face_evidence["face_observations"] = [face()]
    for left, right in zip(rows[::2], rows[1::2]):
        pair = [left.asset.asset_id, right.asset.asset_id]
        for row in (left, right):
            row.quality_evidence[merge.PAIR] = pair.copy()
    left, right = rows[4:6]
    left.quality_evidence[merge.PLAN] = {
        "base": left.asset.asset_id,
        "assignments": [merge.assignment(face(), right.asset.asset_id, face(), "MANUAL")],
    }
    rows[7].quality_evidence["source_requires_reanalysis"] = True

    entries = merge_review_entries(rows, "saved-run")
    by_ids = {entry["asset_ids"]: entry for entry in entries}
    groups = [tuple(row.asset.asset_id for row in rows[i:i + 2]) for i in range(0, 8, 2)]
    assert len(entries) == len(by_ids) == 4
    assert [by_ids[ids]["state"] for ids in groups] == [
        "SOURCE_SELECTED", "SOURCE_SELECTED", "REGIONS_SET", "SOURCE_RECHECK"]
    assert by_ids[groups[2]]["base_id"] == left.asset.asset_id
    assert by_ids[groups[0]]["base_id"] is None
    assert all(merge.PLAN not in row.quality_evidence for row in rows if row is not left)
    assert entries == merge_review_entries(list(reversed(rows)), "saved-run")
    assert {e["entry_key"] for e in entries}.isdisjoint(
        e["entry_key"] for e in merge_review_entries(rows, "another-run"))
