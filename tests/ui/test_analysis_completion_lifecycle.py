"""Finished means native resources are closed and the QThread has stopped."""
from threading import Event
from PIL import Image
from otis_culling.app import AnalysisWorker
from otis_culling.core import CullingSettings

def test_completion_waits_for_native_cleanup_and_thread_exit(qtbot,tmp_path,monkeypatch):
    entered=Event()
    release=Event()
    closed=Event()
    class SlowClosingProvider:
        review_only=True
        model_diagnostic=None
        def __init__(self,*a,**k): pass
        def analyze(self,rgb):
            return {"eye_status":"NO_FACE","issues":[],"face_count":0,"face_regions":[]}
        def close(self):
            entered.set()
            release.wait(10)
            closed.set()
    monkeypatch.setattr("otis_culling.models.isolated_face.IsolatedFaceAnalyzer",SlowClosingProvider)
    Image.new("RGB",(128,128),(80,90,100)).save(tmp_path/"photo.jpg")
    worker=AnalysisWorker(tmp_path,CullingSettings())
    observations=[]
    worker.completed.connect(lambda rows: observations.append((closed.is_set(),worker.isRunning())))
    try:
        worker.start()
        qtbot.waitUntil(entered.is_set,timeout=10000)
        qtbot.wait(50)
        assert observations==[], "Completion was published before native cleanup"
        release.set()
        qtbot.waitUntil(lambda:len(observations)==1,timeout=10000)
        assert observations==[(True,False)]
    finally:
        release.set()
        worker.requestInterruption()
        worker.wait(10000)
