from types import SimpleNamespace

from otis_culling.models.variant_landmarks import VariantAnalyzer


def _landmarks(points, hidden=()):
    out = []
    for i in range(33):
        x, y = points.get(i, (.5, .9))
        seen = 0.0 if i in hidden or i not in points else 0.9
        out.append(SimpleNamespace(x=x, y=y, visibility=seen, presence=seen))
    return out


def test_ears_and_nose_inside_enlarged_box_match_face():
    analyzer = VariantAnalyzer.__new__(VariantAnalyzer)
    pts = {0: (.52, .30), 7: (.47, .29), 8: (.57, .29), 11: (.40, .45), 12: (.62, .45)}
    faces = [{"face_region": [.48, .25, .08, .08], "validity": "VALID"},
             {"face_region": [.80, .25, .06, .08], "validity": "VALID"}]
    person = analyzer._person(_landmarks(pts), 1600, 1067, faces)
    assert person["face_index"] == 0 and person["back_view"] is False


def test_back_view_when_nose_and_eyes_hidden():
    analyzer = VariantAnalyzer.__new__(VariantAnalyzer)
    pts = {11: (.40, .45), 12: (.62, .45)}
    person = analyzer._person(_landmarks(pts), 1600, 1067, [])
    assert person["back_view"] is True and person["face_index"] is None
