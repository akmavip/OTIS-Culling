from otis_culling.culling import keep_series as ks
from test_v3_scene_duplicates import frame


def test_six_file_window_requires_direct_match_and_live_winner():
    rows = [frame(str(i), f"{i}.jpg", str(i), 80) for i in range(7)]
    for i, row in enumerate(rows):
        f = row.face_evidence["face_observations"][0]
        f.update(scene_person_id="a" if i in (0, 5, 6) else str(i),
                 match_confidence="HIGH", visibility=f["visibility_measured"])
    cues = ks.Cues(rows)
    swaps = ks.verified_representatives(cues, rows, set(), list, {}, None)
    assert [(a.asset.asset_id, c.asset.asset_id) for a, _, c in swaps] == [("5", "0"), ("6", "0")]
    rows[5].face_evidence["face_observations"][0]["scene_person_id"] = "other"
    swaps = ks.verified_representatives(cues, rows, {id(rows[6])}, list, {}, None)
    assert [(a.asset.asset_id, c.asset.asset_id) for a, _, c in swaps] == [("0", "6")]
    assert not ks.verified_representatives(cues, rows, {id(rows[6])}, list,
                                           {"0": [rows[5]]}, None)
