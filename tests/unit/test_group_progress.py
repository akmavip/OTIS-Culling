from otis_culling.culling.groups import DuplicateService
from otis_culling.desktop.progress_page import LiveProgressController
from otis_culling.workflows.events import RunPhase
from v3_records import photo, settings


def test_percent_and_label_by_stage():
    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING, total=10)
    assert p.percent == 5
    p.advance(5, 10)
    assert p.percent == 45
    p.phase(RunPhase.GROUPING)
    assert p.percent == 85 and p.label == "Dựng kết quả"
    p.group_advance(3, 6)
    assert p.percent == 92 and p.label == "Dựng kết quả 3/6 cảnh"


def test_scene_progress_reported(tmp_path):
    seen = []
    rows = [photo(tmp_path, f"{i}.jpg", t=1000.0 + 60 * i) for i in range(3)]
    for r, value in zip(rows, (0x00, 0xFF, 0x0F)):
        r.phash, r.color_signature = bytes([value]) * 32, (100., 100., 100., 20., 20., 20.)
    DuplicateService(on_progress=lambda done, total: seen.append((done, total))).apply_groups(rows, settings())
    assert seen and seen[-1][0] == seen[-1][1]
