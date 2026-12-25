import os

# Configure the app before app.config is imported. Environment variables win
# over any developer-local .env file.
os.environ["STORAGE_BACKEND"] = "memory"
os.environ["API_KEYS"] = "test-key"
os.environ["ADMIN_API_KEYS"] = "admin-test-key"
os.environ["RATE_LIMIT_PER_MINUTE"] = "0"
os.environ["DOCS_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import settings
from app.rate_limit import reset_local_counters


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    main_module.store.items.clear()
    main_module.store._locks.clear()
    reset_local_counters()
    monkeypatch.setattr(settings, "rate_limit_per_minute", 0, raising=False)
    yield
    main_module.store.items.clear()
    main_module.store._locks.clear()
    reset_local_counters()


@pytest.fixture
def client():
    with TestClient(main_module.app) as test_client:
        yield test_client


@pytest.fixture
def business_headers():
    return {"X-API-Key": "test-key"}


@pytest.fixture
def admin_headers():
    return {"X-API-Key": "admin-test-key"}
