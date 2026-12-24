import json
from types import SimpleNamespace

from otis_culling.diagnostics import timing
from tools.v3_receipt import receipt


def test_receipt_includes_startup_and_saved_only(tmp_path, monkeypatch):
    path = tmp_path / "trace.jsonl"
    worker = SimpleNamespace(trace_path=path, trace_id="trace", run_generation=11, clicked_at=2.0)
    monkeypatch.setattr(timing.time, "monotonic", lambda: 12.)
    with timing.run_log(path):
        timing.mark("ANALYSIS_START", trace_id="trace", generation=11,
                    fresh=True, source_mode="RAW_ONLY", force_cold=True)
    timing.ui_checkpoint(worker, "DONE_SHOWN", photos=21, successful=20)
    assert receipt(path) is None
    timing.ui_checkpoint(worker, "DONE_SAVED")
    timing.ui_checkpoint(worker, "DONE_SHOWN", photos=21, successful=20)
    assert receipt(path)["images_per_second"] == 2
    assert receipt(path)["incomplete"] == 1
    assert all(json.loads(line)["trace_id"] == "trace" for line in path.read_text().splitlines())
