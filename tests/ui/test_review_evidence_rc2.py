from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.review_filters import breakdown, tags
from otis_culling.engine import PhotoAnalysis


def test_partition_and_specific_overlap_follow_overrides(qtbot, tmp_path):
    win = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(win)
    records = []
    for name, issues, reason in [("A", {"BLUR", "HEAD_DOWN_EYE"}, "BLUR"),
                                 ("B", {"EYES_CLOSED"}, "EYES_CLOSED")]:
        record = PhotoAnalysis(PhotoAsset(name, tmp_path/(name + ".jpg"), tmp_path, name + ".jpg"),
                               PhotoDecision(name, issues=issues), status="OK", workflow_version=3,
                               quality_evidence={"policy_result": {"action":"reject", "winning":reason}})
        records.append(record)
    win._analysis_done(records)
    win.set_filter("REJECT")
    assert breakdown(records)[0] == {"BLUR": 1, "EYES_CLOSED": 1}
    assert win.detail_filter.findData("tag/HEAD_DOWN_EYE") >= 0
    win.set_issue_filter("tag/HEAD_DOWN_EYE")
    assert win.model.rowCount() == 1 and win.model.get(win.model.index(0,0)).asset.asset_id == "A"
    win.set_manual_choice("A", True)
    assert win.model.rowCount() == 0
    win.set_filter("KEEP")
    win.set_issue_filter("why/MANUAL_KEEP")
    assert win.model.rowCount() == 1
    assert "OPEN_EYES" not in tags(win.model.find("A"))


def test_saved_profile_is_only_used_after_opt_in(qtbot, tmp_path):
    win = MainWindow(tmp_path, workflow_version=3)
    qtbot.addWidget(win)
    profiles = win.profiles
    profile = profiles.snapshot()
    profile["params"]["moment_style"] = "off"
    profiles.identifier = profiles.store.save(profile, "Custom", copy=True)
    profiles.refresh()
    action = next(a for a in win.otis_actions.menu.actions() if a.text() == "Lọc theo gu cá nhân")
    assert not action.isChecked()
    standard = profiles.configure_run(win.settings)
    assert not standard.learn_preferences and standard.decision_policy["params"]["moment_style"] == "balanced"
    action.trigger()
    assert profiles.configure_run(win.settings).decision_policy["params"]["moment_style"] == "off"
    from otis_culling.otis_profiles import ProfileStore
    assert ProfileStore(profiles.store.db, win.settings).personal_enabled()
    action.trigger()
    assert not profiles.store.personal_enabled()


def test_clean_set_selects_one_and_filters_retain_the_link(qtbot, tmp_path):
    from otis_culling.core import disposition
    from otis_culling.culling.scenes import resolve_set, relation_label
    from otis_culling.desktop.review_filters import gallery_tags

    win = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(win)
    rows = []
    for rank, name in enumerate(("left", "right"), 1):
        rel = dict(state="MOMENT", set_id="M-test", original_auto_keep=True,
                   representative_eligible=True, display_name=name + ".jpg")
        policy = dict(action="keep", winning="NO_CONFIRMED_DEFECT", moment_action="keep",
                      positive_signs=["OPEN_EYES", "SHARP_SUBJECT"])
        row = PhotoAnalysis(PhotoAsset(name, tmp_path / (name + ".jpg"), tmp_path, name + ".jpg"),
                            PhotoDecision(name, override=True, machine_rank=rank, group_id="scene",
                                          issues={"SAME_MOMENT"}), status="OK", workflow_version=3,
                            quality_evidence={"burst_v3": rel, "policy_result": policy})
        rows.append(row)
    resolve_set(rows)
    assert [disposition(r) for r in rows] == ["keep", "reject"]
    assert "Nhóm left" in relation_label(rows[0]) and "left.jpg" in relation_label(rows[1])
    assert all(gallery_tags(r).isdisjoint({"REPRESENTATIVE", "OPEN_EYES", "SHARP_SUBJECT"}) for r in rows)
    win.model.replace(rows)
    win.analysis_finished = True
    win._refresh_counters()
    assert win.keep_btn.text() == "Đạt 1" and win.review_btn.text() == "Duyệt 0" and win.rej_btn.text() == "Lỗi 1"
    win.rej_btn.click()
    win.issue_buttons["DUPLICATE"].click()
    assert [win.model.analyses[i].asset.asset_id for i in win.model.visible] == ["right"]
    assert win.set_manual_choice("right", True) == 2
    assert [disposition(r) for r in rows] == ["reject", "keep"]
    win.undo_review()
    assert [disposition(r) for r in rows] == ["keep", "reject"]


def test_preloaded_tags_keep_their_rows_and_count_edits_once(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QPersistentModelIndex
    from otis_culling.desktop import review_filters

    win = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(win)
    picker, controls = win.detail_filter, win.filter_controls
    key = "tag/HEAD_DOWN_EYE"
    source = controls.source_index_for(key)
    slot = QPersistentModelIndex(source)
    assert slot.isValid() and slot.data().endswith(" · 0")
    assert picker.findData(key) == -1
    initial_count = controls.source_model.rowCount()
    row = PhotoAnalysis(PhotoAsset("a", tmp_path/"a.jpg", tmp_path, "a.jpg"),
                        PhotoDecision("a", issues={"HEAD_DOWN_EYE"}), workflow_version=3,
                        quality_evidence={"policy_result": {"action": "review", "winning": "HEAD_DOWN_EYE"}})
    win.model.append(row)
    win.set_filter("REVIEW")
    assert slot.data().endswith(" · 1")
    proxy = controls.proxy_model
    visible = QPersistentModelIndex(proxy.mapFromSource(source))
    assert visible.isValid() and proxy.mapToSource(proxy.index(visible.row(), 0)) == source
    win.set_issue_filter(key)
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            raise AssertionError("Changing a gallery filter must only read the tag index")
        patch.setattr(review_filters, "tags", unexpected)
        patch.setattr(review_filters, "primary_reason", unexpected)
        for category, n in (("KEEP", 0), ("REVIEW", 1), ("REJECT", 0)):
            win.set_filter(category)
            assert picker.currentData() == key
            assert visible.isValid()
            assert controls.proxy_row_for(key) == visible.row()
            assert slot.isValid() and slot.data().endswith(f" · {n}")
            assert win.model.rowCount() == n
    row.decision.override = True
    win.model.upsert(row)
    win.set_filter("KEEP")
    assert slot.data().endswith(" · 1")
    assert controls.source_index_for(key) == source and picker.currentData() == key
    win.model.replace([])
    win.set_filter("KEEP")
    assert slot.isValid() and slot.data().endswith(" · 0")
    assert controls.source_model.rowCount() == initial_count and picker.currentData() == key
    assert win.model.rowCount() == 0
    win.set_issue_filter("ANY")
    assert controls.proxy_row_for(key) == -1
