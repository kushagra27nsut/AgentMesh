"""M0 foundation tests: health, system status, admin auth and error envelope."""

from __future__ import annotations

from fastapi.testclient import TestClient
from helpers import assert_error


def test_health_is_public_and_checks_database(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_system_status_defaults_to_running(client: TestClient) -> None:
    response = client.get("/api/v1/system/status")
    assert response.status_code == 200
    body = response.json()
    assert body["estop_active"] is False
    assert body["estop_reason"] is None
    assert body["estop_at"] is None
    assert body["server_time"].endswith("Z")


def test_admin_endpoint_requires_bearer_token(client: TestClient) -> None:
    response = client.get("/api/v1/owners")
    error = assert_error(response, 401, "admin_auth_required")
    assert error["details"] is None
    assert response.headers.get("www-authenticate") == "Bearer"


def test_admin_endpoint_rejects_wrong_token_and_wrong_scheme(client: TestClient) -> None:
    wrong = client.get("/api/v1/owners", headers={"Authorization": "Bearer wrong-token-0123456789"})
    assert_error(wrong, 401, "admin_auth_invalid")
    assert wrong.headers.get("www-authenticate") == "Bearer"

    basic = client.get(
        "/api/v1/owners",
        headers={"Authorization": "Basic dGVzdC1hZG1pbi10b2tlbi0wMTIzNDU2Nzg5YWJjZGVm"},
    )
    assert_error(basic, 401, "admin_auth_invalid")


def test_validation_errors_use_consistent_envelope(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    response = client.post("/api/v1/owners", headers=admin_headers, json={"display_name": "   "})
    error = assert_error(response, 422, "validation_error")
    assert error["message"] == "Request validation failed."
    assert error["details"]
    assert all(set(item.keys()) == {"loc", "msg", "type"} for item in error["details"])
    assert any("display_name" in item["loc"] for item in error["details"])


def test_unknown_route_and_method_use_consistent_envelope(client: TestClient) -> None:
    missing = client.get("/api/v1/does-not-exist")
    assert_error(missing, 404, "not_found")

    wrong_method = client.post("/api/v1/health")
    assert_error(wrong_method, 405, "method_not_allowed")
