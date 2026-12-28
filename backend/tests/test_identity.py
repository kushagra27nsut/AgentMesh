"""Integration tests for real Ed25519 signed agent requests and nonce validation."""

from __future__ import annotations

import time
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    new_key_material,
    register_agent,
    signed_headers,
)
from sqlalchemy import select

from app.clock import to_iso, utc_now
from app.models import Agent

ME_PATH = "/api/v1/agent/me"
HEARTBEAT_PATH = "/api/v1/agent/heartbeat"


def _auth_failures(client: TestClient, admin_headers: dict[str, str]) -> list[dict]:
    response = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "auth.failed"}
    )
    assert response.status_code == 200
    return response.json()["items"]


def _assert_chain_valid(client: TestClient, admin_headers: dict[str, str]) -> None:
    response = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["valid"] is True, response.json()


def test_valid_signed_identity_check(client: TestClient, agent: RegisteredAgent) -> None:
    response = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == agent.agent_id
    assert body["name"] == "Scout"
    assert body["owner_id"] == agent.owner_id
    assert body["permissions"] == ["work:read"]
    assert body["key_fingerprint"] == agent.key.fingerprint
    assert body["online"] is False


def test_heartbeat_updates_presence_without_audit_noise(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    before = client.get("/api/v1/audit", headers=admin_headers).json()["items"]
    assert client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()["online"] is False

    headers = signed_headers(agent, "POST", HEARTBEAT_PATH)
    response = client.post(HEARTBEAT_PATH, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["agent_id"] == agent.agent_id
    assert body["server_time"].endswith("Z")
    assert body["estop_active"] is False
    assert body["heartbeat_interval_seconds"] == 5

    detail = client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()
    assert detail["online"] is True
    assert detail["last_seen_at"] == body["server_time"]

    after = client.get("/api/v1/audit", headers=admin_headers).json()["items"]
    assert len(after) == len(before)

    me = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH))
    assert me.status_code == 200
    assert me.json()["online"] is True


def test_online_status_expires_without_heartbeat(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    heartbeat = client.post(HEARTBEAT_PATH, headers=signed_headers(agent, "POST", HEARTBEAT_PATH))
    assert heartbeat.status_code == 200
    assert client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()["online"] is True

    session_factory = client.app.state.session_factory
    with session_factory() as session:
        stored = session.execute(select(Agent).where(Agent.id == agent.agent_id)).scalar_one()
        stored.last_seen_at = to_iso(utc_now() - timedelta(seconds=16))
        session.commit()

    detail = client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()
    assert detail["online"] is False


def test_tampered_body_is_rejected_with_real_signature(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    signed_body = b'{"note":"original"}'
    sent_body = b'{"note":"tampered"}'
    headers = signed_headers(agent, "POST", HEARTBEAT_PATH, body=signed_body)
    headers["Content-Type"] = "application/json"

    response = client.post(HEARTBEAT_PATH, content=sent_body, headers=headers)
    error = assert_error(response, 401, "invalid_signature")
    assert error["details"] is None

    failures = _auth_failures(client, admin_headers)
    assert len(failures) == 1
    assert failures[0]["actor_id"] == agent.agent_id
    assert failures[0]["data"]["reason"] == "invalid_signature"
    assert failures[0]["data"]["method"] == "POST"
    assert failures[0]["data"]["path"] == HEARTBEAT_PATH

    detail = client.get(f"/api/v1/agents/{agent.agent_id}", headers=admin_headers).json()
    assert detail["online"] is False
    assert detail["last_seen_at"] is None
    _assert_chain_valid(client, admin_headers)


def test_method_path_and_query_are_bound_to_signature(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    headers = signed_headers(agent, "GET", ME_PATH)
    assert_error(client.post(HEARTBEAT_PATH, headers=headers), 401, "invalid_signature")

    signed_with_query = signed_headers(agent, "GET", ME_PATH, query="probe=1")
    assert_error(client.get(ME_PATH, headers=signed_with_query), 401, "invalid_signature")

    valid_with_query = signed_headers(agent, "GET", ME_PATH, query="probe=1")
    ok = client.get(f"{ME_PATH}?probe=1", headers=valid_with_query)
    assert ok.status_code == 200, ok.text
    _assert_chain_valid(client, admin_headers)


def test_wrong_key_cannot_impersonate_another_agent(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    rogue = new_key_material()
    forged = signed_headers(
        agent,
        "GET",
        ME_PATH,
        claimed_agent_id=agent.agent_id,
        signing_key=rogue.private_key,
    )
    response = client.get(ME_PATH, headers=forged)
    assert_error(response, 401, "invalid_signature")

    failures = _auth_failures(client, admin_headers)
    assert len(failures) == 1
    assert failures[0]["actor_id"] == agent.agent_id
    assert failures[0]["data"]["reason"] == "invalid_signature"

    # The real key still works, and no agent row was created for the rogue key.
    legitimate = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH))
    assert legitimate.status_code == 200
    agents = client.get("/api/v1/agents", headers=admin_headers).json()
    assert [item["id"] for item in agents] == [agent.agent_id]
    assert all(item["key_fingerprint"] != rogue.fingerprint for item in agents)
    _assert_chain_valid(client, admin_headers)


def test_missing_unknown_and_malformed_credentials(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    none = client.get(ME_PATH)
    error = assert_error(none, 401, "missing_agent_credentials")
    assert error["details"] is None

    partial = client.get(ME_PATH, headers={"X-Agent-Id": agent.agent_id})
    assert_error(partial, 401, "missing_agent_credentials")

    valid = signed_headers(agent, "GET", ME_PATH)

    bad_timestamp_headers = {**valid, "X-Timestamp": "not-a-number"}
    assert_error(client.get(ME_PATH, headers=bad_timestamp_headers), 401, "invalid_timestamp")

    bad_nonce_headers = {
        **valid,
        "X-Timestamp": str(int(time.time())),
        "X-Nonce": "short",
    }
    assert_error(client.get(ME_PATH, headers=bad_nonce_headers), 401, "invalid_nonce")

    bad_signature_headers = {**valid, "X-Signature": "not-base64!!!"}
    assert_error(client.get(ME_PATH, headers=bad_signature_headers), 401, "invalid_signature")

    unknown_id = "00000000-0000-0000-0000-000000000000"
    unknown_headers = signed_headers(agent, "GET", ME_PATH, claimed_agent_id=unknown_id)
    unknown = client.get(ME_PATH, headers=unknown_headers)
    assert_error(unknown, 401, "unknown_agent")

    failures = _auth_failures(client, admin_headers)
    assert [item["data"]["reason"] for item in failures] == [
        "missing_agent_credentials",
        "missing_agent_credentials",
        "invalid_timestamp",
        "invalid_nonce",
        "invalid_signature",
        "unknown_agent",
    ]
    assert failures[0]["actor_id"] == "unknown"
    assert failures[5]["actor_id"] == unknown_id
    _assert_chain_valid(client, admin_headers)


def test_stale_and_future_timestamps_are_rejected(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    now = int(time.time())
    stale = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH, timestamp=now - 300))
    assert_error(stale, 401, "stale_timestamp")

    future = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH, timestamp=now + 300))
    assert_error(future, 401, "stale_timestamp")

    failures = _auth_failures(client, admin_headers)
    assert [item["data"]["reason"] for item in failures] == ["stale_timestamp", "stale_timestamp"]
    _assert_chain_valid(client, admin_headers)


def test_nonce_replay_is_rejected_and_nonces_are_scoped_per_agent(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent, owner: dict
) -> None:
    headers = signed_headers(agent, "GET", ME_PATH, nonce="replay-nonce-123456")
    first = client.get(ME_PATH, headers=headers)
    assert first.status_code == 200

    replay = client.get(ME_PATH, headers=headers)
    assert_error(replay, 401, "nonce_replayed")

    failures = _auth_failures(client, admin_headers)
    assert len(failures) == 1
    assert failures[0]["actor_id"] == agent.agent_id
    assert failures[0]["data"]["reason"] == "nonce_replayed"

    fresh = client.get(
        ME_PATH, headers=signed_headers(agent, "GET", ME_PATH, nonce="replay-nonce-654321")
    )
    assert fresh.status_code == 200

    other = register_agent(
        client,
        admin_headers,
        owner["id"],
        "Auditor",
        capabilities=("verification",),
        permissions=("work:read",),
    )
    scoped = client.get(
        ME_PATH,
        headers=signed_headers(other, "GET", ME_PATH, nonce="replay-nonce-123456"),
    )
    assert scoped.status_code == 200
    _assert_chain_valid(client, admin_headers)


def test_suspended_agent_cannot_act_until_reactivated(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    suspended = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"status": "suspended"},
    )
    assert suspended.status_code == 200

    heartbeat = client.post(HEARTBEAT_PATH, headers=signed_headers(agent, "POST", HEARTBEAT_PATH))
    error = assert_error(heartbeat, 403, "agent_suspended")
    assert error["details"] is None

    me = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH))
    assert_error(me, 403, "agent_suspended")

    failures = _auth_failures(client, admin_headers)
    assert [item["data"]["reason"] for item in failures] == ["agent_suspended", "agent_suspended"]

    reactivated = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"status": "active"},
    )
    assert reactivated.status_code == 200
    assert client.post(
        HEARTBEAT_PATH, headers=signed_headers(agent, "POST", HEARTBEAT_PATH)
    ).status_code == 200
    assert client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH)).status_code == 200
    _assert_chain_valid(client, admin_headers)


def test_permission_revocation_is_enforced_immediately(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    assert client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH)).status_code == 200

    revoked = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"permissions": ["discover"]},
    )
    assert revoked.status_code == 200

    denied_headers = signed_headers(agent, "GET", ME_PATH)
    denied = client.get(ME_PATH, headers=denied_headers)
    error = assert_error(denied, 403, "missing_permission")
    assert error["details"] == {"required_permission": "work:read"}

    # A denied authenticated request still spends its nonce.
    replay = client.get(ME_PATH, headers=denied_headers)
    assert_error(replay, 401, "nonce_replayed")

    # Heartbeat is an identity-level operation and does not need work:read.
    assert client.post(
        HEARTBEAT_PATH, headers=signed_headers(agent, "POST", HEARTBEAT_PATH)
    ).status_code == 200

    denied_events = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "auth.permission_denied"}
    ).json()["items"]
    assert len(denied_events) == 1
    assert denied_events[0]["actor_id"] == agent.agent_id
    assert denied_events[0]["data"]["permission"] == "work:read"

    cleared = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"permissions": []},
    )
    assert cleared.status_code == 200
    assert_error(
        client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH)),
        403,
        "missing_permission",
    )

    restored = client.patch(
        f"/api/v1/agents/{agent.agent_id}",
        headers=admin_headers,
        json={"permissions": ["work:read", "work:write"]},
    )
    assert restored.status_code == 200
    ok = client.get(ME_PATH, headers=signed_headers(agent, "GET", ME_PATH))
    assert ok.status_code == 200
    assert ok.json()["permissions"] == ["work:read", "work:write"]
    _assert_chain_valid(client, admin_headers)


def test_operator_and_agent_authentication_are_not_interchangeable(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent
) -> None:
    assert_error(client.get(ME_PATH, headers=admin_headers), 401, "missing_agent_credentials")

    signed = signed_headers(agent, "GET", "/api/v1/owners")
    assert_error(client.get("/api/v1/owners", headers=signed), 401, "admin_auth_required")

    assert_error(client.post(HEARTBEAT_PATH, headers=admin_headers), 401, "missing_agent_credentials")
