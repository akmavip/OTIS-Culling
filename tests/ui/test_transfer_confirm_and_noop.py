"""CM15: transfer button intentionally blocked until full user-confirmed UI gate."""
from PySide6.QtWidgets import QMessageBox
from otis_culling.app import MainWindow


def test_transfer_ui_refuses_unaudited_move(qtbot,monkeypatch,tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    source=root/"portrait.jpg"
    source.write_bytes(b"valuable original")
    seen=[]
    monkeypatch.setattr(QMessageBox,"information",lambda *args:seen.append(args))
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    window._transfer_blocked()
    assert seen
    assert source.read_bytes()==b"valuable original"
