from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.models.embeddings import CandidateVerifier, saved_pair
from otis_culling.domain.contracts import Diagnostic


class Model:
    identity, kind, failure = "dino/m1/v1/no-pca", "dino", None
    calls = 0

    def embed(self, rgb):
        self.calls += 1
        if rgb[0, 0, 0] == 255:
            return Diagnostic("MODEL_VECTOR_FAILED", "failed")
        return np.tile(np.eye(1,32, dtype=np.float32)[0], 4)


def item(name, color=0):
    out = BytesIO()
    Image.new("RGB",(30,45),(color,0,0)).save(out,format="PNG")
    return PhotoAnalysis(PhotoAsset(name,Path(name),Path("."),name), PhotoDecision(name),
                         thumbnail_png=out.getvalue())


def test_candidates_cache_and_failure():
    model = Model()
    checker = CandidateVerifier([model])
    a,b,c = item("a"),item("b"),item("c",255)
    assert checker(a,b) and checker(a,b) and model.calls == 2
    assert saved_pair(a,b)
    assert not checker(a,c) and "MODEL_VECTOR_FAILED" in c.diagnostics
    model.identity = "dino/m2/v1/no-pca"
    assert checker(a,b) and model.calls == 5
    cancelled = CandidateVerifier([model], should_cancel=lambda: True)
    assert not cancelled(a,b)


def test_disabled_model_cannot_regroup_using_stored_vectors(monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "off")
    assert CandidateVerifier.configured(cached_only=True) is None
