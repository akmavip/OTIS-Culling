"""Final verification still sees a same-size replacement with its old mtime."""
from collections import Counter
from hashlib import sha256
import os

from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots


def test_final_manifest_only_rewrites_changed_checkpoints(tmp_path, monkeypatch):
    source = tmp_path / "images"
    source.mkdir()
    changed = source / "changed.jpg"
    stable = source / "stable.jpg"
    for path in (changed, stable):
        Image.new("RGB", (128, 128), (70, 110, 90)).save(path)
    # Trailing JPEG bytes let us change the physical file but keep its pixels.
    with changed.open("ab") as file:
        file.write(b"a")

    def edit_after_discovery(*_):
        stat = changed.stat()
        with changed.open("r+b") as file:
            file.seek(-1, os.SEEK_END)
            file.write(b"b")
        os.utime(changed, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    settings = CullingSettings(workflow_version=3)
    roots = source_roots(source, None, "JPG_PLUS_RAW")
    with AnalysisCheckpointStore(tmp_path / "cache.db", source, None, settings, "test") as store:
        writes = Counter()
        put = store.put

        def observe(row):
            writes[row.asset.path] += 1
            put(row)

        monkeypatch.setattr(store, "put", observe)
        rows = analyze_stream(roots, settings, checkpoint_store=store, on_manifest=edit_after_discovery)
        for row in rows:
            cached = store.get(row.asset.asset_id)
            assert cached.status == "OK"
            assert cached.source_fingerprints == row.source_fingerprints
            expected = sha256(row.asset.path.read_bytes()).hexdigest()
            assert cached.source_fingerprints[str(row.asset.path)]["sha256"] == expected
    assert writes == {stable: 1, changed: 2}
