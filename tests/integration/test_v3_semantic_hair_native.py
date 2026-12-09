"""Replay the licensed public portrait through both actual CPU models when installed."""
from hashlib import sha256
import os
from pathlib import Path
from shutil import copyfile

import numpy as np
from PIL import Image
import pytest

from otis_culling.core import CullingSettings, PhotoAsset
from otis_culling.engine import analyze_asset
from otis_culling.face import LocalFaceAnalyzer
from otis_culling.models.face_parsing import MODEL_SHA256, model_fingerprint
from otis_culling.models.scene_subjects import analyze_scene_subjects


def test_real_landmarks_and_parser_leave_clear_eyes_open_and_flag_one_covered_eye(tmp_path):
    fixture = os.environ.get("OTIS_V3_ASTRONAUT_FIXTURE")
    landmark = os.environ.get("OTIS_CULLING_FACE_LANDMARKER")
    if not fixture or not landmark or model_fingerprint() != MODEL_SHA256:
        pytest.skip("Set the public astronaut fixture path and both pinned local face models.")
    assert sha256(Path(fixture).read_bytes()).hexdigest() == "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5"
    assert sha256(Path(landmark).read_bytes()).hexdigest() == "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
    original, edited = tmp_path / "original.png", tmp_path / "fringe.png"
    copyfile(fixture, original)
    with Image.open(original) as im:
        frame = np.asarray(im.convert("RGB"))
    y, x = np.mgrid[:frame.shape[0], :frame.shape[1]]
    column = np.clip(1 - ((x-201) / 22)**2, 0, 1)
    end = 79 + 34*column
    sy = np.rint(58 + 21*np.clip((y-58)/(end-58),0,1)).astype(int)
    # Extend the original fringe only over the anatomical right eye.
    alpha = (np.clip((end-y)/2,0,1) * np.clip(column*8,0,1)
             * ((x >= 179) & (x <= 223) & (y > 58) & (y < end)))[...,None]
    Image.fromarray((frame*(1-alpha) + frame[sy,x]*alpha).astype(np.uint8)).save(edited)
    cfg = CullingSettings(workflow_version=3)
    analyzer = LocalFaceAnalyzer(Path(landmark), settings=cfg)
    try:
        records = [analyze_asset(PhotoAsset(p.stem, p, tmp_path, p.name),cfg,face_analyzer=analyzer)
                   for p in (original,edited)]
        analyze_scene_subjects(records,cfg)
    finally:
        analyzer.close()
    assert [r.eye_status for r in records] == ["OPEN","UNKNOWN"]
    a, b = [r.face_evidence["face_observations"][0] for r in records]
    assert a["semantic_regions"]["right_eye"]["hair_fraction"] <= .1
    assert b["semantic_regions"]["right_eye"]["hair_fraction"] >= .60
    assert b["semantic_regions"]["left_eye"]["hair_fraction"] <= .1
    assert b["eye_gaze"] == "UNKNOWN"
    assert b["visibility"]["right_eye"] == "UNCERTAIN" and b["visibility"]["left_eye"] == "CLEAR"
    assert records[1].decision.is_kept and "EYE_UNCERTAIN" in records[1].decision.issues
