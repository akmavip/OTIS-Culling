from hashlib import sha256

from otis_culling.app import MainWindow
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.culling.scenes import KEY, relation_label
from otis_culling.desktop.scene_review import SceneReviewDialog
from otis_culling.engine import PhotoAnalysis


def test_switch_named_representative_atomically_undo_and_reopen(qtbot,tmp_path):
    root=tmp_path/'source'; root.mkdir()
    rows=[]
    for key,name in [('a','CameraA/DSC.JPG'),('b','CameraB/DSC.JPG'),('c','other.JPG')]:
        path=root/name; path.parent.mkdir(exist_ok=True); path.write_bytes(b'identical family')
        r=PhotoAnalysis(PhotoAsset(key,path,root,name),PhotoDecision(key),sharpness=100 if key=='b' else 50,
                        phash=bytes(32),color_signature=(0.,0.,0.))
        r.source_fingerprints[str(path)]={'sha256':sha256(path.read_bytes()).hexdigest(),
            'mtime_ns':path.stat().st_mtime_ns,'size_bytes':path.stat().st_size}
        rows.append(r)
    settings=CullingSettings(workflow_version=3)
    DuplicateService().apply_groups(rows,settings)
    win=MainWindow(data_dir=tmp_path/'data'); qtbot.addWidget(win)
    win.settings=settings; win.model.replace(rows)
    run=win.session_catalog.record_run(root,None,source_mode='JPG_PLUS_RAW',records=rows,settings=settings)
    win._active_catalog_run_id=run.run_id
    win.analysis_finished=True
    assert 'CameraB/DSC.JPG' in relation_label(rows[2])
    dialog=SceneReviewDialog(rows, group_id=rows[0].decision.group_id, initial_asset_id='a',
        current_records=lambda:win.model.analyses,on_representative=win.choose_representative,
        on_set_decision=win.set_manual_choice,on_undo=win.undo_review,on_redo=win.redo_review,parent=win)
    qtbot.addWidget(dialog); dialog.show()
    assert dialog.partner.currentData()=='b'
    dialog.choose.click()
    for records in (rows, win.session_catalog.load_run(run.run_id)):
        assert [r.asset.asset_id for r in records if r.decision.is_kept]==['a']
        assert all(r.quality_evidence[KEY]['representative_id']=='a' for r in records)
        assert 'CameraA/DSC.JPG' in relation_label(records[2])
    assert len([r for r in rows if r.decision.override is not None])==1
    win.undo_review()
    restored=win.session_catalog.load_run(run.run_id)
    assert all(r.quality_evidence[KEY]['representative_id']=='b' for r in restored)
    assert sum(r.decision.is_kept for r in restored)==1
    assert win.session_catalog.list_runs()[0].kept==1
    win.redo_review()
    assert 'CameraA/DSC.JPG' in relation_label(win.session_catalog.load_run(run.run_id)[2])
    dialog.close(); win.close()
