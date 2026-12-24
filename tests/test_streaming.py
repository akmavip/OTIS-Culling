"""Source-inspired live scoring: partial cards before the final group build."""
from pathlib import Path
import numpy as np
from PIL import Image

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis, analyze_folder
from otis_culling.photo_grid import PhotoListModel
from otis_culling.app import MainWindow


def _create_photo(path: Path, offset: int):
    rgb = np.empty((140, 200, 3), dtype=np.uint8)
    rgb[:, :] = [70 + offset, 45 + offset, 20 + offset]
    rgb[::7, :] = [220, 210, 200]
    Image.fromarray(rgb, "RGB").save(path, quality=94)


def _record(root: Path, name: str, status: str, keep: bool = True) -> PhotoAnalysis:
    asset = PhotoAsset(
        asset_id=name, path=root / name, root=root, relative_path=name
    )
    decision = PhotoDecision(asset_id=name, auto_keep=keep)
    return PhotoAnalysis(asset=asset, decision=decision, status=status)


def test_engine_reports_live_photo_before_group_complete(tmp_path):
    _create_photo(tmp_path / "a.jpg", 0)
    _create_photo(tmp_path / "b.jpg", 30)
    received = []
    progress = []
    final = analyze_folder(
        tmp_path,
        CullingSettings(),
        on_photo=lambda record, index, total: received.append((record, index, total)),
        on_progress=lambda index, total: progress.append((index, total)),
    )
    assert len(received) == 2
    assert [(i, total) for _, i, total in received] == [(1, 2), (2, 2)]
    assert progress == [(1, 2), (2, 2)]
    assert all(item.status == "OK" for item, _, _ in received)
    assert received[0][0].asset.asset_id == final[0].asset.asset_id
    assert received[0][0] is not final[0]  # snapshot cannot race group mutation


def test_photo_model_upsert_keeps_one_asset_and_live_filters(tmp_path):
    model = PhotoListModel()
    model.append(_record(tmp_path, "a.jpg", status="PENDING"))
    model.set_filter("KEEP")
    assert model.rowCount() == 0  # not yet analyzed is NOT a suggested keep
    model.upsert(_record(tmp_path, "a.jpg", status="OK", keep=True))
    assert model.rowCount() == 1
    assert len(model.analyses) == 1
    model.upsert(_record(tmp_path, "a.jpg", status="OK", keep=False))
    assert model.rowCount() == 0
    model.set_filter("REJECT")
    assert model.rowCount() == 1
    assert len(model.analyses) == 1
    model.upsert(_record(tmp_path, "a.jpg", status="OK", keep=True))
    assert model.rowCount() == 0
    assert len(model.analyses) == 1


def test_window_preview_is_pending_until_live_scored(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    # Drive both worker signals and the stats clock, without sleeping five seconds.
    now = [100.]
    window._live_clock = lambda: now[0]
    window._reset_live_render()
    pending = _record(tmp_path, "a.jpg", status="PENDING")
    window._preview_photo(pending)
    assert window.model.rowCount() == 1
    assert window.keep_btn.text() == "Đạt 0"
    assert window.rej_btn.text() == "Bỏ 0"
    scored = _record(tmp_path, "a.jpg", status="OK", keep=False)
    window._analysis_sample((scored.asset.asset_id, 0., .5, "VALID", "INFERENCE"))
    window._analysis_live_photo(scored)
    assert len(window.model.analyses) == 1
    now[0] += window._progress_cadence.intervals[1]
    window._arm_live_render()
    qtbot.waitUntil(lambda: window.rej_btn.text() == "Bỏ 1", timeout=1000)
    assert window.keep_btn.text() == "Đạt 0"
    assert window.rej_btn.accessibleName() == "Bỏ 1"
    assert window.live_analyzed_count == 1
    assert window.analysis_finished is False
