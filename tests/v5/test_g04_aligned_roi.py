"""Task 1.7 aligned pixel corroboration, independent of any decision policy."""
from hashlib import file_digest
import os
from types import SimpleNamespace

import cv2
import numpy as np
from PIL import Image
import pytest


def picture(tmp_path, name, rgb):
    path = tmp_path / (name + ".png")
    Image.fromarray(rgb).save(path)
    with path.open("rb") as stream:
        sha256 = file_digest(stream, "sha256").hexdigest()
    return SimpleNamespace(asset=SimpleNamespace(path=path, media_type="JPG"),
                           source_fingerprints={str(path): {"sha256": sha256}})


def texture(width, height):
    rng = np.random.default_rng(1093)
    image = np.full((height, width, 3), 110, np.uint8)
    for _ in range(450):
        x, y = rng.integers((0, 0), (width, height))
        value = int(rng.integers(36, 204))
        cv2.circle(image, (int(x), int(y)), int(rng.integers(3, 13)), (value,) * 3, -1)
    return image


def normalized(box, shape):
    height, width = shape
    return [value / dimension for value, dimension in zip(box, (width, height, width, height))]


def geometry(matrix, left, right, *, left_shape=(180, 240), right_shape=(180, 240)):
    return {"status": "VERIFIED", "transform": np.asarray(matrix).tolist(),
            "preview_left_shape": left_shape, "preview_right_shape": right_shape,
            "roi_left": normalized(left, left_shape), "roi_right": normalized(right, right_shape)}


def test_translation_compares_only_corresponding_visible_subject_pixels(tmp_path):
    from otis_culling.culling.source_detail import compare_region_detail

    left = texture(240, 180)
    matrix = np.float32([[1, 0, 20], [0, 1, -10]])
    right = np.zeros_like(left)
    # Deliberately different surrounding pixels and ROI extents. A naive
    # independently resized crop compares different subject locations.
    right[30:100, 70:145] = left[40:110, 50:125] + 12
    a, b = picture(tmp_path, "a", left), picture(tmp_path, "b", right)
    proof = geometry(matrix, (40, 40, 85, 70), (70, 30, 75, 70))
    metrics = compare_region_detail(a, b, proof)
    assert metrics["status"] == "MEASURED"
    assert metrics["overlap_left"] == pytest.approx(75 / 85)
    assert metrics["overlap_right"] == pytest.approx(1)
    assert metrics["pixels_left"] == metrics["pixels_right"] == 75 * 70
    assert metrics["corr"] == pytest.approx(1)
    assert metrics["tail"] == pytest.approx(0)
    assert metrics["exposure_delta"] == pytest.approx(12)


def test_zoom_measures_both_roi_supports_in_their_own_canvases(tmp_path):
    from otis_culling.culling.source_detail import compare_region_detail

    left = cv2.GaussianBlur(texture(240, 180), (5, 5), 1.1)
    transform = np.float64([[1.25, 0, -45], [0, 1.25, -25]])
    right = cv2.warpAffine(left, transform, (240, 180))
    a, b = picture(tmp_path, "a", left), picture(tmp_path, "b", right)
    # Left ROI extends past x=228, which is right's transformed frame limit.
    left_box, right_box = (184, 40, 56, 80), (185, 25, 55, 100)
    metrics = compare_region_detail(a, b, geometry(transform, left_box, right_box))
    assert metrics["status"] == "MEASURED"
    assert metrics["overlap_left"] == pytest.approx(44 / 56, abs=.03)
    assert metrics["overlap_right"] == pytest.approx(1, abs=.03)
    assert metrics["pixels_left"] < metrics["pixels_right"]
    assert metrics["corr"] > .96
    assert metrics["tail"] < 8

    inverse = geometry(cv2.invertAffineTransform(transform), right_box, left_box)
    reversed_metrics = compare_region_detail(b, a, inverse)
    assert reversed_metrics["overlap_left"] == pytest.approx(metrics["overlap_right"])
    assert reversed_metrics["overlap_right"] == pytest.approx(metrics["overlap_left"])
    assert reversed_metrics["corr"] == pytest.approx(metrics["corr"])


def test_same_aligned_detail_metrics_detect_texture_change_only_inside_overlap(tmp_path):
    from otis_culling.culling.source_detail import compare_region_detail

    left = texture(240, 180)
    right = left.copy()
    right[40:110, 70:145] = 240 - right[40:110, 70:145]
    a, b = picture(tmp_path, "a", left), picture(tmp_path, "b", right)
    box = (70, 40, 75, 70)
    metrics = compare_region_detail(a, b, geometry([[1, 0, 0], [0, 1, 0]], box, box))
    assert metrics["status"] == "MEASURED"
    assert metrics["corr"] < .1
    assert metrics["tail"] > 28


@pytest.mark.parametrize("edited", ["unverified", "invalid_shape", "wrong_shape", "nonfinite", "singular", "absent_roi"])
def test_invalid_geometry_stays_unknown_without_a_photometric_score(tmp_path, edited):
    from otis_culling.culling.source_detail import compare_region_detail

    a = picture(tmp_path, "a", texture(240, 180))
    proof = geometry([[1, 0, 0], [0, 1, 0]], (44, 40, 140, 90), (44, 40, 140, 90))
    if edited == "unverified":
        proof["status"] = "UNKNOWN"
    elif edited == "invalid_shape":
        proof["preview_left_shape"] = (451, 240)
    elif edited == "wrong_shape":
        proof["preview_left_shape"] = (181, 240)
    elif edited == "nonfinite":
        proof["transform"][1][2] = np.inf
    elif edited == "singular":
        proof["transform"][1] = [0, 0, 2]
    else:
        del proof["roi_right"]
    result = compare_region_detail(a, a, proof)
    assert result["status"] == "UNKNOWN"
    assert result["corr"] is None


@pytest.mark.parametrize("case", ["disjoint", "tiny", "flat", "outside"])
def test_unsupported_or_untextured_match_stays_unknown(tmp_path, case):
    from otis_culling.culling.source_detail import compare_region_detail

    pixels = np.full((180, 240, 3), 120, np.uint8) if case == "flat" else texture(240, 180)
    a = picture(tmp_path, "a", pixels)
    left, right = (44, 40, 65, 90), (44, 40, 65, 90)
    if case == "disjoint":
        right = (125, 40, 65, 90)
    elif case == "tiny":
        left = right = (60, 60, 5, 20)
    elif case == "outside":
        left = (-100, 40, 40, 90)
    result = compare_region_detail(a, a, geometry([[1, 0, 0], [0, 1, 0]], left, right))
    assert result["status"] == "UNKNOWN"
    assert result["corr"] is None


def test_warm_measurement_rechecks_source_content_and_defends_cached_dictionary(tmp_path):
    from otis_culling.culling.source_detail import compare_region_detail

    pixels = texture(240, 180)
    a, b = picture(tmp_path, "a", pixels), picture(tmp_path, "b", pixels)
    proof = geometry([[1, 0, 0], [0, 1, 0]], (44, 40, 140, 90), (44, 40, 140, 90))
    metrics = compare_region_detail(a, b, proof)
    assert metrics["status"] == "MEASURED"
    metrics["corr"] = -999
    assert compare_region_detail(a, b, proof)["corr"] == pytest.approx(1)
    path = b.asset.path
    contents = bytearray(path.read_bytes())
    stat = path.stat()
    contents[len(contents) // 2] ^= 1
    path.write_bytes(contents)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    result = compare_region_detail(a, b, proof)
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "source_unavailable"


def test_accepts_real_450px_geometry_from_same_verified_upright_previews(tmp_path):
    from otis_culling.culling.geometric_match import verify_pair_geometry
    from otis_culling.culling.moments import _preview
    from otis_culling.culling.source_detail import compare_region_detail

    left = texture(820, 720)
    shift = np.float32([[1, 0, 24], [0, 1, -16]])
    right = cv2.warpAffine(left, shift, (820, 720))
    a, b = picture(tmp_path, "a", left), picture(tmp_path, "b", right)
    proof = verify_pair_geometry(_preview(a), _preview(b))
    assert proof["status"] == "VERIFIED"
    assert max(proof["preview_left_shape"]) == 450
    proof.update(roi_left=[.2, .3, .4, .4], roi_right=[.2 + 24 / 820, .3 - 16 / 720, .4, .4])
    result = compare_region_detail(a, b, proof)
    assert result["status"] == "MEASURED"
    assert min(result["overlap_left"], result["overlap_right"]) > .94
    assert result["corr"] > .97
