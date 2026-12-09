from collections import Counter
from types import SimpleNamespace

from otis_culling.app import MainWindow


def test_filter_choices_sorted_by_count_then_label(qtbot, tmp_path):
    w = MainWindow(data_dir=tmp_path / "store", workflow_version=3)
    qtbot.addWidget(w)
    try:
        controls = w.filter_controls
        keys = [k for k in controls.positions if k.startswith("why/")]
        counts = Counter({keys[-1]: 9, keys[0]: 3})
        picker = controls.picker
        picker.setCurrentIndex(picker.findData(keys[0]))
        controls.refresh("KEEP", SimpleNamespace(counts={"KEEP": counts}, extra_keys=set()))
        order = [picker.itemData(i) for i in range(picker.count()) if str(picker.itemData(i)).startswith("why/")]
        assert order[:2] == [keys[-1], keys[0]]
        assert order[2:] == sorted(order[2:], key=lambda k: controls.labels[k])
        assert all(controls.positions[k] == picker.findData(k) for k in order)
        assert picker.currentData() == keys[0]
    finally:
        w.close()


def test_imported_filter_codes_stay_in_their_sections_and_keep_selection(qtbot, tmp_path):
    w = MainWindow(data_dir=tmp_path / "store", workflow_version=3)
    qtbot.addWidget(w)
    try:
        controls = w.filter_controls
        picker = controls.picker
        extra = {"why/IMPORTED_REASON", "tag/IMPORTED_TAG"}
        counts = Counter({"why/IMPORTED_REASON": 12, "tag/IMPORTED_TAG": 14})
        controls.refresh("KEEP", SimpleNamespace(counts={"KEEP": counts}, extra_keys=extra))
        groups = [[]]
        for row in range(1, picker.count()):
            key = picker.itemData(row)
            if key is None:
                assert not picker.model().item(row).isEnabled()
                groups.append([])
            else:
                groups[-1].append(key)
        assert len(groups) == 3
        assert groups[0] == []
        assert groups[1][0] == "why/IMPORTED_REASON"
        assert groups[2][0] == "tag/IMPORTED_TAG"
        assert all(k.startswith("why/") for k in groups[1])
        assert all(k.startswith("tag/") for k in groups[2])
        picker.setCurrentIndex(picker.findData("tag/IMPORTED_TAG"))
        controls.refresh("KEEP", SimpleNamespace(counts={"KEEP": Counter()}, extra_keys=extra))
        assert picker.currentData() == "tag/IMPORTED_TAG"
        assert controls.positions["tag/IMPORTED_TAG"] == picker.currentIndex()
    finally:
        w.close()
