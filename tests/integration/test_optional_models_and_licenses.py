"""CM17: no rights, no inference; optional offline adapter fails explicitly."""
from otis_culling.models.embeddings import EmbeddingAdapter
from otis_culling.domain.contracts import Diagnostic


def test_embedding_requires_authorized_local_model():
    adapter=EmbeddingAdapter()
    result=adapter.embed(b"synthetic picture")
    assert isinstance(result,Diagnostic)
    assert result.code=="MODEL_UNAVAILABLE"
