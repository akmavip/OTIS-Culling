"""UI manual review history in WAL, reversible across process restart."""
from otis_culling.desktop.review_controller import ReviewHistory


def test_multiple_manual_reviews_undo_redo_and_redo_invalidation(tmp_path):
    path=tmp_path/"appdata"/"review_actions.db"
    history=ReviewHistory(path)
    history.record("asset1",None,False)
    history.record("asset2",None,True)
    assert history.undo()==("asset2",None)
    history.close()
    history=ReviewHistory(path)
    assert history.redo()==("asset2",True)
    assert history.undo()==("asset2",None)
    history.record("asset2",None,False)
    assert history.redo() is None
    assert history.undo()==("asset2",None)
    assert history.undo()==("asset1",None)
    assert history.undo() is None
    history.close()
