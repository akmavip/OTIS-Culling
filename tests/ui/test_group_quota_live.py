"""CM11 group quota controls must update actual duplicate recommendations."""
from PIL import Image
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.app import MainWindow
from otis_culling.desktop.group_review import GroupReviewDialog
from otis_culling.sources.fingerprints import capture_source_fingerprints


def _records(root):
    records=[]
    for i in range(7):
        path=root/(f"photo{i}.jpg")
        Image.new("RGB", (32, 24), (30, 40, 50)).save(path)
        asset=PhotoAsset(str(i),path,root,path.name,captured_at=100)
        rec=PhotoAnalysis(asset,PhotoDecision(str(i)),status="OK")
        rec.phash=b"\x00"*32
        rec.color_signature=(30.,40.,50.,2.,2.,2.)
        rec.sharpness=i+1
        rec.source_fingerprints = capture_source_fingerprints((path,))
        records.append(rec)
    return records


def test_quota_count_changes_real_recommendations_without_losing_manual_review(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(window)
    source = tmp_path / "photos"
    source.mkdir()
    records=_records(source)
    from otis_culling.culling.groups import DuplicateService
    DuplicateService().apply_groups(records,window.settings)
    window.source_folder = source
    window.preview_complete = True
    window._analysis_done(records)
    assert window.analysis_finished and window._active_catalog_run_id
    assert sum(r.decision.is_kept for r in window.model.analyses)==3
    window.set_manual_choice("0",True)
    group=records[0].decision.group_id
    dialog=GroupReviewDialog(
        window.model.analyses,group_id=group,
        keep_percent=window.settings.keep_percent,
        keep_count=window.settings.keep_count,
        on_quota=window.apply_group_quota,
    )
    qtbot.addWidget(dialog)
    dialog.quota_type.setCurrentText("COUNT")
    dialog.keep_count.setValue(1)
    dialog.apply_quota()
    assert window.settings.keep_policy=="COUNT"
    assert window.settings.keep_count==1
    assert window.model.find("0").decision.is_kept
    assert sum(r.decision.auto_keep for r in window.model.analyses)==1
    saved = window.session_catalog.load_run(window._active_catalog_run_id)
    assert sum(r.decision.auto_keep for r in saved) == 1
    assert next(r for r in saved if r.asset.asset_id == "0").decision.override is True
    dialog.close()
    window.close()
