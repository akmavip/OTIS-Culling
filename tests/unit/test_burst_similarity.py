from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.culling.groups import DuplicateService


def record(key, bits, time=100, confidence="EXIF", color=30):
    asset = PhotoAsset(key, Path(key), Path("."), key, captured_at=time, timestamp_confidence=confidence)
    return PhotoAnalysis(asset, PhotoDecision(key), phash=bits.to_bytes(32, "little"),
                         sharpness=5, color_signature=(color,) * 6)


def pairs(records, verify=None):
    return [g.member_ids for g in DuplicateService(verify).build_groups(records, CullingSettings())]


def test_burst_60_and_anchor_prevent_chaining():
    a = record("a", 0)
    b = record("b", (1 << 60)-1, 100.5)
    c = record("c", (1 << 120)-1, 101)
    assert pairs([a,b,c]) == pairs([c,b,a]) == [("a","b")]
    assert pairs([a, record("b", 0, 111)]) == []


def test_mtime_similarity_does_not_widen_gate_even_with_matching_file_times():
    a = record("a", 0, confidence="FALLBACK_MTIME")
    b = record("b", (1<<60)-1, confidence="FALLBACK_MTIME")
    assert pairs([a,b]) == []
    assert pairs([a,record("b", 7, 0, "UNKNOWN")]) == [("a","b")]
    assert pairs([a,record("b", 7, 0, "UNKNOWN", 64)]) == []


def test_only_ambiguous_candidates_request_optional_verification():
    visited = []
    def verify(a,b):
        visited.append((a.asset.asset_id,b.asset.asset_id))
        return True
    a, b = record("a", 0), record("b", (1<<76)-1, 101)
    assert pairs([a,b]) == []
    assert pairs([a,b], verify) == [("a","b")]
    assert len(visited) == 1
