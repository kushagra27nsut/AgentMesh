"""Owner and agent profile tests (operator-managed APIs)."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from helpers import (
    assert_error,
    create_owner,
    new_key_material,
    register_agent,
)


def _agent_payload(owner_id: str, public_key: str, **overrides: object) -> dict:
    payload: dict[str, object] = {
        "owner_id": owner_id,
        "name": "Scout",
        "public_key": public_key,
        "capabilities": ["research"],
    }
    payload.update(overrides)
    return payload


def test_create_and_list_owners_with_trimmed_fields(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    first = client.post(
        "/api/v1/owners",
        headers=admin_headers,
        json={"display_name": "  Owner One  ", "contact": "  owner@example.test  "},
    )
    assert first.status_code == 201, first.text
    first_body = first.json()
    assert first_body["display_name"] == "Owner One"
    assert first_body["contact"] == "owner@example.test"
    assert first_body["id"]
    assert first_body["created_at"].endswith("Z")

    second = client.post(
        "/api/v1/owners",
        headers=admin_headers,
        json={"display_name": "Owner Two", "contact": "   "},
    )
    assert second.status_code == 201
    assert second.json()["contact"] is None

    listed = client.get("/api/v1/owners", headers=admin_headers)
    assert listed.status_code == 200
    names = [item["display_name"] for item in listed.json()]
    assert names == ["Owner One", "Owner Two"]


def test_register_agent_normalizes_profile_and_uses_safe_default_permissions(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    material = new_key_material()
    response = client.post(
        "/api/v1/agents",
        headers=admin_headers,
        json=_agent_payload(
            owner["id"],
            material.public_key_b64,
            name="  Scout  ",
            description="  Finds evidence  ",
            capabilities=[" Research ", "SYNTHESIS", "research"],
        ),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["owner_id"] == owner["id"]
    assert body["name"] == "Scout"
    assert body["description"] == "Finds evidence"
    assert body["capabilities"] == ["research", "synthesis"]
    assert body["permissions"] == ["discover", "work:read"]
    assert body["trust_score"] == 0.5
    assert body["public_key"] == material.public_key_b64
    assert body["key_fingerprint"] == material.fingerprint
    assert len(body["key_fingerprint"]) == 64
    assert body["status"] == "active"
    assert body["online"] is False
    assert body["last_seen_at"] is None

    audit = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "agent.registered"}
    ).json()["items"]
    assert len(audit) == 1
    assert audit[0]["entity_id"] == body["id"]
    assert audit[0]["actor_id"] == "operator"
    assert audit[0]["data"]["permissions"] == ["discover", "work:read"]
    assert audit[0]["data"]["trust_score"] == 0.5
    assert audit[0]["data"]["key_fingerprint"] == material.fingerprint


def test_agent_trust_score_is_operator_managed_and_audited(
    client: TestClient, admin_headers: dict[str, str], agent, owner: dict
) -> None:
    assert agent.public["trust_score"] == 0.5

    registered = register_agent(
        client,
        admin_headers,
        owner["id"],
        "Trusted Worker",
        capabilities=("research",),
        trust_score=0.82,
        key=new_key_material(),
    )
    assert registered.public["trust_score"] == 0.82
    registered_audit = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "agent.registered"}
    ).json()["items"]
    assert registered_audit[-1]["data"]["trust_score"] == 0.82

    updated = client.patch(
        f"/api/v1/agents/{registered.agent_id}",
        headers=admin_headers,
        json={"trust_score": 0.25},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["trust_score"] == 0.25
    update_audit = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "agent.updated"}
    ).json()["items"]
    assert update_audit[-1]["data"]["changes"]["trust_score"] == {"from": 0.82, "to": 0.25}


def test_explicit_permissions_are_deduplicated_and_sorted(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    material = new_key_material()
    registered = register_agent(
        client,
        admin_headers,
        owner["id"],
        "Auditor",
        capabilities=("verification",),
        permissions=("review:write", "work:read", "work:write", "review:write"),
        key=material,
    )
    assert registered.public["permissions"] == ["review:write", "work:read", "work:write"]


def test_duplicate_public_key_is_rejected_across_owners(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    first = register_agent(
        client,
        admin_headers,
        owner["id"],
        "Original",
        capabilities=("research",),
        key=new_key_material(),
    )
    other_owner = create_owner(client, admin_headers, "Other Owner")
    response = client.post(
        "/api/v1/agents",
        headers=admin_headers,
        json=_agent_payload(other_owner["id"], first.key.public_key_b64, name="Lookalike"),
    )
    error = assert_error(response, 409, "duplicate_public_key")
    assert error["details"]["agent_id"] == first.agent_id


def test_unknown_owner_is_rejected(client: TestClient, admin_headers: dict[str, str]) -> None:
    material = new_key_material()
    response = client.post(
        "/api/v1/agents",
        headers=admin_headers,
        json=_agent_payload("00000000-0000-0000-0000-000000000000", material.public_key_b64),
    )
    assert_error(response, 404, "owner_not_found")


@pytest.mark.parametrize(
    "bad_public_key",
    [
        "short",
        "not base64!!",
        base64.b64encode(b"x" * 31).decode("ascii"),
        base64.b64encode(b"x" * 33).decode("ascii"),
    ],
)
def test_invalid_public_key_is_rejected_with_domain_error(
    client: TestClient, admin_headers: dict[str, str], owner: dict, bad_public_key: str
) -> None:
    response = client.post(
        "/api/v1/agents",
        headers=admin_headers,
        json=_agent_payload(owner["id"], bad_public_key),
    )
    assert_error(response, 422, "invalid_public_key")


@pytest.mark.parametrize(
    "overrides",
    [
        {"permissions": ["admin:all"]},
        {"permissions": ["work:read", "work:read", "unknown"]},
        {"capabilities": []},
        {"capabilities": ["Bad Capability!"]},
        {"capabilities": ["a" * 40]},
        {"name": "   "},
        {"public_key": ""},
        {"public_key": "A" * 129},
        {"trust_score": -0.01},
        {"trust_score": 1.01},
        {"trust_score": True},
        {"trust_score": "high"},
        {"unexpected": True},
    ],
)
def test_agent_registration_validates_input(
    client: TestClient,
    admin_headers: dict[str, str],
    owner: dict,
    overrides: dict,
) -> None:
    payload = _agent_payload(owner["id"], new_key_material().public_key_b64)
    payload.update(overrides)
    response = client.post("/api/v1/agents", headers=admin_headers, json=payload)
    assert_error(response, 422, "validation_error")


def test_list_and_get_agents(client: TestClient, admin_headers: dict[str, str], agent) -> None:
    listed = client.get("/api/v1/agents", headers=admin_headers)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [agent.agent_id]

    detail = client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers)
    assert detail.status_code == 200
    assert detail.json()["name"] == "Scout"
    assert detail.json()["permissions"] == ["work:read"]

    missing = client.get("/api/v1/agents/00000000-0000-0000-0000-000000000000", headers=admin_headers)
    assert_error(missing, 404, "agent_not_found")
    assert_error(client.get("/api/v1/agents"), 401, "admin_auth_required")


def test_update_agent_permissions_status_and_profile_with_audit(
    client: TestClient, admin_headers: dict[str, str], agent
) -> None:
    response = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={
            "name": "  Scout Prime  ",
            "description": " Senior researcher ",
            "capabilities": ["Synthesis", "synthesis"],
            "permissions": ["discover", "work:write", "discover"],
            "status": "suspended",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "Scout Prime"
    assert body["description"] == "Senior researcher"
    assert body["capabilities"] == ["synthesis"]
    assert body["permissions"] == ["discover", "work:write"]
    assert body["status"] == "suspended"
    assert body["owner_id"] == agent.owner_id
    assert body["public_key"] == agent.public["public_key"]

    audit = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "agent.updated"}
    ).json()["items"]
    assert len(audit) == 1
    changes = audit[0]["data"]["changes"]
    assert changes["permissions"] == {
        "from": ["work:read"],
        "to": ["discover", "work:write"],
    }
    assert changes["status"] == {"from": "active", "to": "suspended"}
    assert changes["name"] == {"from": "Scout", "to": "Scout Prime"}
    assert "public_key" not in changes
    assert "owner_id" not in changes

    verified = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert verified.json()["valid"] is True


def test_noop_update_does_not_append_audit_entry(
    client: TestClient, admin_headers: dict[str, str], agent
) -> None:
    before = client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()
    response = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"name": "Scout", "permissions": ["work:read"]},
    )
    assert response.status_code == 200
    after = response.json()
    assert after["updated_at"] == before["updated_at"]
    audit = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "agent.updated"}
    ).json()["items"]
    assert audit == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": None},
        {"permissions": None},
        {"public_key": "AAAA"},
        {"key_fingerprint": "00" * 32},
        {"owner_id": "someone-else"},
        {"permissions": ["root"]},
        {"capabilities": []},
        {"status": "deleted"},
        {"trust_score": -0.01},
        {"trust_score": 1.01},
        {"trust_score": True},
        {"trust_score": "high"},
    ],
)
def test_update_agent_validates_mutable_fields(
    client: TestClient, admin_headers: dict[str, str], agent, payload: dict
) -> None:
    response = client.patch(
        f"/api/v1/agents/{agent.agent_id}", headers=admin_headers, json=payload
    )
    assert_error(response, 422, "validation_error")


def test_update_unknown_agent_returns_404(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    response = client.patch(
        "/api/v1/agents/00000000-0000-0000-0000-000000000000",
        headers=admin_headers,
        json={"permissions": ["work:read"]},
    )
    assert_error(response, 404, "agent_not_found")
