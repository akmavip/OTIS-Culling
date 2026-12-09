"""CM13: GUI relink missing source roots using verified existing files."""
from PIL import Image
from PySide6.QtWidgets import QFileDialog
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.desktop.history_dialog import HistoryDialog


def test_history_gui_relink_is_verified_and_non_destructive(qtbot,monkeypatch,tmp_path):
    root=tmp_path/"old";root.mkdir()
    image=root/"a.jpg";Image.new("RGB",(64,48)).save(image)
    before=image.read_bytes()
    rec=PhotoAnalysis(PhotoAsset("a",image,root,"a.jpg"),
                      PhotoDecision("a"),status="OK")
    catalog=SessionCatalog(tmp_path/"app"/"runs.db")
    entry=catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[rec])
    moved=tmp_path/"new"
    root.rename(moved)
    dialog=HistoryDialog(catalog)
    qtbot.addWidget(dialog)
    assert dialog.selected_missing_source()
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",lambda *a:str(moved))
    assert dialog.relink_selected()
    assert not dialog.selected_missing_source()
    assert catalog.list_runs()[0].source_root==moved.resolve()
    assert (moved/"a.jpg").read_bytes()==before
    dialog.close()
    catalog.close()


def test_history_gui_relinks_both_missing_roots_in_one_operation(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    jpg_root, raw_root = tmp_path / "jpg", tmp_path / "raw"
    jpg_root.mkdir()
    raw_root.mkdir()
    primary, companion = jpg_root / "a.jpg", raw_root / "a.cr3"
    primary.write_bytes(b"jpg fixture")
    companion.write_bytes(b"raw fixture")
    rec = PhotoAnalysis(
        PhotoAsset("a", primary, jpg_root, primary.name, companions=(companion,)),
        PhotoDecision("a"),
        source_fingerprints=capture_source_fingerprints([primary, companion]),
    )
    catalog = SessionCatalog(tmp_path / "app" / "runs.db")
    entry = catalog.record_run(jpg_root, raw_root, source_mode="JPG_PLUS_RAW", records=[rec])
    new_jpg, new_raw = tmp_path / "new-jpg", tmp_path / "new-raw"
    jpg_root.rename(new_jpg)
    raw_root.rename(new_raw)
    dialog = HistoryDialog(catalog)
    qtbot.addWidget(dialog)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    cancelled = iter([str(new_jpg), ""])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: next(cancelled))
    assert not dialog.relink_selected()
    assert catalog.list_runs()[0] == entry

    choices = iter([str(new_jpg), str(new_raw)])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: next(choices))
    assert dialog.relink_selected()
    recovered = catalog.list_runs()[0]
    assert (recovered.source_root, recovered.raw_root) == (new_jpg, new_raw)
    assert (new_jpg / primary.name).read_bytes() == b"jpg fixture"
    assert (new_raw / companion.name).read_bytes() == b"raw fixture"
    dialog.close()
    catalog.close()
