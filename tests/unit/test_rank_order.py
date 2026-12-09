from otis_culling.culling.ranker import rank_group
from v3_records import face, photo, settings


def _member(tmp_path, name, **values):
    issues = values.pop("issues", ())
    record = photo(tmp_path, name, issues=issues)
    record.face_evidence["face_observations"] = [face(**values)]
    record.quality_evidence["glare_fraction"] = values.get("glare", 0)
    return record


def test_clean_frame_beats_sharper_frame_with_intruder(tmp_path):
    sharp_intruder = _member(tmp_path, "a.jpg", normalized_face_blur=.30, issues=["EDGE_INTRUDER"])
    clean = _member(tmp_path, "b.jpg", normalized_face_blur=.20)
    order = [row.asset_id for row in rank_group([sharp_intruder, clean], settings())]
    assert order[0] == "b.jpg"


def test_expression_breaks_tie_inside_sharp_bucket(tmp_path):
    neutral = _member(tmp_path, "a.jpg", normalized_face_blur=.20, smile=.1)
    smiling = _member(tmp_path, "b.jpg", normalized_face_blur=.19, smile=.8)
    assert rank_group([neutral, smiling], settings())[0].asset_id == "b.jpg"
