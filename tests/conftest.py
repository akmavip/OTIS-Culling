"""Shared test isolation.

A source checkout ships the runtime models in ``<repo>/models``. Tests must not
pick those files up by accident, so by default every test sees an empty models
folder. Tests that exercise real model files set ``OTIS_CULLING_MODELS``
themselves (or remove this override explicitly).
"""
import pytest


@pytest.fixture(autouse=True)
def _isolated_models_folder(tmp_path_factory, monkeypatch):
    empty = tmp_path_factory.mktemp("no-models")
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(empty))
    # Synthetic tests intentionally exercise the existing model-unavailable
    # paths. Only bypass the new preflight in that exact empty fixture.
    from otis_culling.models import health
    from otis_culling.models.installed import model_directory
    strict = health.worker_health_provider
    def synthetic_preflight(settings, **kwargs):
        if model_directory() == empty and not any(empty.iterdir()):
            return []
        return strict(settings, **kwargs)
    monkeypatch.setattr(health, "worker_health_provider", synthetic_preflight)
