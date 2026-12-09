from types import SimpleNamespace

from otis_culling.desktop.otis_actions import GalleryActions


def _actions(**window):
    calls = []
    base = dict(analysis_finished=True, _active_catalog_run_id="run", launch_workflow_version=3,
                _selected_source_matches_run=lambda: True, _preview_assets=[1, 2], model=SimpleNamespace(analyses=[1, 2]),
                refilter_saved_run=lambda: calls.append("fast") or True,
                start_analysis=lambda **kw: calls.append("full"))
    base.update(window)
    actions = GalleryActions.__new__(GalleryActions)
    actions.window = SimpleNamespace(**base)
    actions.can_analyze = lambda: True
    actions._refresh_gates = lambda: None
    return actions, calls


def test_refilter_uses_saved_measurements_when_nothing_changed():
    actions, calls = _actions()
    actions.analyze()
    assert calls == ["fast"]


def test_new_photos_or_failed_fast_path_reanalyze():
    actions, calls = _actions(_preview_assets=[1, 2, 3])
    actions.analyze()
    assert calls == ["full"]
    actions, calls = _actions(refilter_saved_run=lambda: False)
    actions.analyze()
    assert calls == ["full"]
