from pathlib import Path
import sys

import pytest
from test_g04_relations import measured_photo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def test_reports_pair_membership_without_equating_keeper_counts(tmp_path):
    from tools.eval.variant_pairs import summarize_pairs

    photos = [measured_photo(tmp_path, name) for name in ("a.jpg","b.jpg","c.jpg")]
    for row in photos[:2]:
        row.quality_evidence["burst_v3"] = {"set_id":"dup","state":"CONFIRMED"}
    photos[0].decision.auto_keep = False
    result = summarize_pairs(photos, {("a.jpg","b.jpg"):"DIFFERENT",("a.jpg","c.jpg"):"SAME"})
    assert result["distinct_pairs_collapsed"] == 1
    assert result["same_pairs_with_one_keeper"] == 0
    assert result["pairs"][0]["same_set"] is True
    assert result["pairs"][0]["eligible_keepers"] == 1


def test_rejects_duplicate_assets_and_labels_outside_the_chosen_subset(tmp_path):
    from tools.eval.variant_pairs import summarize_pairs

    a = measured_photo(tmp_path,"a.jpg")
    with pytest.raises(ValueError,match="duplicate"):
        summarize_pairs([a,a],{})
    with pytest.raises(ValueError,match="outside"):
        summarize_pairs([a],{("a.jpg","elsewhere.jpg"):"DIFFERENT"})



def test_binds_flat_labels_to_unique_manifest_members():
    from tools.eval.variant_pairs import bind_label_paths

    expectations = {("A.JPG", "B.JPG"):"SAME"}
    assert bind_label_paths(expectations, {"1/A.JPG", "1/B.JPG"}) == {("1/A.JPG", "1/B.JPG"):"SAME"}
    with pytest.raises(ValueError, match="ambiguous"):
        bind_label_paths(expectations, {"1/A.JPG", "2/A.JPG", "1/B.JPG"})
