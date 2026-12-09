"""CM18: Windows UIA button names must follow dynamic visual counters."""
from pathlib import Path
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _record(index, *, keep=True, status="OK", issues=()):
    path=Path(f"synthetic_{index}.jpg")
    decision=PhotoDecision(str(index),auto_keep=keep)
    decision.issues.update(issues)
    return PhotoAnalysis(
        PhotoAsset(str(index),path,Path("."),path.name),
        decision,status=status
    )


def test_dynamic_count_buttons_update_accessible_name_and_union(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(window)
    window.model.replace([
        _record(0,keep=True),
        _record(1,keep=False,issues=("BLUR","DUPLICATE")),
        _record(2,status="PENDING"),
    ])
    window._refresh_counters()
    for control, expected in (
        (window.all_btn,"Tất cả 3"),
        (window.rej_btn,"Lỗi 1"),
        (window.keep_btn,"Đạt 1"),
    ):
        assert control.text()==expected
        assert control.accessibleName()==expected, (
            f"UIA stale button: visual={control.text()} accessible={control.accessibleName()}"
        )
    window.close()
