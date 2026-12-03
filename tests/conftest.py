"""Shared pytest fixtures for the KADOMA test suite.

A single TestClient is reused everywhere so every test module — API, forms,
save, window front — sees the same app and the same clean document store.
"""
from fastapi.testclient import TestClient
import pytest

from app.server import app, engine


@pytest.fixture
def client():
    engine.documents.clear()
    app.state.token = None
    app.state.desktop = False
    with TestClient(app, raise_server_exceptions=True) as client:
        yield client
    app.state.token = None
    app.state.desktop = False
    engine.documents.clear()
