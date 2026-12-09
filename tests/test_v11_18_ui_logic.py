"""v11.18 non-Qt UI contracts (plan 2026-12-09-otis-v11-18-ui-run-and-forget)."""
from otis_culling.desktop.review_filters import (
    DEFAULT_KEEP_EXCLUSIONS, VARIANT_KEY, reset_keep_exclusions,
)
from otis_culling.desktop.thumb_steps import THUMB_STEPS, snap_thumbnail_width


def test_variants_shown_by_default_pd02():
    assert DEFAULT_KEEP_EXCLUSIONS == frozenset()
    assert reset_keep_exclusions(()) == frozenset()
    assert reset_keep_exclusions({VARIANT_KEY, "tag/SIMILAR_REVIEW"}) == frozenset()


def test_reset_preserves_owner_variant_choice_pd02():
    hidden = frozenset({VARIANT_KEY, "tag/SIMILAR_REVIEW"})
    assert reset_keep_exclusions(hidden, preserve_variant=True) == {VARIANT_KEY}
    assert reset_keep_exclusions({"tag/SIMILAR_REVIEW"}, preserve_variant=True) == frozenset()


def test_thumbnail_steps_pd04():
    assert THUMB_STEPS == (130, 188, 246, 304, 362, 420)
    cases = {130: 130, 194: 188, 210: 188, 230: 246, 217: 188, 999: 420, 0: 130, 420: 420}
    for width, expected in cases.items():
        assert snap_thumbnail_width(width) == expected, width
    assert snap_thumbnail_width("bad") == 188


def test_elapsed_wording_pd07_pd08():
    from otis_culling.desktop.elapsed_text import format_clock, format_elapsed
    assert format_clock(754) == "12:34"
    assert format_clock(3725) == "1:02:05"
    assert format_clock(-5) == "00:00"
    assert format_elapsed(45) == "45 giây"
    assert format_elapsed(1152) == "19 phút 12 giây"
    assert format_elapsed(120) == "2 phút"
    assert format_elapsed(3720) == "1 giờ 2 phút"
    assert format_elapsed(None) == "0 giây"


def _entry():
    from types import SimpleNamespace
    return SimpleNamespace(total=10, kept=6, review_count=1, rejected=3)


def test_snapshot_optional_elapsed_and_folder_pd08():
    from types import SimpleNamespace
    from otis_culling.storage.notification_snapshot import _validated, result_snapshot, snapshot_lines
    settings = SimpleNamespace(decision_policy={"name": "OTIS mặc định", "mode": "less_review", "version": 1})
    old = result_snapshot(_entry(), settings)
    assert "elapsed_s" not in old and "folder" not in old  # N2: old payload shape unchanged
    new = result_snapshot(_entry(), settings, elapsed_s=1152, folder="Image 3")
    assert new["elapsed_s"] == 1152 and new["folder"] == "Image 3"
    assert _validated(new) == new
    for bad in (-1, 1.5, True, "12"):
        cleaned = _validated(dict(new, elapsed_s=bad))
        assert cleaned is not None and "elapsed_s" not in cleaned
    assert "folder" not in _validated(dict(new, folder="   "))
    assert "folder" not in _validated(dict(new, folder=7))
    event = {"kind": "analysis", "status": "COMMITTED", "result": new}
    assert snapshot_lines(event) == snapshot_lines({**event, "result": old})


def test_notification_text_elapsed_and_cancel_pd08_pd09():
    from otis_culling.desktop.background_tasks import notification_text
    result = {"total": 10, "kept": 6, "review": 1, "rejected": 3, "name": None, "mode": None,
              "version": None, "elapsed_s": 1152, "folder": "Image 3"}
    assert notification_text({"kind": "analysis", "status": "COMMITTED", "result": result}) == \
        "Đã lọc xong Image 3 trong 19 phút 12 giây."
    assert notification_text({"kind": "refilter", "status": "COMMITTED", "result": result}) == \
        "Đã lọc lại Image 3 trong 19 phút 12 giây."
    no_folder = dict(result, folder=None)
    assert notification_text({"kind": "analysis", "status": "COMMITTED", "result": no_folder}) == \
        "Đã lọc xong trong 19 phút 12 giây."
    # Old records keep their old wording (N2).
    assert notification_text({"kind": "analysis", "status": "COMMITTED"}) == "Đã phân tích và lưu kết quả."
    assert notification_text({"kind": "analysis", "status": "CANCELLED",
                              "diagnostic": "sau 12 phút 3 giây · 1.240/2.000 ảnh"}) == \
        "Đã dừng phân tích sau 12 phút 3 giây · 1.240/2.000 ảnh."
    assert notification_text({"kind": "analysis", "status": "CANCELLED", "diagnostic": ""}) == \
        "Đã dừng phân tích."


def test_stop_gate_pd12_n3():
    from otis_culling.desktop.stop_gate import can_queue_analysis
    stopping, other = object(), object()
    assert can_queue_analysis([stopping], stopping, has_sources=True)
    assert not can_queue_analysis([stopping, other], stopping, has_sources=True)
    assert not can_queue_analysis([other], stopping, has_sources=True)
    assert not can_queue_analysis([], stopping, has_sources=True)
    assert not can_queue_analysis([stopping], None, has_sources=True)
    assert not can_queue_analysis([stopping], stopping, has_sources=False)
    assert not can_queue_analysis([stopping], stopping, has_sources=True, busy=True)


def test_detect_source_kind_pd14(tmp_path):
    from otis_culling.desktop.source_kind import detect_source_kind
    raw = tmp_path / "raw"
    (raw / "sub").mkdir(parents=True)
    (raw / "sub" / "A1.ARW").write_bytes(b"")
    (raw / "notes.txt").write_text("x")
    assert detect_source_kind(raw) == "RAW_ONLY"
    assert detect_source_kind(raw, recursive=False) is None
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    (mixed / "A1.cr3").write_bytes(b"")
    (mixed / "A1.JPG").write_bytes(b"")
    assert detect_source_kind(mixed) == "JPG"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert detect_source_kind(empty) is None
    assert detect_source_kind(tmp_path / "missing") is None
    assert detect_source_kind(raw, limit=1) is None
    hidden = tmp_path / "hidden"
    (hidden / ".cache").mkdir(parents=True)
    (hidden / ".cache" / "x.jpg").write_bytes(b"")
    (hidden / "B.nef").write_bytes(b"")
    assert detect_source_kind(hidden) == "RAW_ONLY"


def test_summary_speed_text():
    from otis_culling.desktop.live_lanes import summary_speed_text
    assert summary_speed_text(None, None) == "Đang đo tốc độ…"
    assert summary_speed_text(2.6, 420) == "Còn khoảng 7 phút · 2,6 ảnh/giây"
    assert summary_speed_text(0.5, 30) == "Còn khoảng 30 giây · 2,0 giây/ảnh"
    assert summary_speed_text(None, 75) == "Còn khoảng 1 phút"


def test_summary_rate_and_eta_text():
    from otis_culling.desktop.live_lanes import summary_eta_text, summary_rate_text
    assert summary_rate_text(None) == "Đang đo…"
    assert summary_rate_text(2.64) == "2,6 ảnh/giây"
    assert summary_rate_text(0.25) == "4,0 giây/ảnh"
    assert summary_eta_text(None) == "Đang đo…"
    assert summary_eta_text(42) == "42 giây"
    assert summary_eta_text(420) == "7 phút"
