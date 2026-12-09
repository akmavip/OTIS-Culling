"""Exercise real process/pipe lifetime when a responsive provider is closing."""
import json
import multiprocessing
from multiprocessing import shared_memory
import time

import numpy as np

from otis_culling.models.isolated_face import IsolatedFaceAnalyzer


def _provider_peer(connection, processing, marker, cleanup_s, reply_bytes):
    """Only the native computation is replaced; IPC/process ownership is real."""
    segment = None
    observed = {"closed": False}
    try:
        connection.send(("ready", None))
        while True:
            message = connection.recv()
            if message[0] == "close":
                break
            _, name, shape = message
            segment = shared_memory.SharedMemory(name=name)
            frame = np.ndarray(tuple(shape), dtype=np.uint8, buffer=segment.buf)
            observed["first_pixel"] = int(frame[0, 0, 0])
            del frame
            processing.set()
            connection.send(("result", {
                "eye_status": "NO_FACE", "issues": [], "face_count": 0,
                "face_regions": [], "model_provider": "CPU",
                "diagnostics": ["x" * reply_bytes] if reply_bytes else [],
            }))
            segment.close()
            segment = None
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        if segment is not None:
            segment.close()
        time.sleep(cleanup_s)
        observed["closed"] = True
        marker.write_text(json.dumps(observed), encoding="utf-8")
        connection.close()


def _connected_provider(tmp_path, *, cleanup_s=0.0, reply_bytes=0):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    processing = context.Event()
    marker = tmp_path / "provider-cleanup.json"
    process = context.Process(
        target=_provider_peer,
        args=(child, processing, marker, cleanup_s, reply_bytes),
        daemon=True,
    )
    process.start()
    child.close()
    assert parent.poll(10.0), "Provider never reached its protocol loop"
    assert parent.recv() == ("ready", None)
    analyzer = IsolatedFaceAnalyzer(None)
    analyzer.available = True
    analyzer._process = process
    analyzer._connection = parent
    return analyzer, process, processing, marker


def test_close_waits_for_responsive_cleanup_instead_of_terminating(tmp_path):
    # Native provider teardown can outlast the old fixed 0.5-second join.
    analyzer, process, _, marker = _connected_provider(tmp_path, cleanup_s=0.8)
    try:
        started = time.monotonic()
        analyzer.close()
        assert time.monotonic() - started < 4.0
        assert not process.is_alive()
        assert process.exitcode == 0, "Responsive cleanup was forcibly terminated"
        assert json.loads(marker.read_text(encoding="utf-8"))["closed"] is True
    finally:
        analyzer.close()


def test_cancel_pending_reply_releases_pipe_without_killing_responsive_child(tmp_path):
    # A child blocked publishing a reply must be allowed to unwind its frame.
    analyzer, process, processing, marker = _connected_provider(
        tmp_path, reply_bytes=512 * 1024,
    )
    checks = 0

    def cancel_after_child_opens_frame():
        nonlocal checks
        checks += 1
        if checks == 1:
            return False
        assert processing.wait(5.0), "Child did not open the in-flight frame"
        return True

    analyzer.should_cancel = cancel_after_child_opens_frame
    frame = np.full((128, 128, 3), 37, dtype=np.uint8)
    try:
        started = time.monotonic()
        result = analyzer.analyze(frame)
        assert result["diagnostics"] == ["MODEL_WORKER_CANCELLED"]
        assert result["eye_status"] == "UNKNOWN"
        assert time.monotonic() - started < 4.0
        assert not process.is_alive()
        assert process.exitcode == 0, "A pending reply prevented cooperative exit"
        observed = json.loads(marker.read_text(encoding="utf-8"))
        assert observed == {"closed": True, "first_pixel": 37}
    finally:
        analyzer.close()
