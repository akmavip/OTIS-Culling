from hashlib import sha256
import os
from pathlib import Path
from unittest.mock import patch

from otis_culling.culling import moments
from otis_culling.culling.variants import PairFinding
from test_editorial_moments033 import burst


STRICT = PairFinding("REVIEW", "fallback")


def test_moment_tile_cache_is_directional_and_keeps_radius_separate(tmp_path):
    a, b, _ = burst(tmp_path)
    with patch.object(moments, "_image_agreement", wraps=moments._image_agreement) as measure:
        first = moments.compare_moment(a, b, "balanced", STRICT)
        assert first.state == "MOMENT"
        assert moments.compare_moment(a, b, "balanced", STRICT) == first
        assert measure.call_count == 1
        moments.compare_moment(b, a, "balanced", STRICT)
        moments.compare_moment(a, b, "compact", STRICT)
        assert measure.call_count == 3
        # Cached pixel agreement cannot bypass new subject or manual evidence.
        a.decision.issues.add("PAIR_CONFLICT")
        assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT


def test_warm_agreement_cannot_hide_unreadable_or_same_metadata_source(tmp_path):
    a, b, _ = burst(tmp_path)
    assert moments.compare_moment(a, b, "balanced", STRICT).state == "MOMENT"
    path = b.asset.path
    original = path.read_bytes()
    stat = path.stat()
    original_open = Path.open

    def deny(self, *args, **kwargs):
        if self == path:
            raise PermissionError("simulated revoked access")
        return original_open(self, *args, **kwargs)

    with patch.object(Path, "open", deny):
        assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT
    assert moments.compare_moment(a, b, "balanced", STRICT).state == "MOMENT"
    invalid = bytes(len(original))
    path.write_bytes(invalid)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT
    b.source_fingerprints[str(path)]["sha256"] = sha256(invalid).hexdigest()
    assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT
    path.unlink()
    assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT


def test_cache_reuses_pixel_abstention_and_rechecks_changed_rois(tmp_path):
    from PIL import Image

    a, b, _ = burst(tmp_path)
    boxes = [[.3, .2, .2, .2], [.31, .21, .2, .2]]
    with patch.object(moments, "_compare_regions", wraps=moments._compare_regions) as measure:
        first = moments._region_metrics(a, b, boxes)
        assert first is not None
        assert moments._region_metrics(a, b, boxes) == first
        boxes[0][0] += .1
        moments._region_metrics(a, b, boxes)
        assert measure.call_count == 2

    for row in (a, b):
        Image.new("RGB", (300, 250)).save(row.asset.path)
        row.source_fingerprints[str(row.asset.path)]["sha256"] = sha256(row.asset.path.read_bytes()).hexdigest()
    with patch.object(moments, "_image_agreement", wraps=moments._image_agreement) as tiles:
        for _ in range(2):
            assert moments.compare_moment(a, b, "balanced", STRICT) == STRICT
        assert tiles.call_count == 1
