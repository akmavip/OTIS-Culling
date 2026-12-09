"""Background copy UI: confirmed plan identity and non-blocking shutdown."""
import sqlite3
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from PIL import Image
from PySide6.QtCore import QThread, Qt
from PySide6.QtWidgets import QMessageBox, QDialog
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.desktop import background_tasks
from otis_culling.sources.fingerprints import capture_source_fingerprints


def fixture(tmp_path):
    root = tmp_path/"album"
    root.mkdir()
    path = root/"a.jpg"
    Image.new("RGB", (64,48), "red").save(path)
    row = PhotoAnalysis(PhotoAsset("a",path,root,path.name),PhotoDecision("a"),status="OK")
    row.source_fingerprints = capture_source_fingerprints((path,))
    return root, row


def test_confirmed_dialog_hands_exact_plan_to_manager_and_closes(qtbot,tmp_path,monkeypatch):
    root,row=fixture(tmp_path)
    submitted=[]
    manager=SimpleNamespace(submit_copy=lambda p,j,**kw: submitted.append((p,j,kw)) or "job")
    dialog=TransferPlanDialog(source_root=root,records=[row],app_data_dir=tmp_path/"app",
                              run_id="saved",task_manager=manager)
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"out"))
    assert dialog.preview_plan()
    preview=dialog.plan
    monkeypatch.setattr(QMessageBox,"question",lambda *args: QMessageBox.StandardButton.Yes)
    assert dialog.confirm_copy()
    assert dialog.result()==QDialog.DialogCode.Accepted
    assert submitted[0][0] is preview
    assert submitted[0][2]=={"run_id":"saved"}
    assert dialog.copy_worker is None


def test_conflict_keeps_preview_open(qtbot,tmp_path,monkeypatch):
    root,row=fixture(tmp_path)
    dialog=TransferPlanDialog(source_root=root,records=[row],app_data_dir=tmp_path/"app",
        task_manager=SimpleNamespace(submit_copy=lambda *args,**kw:None))
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"out"))
    assert dialog.preview_plan()
    original=dialog.plan
    monkeypatch.setattr(QMessageBox,"question",lambda *args: QMessageBox.StandardButton.Yes)
    assert not dialog.confirm_copy()
    assert dialog.plan is original
    assert dialog.result()!=QDialog.DialogCode.Accepted
    assert "xung \u0111\u1ed9t" in dialog.summary_label.text()


class GatedCopy(QThread):
    def __init__(self,plan,journal_root,parent=None):
        super().__init__(parent)
        self.plan=plan
        self.release=Event()
        self.entered=Event()
        self.outcome=None
        self.interrupted=False

    def requestInterruption(self):
        self.interrupted=True
        super().requestInterruption()

    def run(self):
        self.entered.set()
        self.release.wait(8)
        self.outcome=SimpleNamespace(status="COMMITTED",copied=("a.jpg",),diagnostic="")


class GatedReader(QThread):
    def run(self):
        while not self.isInterruptionRequested():
            self.msleep(10)


def test_close_waits_for_copy_and_reader_without_interrupting_copy(qtbot,tmp_path,monkeypatch):
    monkeypatch.setattr(background_tasks,"CopyWorker",GatedCopy)
    root,row=fixture(tmp_path)
    out=tmp_path/"out";out.mkdir()
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    w.show()
    plan=SimpleNamespace(tx_id="copy",source_root=root,dest_root=out,members=(),mode="COPY")
    assert w.task_manager.submit_copy(plan,tmp_path/"j",run_id="saved")
    copy,=w.task_manager.active_jobs()
    qtbot.waitUntil(copy.entered.is_set)
    reader=GatedReader(w)
    w._analysis_worker=reader
    reader.start()
    qtbot.waitUntil(reader.isRunning)
    try:
        w.close()
        assert w._close_after_tasks and w.isVisible()
        assert reader.isInterruptionRequested()
        assert not copy.interrupted
        assert not w._review_history_closed
        copy.release.set()
        qtbot.waitUntil(lambda:not w.isVisible(),timeout=6000)
        assert reader.isFinished()
        assert not w.task_manager.running()
        assert w._review_history_closed
        assert not copy.interrupted
    finally:
        copy.release.set()
        reader.requestInterruption()
        qtbot.waitUntil(lambda:not w.task_manager.running() and reader.isFinished(),timeout=6000)
        w.close()


def test_bell_and_toast_open_original_destination_not_current_settings(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    w.show()
    try:
        out=tmp_path/"original-out";out.mkdir()
        opened=[]
        from PySide6.QtGui import QDesktopServices
        monkeypatch.setattr(QDesktopServices,"openUrl",lambda url: opened.append(Path(url.toLocalFile())) or True)
        event=w.task_manager.notify(kind="copy",status="COMMITTED",run_id="a",dest=str(out),copied=3)
        w._task_finished(event)
        assert w.task_manager.unread_count()==1
        assert w.notification_toast.isVisible()
        assert w.notification_toast.geometry().right()==w.width()-17
        w.notification_bell.menu().aboutToShow.emit()
        w.notification_bell.menu().actions()[0].trigger()
        assert opened==[out]
        assert w.task_manager.unread_count()==0
        partial=w.task_manager.notify(kind="copy",status="PARTIAL",run_id="a",dest=str(out),copied=1)
        w._task_finished(partial)
        qtbot.mouseClick(w.notification_toast,Qt.MouseButton.LeftButton)
        assert opened==[out]
        event=w.task_manager.notify(kind="copy",status="COMMITTED",run_id="a",dest=str(out),copied=3)
        w._task_finished(event)
        qtbot.waitUntil(lambda:not w.notification_toast.isVisible(),timeout=6000)
    finally:
        w.close()


def test_recovery_is_blocked_by_copy_source_lock(qtbot,tmp_path,monkeypatch):
    monkeypatch.setattr(background_tasks,"CopyWorker",GatedCopy)
    root,row=fixture(tmp_path)
    from otis_culling.transfers.plan import prepare_copy_plan
    p=prepare_copy_plan(root,tmp_path/"out",["a.jpg"])
    db=sqlite3.connect(":memory:")
    manager=background_tasks.TaskManager(db)
    assert manager.submit_copy(p,tmp_path/"j",run_id="r")
    dialog=None
    try:
        dialog=TransferPlanDialog(source_root=None,records=[],app_data_dir=tmp_path/"app",task_manager=manager)
        qtbot.addWidget(dialog)
        monkeypatch.setattr(dialog.move_service,"inventory",lambda:{p.tx_id:(p,"COPY_INTERRUPTED")})
        dialog._refresh_recovery()
        monkeypatch.setattr(QMessageBox,"question",lambda *args: QMessageBox.StandardButton.Yes)
        assert not dialog._confirm_recovery(True)
        assert dialog.copy_worker is None
    finally:
        manager.active_jobs()[0].release.set()
        qtbot.waitUntil(lambda:not manager.running(),timeout=6000)
        db.close()
        if dialog is not None:
            dialog.close()


def test_independent_history_can_open_while_copy_owns_other_album(qtbot,tmp_path,monkeypatch):
    monkeypatch.setattr(background_tasks,"CopyWorker",GatedCopy)
    source,row=fixture(tmp_path)
    second=tmp_path/"second"; second.mkdir()
    path=second/"b.jpg"; Image.new("RGB",(32,24),"blue").save(path)
    other=PhotoAnalysis(PhotoAsset("b",path,second,path.name),PhotoDecision("b"),status="OK")
    other.source_fingerprints=capture_source_fingerprints((path,))
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    w.source_folder=second
    w._analysis_done([other])
    entry=w.session_catalog._entry(w._active_catalog_run_id)
    dest=tmp_path/"out"; dest.mkdir()
    plan=SimpleNamespace(tx_id="copy-independent",source_root=source,dest_root=dest,members=(),mode="COPY")
    assert w.task_manager.submit_copy(plan,tmp_path/"j",run_id="other-run")
    copy,=w.task_manager.active_jobs()
    try:
        qtbot.waitUntil(copy.entered.is_set)
        w.reopen_history_entry(entry)
        qtbot.waitUntil(lambda:w.model.find("b") is not None and not w._active_workers(),timeout=10000)
        assert w.task_manager.running()
        assert w._active_catalog_run_id==entry.run_id
        assert copy.plan.source_root==source and copy.plan.dest_root==dest
        event=w.task_manager.notify(kind="analysis",status="COMMITTED",run_id=entry.run_id)
        w._activate_notification(event)
        qtbot.waitUntil(lambda:not w._active_workers(),timeout=10000)
        assert w._active_catalog_run_id==entry.run_id
    finally:
        copy.release.set()
        qtbot.waitUntil(lambda:not w.task_manager.running(),timeout=6000)
        w.close()


def test_recovery_reservation_releases_after_real_worker_finishes(qtbot,tmp_path,monkeypatch):
    from otis_culling.transfers.copy_transaction import VerifiedCopyService
    from otis_culling.transfers.plan import prepare_copy_plan
    source,row=fixture(tmp_path)
    plan=prepare_copy_plan(source,tmp_path/"out",["a.jpg"])
    data=tmp_path/"app"
    def interrupt(stage,member):
        if stage=="PUBLISHED":
            raise OSError("synthetic interruption")
    outcome=VerifiedCopyService(data/"transfer_journals",fault_hook=interrupt).commit(plan)
    assert outcome.status=="PARTIAL"
    db=sqlite3.connect(":memory:")
    manager=background_tasks.TaskManager(db)
    dialog=TransferPlanDialog(source_root=None,records=[],app_data_dir=data,task_manager=manager)
    qtbot.addWidget(dialog)
    try:
        monkeypatch.setattr(QMessageBox,"question",lambda *a: QMessageBox.StandardButton.Yes)
        assert dialog._confirm_recovery(True)
        assert manager.running()
        assert manager.conflicts(plan)
        qtbot.waitUntil(lambda:dialog.recovery_result is not None and not manager.running(),timeout=15000)
        assert dialog.recovery_result.status=="COMMITTED"
        assert not manager.conflicts(plan)
        assert plan.members[0].source_path.read_bytes()==plan.members[0].destination_path.read_bytes()
    finally:
        qtbot.waitUntil(lambda:not manager.running(),timeout=15000)
        dialog.close()
        db.close()
