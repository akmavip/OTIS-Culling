from dataclasses import replace
from io import BytesIO
import json

from PIL import Image

from otis_culling import engine
from otis_culling.analysis import scan_folder
from otis_culling.core import CullingSettings
from otis_culling.domain.contracts import SourceRoot, SourceRoots
from otis_culling.sources.compat import to_legacy_assets
from otis_culling.sources.scanner import ScanOptions, SourceScanner
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
from otis_culling.storage.session_catalog import SessionCatalog


def test_source_dimensions_stay_upright_while_analysis_and_thumbnail_stay_bounded(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    photo = source / "portrait.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (2400, 900), "#654321").save(photo, exif=exif)
    roots = SourceRoots(jpg_root=SourceRoot("jpg", source, "JPG"))
    preview = to_legacy_assets(SourceScanner().scan(roots, ScanOptions()), roots)[0]
    assert (preview.width, preview.height) == (900, 2400)
    assert preview.source_dimensions_known
    legacy = scan_folder(source)[0]
    assert (legacy.width, legacy.height) == (900, 2400)
    assert legacy.source_dimensions_known

    sizes = []
    original = engine.compute_phash256

    def measure(rgb):
        sizes.append((rgb.shape[1], rgb.shape[0]))
        return original(rgb)

    monkeypatch.setattr(engine, "compute_phash256", measure)
    record, = engine.analyze_folder(source, assets_override=[preview])
    assert sizes == [(600, 1600)]
    assert (record.asset.width, record.asset.height) == (900, 2400)
    assert record.asset.source_dimensions_known and record.status == "OK"
    with Image.open(BytesIO(record.thumbnail_png)) as thumbnail:
        assert thumbnail.width < thumbnail.height == 450

    with AnalysisCheckpointStore(tmp_path / "checkpoint.sqlite3", source, None, CullingSettings(), "test") as store:
        # An older checkpoint can reuse its scores while refreshing geometry
        # from the verified file in the worker.
        older = replace(record, asset=replace(record.asset, width=600, height=1600, source_dimensions_known=False),
                        eye_status="UNKNOWN")
        store.put(older)
        restored, = engine.analyze_folder(source, assets_override=[preview], checkpoint_store=store,
                                          resume_cached=True)
        assert sizes == [(600, 1600)]
        assert (restored.asset.width, restored.asset.height) == (900, 2400)
        assert store.get(record.asset.asset_id).asset.source_dimensions_known

    catalog = SessionCatalog(tmp_path / "sessions.sqlite3")
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=[record])
        saved, = catalog.load_run(entry.run_id)
        assert saved.asset.source_dimensions_known
        assert (saved.asset.width, saved.asset.height) == (900, 2400)
        payload, = catalog.connection.execute(
            "SELECT payload_json FROM run_photo_snapshots WHERE run_id=?", (entry.run_id,)
        ).fetchone()
        legacy_payload = json.loads(payload)
        del legacy_payload["source_dimensions_known"]
        legacy_payload.update(width=600, height=1600)
        catalog.connection.execute("UPDATE run_photo_snapshots SET payload_json=? WHERE run_id=?",
                                   (json.dumps(legacy_payload), entry.run_id))
        legacy_saved, = catalog.load_run(entry.run_id)
        assert not legacy_saved.asset.source_dimensions_known
        assert (legacy_saved.asset.width, legacy_saved.asset.height) == (600, 1600)
    finally:
        catalog.close()
