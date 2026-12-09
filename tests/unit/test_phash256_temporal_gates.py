"""CM09: source-length phash and time/scene/setting gates."""
from datetime import timedelta
import numpy as np

from otis_culling.analysis import compute_phash256
from otis_culling.culling.similarity import CandidateEvidence, similarity_gate, p_hash_limit


def test_source_phash_is_256_bits():
    rgb = np.tile(np.arange(64,dtype=np.uint8),(64,1))
    rgb = np.repeat(rgb[:,:,None],3,axis=2)
    assert len(compute_phash256(rgb)) == 32


def test_sensitivity_zero_disables_and_increases_monotonically():
    assert p_hash_limit(0) is None
    ordered = [p_hash_limit(v) for v in (25,50,75,100)]
    assert ordered == sorted(ordered)
    assert len(set(ordered)) == 4


def test_temporal_gate_rejects_unrelated_scene_and_long_gap():
    a = CandidateEvidence(phash=b"\x00"*32,timestamp_seconds=120.0,
                          color_signature=(40.,50.,60.,2.,3.,4.))
    b = CandidateEvidence(phash=b"\x00"*32,timestamp_seconds=140.0,
                          color_signature=a.color_signature)
    assert not similarity_gate(a,b,sensitivity=50)
    c = CandidateEvidence(phash=b"\x00"*32,timestamp_seconds=121.0,
                          color_signature=(230.,230.,230.,20.,20.,20.))
    assert not similarity_gate(a,c,sensitivity=50)
    d = CandidateEvidence(phash=b"\x00"*32,timestamp_seconds=121.0,
                          color_signature=a.color_signature)
    assert similarity_gate(a,d,sensitivity=50)
