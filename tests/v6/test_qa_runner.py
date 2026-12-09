"""Exercise the V6 entry point with real, exclusively test-owned processes."""
import json
import os
from pathlib import Path
import subprocess
import sys

import psutil


def test_deadline_stops_owned_tree_only(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import qa_v6

    root = tmp_path / "qa"
    monkeypatch.setattr(qa_v6, "QA_ROOT", root)
    control = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        probe = (
            "import faulthandler, os, subprocess, sys, time\n"
            "faulthandler.dump_traceback_later(2)\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(os.getpid(), child.pid, flush=True)\n"
            "time.sleep(60)\n"
        )
        assert qa_v6.main(["run", "--campaign", str(root / "test"), "--name", "probe",
                           "--timeout", "4", "--", sys.executable, "-c", probe]) == 124
        run = root / "test" / "runs" / "probe"
        receipt = json.loads((run / "receipt.json").read_text(encoding="utf-8"))
        root_pid, grandchild_pid = map(int, (run / "stdout.log").read_text().split())
        assert receipt["status"] == "TIMEOUT"
        assert receipt["exit_code"] not in (None, 0)
        assert receipt["remaining_owned_pids"] == []
        assert "Timeout" in (run / "stderr.log").read_text()
        assert receipt["identity"]["git_head"]
        owned = {entry["pid"]: entry["create_time"] for entry in receipt["owned_processes"]}
        assert {root_pid, grandchild_pid} <= owned.keys()
        assert control.pid not in owned
        assert control.poll() is None
        for pid, created in owned.items():
            if psutil.pid_exists(pid):
                try:
                    assert psutil.Process(pid).create_time() != created
                except psutil.NoSuchProcess:
                    pass
        assert Path(receipt["env_paths"]["TEMP"]).is_relative_to(run)
        assert os.environ.get("USERPROFILE") == qa_v6.child_env(
            run, unit=False).get("USERPROFILE")
    finally:
        descendants = psutil.Process(control.pid).children(recursive=True) if control.poll() is None else []
        for child in descendants:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        control.terminate()
        control.wait(timeout=5)
        psutil.wait_procs(descendants, timeout=3)
