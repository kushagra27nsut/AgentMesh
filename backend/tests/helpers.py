"""Test helpers: real Ed25519 keys and an independent implementation of the signing spec."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import Client, Response

SIGNATURE_CONTEXT = "agentmesh-agent-request-v1"

# Deliberately independent from app.security so protocol regressions are caught.
def build_signing_string(
    method: str,
    path: str,
    query: str,
    body: bytes,
    timestamp: str,
    nonce: str,
) -> bytes:
    target = f"{path}?{query}" if query else path
    return "\n".join(
        [
            SIGNATURE_CONTEXT,
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            timestamp,
            nonce,
        ]
    ).encode("utf-8")


@dataclass(frozen=True)
class KeyMaterial:
    private_key: Ed25519PrivateKey
    public_key_b64: str
    raw_public_key: bytes
    fingerprint: str


@dataclass(frozen=True)
class RegisteredAgent:
    agent_id: str
    owner_id: str
    name: str
    key: KeyMaterial
    public: dict[str, Any]


def new_key_material() -> KeyMaterial:
    private_key = Ed25519PrivateKey.generate()
    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return KeyMaterial(
        private_key=private_key,
        public_key_b64=base64.b64encode(raw).decode("ascii"),
        raw_public_key=raw,
        fingerprint=hashlib.sha256(raw).hexdigest(),
    )


def signed_headers(
    agent: RegisteredAgent,
    method: str,
    path: str,
    *,
    body: bytes = b"",
    query: str = "",
    timestamp: int | str | None = None,
    nonce: str | None = None,
    claimed_agent_id: str | None = None,
    signing_key: Ed25519PrivateKey | None = None,
) -> dict[str, str]:
    timestamp_text = str(int(time.time()) if timestamp is None else timestamp)
    nonce_text = nonce if nonce is not None else secrets.token_urlsafe(18)
    message = build_signing_string(method, path, query, body, timestamp_text, nonce_text)
    signature = (signing_key or agent.key.private_key).sign(message)
    return {
        "X-Agent-Id": claimed_agent_id if claimed_agent_id is not None else agent.agent_id,
        "X-Timestamp": timestamp_text,
        "X-Nonce": nonce_text,
        "X-Signature": base64.b64encode(signature).decode("ascii"),
    }


def create_owner(
    client: Client,
    admin_headers: dict[str, str],
    display_name: str = "Owner One",
    contact: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"display_name": display_name}
    if contact is not None:
        payload["contact"] = contact
    response = client.post("/api/v1/owners", headers=admin_headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def register_agent(
    client: Client,
    admin_headers: dict[str, str],
    owner_id: str,
    name: str = "Scout",
    *,
    capabilities: tuple[str, ...] = ("research",),
    permissions: tuple[str, ...] | None = None,
    key: KeyMaterial | None = None,
    description: str = "",
    trust_score: float | None = None,
) -> RegisteredAgent:
    material = key or new_key_material()
    payload: dict[str, Any] = {
        "owner_id": owner_id,
        "name": name,
        "description": description,
        "public_key": material.public_key_b64,
        "capabilities": list(capabilities),
    }
    if permissions is not None:
        payload["permissions"] = list(permissions)
    if trust_score is not None:
        payload["trust_score"] = trust_score
    response = client.post("/api/v1/agents", headers=admin_headers, json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    return RegisteredAgent(
        agent_id=body["id"],
        owner_id=owner_id,
        name=name,
        key=material,
        public=body,
    )


HEARTBEAT_PATH = "/api/v1/agent/heartbeat"


def heartbeat_agent(client: Client, agent: RegisteredAgent) -> Response:
    return client.post(
        HEARTBEAT_PATH,
        headers=signed_headers(agent, "POST", HEARTBEAT_PATH),
    )


def register_worker(
    client: Client,
    admin_headers: dict[str, str],
    owner_id: str,
    name: str,
    *,
    capabilities: tuple[str, ...],
    trust_score: float = 0.8,
    permissions: tuple[str, ...] = ("discover", "work:read", "work:write"),
    online: bool = True,
    description: str = "",
) -> RegisteredAgent:
    """Register an assignable agent (work permissions granted) and heartbeat it online."""
    worker = register_agent(
        client,
        admin_headers,
        owner_id,
        name,
        capabilities=capabilities,
        permissions=permissions,
        description=description,
        trust_score=trust_score,
    )
    if online:
        response = heartbeat_agent(client, worker)
        assert response.status_code == 200, response.text
    return worker


def post_signed_json(
    client: Client,
    agent: RegisteredAgent,
    path: str,
    payload: dict[str, Any],
) -> Response:
    """Sign and POST a JSON body (signature covers the exact body bytes sent)."""
    body = json.dumps(payload).encode("utf-8")
    headers = signed_headers(agent, "POST", path, body=body)
    headers["Content-Type"] = "application/json"
    return client.post(path, content=body, headers=headers)


def submit_work(
    client: Client,
    agent: RegisteredAgent,
    assignment_id: str,
    content: dict[str, Any],
) -> Response:
    return post_signed_json(
        client,
        agent,
        f"/api/v1/agent/assignments/{assignment_id}/submissions",
        {"content": content},
    )


def post_review(
    client: Client,
    agent: RegisteredAgent,
    task_id: str,
    payload: dict[str, Any],
) -> Response:
    return post_signed_json(
        client, agent, f"/api/v1/agent/tasks/{task_id}/reviews", payload
    )


def assert_error(response: Response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body.keys()) == {"error"}, body
    assert body["error"]["code"] == code, body
    assert "message" in body["error"]
    assert "details" in body["error"]
    return body["error"]
