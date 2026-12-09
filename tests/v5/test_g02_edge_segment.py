"""Diagnostic segmentation spike: no semantic mask becomes an independent verdict."""
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.eval.edge_segment_spike import probe_edge_segments


class Session:
    def __init__(self, labels, shape=(1,256,256,6)):
        self.labels=labels
        self.shape=shape
        self.calls=0

    def get_inputs(self):
        return [SimpleNamespace(name="input_29",shape=[1,256,256,3],type="tensor(float)")]

    def get_outputs(self):
        return [SimpleNamespace(name="Identity",shape=list(self.shape),type="tensor(float)")]

    def run(self, names, inputs):
        self.calls+=1
        assert inputs["input_29"].shape==(1,256,256,3)
        logits=np.full((1,256,256,6),-8,dtype=np.float32)
        for c in range(6):
            logits[0,:,:,c][self.labels==c]=8
        return [logits]


def run(labels, boxes=()):
    parser=SimpleNamespace(status="READY",session=Session(labels))
    entries=probe_edge_segments(np.zeros((256,256,3),np.uint8),parser,boxes)
    assert parser.session.calls==1
    return entries


def test_mask_area_not_bbox_and_corroboration_required():
    labels=np.zeros((256,256),np.uint8)
    labels[:128,:32]=2
    labels[96:128,:128]=4
    regions=run(labels,[[.6,.4,.2,.2]])
    assert len(regions)==1
    r=regions[0]
    assert r["mask_area"]==pytest.approx(7168/65536)
    assert r["bbox"]==[0,0,.5,.5]
    assert r["edge_distance"]==0
    assert r["subject_association"]=="SEPARATE"
    assert r["evidence_quality"]=="NEEDS_CORROBORATION"
    assert r["class_coverage"]["body_skin"]>0
    assert r["class_coverage"]["clothes"]>0


def test_accessory_not_human_and_clothes_only_abstains():
    labels=np.zeros((256,256),np.uint8)
    labels[:,:64]=5
    labels[:,192:]=4
    regions=run(labels,[[.35,.2,.2,.4]])
    assert len(regions)==1
    assert regions[0]["evidence_quality"]=="INSUFFICIENT_HUMAN_EVIDENCE"


def test_known_subject_overlap_and_unknown_anchors_abstain():
    labels=np.zeros((256,256),np.uint8)
    labels[:,:64]=2
    assert run(labels,[[0,.2,.25,.4]])[0]["subject_association"]=="ASSOCIATED"
    assert run(labels)[0]["subject_association"]=="UNKNOWN"


def test_wrong_model_schema_rejected():
    parser=SimpleNamespace(status="READY",session=Session(np.zeros((256,256),np.uint8),(1,256,256,5)))
    with pytest.raises(ValueError,match="schema"):
        probe_edge_segments(np.zeros((256,256,3),np.uint8),parser,[])
    assert parser.session.calls==0


def test_low_confidence_and_nonfinite_output():
    labels=np.zeros((256,256),np.uint8)
    session=Session(labels)
    parser=SimpleNamespace(status="READY",session=session)
    session.run=lambda *_:[np.zeros((1,256,256,6),np.float32)]
    assert probe_edge_segments(np.zeros((256,256,3),np.uint8),parser,[])==[]
    session.run=lambda *_:[np.full((1,256,256,6),np.nan,np.float32)]
    with pytest.raises(ValueError,match="schema"):
        probe_edge_segments(np.zeros((256,256,3),np.uint8),parser,[])
