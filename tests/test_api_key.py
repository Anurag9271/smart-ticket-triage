import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def test_client():
    return TestClient(app)


def test_health_check_accessible_without_api_key(test_client, monkeypatch):
    monkeypatch.setenv("API_KEY", "super-secret-key-123")
    response = test_client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_missing_api_key_returns_401(test_client, monkeypatch):
    monkeypatch.setenv("API_KEY", "super-secret-key-123")
    response = test_client.get("/tickets")
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or missing API Key."


def test_invalid_api_key_returns_401(test_client, monkeypatch):
    monkeypatch.setenv("API_KEY", "super-secret-key-123")
    response = test_client.get(
        "/tickets",
        headers={"X-API-Key": "wrong-api-key"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or missing API Key."


def test_valid_api_key_allows_access(test_client, monkeypatch):
    monkeypatch.setenv("API_KEY", "super-secret-key-123")
    response = test_client.get(
        "/tickets",
        headers={"X-API-Key": "super-secret-key-123"},
    )
    # Accessible: status code should be 200 OK
    assert response.status_code == 200
    assert "tickets" in response.json()


def test_unconfigured_api_key_allows_access(test_client, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    response = test_client.get("/tickets")
    assert response.status_code == 200
    assert "tickets" in response.json()
