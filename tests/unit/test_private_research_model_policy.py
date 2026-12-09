"""CM08 private local research pinned model: never masquerades as licensed release."""
from pathlib import Path

from otis_culling.models.private_research import (
    GOOGLE_FACE_MODEL_SHA256, validate_private_face_research
)


def test_mismatched_hash_or_missing_opt_in_is_rejected(tmp_path):
    candidate=tmp_path/"face_landmarker.task"
    candidate.write_bytes(b"unknown third party binary")
    gate=tmp_path/"PRIVATE_RESEARCH_OPT_IN.txt"
    assert not validate_private_face_research(candidate,gate).allowed
    gate.write_text("LOCAL_EVALUATION_ONLY",encoding="ascii")
    result=validate_private_face_research(candidate,gate)
    assert not result.allowed
    assert result.diagnostic=="RESEARCH_MODEL_HASH_MISMATCH"
    assert GOOGLE_FACE_MODEL_SHA256==("64184e229b263107bc2b804c6625db"
                                       "1341ff2bb731874b0bcc2fe6544e0bc9ff")


def test_opt_in_does_not_grant_auto_reject_or_redistribution(tmp_path):
    result=validate_private_face_research(
        tmp_path/"missing.task",tmp_path/"PRIVATE_RESEARCH_OPT_IN.txt"
    )
    assert result.auto_reject_allowed is False
    assert result.redistribution_allowed is False
