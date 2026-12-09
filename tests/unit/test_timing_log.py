import json

from otis_culling.diagnostics import timing


def test_mark_writes_only_when_enabled(tmp_path, monkeypatch):
    log = tmp_path / "t.log"
    monkeypatch.delenv("OTIS_CULLING_TIMING_LOG", raising=False)
    timing.mark("A")
    assert not log.exists()
    monkeypatch.setenv("OTIS_CULLING_TIMING_LOG", str(log))
    timing.mark("B", photos=3)
    row = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert row["event"] == "B" and row["photos"] == 3 and isinstance(row["t"], float)
