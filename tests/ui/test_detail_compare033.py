from PIL import Image
from PySide6.QtWidgets import QLabel

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def photo(root, name, color):
    path = root / name
    Image.new("RGB", (600, 900), color).save(path)
    return PhotoAnalysis(PhotoAsset(name, path, root, name), PhotoDecision(name))


def open_detail(qtbot, rows, **options):
    dialog = PhotoDetailDialog(rows, start_asset_id=rows[0].asset.asset_id, **options)
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog


def test_kept_variant_shows_two_large_photos_and_only_expands_measurements_on_request(qtbot, tmp_path):
    current = photo(tmp_path, "DSC04597.png", "#dec3b8")
    peer = photo(tmp_path, "DSC04610.png", "#885435")
    current.quality_evidence.update(
        burst_v3=dict(state="VARIANT", region="face", peer_id=peer.asset.asset_id),
        policy_result=dict(action="keep", winning="EYE_UNCERTAIN", rules=[]),
    )
    current.decision.issues.add("EYE_UNCERTAIN")
    current.face_evidence["face_observations"] = [dict(left_ear=.317, right_ear=.351)]
    current.face_regions = [(0., 0., .2, .2)]
    detail = open_detail(qtbot, [current, peer])
    assert not detail.issues_label.isVisible()
    assert not detail.evidence_image.isVisible()
    assert "Giữ" in detail.summary.text() and "duyệt" not in detail.summary.text().lower()
    assert "\n" not in detail.summary.text()
    qtbot.waitUntil(lambda: detail.peer_image.pixmap().height() > 425, timeout=5000)
    assert detail.image_label.pixmap().height() > 425
    assert detail.peer_image.pixmap().toImage().pixelColor(10, 10).name() == "#885435"
    assert detail.peer_caption.text().endswith(peer.asset.path.name)
    assert detail.image_label.mapTo(detail, detail.image_label.rect().center()).x() < detail.peer_image.mapTo(
        detail, detail.peer_image.rect().center()).x()
    detail.preview_size_button.click()
    assert detail.peer_image.pixmap().height() == detail.image_label.pixmap().height() == 900
    detail.zoom_in_button.click()
    assert detail.peer_image.pixmap().height() == detail.image_label.pixmap().height() == 1125
    detail.fit_button.click()
    detail.evidence_button.click()
    assert detail.issues_label.isVisible() and detail.evidence_image.isVisible()
    assert "0.317" in detail.technical_label.text()
    detail.evidence_button.click()
    detail.compare_button.click()
    assert not detail.peer_image.isVisible()
    assert not detail.issues_label.isVisible()
    detail.close()


def test_named_kept_representative_precedes_other_peer_and_is_never_replaced_by_a_neighbor(qtbot, tmp_path):
    spare = photo(tmp_path, "extra.png", "#737373")
    representative = photo(tmp_path, "kept.png", "#aea012")
    variant = photo(tmp_path, "other.png", "#fea321")
    for row in (spare, representative):
        row.quality_evidence["burst_v3"] = dict(
            state="MOMENT", set_id="set", representative_id="kept.png",
            representative_name="kept.png", duplicate_count=1, peer_id=variant.asset.asset_id,
        )
    spare.decision.auto_keep = False
    detail = open_detail(qtbot, [spare, representative, variant])
    assert any("Đã giữ kept.png" in label.text() for label in detail.findChildren(QLabel) if label.isVisible())
    qtbot.waitUntil(lambda: not detail.peer_image.pixmap().isNull())
    assert detail.peer_image.pixmap().toImage().pixelColor(10, 10).name() == "#aea012"
    while detail.active_asset_id != variant.asset.asset_id:
        detail.next_button.click()
    assert not detail.compare_button.isVisible() and not detail.peer_image.isVisible()
    detail.close()


def test_history_peer_rejects_changed_source_and_thumbnail_fallback(qtbot, tmp_path):
    left = photo(tmp_path, "left.png", "#151515")
    right = photo(tmp_path, "right.png", "#252525")
    left.quality_evidence["burst_v3"] = dict(state="REVIEW", peer_id=right.asset.asset_id)
    for row in (left, right):
        row.source_fingerprints = capture_source_fingerprints((row.asset.path,))
    right.thumbnail_png = right.asset.path.read_bytes()
    Image.new("RGB", (600, 900), "#123456").save(right.asset.path)
    detail = open_detail(qtbot, [left, right], require_source_verification=True)
    try:
        qtbot.waitUntil(lambda: detail._verified_worker is None, timeout=5000)
        visible_text = " ".join(label.text() for label in detail.findChildren(QLabel) if label.isVisible())
        assert "đã thay đổi" in visible_text
        assert detail.peer_image.pixmap().isNull() and not detail.image_label.pixmap().isNull()
    finally:
        detail.close()


def test_replacing_active_photo_during_peer_read_keeps_valid_comparison(qtbot, tmp_path, monkeypatch):
    from dataclasses import replace
    from threading import Event
    from otis_culling.desktop import detail_dialog

    left = photo(tmp_path, "left.png", "#111111")
    right = photo(tmp_path, "right.png", "#151f28")
    left.quality_evidence["burst_v3"] = dict(state="REVIEW", peer_id=right.asset.asset_id)
    right.source_fingerprints = capture_source_fingerprints((right.asset.path,))
    entered, release = Event(), Event()
    verify = detail_dialog.verified_source_preview

    def slow_source(record, decode, *, should_cancel):
        entered.set()
        release.wait(4)
        return verify(record, decode, should_cancel=should_cancel)

    monkeypatch.setattr(detail_dialog, "verified_source_preview", slow_source)
    detail = open_detail(qtbot, [left, right])
    try:
        qtbot.waitUntil(entered.is_set)
        replacement = photo(tmp_path, "relinked.png", "#758585")
        left.asset = replace(left.asset, path=replacement.asset.path)
        detail.refresh_current()
        release.set()
        qtbot.waitUntil(lambda: detail._verified_worker is None)
        assert not detail.peer_image.pixmap().isNull()
        assert detail.peer_image.pixmap().toImage().pixelColor(5, 5).name() == "#151f28"
    finally:
        release.set()
        detail.close()


def test_merge_sources_compare_only_with_their_assigned_partner(qtbot, tmp_path):
    base = photo(tmp_path, "base.png", "#172646")
    donor = photo(tmp_path, "donor.png", "#fe3411")
    base.quality_evidence.update(merge_protected=True, merge_plan_v3=dict(
        base="base.png", assignments=[dict(target_face="1", donor_face="1", donor="donor.png")]))
    donor.quality_evidence["merge_protected"] = True
    detail = open_detail(qtbot, [donor, base])
    assert detail.peer_pane.isVisible()
    qtbot.waitUntil(lambda: not detail.peer_image.pixmap().isNull())
    assert detail.peer_image.pixmap().toImage().pixelColor(5, 5).name() == "#172646"
    detail.previous_button.click()
    assert detail.active_asset_id == "base.png"
    qtbot.waitUntil(lambda: not detail.peer_image.pixmap().isNull())
    assert detail.peer_image.pixmap().toImage().pixelColor(5, 5).name() == "#fe3411"
    detail.close()


def test_quality_reject_marks_only_the_actual_subject_even_if_there_is_a_kept_peer(qtbot, tmp_path):
    person = photo(tmp_path, "subject.png", "#918585")
    peer = photo(tmp_path, "rep.png", "#151515")
    regions = [(0., 0., .2, .2), (.5, .2, .3, .3)]
    person.face_regions = regions
    person.face_evidence["face_observations"] = [
        dict(face_id="guest", face_region=regions[0], significance="BACKGROUND"),
        dict(face_id="bride", face_region=regions[1], significance="PINNED")]
    person.decision.issues.add("BLUR")
    person.decision.auto_keep = False
    person.quality_evidence.update(
        burst_v3=dict(state="MOMENT", representative_id="rep.png", representative_name="rep.png"),
        policy_result=dict(action="reject", winning="BLUR", rules=[],
                           subject_regions=[dict(code="BLUR", face_id="bride", box=regions[1])]))
    detail = open_detail(qtbot, [person, peer])
    try:
        assert "mờ" in detail.summary.text().lower() and "người 2" in detail.summary.text().lower()
        detail.evidence_button.click()
        assert detail.evidence_selector.count() == 1
        assert "2" in detail.evidence_selector.currentText()
        assert detail.rendered_face_rectangles == ((300., 180., 180., 270.),)
    finally:
        detail.close()
        qtbot.waitUntil(lambda: detail._verified_worker is None)


def test_opening_eye_issue_crops_only_the_person_who_triggered_the_decision(qtbot, tmp_path):
    person = photo(tmp_path, "eyes.png", "#784245")
    person.decision.issues.add("EYES_CLOSED")
    faces = person.face_evidence["face_observations"] = [
        dict(face_id="guest", validity="VALID", eye_regions=dict(left=(0., 0., .1, .1))),
        dict(face_id="bride", validity="VALID", eye_regions=dict(left=(.5, .2, .1, .1)))]
    person.quality_evidence["policy_result"] = dict(
        action="reject", winning="EYES_CLOSED", rules=[],
        subject_regions=[dict(code="EYES_CLOSED", face_id=faces[1]["face_id"], box=(.4, .1, .3, .3))])
    detail = open_detail(qtbot, [person], focus_issue="EYES_CLOSED")
    assert detail.evidence_selector.count() == 1 and "2" in detail.evidence_selector.currentText()
    assert detail._evidence_regions[0][1] == (300., 180., 60., 90.)
    detail.close()


def test_oversized_stored_raw_peer_never_enters_comparison(qtbot, tmp_path):
    from dataclasses import replace
    from io import BytesIO

    left = photo(tmp_path, "left.png", "#828282")
    peer = photo(tmp_path, "peer.png", "#292929")
    left.quality_evidence["burst_v3"] = dict(state="VARIANT", peer_id=peer.asset.asset_id)
    peer.asset = replace(peer.asset, media_type="RAW")
    with BytesIO() as buf:
        Image.new("RGB", (1601, 1), "#12c345").save(buf, format="PNG")
        peer.thumbnail_png = buf.getvalue()
    detail = open_detail(qtbot, [left, peer])
    qtbot.waitUntil(lambda: "Đang" not in detail.peer_image.text(), timeout=5000)
    assert detail.peer_image.pixmap().isNull() and not detail.image_label.pixmap().isNull()
    detail.close()


def test_summary_explains_retained_group_gesture_and_unconfirmed_subject_quality(qtbot, tmp_path):
    bow = photo(tmp_path, "bow.png", "#735e68")
    bow.quality_evidence["policy_result"] = dict(action="keep", winning="COORDINATED_POSE", rules=[])
    uncertain = photo(tmp_path, "uncertain.png", "#414158")
    uncertain.quality_evidence["policy_result"] = dict(action="keep", winning="NO_CONFIRMED_DEFECT", rules=[])
    detail = open_detail(qtbot, [bow, uncertain])
    assert "đồng loạt" in detail.summary.text() and "duyệt" not in detail.summary.text()
    detail.next_photo()
    assert "bằng chứng lỗi trên chủ thể" in detail.summary.text() and "duyệt" not in detail.summary.text()
    detail.close()


def test_visibility_review_uses_the_link_for_the_affected_subject(qtbot, tmp_path):
    current = photo(tmp_path, "group.png", "#757575")
    witness = photo(tmp_path, "face-visible.png", "#4d94bf")
    neighbor = photo(tmp_path, "same-scene.png", "#2c2c2c")
    for issue in ("FACE_NOT_VISIBLE", "FACE_REGION_UNCERTAIN"):
        missing = issue == "FACE_NOT_VISIBLE"
        current.decision.issues = {issue}
        current.quality_evidence.update(
            burst_v3=dict(state="REVIEW", peer_id=neighbor.asset.asset_id),
            policy_result=dict(action="review", winning=issue, rules=[]),
            subject_context=dict(face_ids=["important"], body_ids=["important"]))
        people = [dict(face_id="guest", significance="BACKGROUND", comparison_asset_id=neighbor.asset.asset_id),
                  dict(face_id="important", significance="SUBJECT", comparison_asset_id=witness.asset.asset_id,
                       review_regions=[dict(code=issue, region="face", box=(.4,.2,.1,.2))])]
        current.quality_evidence["unlocated_faces"] = people if missing else []
        current.face_evidence["face_observations"] = [] if missing else people
        detail = open_detail(qtbot, [current, neighbor, witness])
        try:
            qtbot.waitUntil(lambda: not detail.peer_image.pixmap().isNull())
            assert detail.peer_caption.text().endswith("face-visible.png")
            assert detail.peer_image.pixmap().toImage().pixelColor(3, 3).name() == "#4d94bf"
            people[1]["comparison_asset_id"] = "source-no-longer-present"
            detail.refresh_current()
            assert not detail.peer_pane.isVisible()
        finally:
            detail.close()
            qtbot.waitUntil(lambda: detail._verified_worker is None)


def test_review_question_and_peer_follow_the_same_persons_eye_alternative(qtbot, tmp_path):
    subject = photo(tmp_path, "smile.png", "#202c77")
    eyes_open = photo(tmp_path, "open.png", "#784256")
    neighbor = photo(tmp_path, "other-expression.png", "#45915e")
    prompt = "Giữ nụ cười này hay chọn tấm mở mắt?"
    subject.quality_evidence.update(
        burst_v3=dict(state="VARIANT", peer_id=neighbor.asset.asset_id),
        subject_context=dict(eye_alternative=dict(asset_id=eyes_open.asset.asset_id, face_id="bride",
                                                 peer_face_id="bride-peer", prompt=prompt)),
        policy_result=dict(action="review", winning="SIMILAR_REVIEW", rules=[]))
    detail = open_detail(qtbot, [subject, neighbor, eyes_open])
    try:
        qtbot.waitUntil(lambda: not detail.peer_image.pixmap().isNull())
        assert detail.peer_caption.text().endswith("open.png")
        assert detail.peer_image.pixmap().toImage().pixelColor(5, 5).name() == "#784256"
        assert prompt in detail.summary.text()
        subject.decision.set_manual(True)
        detail.refresh_current()
        assert prompt not in detail.summary.text() and "duyệt" not in detail.summary.text().lower()
    finally:
        detail.close()
        qtbot.waitUntil(lambda: detail._verified_worker is None)
