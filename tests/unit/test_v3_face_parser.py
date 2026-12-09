import numpy as np
from otis_culling.models.face_parsing import region_fractions


def test_eye_overlap_requires_hair_class_while_forehead_and_foreground_stay_distinct():
    logits = np.full((256,256,6), -8., dtype=np.float32)
    logits[:,:,3] = 0
    logits[10:40,40:150,1] = 8
    logits[50:65,50:85,1] = 8
    logits[50:65,110:145,5] = 8
    boxes = {"forehead":[40/256,10/256,100/256,30/256],
             "left_eye":[50/256,53/256,34/256,8/256],
             "right_eye":[110/256,53/256,34/256,8/256],
             "mouth":[70/256,110/256,40/256,10/256]}
    data = region_fractions(logits, boxes, (0,0,256,256), (256,256))
    assert data["forehead"]["state"] == data["left_eye"]["state"] == "HAIR_OVERLAP"
    assert data["right_eye"]["state"] == "UNCERTAIN_FOREGROUND"
    assert data["mouth"]["state"] == "NO_SIGNAL"


def test_tiny_or_empty_mask_abstains():
    assert not region_fractions(np.zeros((12,12,5)), {}, (0,0,256,256), (256,256))
    assert not region_fractions(np.zeros((256,256,6)), {"left_eye":[0,0,.003,.001]},
                                (0,0,256,256), (256,256))
