"""Regression tests for the V3 coordinator, using only synthetic sources."""
from types import SimpleNamespace

from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.diagnostics import timing
from otis_culling.performance.cache_probe import CacheProbe
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots


def jpeg(path, color):
    Image.new("RGB", (96, 64), color).save(path)


def test_late_mutation(tmp_path):
    d = tmp_path
    jpeg(d/'a.jpg','red')
    jpeg(d/'b.jpg','red')
    paths=[]
    def manifest(items,*args):
        paths.extend([item.path for item in items])
    def progress(i,n):
        if i==1: jpeg(paths[1],'blue')
    rows=analyze_stream(source_roots(d,None,"JPG_PLUS_RAW"), CullingSettings(workflow_version=3,duplicate_sensitivity=0),on_manifest=manifest,on_progress=progress)
    row=rows[1]
    now=capture_source_fingerprints([row.asset.path])
    assert row.source_fingerprints == now


def test_late_companion(tmp_path, monkeypatch):
    from test_perf_continuous_logic import _run_stream, _FakePool
    from otis_culling.sources import scanner as scanner_mod
    d, patch = tmp_path, monkeypatch
    jpeg(d/'a.jpg','red')
    (d/'a.nef').write_bytes(b'synthetic companion, never decoded')
    original=scanner_mod.SourceScanner.scan
    def scanner(*args, on_batch, **kwargs):
        physical=[]
        report=original(*args,on_batch=physical.extend,**kwargs)
        on_batch(tuple(sorted(physical,key=lambda a: str(a.source_path))))
        return report
    patch.setattr(scanner_mod.SourceScanner,'scan',scanner)
    original_submit = _FakePool.submit
    def delayed(self, asset):
        self.delays[asset.asset_id] = 0.20
        return original_submit(self, asset)
    patch.setattr(_FakePool, "submit", delayed)
    with timing.perf_run() as c:
        rows,pool,published,report=_run_stream(d,patch,[1,1])
    assert len(pool.submitted) == len(rows) == 1
    assert len(rows[0].source_fingerprints) == 2


def test_probe_context(tmp_path):
    file = tmp_path / 'test.jpg'
    file.write_bytes(b"p"*1073)
    asset = SimpleNamespace(asset_id="1", path=file, companions=())
    store = SimpleNamespace(has_any_observation=lambda: True, observation_key_for=lambda *args: None)
    probe = CacheProbe(store, None, lambda: False)
    with timing.perf_run() as counts:
        result = probe.probe([asset])[0]
    probe.close()
    assert result.fingerprints[str(file)]["size_bytes"] == 1073
    assert counts.snapshot()["logical_bytes|purpose=probe"] == 1073


def test_batched_probe(tmp_path, monkeypatch):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.performance import analysis_pool
    from otis_culling.workflows.adaptive_prefetch import RunStrategy
    from test_perf_continuous_logic import _settings, _FakePool
    d, patch = tmp_path, monkeypatch
    for i in range(9):
        jpeg(d / f"{i}.jpg", "red")
    sizes = []
    original_probe = CacheProbe.probe
    def track_probe(self, assets):
        sizes.append(len(assets))
        return original_probe(self, assets)
    patch.setattr(CacheProbe, "probe", track_probe)
    patch.setattr(analysis_pool, "OrderedAnalysisPool", _FakePool)
    store = SimpleNamespace(raw_observations_configured=True, clear=lambda: None,
                            has_any_observation=lambda: True, put=lambda row: None,
                            observation_key_for=lambda *args: "x" * 64,
                            has_observation=lambda key: False,
                            get_observation=lambda *args: None,
                            put_observation=lambda *args, **kwargs: True)
    face = object.__new__(IsolatedFaceAnalyzer)
    face.available = True
    face.landmarker_path = "face.task"
    face.blinkcnn_path = None
    rows = analyze_stream(source_roots(d, None, "JPG_PLUS_RAW"), _settings(),
                          checkpoint_store=store, face_analyzer=face,
                          strategy=RunStrategy(auto=True, parallel_analysis=True))
    assert len(rows) == 9
    assert sizes == [1, 8]


def test_real_dispatcher_summary_before_shutdown(monkeypatch):
    from test_perf_continuous_logic import _make_pool, _assets
    pool, _ = _make_pool(monkeypatch, {})
    summaries = []
    monkeypatch.setattr(timing, "mark", lambda event, **kw: summaries.append(kw)
                        if event == "PERF_LANE_SUMMARY" else None)
    try:
        list(pool.score_batch(_assets("a0")))
    finally:
        pool.close()
        pool.close()
    assert len(summaries) == 1
    assert summaries[0]["lanes_target"] >= 1


def test_stale_first_read_hint_cannot_authorize_prior(tmp_path):
    from otis_culling.engine import analyze_asset
    from otis_culling.core import PhotoAsset
    path = tmp_path / "frame.jpg"
    jpeg(path, "red")
    asset = PhotoAsset("frame", path, tmp_path, path.name)
    opts = CullingSettings(workflow_version=3)
    prior = analyze_asset(asset, opts, force_cold=True)
    old = prior.source_fingerprints
    jpeg(path, "blue")
    with timing.perf_run() as counts:
        row = analyze_asset(asset, opts, prior=prior, force_cold=True, verified_fingerprints=old)
    assert counts.snapshot()["hash_calls|purpose=final"] == 1
    assert row.source_fingerprints != old
    assert row.source_fingerprints == capture_source_fingerprints([path])
