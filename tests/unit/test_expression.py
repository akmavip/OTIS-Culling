from otis_culling.models.expression import expression_score, group_expression


def test_expression_formula():
    assert expression_score({"smile": .8, "cheek_squint": .5}) == .8 + .15
    talking = expression_score({"smile": .1, "jaw_open": .6})
    assert abs(talking - (.1 - .8 * .3)) < 1e-9
    assert abs(expression_score({"smile": .1, "mouth_frown": .4, "brow_down": .6}) - (.1 - .28 - .3)) < 1e-9
    assert expression_score({"jaw_open": .5}) is None


def test_group_counts_worst_twice():
    faces = [{"smile": .8}, {"smile": .2}, {"smile": None}]
    assert abs(group_expression(faces) - (1.0 + .2) / 3) < 1e-9
    assert group_expression([{}]) is None
