"""Task ownership: the verified COPY plan outlives its dialog, locks outlive run()."""
from pathlib import Path
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QThread, Signal
from otis_culling.desktop import background_tasks


class FakeWorker(QThread):
    completed = Signal(object)
    status = "COMMITTED"

    def __init__(self, plan, journal_root, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.journal_root = journal_root
        self.release = Event()
        self.entered = Event()
        self.outcome = None
        self.result_status = FakeWorker.status

    def run(self):
        self.entered.set()
        self.completed.emit(None)  # deliberately before native completion
        self.release.wait(5)
        self.outcome = SimpleNamespace(status=self.result_status, copied=("a",), diagnostic="")


def plan(tmp, tx="t1", source="src", dest="out", **kw):
    return SimpleNamespace(source_root=tmp/source, dest_root=tmp/dest,
                           tx_id=tx, members=[], mode="COPY", **kw)


@pytest.fixture
def manager(qtbot, monkeypatch):
    monkeypatch.setattr(background_tasks, "CopyWorker", FakeWorker)
    db = sqlite3.connect(":memory:")
    tasks = background_tasks.TaskManager(db)
    try:
        yield tasks, db
    finally:
        for worker in tasks.active_jobs():
            worker.release.set()
        qtbot.waitUntil(lambda: not tasks.running(), timeout=6000)
        db.close()


def test_copy_job_runs_alone_per_destination_and_reports(manager, qtbot, tmp_path):
    tasks, _ = manager
    p = plan(tmp_path)
    events = []
    tasks.taskFinished.connect(events.append)
    job = tasks.submit_copy(p, tmp_path/"j", run_id="r1")
    assert job and tasks.running()
    worker, = tasks.active_jobs()
    qtbot.waitUntil(worker.entered.is_set)
    assert tasks.running() and not events  # early completed is not finished
    assert tasks.submit_copy(p, tmp_path/"j", run_id="r1") is None
    p.members.append("changed")
    p.dest_root = tmp_path/"different"
    assert worker.plan.members == [] and worker.plan.dest_root == tmp_path/"out"
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000):
        worker.release.set()
    assert not tasks.running()
    assert len(events) == 1 and events[0]["status"] == "COMMITTED"
    assert events[0]["dest"] == str(tmp_path/"out") and events[0]["run_id"] == "r1"
    assert events[0]["copied"] == 1
    assert tasks.unread_count() == 1
    tasks.mark_read(tasks.notifications()[0]["id"])
    assert tasks.unread_count() == 0


def test_paths_and_recovery_reservations(manager, qtbot, tmp_path):
    tasks, _ = manager
    p = plan(tmp_path)
    assert tasks.submit_copy(p, tmp_path/"j", run_id="r")
    assert tasks.conflicts(plan(tmp_path, "t2", dest="out/child"))
    assert tasks.conflicts(plan(tmp_path, "t2", source="out", dest="another"))
    assert tasks.conflicts(plan(tmp_path, "t2", source="other", dest="SRC/child"))
    assert tasks.conflicts(plan(tmp_path, "t2", source="other", dest="."))
    assert tasks.conflicts(plan(tmp_path, "t1", source="other", dest="another"))
    assert not tasks.conflicts(plan(tmp_path, "t2", dest="out-sibling"))
    assert not tasks.reserve_recovery("recover", [tmp_path/"src"])
    assert tasks.reserve_recovery("recover", [tmp_path/"unrelated"])
    assert tasks.conflicts(plan(tmp_path, "t2", source="unrelated", dest="out2"))
    tasks.release_recovery("recover")
    assert tasks.submit_copy(plan(tmp_path, "t2", dest="out2"), tmp_path/"j", run_id="r2")
    assert len(tasks.active_jobs()) == 2
    for worker in tasks.active_jobs():
        worker.release.set()
    qtbot.waitUntil(lambda: not tasks.running(), timeout=5000)
    assert tasks.unread_count() == 2


def test_multi_root_children_and_recovery_are_checked(manager, tmp_path):
    tasks, _ = manager
    p = plan(tmp_path, raw_root=tmp_path/"raw",
             plans=(plan(tmp_path,"child",source="raw",dest="out/RAW"),))
    assert tasks.reserve_recovery("recovery", p)
    assert tasks.conflicts(plan(tmp_path,"new",source="raw",dest="other"))
    assert tasks.conflicts(plan(tmp_path,"child",source="other",dest="else"))
    assert not tasks.conflicts(plan(tmp_path,"new",source="other",dest="else"))
    tasks.release_recovery("recovery")
    assert not tasks.conflicts(p)


def test_partial_and_db_failure_never_falsify_transaction_status(manager, qtbot, tmp_path):
    tasks, db = manager
    FakeWorker.status = "PARTIAL"
    try:
        assert tasks.submit_copy(plan(tmp_path), tmp_path/"j", run_id=None)
    finally:
        FakeWorker.status = "COMMITTED"
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000) as done:
        tasks.active_jobs()[0].release.set()
    assert done.args[0]["status"] == "PARTIAL" and done.args[0]["dest"] is None
    assert tasks.submit_copy(plan(tmp_path,"t2"), tmp_path/"j", run_id="r")
    db.execute("DROP TABLE otis_notifications")
    db.commit()
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000) as done:
        tasks.active_jobs()[0].release.set()
    assert done.args[0]["status"] == "COMMITTED"
    assert done.args[0]["notification_error"]
    assert not tasks.running()


def test_manager_stop_accepting_disallows_new_jobs_but_not_completion(manager, qtbot, tmp_path):
    tasks, _ = manager
    assert tasks.submit_copy(plan(tmp_path), tmp_path/"j", run_id="r")
    tasks.stop_accepting()
    assert tasks.submit_copy(plan(tmp_path,"t2",dest="out2"), tmp_path/"j",run_id="r") is None
    assert not tasks.reserve_recovery("recovery",[tmp_path/"other"])
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000):
        tasks.active_jobs()[0].release.set()
    assert not tasks.running()


def test_partial_counts_only_verified_journal_members(manager, qtbot, tmp_path):
    from otis_culling.transfers.journal import TransferJournal
    tasks, _ = manager
    FakeWorker.status = "PARTIAL"
    try:
        assert tasks.submit_copy(plan(tmp_path), tmp_path/"j", run_id=None)
    finally:
        FakeWorker.status = "COMMITTED"
    log = TransferJournal(tmp_path/"j", "t1")
    log.append("PREPARED")
    log.append("ITEM_VERIFIED", member="a")
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000) as done:
        tasks.active_jobs()[0].release.set()
    assert done.args[0]["copied"] == 1
    assert done.args[0]["dest"] is None


def test_actual_verified_copy_persists_notification(qtbot, tmp_path):
    from otis_culling.transfers.plan import prepare_copy_plan
    src = tmp_path/"source"
    src.mkdir()
    (src/"a.jpg").write_bytes(b"synthetic copy fixture")
    target = tmp_path/"out"
    p = prepare_copy_plan(src, target, ["a.jpg"])
    db = sqlite3.connect(tmp_path/"notifications.sqlite")
    tasks = background_tasks.TaskManager(db)
    try:
        with qtbot.waitSignal(tasks.taskFinished, timeout=5000) as done:
            assert tasks.submit_copy(p, tmp_path/"j", run_id="saved-run")
        assert done.args[0]["status"] == "COMMITTED"
        assert done.args[0]["copied"] == 1
        assert (target/"a.jpg").read_bytes() == (src/"a.jpg").read_bytes()
        assert tasks.notifications()[0]["run_id"] == "saved-run"
        tasks.mark_read(tasks.notifications()[0]["id"])
        assert tasks.unread_count() == 0
    finally:
        qtbot.waitUntil(lambda: not tasks.running(), timeout=6000)
        db.close()
    db = sqlite3.connect(tmp_path/"notifications.sqlite")
    try:
        restored = background_tasks.TaskManager(db)
        assert restored.notifications()[0]["status"] == "COMMITTED"
        assert restored.unread_count() == 0
    finally:
        db.close()


def test_read_conflict_only_blocks_write_overlap(manager, qtbot, tmp_path):
    tasks, _ = manager
    assert tasks.submit_copy(plan(tmp_path), tmp_path/"j", run_id="r")
    assert not tasks.conflicts_read([tmp_path/"src"])
    assert not tasks.conflicts_read([tmp_path/"independent"])
    assert tasks.conflicts_read([tmp_path/"out"/"child"])
    assert tasks.conflicts_read([tmp_path])
    with qtbot.waitSignal(tasks.taskFinished, timeout=5000):
        tasks.active_jobs()[0].release.set()
