import json

from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS_V9 as V9, KEEP_BUDGET_DEFAULTS_V8 as V8
from otis_culling.otis_profiles import FACTORY
from test_keep_fit_logic import _store, kb, rec, kept, by_sharpness, settings


def test_new_factory_range_and_content_roundtrip():
    db, store = _store()
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == V9
    off = dict(snap, keep_budget=dict(V9, fit_mode="content"))
    store.save_factory_delivery(off, expected=snap)
    assert store.snapshot(FACTORY, "less_review") == off


def test_legacy_fit_unchanged_until_opt_in():
    db, store = _store()
    old = dict(V8, fit_mode="count", fit_count=99)
    db.execute("CREATE TABLE factory_keep_budget_v8 (slot INTEGER PRIMARY KEY, payload TEXT)")
    db.execute("INSERT INTO factory_keep_budget_v8 VALUES(1,?)", (json.dumps(old),))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == old
    store.save_factory_delivery(dict(snap, keep_budget=V9), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == V9
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v8").fetchone()[0]) == old


def test_never_backfill_moment():
    for mode in ("range", "content"):
        rows = [rec(f"p{i}", 1, sharp=100-i) for i in range(20)]
        result = kb.apply_keep_budget(rows, settings(V9, fit_mode=mode), rank=by_sharpness)
        assert kept(rows) == ["p0"]
        assert result["below_min"] == (mode == "range")
        assert "fit_target" not in result


def test_range_can_trim_only_directly_confirmed_secondary_views(monkeypatch):
    from types import SimpleNamespace
    from otis_culling.culling import variants, keep_series as ks
    rows = [rec(f"a{i}", 1, sharp=90-i) for i in range(4)]
    for r in rows:
        r.quality_evidence[kb.KEY6] = dict(role="keep", series_id="s", pose_id="p")
    cues = ks.Cues(rows)
    monkeypatch.setattr(variants, "compare_variants", lambda a, b: SimpleNamespace(
        state="CONFIRMED" if b is rows[-1] else "VARIANT"))
    def mark(role, cause, signal, win, sid, pid):
        return dict(role=role, anchor_id=win.asset.asset_id)
    delta = kb._soft_range(rows, 10, cues, list, mark, lambda: False)
    assert delta["range_removed"] == 1
    assert rows[-1].quality_evidence[kb.KEY6]["anchor_id"] == rows[0].asset.asset_id


def test_editor_soft_range_and_fit_are_exclusive(qtbot, tmp_path):
    from otis_culling.app import MainWindow
    from otis_culling.desktop.profile_editor import ProfileEditor
    win = MainWindow(tmp_path, workflow_version=3)
    qtbot.addWidget(win)
    editor = ProfileEditor(win.profiles, 1)
    qtbot.addWidget(editor)
    assert editor.soft_range.isChecked()
    assert editor.draft()["keep_budget"] == V9
    editor.soft_range.setChecked(False)
    assert editor.draft()["keep_budget"]["fit_mode"] == "content"
    editor.fit_mode.setCurrentIndex(editor.fit_mode.findData("count"))
    editor.fit_absolute.setChecked(True)
    editor.soft_range.setChecked(True)
    assert editor.draft()["keep_budget"] == V9
    editor.keep_budget_enabled.setChecked(False)
    assert not editor.soft_range.isEnabled()
