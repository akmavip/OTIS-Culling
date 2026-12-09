"""Pinned roots are a lazy folder list, not a source selection gesture."""
from pathlib import Path
import os
from PySide6.QtCore import Qt
from otis_culling.app import MainWindow

ROLE = Qt.ItemDataRole.UserRole


def setup(qtbot, tmp_path, monkeypatch):
    root = tmp_path / "pin"
    root.mkdir()
    w = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(w)
    w.set_source_folder(root)
    folders = w.otis_actions.folders
    folders.toggle_pin()
    folders.set_tab(True)
    calls = []
    monkeypatch.setattr(w, "_select_active_source", calls.append)
    w.show()
    return w, folders, root, calls


def test_pin_click_expand_collapse_and_explicit_open(qtbot, tmp_path, monkeypatch):
    w, f, root, calls = setup(qtbot, tmp_path, monkeypatch)
    (root / "a" / "a1").mkdir(parents=True)
    (root / "b").mkdir()
    (root / ".hidden").mkdir()
    (root / "file.txt").touch()
    scans = []
    original = os.scandir
    def scan(path):
        scans.append(Path(path))
        return original(path)
    monkeypatch.setattr(os, "scandir", scan)
    try:
        item = f.results.item(0)
        f.results.itemClicked.emit(item)
        assert calls == []
        f.toggle_pin_row(item)
        assert f.results.count() == 3
        assert scans == [root]
        assert f.results.item(1).data(ROLE) == str(root / "a")
        assert f.results.item(1).data(ROLE+1) == 1
        f.toggle_pin_row(f.results.item(1))
        assert scans == [root, root/"a"]
        assert f.results.item(2).data(ROLE) == str(root/"a"/"a1")
        assert f.results.item(2).data(ROLE+1) == 2
        f.toggle_pin_row(item)
        assert f.results.count() == 1
        assert not calls
        f.results.setCurrentRow(0)
        f.open_current_pin()
        assert calls == [root]
    finally:
        w.close()


def test_pin_pagination_and_more_never_open_source(qtbot, tmp_path, monkeypatch):
    w, f, root, calls = setup(qtbot, tmp_path, monkeypatch)
    for i in range(201):
        (root / f"child-{i:03}").mkdir()
    try:
        f.toggle_pin_row(f.results.item(0))
        assert f.results.count() == 202
        more = f.results.item(201)
        assert more.data(ROLE) is None
        f.results.setCurrentItem(more)
        f.open_current_pin()
        assert not calls
        assert f.results.count() == 202
        assert f.results.item(201).data(ROLE) == str(root/"child-200")
        assert len({f.results.item(i).data(ROLE) for i in range(f.results.count())}) == 202
        f.toggle_pin_row(f.results.item(0))
        assert f.results.count() == 1
    finally:
        w.close()


def test_pin_scan_error_leaves_root_collapsed(qtbot, tmp_path, monkeypatch):
    w, f, root, calls = setup(qtbot, tmp_path, monkeypatch)
    def denied(path):
        raise PermissionError("denied")
    monkeypatch.setattr(os, "scandir", denied)
    try:
        f.toggle_pin_row(f.results.item(0))
        assert f.results.count() == 1
        assert not f.results.item(0).data(ROLE+2)
        assert str(root) in w.status_label.text()
        assert not calls
    finally:
        w.close()


def test_pin_enter_opens_only_current_row(qtbot, tmp_path, monkeypatch):
    w, f, root, calls = setup(qtbot, tmp_path, monkeypatch)
    (root / "child").mkdir()
    try:
        f.toggle_pin_row(f.results.item(0))
        f.results.setCurrentRow(1)
        f.results.setFocus()
        qtbot.keyClick(f.results, Qt.Key.Key_Return)
        assert calls == [root/"child"]
    finally:
        w.close()


def test_junction_is_not_a_child(qtbot, tmp_path, monkeypatch):
    import subprocess
    w, f, root, calls = setup(qtbot, tmp_path, monkeypatch)
    (root/"real").mkdir()
    # A Windows directory junction does not require elevation, unlike symlinks.
    junction = root/"cycle"
    made = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(root)],
                          capture_output=True)
    assert made.returncode == 0, made.stderr
    try:
        f.toggle_pin_row(f.results.item(0))
        assert f.results.count() == 2
        assert f.results.item(1).data(ROLE) == str(root/"real")
        assert not calls
    finally:
        # rmdir removes the junction itself, never its target.
        os.rmdir(junction)
        w.close()
