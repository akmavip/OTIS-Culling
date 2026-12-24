"""Evidence counts match the rows available in the active outcome filter."""

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def item(root, asset_id, issues):
    from PIL import Image
    path = root / (asset_id + ".jpg")
    Image.new("RGB", (20, 20)).save(path)
    return PhotoAnalysis(PhotoAsset(asset_id, path, root, path.name),
                         PhotoDecision(asset_id, issues=set(issues), auto_keep=False), status="OK")


def chip(window, label):
    return next(button for button in window.issue_buttons.values()
                if (button.text() == label or button.text().startswith(label + " ")))


def test_two_hard_issues_count_one_reject_and_one_in_each_visible_chip(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.source_folder = tmp_path
    window._analysis_done([item(tmp_path, "both", {"BLUR", "EYES_CLOSED"})])
    assert window.analysis_finished, window.last_error
    assert window.rej_btn.text() == "Bỏ 1"
    assert window.keep_btn.text() == "Đạt 0"
    assert chip(window, "Mờ / rung").text() == "Mờ / rung 1"
    assert chip(window, "Mắt").text() == "Mắt 1"
    assert chip(window, "Trùng").text() == "Trùng / cùng khoảnh khắc 0"
    for label in ("Mờ / rung", "Mắt", "Trùng"):
        assert chip(window, label).accessibleName() == chip(window, label).text()
    window.close()


def test_issue_chip_counts_keep_unique_membership_across_filters_and_manual_keep(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.source_folder = tmp_path
    window._analysis_done([
        item(tmp_path, "both", {"BLUR", "BLUR_SUSPECTED_GLOBAL", "EYES_CLOSED"}),
        item(tmp_path, "duplicate", {"DUPLICATE"}),
    ])
    assert window.analysis_finished, window.last_error
    assert window.rej_btn.text() == "Bỏ 2"
    window.set_filter("KEEP")
    window.set_issue_filter("DUPLICATE")
    assert window.model.rowCount() == 0
    assert [chip(window, label).text() for label in ("Mờ / rung", "Mắt", "Trùng")] == [
        "Mờ / rung 0", "Mắt 0", "Trùng / cùng khoảnh khắc 0",
    ]
    window.set_manual_choice("both", True)
    assert window.rej_btn.text() == "Bỏ 1" and window.keep_btn.text() == "Đạt 1"
    assert [chip(window, label).text() for label in ("Mờ / rung", "Mắt", "Trùng")] == [
        "Mờ / rung 1", "Mắt 1", "Trùng / cùng khoảnh khắc 0",
    ]
    assert window.model.find("both").decision.issues == {"BLUR", "BLUR_SUSPECTED_GLOBAL", "EYES_CLOSED"}
    window.close()


def test_editorial_group_is_filterable_and_eye_evidence_does_not_request_manual_review(qtbot,tmp_path):
    from otis_culling.desktop.issue_presentation import issue_badges
    w=MainWindow(data_dir=tmp_path/'ui')
    qtbot.addWidget(w)
    w.source_folder = tmp_path
    spare=item(tmp_path, 'spare',{'SAME_MOMENT','EYE_UNCERTAIN'})
    spare.quality_evidence['policy_result']=dict(action='reject',winning='SAME_MOMENT')
    w._analysis_done([spare])
    assert w.analysis_finished, w.last_error
    assert 'SAME_MOMENT' not in w.issue_buttons
    assert w.model.rowCount()==1
    assert w.rej_btn.text()=='Bỏ 1'
    badges={b.code:b.label for b in issue_badges(spare.decision.issues)}
    assert badges['SAME_MOMENT']=='Trùng'
    assert 'duyệt' not in badges['EYE_UNCERTAIN'].lower()
    w.close()
