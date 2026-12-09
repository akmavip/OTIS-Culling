"""CM05: SQLite review remains durable if legacy JSON compatibility mirror fails."""
import os

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def test_legacy_json_mirror_failure_does_not_lose_committed_review(qtbot,tmp_path,monkeypatch):
    root=tmp_path/"store"
    photo=tmp_path/"portrait.jpg"
    photo.write_bytes(b"valuable-photo")
    window=MainWindow(data_dir=root)
    qtbot.addWidget(window)
    window.model.replace([
        PhotoAnalysis(PhotoAsset("a",photo,tmp_path,photo.name),
                      PhotoDecision("a"),status="OK")
    ])
    original_replace=os.replace
    def broken_replace(src,dst):
        if str(dst).endswith("manual_overrides.json"):
            raise OSError("simulated disk-full legacy backup")
        return original_replace(src,dst)
    monkeypatch.setattr(os,"replace",broken_replace)
    window.toggle_keep("a")
    assert window.review_history.current_override("a") is False
    assert window.model.find("a").decision.is_kept is False
    assert window.session_store.mirror_warning is not None
    window.close()
    fresh=MainWindow(data_dir=root)
    qtbot.addWidget(fresh)
    assert fresh.session_store.load_override("a") is False
    assert photo.read_bytes()==b"valuable-photo"
    fresh.close()
