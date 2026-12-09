import numpy as np

from otis_culling.models.face_crops import extract_square, pick_center, square_crop, to_frame


def test_square_crop_and_mapping_round_trip():
    left, top, side = square_crop([.5, .5, .1, .1], 1000, 800)
    assert side == 220 and left == round(550 - 110) and top == round(440 - 110)
    assert to_frame([(.5, .5), (0, 0)], left, top, side) == [(left + 110.0, top + 110.0), (float(left), float(top))]


def test_extract_square_pads_outside_black():
    rgb = np.full((100, 100, 3), 200, np.uint8)
    out = extract_square(rgb, -50, -50, 100, size=10)
    assert out.shape == (10, 10, 3) and out.dtype == np.uint8
    assert out[0, 0].tolist() == [0, 0, 0] and out[9, 9].tolist() == [200, 200, 200]


def test_pick_center():
    near = [(.45, .5), (.55, .5)]
    far = [(.9, .9), (.95, .95)]
    assert pick_center([far, near]) == 1
    assert pick_center([far]) is None
