from pathlib import Path

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.review_order import review_order
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def photo(key, when, **relation):
    root = Path(key)
    row = PhotoAnalysis(PhotoAsset(key, root/"same.JPG", root, "same.JPG", captured_at=when),
                        PhotoDecision(key, group_id="scene" if relation else None), status="OK")
    if relation:
        row.quality_evidence["burst_v3"] = relation
    return row


def test_related_order_and_direct_context_keep_membership_separate():
    child = photo("dup", 1, representative_id="rep", state="CONFIRMED")
    rep = photo("rep", 4, representative_id="rep", state="CONFIRMED")
    donor = photo("donor", 3, peer_id="peer", state="VARIANT")
    peer = photo("peer", 5, peer_id="donor", state="VARIANT")
    single = photo("single", 2)
    rep.quality_evidence["merge_plan_v3"] = dict(base="rep", assignments=[dict(donor="donor")])
    rows = [peer, single, child, donor, rep]
    assert [r.asset.asset_id for r in review_order(rows)[0]] == ["rep", "dup", "donor", "peer", "single"]
    filtered, context = review_order(rows, lambda r:r is donor)
    assert {r.asset.asset_id for r in filtered} == {"rep", "donor", "peer"}
    assert context == {"rep", "peer"}
    assert [r.asset.asset_id for r in rows] == ["peer", "single", "dup", "donor", "rep"]


def test_late_peer_keeps_current_and_does_not_join_filter(qtbot):
    model = PhotoListModel()
    anchor = photo("a", 2, state="VARIANT", peer_id="b")
    anchor.decision.issues.add("EYE_UNCERTAIN")
    model.replace([anchor, photo("single", 1)])
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    model.set_issue("EYE_UNCERTAIN")
    grid.setCurrentIndex(model.visible_index("a"))
    model.append(photo("b", 1, state="VARIANT", peer_id="a"))
    assert grid.currentIndex().data() == "same.JPG"
    assert model.get(grid.currentIndex()) is anchor
    assert model.context_ids == {"b"}
    assert sum(model._accept(r) for r in model.analyses) == 1
