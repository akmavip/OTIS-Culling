"""Compare two source trees on identical JPEGs using their normal v3 streaming workers.

Set PYTHONPATH to each checkout's src in turn and run this script against the
same fixture directory. Pass --create on the first call to create 12 pairs of
3000 x 2000 JPEGs. Keep the directory between runs since path and mtime are
part of the evidence. We isolate external models to time image processing,
hashing, SQLite checkpoints and grouping, with live photo/group callbacks.
"""
from argparse import ArgumentParser
from collections import Counter
import cProfile
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import pstats
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import cv2
import numpy as np
from PIL import Image, __version__ as pillow_version

from otis_culling.core import CullingSettings, disposition
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore, _encode
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots


def create_fixture(folder):
    folder.mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(574)
    for pair in range(12):
        pixels = rng.integers(0, 256, (2000, 3000, 3), dtype=np.uint8)
        output = BytesIO()
        Image.fromarray(pixels).save(output, "JPEG", quality=83)
        for index in (2 * pair, 2 * pair + 1):
            path = folder / f"{index:03d}.jpg"
            path.write_bytes(output.getvalue())
            os.utime(path, (1740000000 + index,) * 2)


def run(folder, cache, profile):
    roots = source_roots(folder, None, "JPG_PLUS_RAW")
    policy = factory_snapshot("automatic")
    # This fixture has no face provider. Evaluate duplicate decisions explicitly.
    policy["params"].update(eye_sensitivity=0, blur_sensitivity=0)
    settings = snapshot_settings(CullingSettings(workflow_version=3), policy)
    with AnalysisCheckpointStore(cache, folder, None, settings, "pixel-benchmark") as store:
        previous_writes = store.connection.total_changes
        if profile:
            profile.enable()
        started = perf_counter()
        rows = analyze_stream(roots, settings, checkpoint_store=store,
                              on_photo=lambda *_: None, on_live_groups=lambda _: None)
        elapsed = perf_counter() - started
        if profile:
            profile.disable()
        # Fresh empty DB, embeddings off, so only per-photo writes add changes.
        writes = store.connection.total_changes - previous_writes
        stored = store.connection.execute("SELECT payload_sha256 FROM analysis_checkpoints ORDER BY asset_id")
        stored_digest = sha256("".join(r[0] for r in stored).encode()).hexdigest()
    outputs = sha256()
    representatives = {}
    for row in sorted(rows, key=lambda r: r.asset.asset_id):
        outputs.update(sha256(_encode(row).encode()).digest())
        outputs.update(sha256(row.thumbnail_png).digest())
        relation = row.quality_evidence["burst_v3"]
        if relation.get("set_id"):
            representatives[row.asset.relative_path] = relation["representative_name"]
    if len(rows) != 24 or any(r.status != "OK" for r in rows):
        raise ValueError("Expected 24 successfully processed fixture JPEGs")
    return dict(seconds=round(elapsed, 4), rows=len(rows), checkpoint_writes=writes,
                checkpoint_sha256=stored_digest, complete_output_sha256=outputs.hexdigest(),
                outcomes=Counter(disposition(r) for r in rows), representatives=representatives)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--create", action="store_true", help="Create a NEW fixture directory")
    parser.add_argument("--profile", action="store_true", help="Write top 25 cumulative profile entries to stderr")
    args = parser.parse_args()
    if args.create:
        create_fixture(args.fixture)
    if sorted(p.name for p in args.fixture.iterdir()) != [f"{idx:03d}.jpg" for idx in range(24)]:
        parser.error("Expected the dedicated fixture created with --create")
    profile = cProfile.Profile() if args.profile else None
    cv2.setNumThreads(1)
    with TemporaryDirectory(prefix="otis-rgb-stream-") as temp:
        os.environ["OTIS_CULLING_MODELS"] = temp
        os.environ["OTIS_CULLING_GROUP_MODE"] = "off"
        row = run(args.fixture, Path(temp) / "metrics.db", profile)
    row.update(python=platform.python_version(), system=platform.system(), numpy=np.__version__,
               pillow=pillow_version, opencv=cv2.__version__)
    print(json.dumps(row, ensure_ascii=False, sort_keys=True))
    if profile:
        pstats.Stats(profile, stream=sys.stderr).strip_dirs().sort_stats("cumulative").print_stats(25)


if __name__ == "__main__":
    main()
