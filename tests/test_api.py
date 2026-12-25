import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.config import settings

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "test-key")
    return TestClient(app)

def test_requires_api_key(client):
    response = client.post("/v1/proxies/lease", json={})
    assert response.status_code == 401

def test_health_shape(client):
    response = client.get("/v1/health")
    assert response.status_code == 200
    assert "status" in response.json()
