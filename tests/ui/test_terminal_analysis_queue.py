"""Actions in the native-finished/GUI-queued interval cannot publish an obsolete run."""
from PIL import Image
from otis_culling.app import MainWindow


def ready(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER", str(tmp_path / "missing-model"))
    parent = tmp_path / "photos"
    source = parent / "first"
    source.mkdir(parents=True)
    Image.new("RGB", (80, 60), "red").save(source / "first.jpg")
    Image.new("RGB", (80, 60), "blue").save(parent / "second.jpg")
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    window.start_analysis()
    # Deliberately hold the GUI event loop while the actual QThread finishes.
    assert window._analysis_worker.wait(15000)
    assert not window.analysis_finished
    return window, source, parent


def test_cancel_after_native_finish_discards_queued_completion(qtbot, tmp_path, monkeypatch):
    window, source, parent = ready(qtbot, tmp_path, monkeypatch)
    window.cancel_analysis()
    qtbot.wait(120)
    assert not window.analysis_finished
    assert window.progress_bar.value() < 100
    assert not window.transfer_button.isEnabled()
    assert list(window.session_catalog.list_runs()) == []


def test_source_switch_after_native_finish_discards_old_photos_and_run(qtbot, tmp_path, monkeypatch):
    window, source, parent = ready(qtbot, tmp_path, monkeypatch)
    window.set_source_folder(parent)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    qtbot.wait(100)
    assert window.source_folder == parent
    assert len(window.model.analyses) == 2
    assert not window.analysis_finished
    assert not window.transfer_button.isEnabled()
    assert list(window.session_catalog.list_runs()) == []


def test_mode_switch_after_native_finish_discards_old_run(qtbot, tmp_path, monkeypatch):
    window, source, parent = ready(qtbot, tmp_path, monkeypatch)
    window.mode.setCurrentIndex(1)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    qtbot.wait(100)
    assert window.settings.source_mode == "RAW_ONLY"
    assert len(window.model.analyses) == 0
    assert not window.analysis_finished
    assert list(window.session_catalog.list_runs()) == []


def test_completed_run_releases_grid_space_and_consumes_outcome_once(qtbot, tmp_path, monkeypatch):
    window, source, parent = ready(qtbot, tmp_path, monkeypatch)
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    assert not window.live_lanes.isVisible()
    assert len(window.session_catalog.list_runs()) == 1
    window._analysis_worker._publish_outcome()
    qtbot.wait(50)
    assert len(window.session_catalog.list_runs()) == 1

def test_finished_worker_does_not_retain_hidden_photo_payloads(qtbot, tmp_path, monkeypatch):
    import gc
    import weakref
    window, source, parent = ready(qtbot, tmp_path, monkeypatch)
    photo = weakref.ref(window._analysis_worker._completed_results[0])
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    window.back_to_home()
    window.live_lanes.start("empty", 999)
    qtbot.wait(20)
    gc.collect()
    assert photo() is None
