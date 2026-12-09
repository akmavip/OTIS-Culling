from pathlib import Path
import cv2
import numpy as np
from PIL import Image

from otis_culling.core import CullingSettings, PhotoDecision, keep_quota
from otis_culling.analysis import (
    compute_phash256, hamming_distance256, scan_folder, global_sharpness
)


def test_defaults_match_original_ui_config():
    s = CullingSettings()
    assert (s.keep_policy, s.keep_percent, s.keep_count) == ("PERCENT", 30, 3)
    assert (s.blur_sensitivity, s.eye_sensitivity, s.duplicate_sensitivity) == (67, 67, 50)


def test_percent_quota_source_behavior():
    s = CullingSettings()
    assert keep_quota(7, s) == 3
    assert keep_quota(2, s) == 1
    assert keep_quota(1, s) == 1
    assert keep_quota(0, s) == 0
    s.keep_policy = "COUNT"
    assert keep_quota(2, s) == 2
    assert keep_quota(7, s) == 3


def test_black_phash256_has_32_zero_bytes():
    image = np.zeros((128, 128, 3), dtype=np.uint8)
    f = compute_phash256(image)
    assert isinstance(f, bytes) and len(f) == 32
    assert f == b"\0" * 32
    assert hamming_distance256(f, f) == 0


def test_similarity_hamming_bounds():
    black = bytes(32)
    white = bytes([255] * 32)
    assert hamming_distance256(black, white) == 256


def test_scan_folder_reads_without_modifying_photos(tmp_path):
    (tmp_path / "nested").mkdir()
    Image.new("RGB", (64, 32), (100, 10, 20)).save(tmp_path / "a.jpg")
    Image.new("RGB", (64, 32), (50, 200, 70)).save(tmp_path / "nested" / "b.jpg")
    (tmp_path / "notes.txt").write_text("leave unchanged")
    before = [(x, x.stat().st_size, x.stat().st_mtime_ns) for x in tmp_path.rglob("*") if x.is_file()]
    assets = scan_folder(tmp_path)
    assert len(assets) == 2
    assert sorted(a.path.name for a in assets) == ["a.jpg", "b.jpg"]
    assert all(len(a.asset_id) == 40 for a in assets)
    assert [a.asset_id for a in assets] == [a.asset_id for a in scan_folder(tmp_path)]
    after = [(x, x.stat().st_size, x.stat().st_mtime_ns) for x in tmp_path.rglob("*") if x.is_file()]
    assert before == after


def test_decision_keeps_all_issue_labels_after_manual_override():
    d = PhotoDecision(asset_id="123", issues={"DUPLICATE", "BLUR"}, auto_keep=False)
    assert d.is_kept is False
    d.override = True
    assert d.is_kept is True
    assert d.issues == {"DUPLICATE", "BLUR"}


def test_sharpness_has_order_on_synthetic_grid():
    image = np.zeros((256, 256, 3), dtype=np.uint8)
    image[::8] = 255
    blurry = cv2.GaussianBlur(image, (19, 19), 6)
    assert global_sharpness(image) > global_sharpness(blurry)
