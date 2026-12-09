from pathlib import Path

import pytest

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _record(asset_id, *, issues, keep):
    path = Path(asset_id + '.jpg')
    return PhotoAnalysis(PhotoAsset(asset_id, path, path.parent, path.name),
                         PhotoDecision(asset_id, issues=set(issues), auto_keep=keep))


@pytest.fixture
def review(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / 'state')
    qtbot.addWidget(window)
    window.show()
    window.model.replace([
        _record('closed', issues=['EYES_CLOSED'], keep=False),
        _record('down', issues=['HEAD_DOWN_EYE'], keep=True),
        _record('both', issues=['EYES_CLOSED', 'HEAD_DOWN_EYE'], keep=False),
        _record('blur', issues=['BLUR'], keep=False),
    ])
    window._refresh_counters()
    return window


def _visible(model):
    return [model.get(model.index(row, 0)).asset.asset_id for row in range(model.rowCount())]


def test_eye_results_chip_unifies_evidence_and_respects_review_outcomes(review):
    chip = review.issue_buttons['EYES_CLOSED']
    assert chip.text() == chip.accessibleName() == 'Mắt 3'
    assert review.rej_btn.text() == 'Lỗi 3'
    assert review.keep_btn.text() == 'Đạt 1'
    review.rej_btn.click()
    chip.click()
    assert _visible(review.model) == ['closed', 'both']
    review.keep_btn.click()
    assert _visible(review.model) == ['down']
    assert review.model.find('down').decision.issues == {'HEAD_DOWN_EYE'}


def test_live_closed_eyes_lane_and_returning_results_chip_keep_their_meanings(review, qtbot):
    lane = review.live_lanes
    lane.start('eye-run', 1)
    lane.load_results(review.model.analyses, run_id='eye-run', generation=1)
    lane.show()
    lane.lane_buttons['EYES_CLOSED'].click()
    assert lane.visible_asset_ids() == ('closed', 'both')
    assert lane.strips['EYES_CLOSED'].count_label.text() == '2 ảnh'
    lane.hide()
    chip = review.issue_buttons['EYES_CLOSED']
    qtbot.waitUntil(chip.isVisible)
    assert chip.text() == 'Mắt 3'
    assert chip.isChecked()
    assert _visible(review.model) == ['closed', 'down', 'both']


def test_single_kept_moment_with_eye_warning_is_visible_for_review(review):
    review.model.replace([_record('only', issues=['EYES_CLOSED'], keep=True)])
    review._refresh_counters()
    review.keep_btn.click()
    review.issue_buttons['EYES_CLOSED'].click()
    assert _visible(review.model) == ['only']
    assert review.model.find('only').decision.auto_keep
