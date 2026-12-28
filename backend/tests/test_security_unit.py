"""Unit tests for canonical signing bytes, Ed25519 helpers and settings validation."""

from __future__ import annotations

import base64
import hashlib

import pytest

from app.config import Settings
from fastapi.testclient import TestClient

from app.security import (
    _reserve_nonce,
    canonical_request_bytes,
    decode_public_key,
    fingerprint_public_key,
    verify_ed25519,
)
from helpers import RegisteredAgent, build_signing_string, new_key_material

_ENV_NAMES = (
    "AGENTMESH_ADMIN_TOKEN",
    "AGENTMESH_DATABASE_URL",
    "AGENTMESH_AGENT_ONLINE_SECONDS",
    "AGENTMESH_AGENT_HEARTBEAT_INTERVAL_SECONDS",
    "AGENTMESH_AUTH_TIMESTAMP_WINDOW_SECONDS",
    "AGENTMESH_AUDIT_DEFAULT_LIMIT",
    "AGENTMESH_AUDIT_MAX_LIMIT",
    "AGENTMESH_TRUST_THRESHOLD",
)


def test_canonical_signing_string_is_exact() -> None:
    expected = (
        "agentmesh-agent-request-v1\n"
        "GET\n"
        "/api/v1/agent/me\n"
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
        "1700000000\n"
        "nonce-12345678"
    ).encode("utf-8")
    actual = canonical_request_bytes(
        method="get",
        path="/api/v1/agent/me",
        query="",
        body=b"",
        timestamp="1700000000",
        nonce="nonce-12345678",
    )
    assert actual == expected
    assert actual == build_signing_string(
        "GET", "/api/v1/agent/me", "", b"", "1700000000", "nonce-12345678"
    )


def test_canonical_signing_string_includes_raw_query_and_body_hash() -> None:
    body = b'{"note":"hello"}'
    actual = canonical_request_bytes(
        method="POST",
        path="/api/v1/discover",
        query="capability=research&online=true",
        body=body,
        timestamp="1700000001",
        nonce="nonce-abcdefgh",
    )
    lines = actual.decode("utf-8").split("\n")
    assert lines[0] == "agentmesh-agent-request-v1"
    assert lines[1] == "POST"
    assert lines[2] == "/api/v1/discover?capability=research&online=true"
    assert lines[3] == hashlib.sha256(body).hexdigest()
    assert lines[4:] == ["1700000001", "nonce-abcdefgh"]
    assert actual == build_signing_string(
        "POST", "/api/v1/discover", "capability=research&online=true", body, "1700000001", "nonce-abcdefgh"
    )


def test_canonical_signing_bytes_bind_every_component() -> None:
    base = {
        "method": "POST",
        "path": "/api/v1/agent/discover",
        "query": "capability=research&limit=5",
        "body": b'{"note":"hello"}',
        "timestamp": "1700000000",
        "nonce": "nonce-12345678",
    }
    original = canonical_request_bytes(**base)
    altered_values = {
        "method": "PUT",
        "path": "/api/v1/agent/tasks",
        "query": "limit=5&capability=research",
        "body": b'{"note":"tampered"}',
        "timestamp": "1700000001",
        "nonce": "nonce-87654321",
    }
    assert original.decode("utf-8").split("\n") == [
        "agentmesh-agent-request-v1",
        "POST",
        "/api/v1/agent/discover?capability=research&limit=5",
        hashlib.sha256(base["body"]).hexdigest(),
        "1700000000",
        "nonce-12345678",
    ]
    for key, altered in altered_values.items():
        assert canonical_request_bytes(**{**base, key: altered}) != original, key


def test_ed25519_real_signature_verification_and_rejections() -> None:
    material = new_key_material()
    other = new_key_material()
    message = b"agentmesh test message"
    signature = base64.b64encode(material.private_key.sign(message)).decode("ascii")

    assert verify_ed25519(material.public_key_b64, signature, message) is True
    assert verify_ed25519(material.public_key_b64, signature, message + b"!") is False
    assert verify_ed25519(other.public_key_b64, signature, message) is False
    assert verify_ed25519(material.public_key_b64, "not-base64!!!", message) is False
    assert verify_ed25519(material.public_key_b64, base64.b64encode(b"short").decode(), message) is False
    assert verify_ed25519(
        material.public_key_b64, base64.b64encode(b"\x00" * 64).decode(), message
    ) is False


def test_public_key_decode_and_fingerprint() -> None:
    material = new_key_material()
    raw = decode_public_key(material.public_key_b64)
    assert raw == material.raw_public_key
    assert len(raw) == 32
    assert fingerprint_public_key(material.public_key_b64) == hashlib.sha256(raw).hexdigest()
    assert fingerprint_public_key(material.public_key_b64) == material.fingerprint


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "not base64!!",
        base64.b64encode(b"x" * 31).decode("ascii"),
        base64.b64encode(b"x" * 33).decode("ascii"),
    ],
)
def test_invalid_public_keys_are_rejected(bad_key: str) -> None:
    with pytest.raises(ValueError):
        decode_public_key(bad_key)


def test_nonce_lifetime_covers_full_future_timestamp_window(
    client: TestClient, agent: RegisteredAgent
) -> None:
    """A future-dated request must not become replayable after its nonce expires early."""
    engine = client.app.state.engine
    window = 120
    now = 1_700_000_000
    future_timestamp = now + window
    kwargs = {
        "agent_id": agent.agent_id,
        "nonce": "future-timestamp-nonce",
        "window_seconds": window,
    }

    assert _reserve_nonce(
        engine,
        now_epoch=now,
        timestamp_epoch=future_timestamp,
        **kwargs,
    ) is True

    # One second after the original request time, the future-dated timestamp is
    # still fresh (age is only one second), so the nonce must still be retained.
    assert _reserve_nonce(
        engine,
        now_epoch=future_timestamp + 1,
        timestamp_epoch=future_timestamp,
        **kwargs,
    ) is False

    # Once the timestamp is stale, cleanup may remove the nonce and the string
    # can be reused by a new request; stale-timestamp checks handle old replays.
    assert _reserve_nonce(
        engine,
        now_epoch=future_timestamp + window + 5,
        timestamp_epoch=future_timestamp + window + 5,
        **kwargs,
    ) is True


def test_settings_rejects_short_token_and_non_sqlite_url() -> None:
    with pytest.raises(ValueError, match="at least 16"):
        Settings(admin_token="too-short")
    with pytest.raises(ValueError, match="SQLite"):
        Settings(admin_token="x" * 24, database_url="postgresql://example/db")
    with pytest.raises(ValueError, match="heartbeat_interval_seconds"):
        Settings(
            admin_token="x" * 24,
            agent_online_seconds=5,
            agent_heartbeat_interval_seconds=5,
        )
    with pytest.raises(ValueError, match="audit_default_limit"):
        Settings(admin_token="x" * 24, audit_default_limit=10, audit_max_limit=5)
    for bad_threshold in (-0.1, 1.1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="trust_threshold"):
            Settings(admin_token="x" * 24, trust_threshold=bad_threshold)  # type: ignore[arg-type]


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="AGENTMESH_ADMIN_TOKEN"):
        Settings.from_env()

    monkeypatch.setenv("AGENTMESH_ADMIN_TOKEN", "x" * 24)
    defaults = Settings.from_env()
    assert defaults.database_url == "sqlite:///./data/agentmesh.db"
    assert defaults.agent_online_seconds == 15
    assert defaults.auth_timestamp_window_seconds == 120
    assert defaults.trust_threshold == 0.5

    monkeypatch.setenv("AGENTMESH_DATABASE_URL", "sqlite:///./data/custom.db")
    monkeypatch.setenv("AGENTMESH_AGENT_ONLINE_SECONDS", "30")
    monkeypatch.setenv("AGENTMESH_AGENT_HEARTBEAT_INTERVAL_SECONDS", "10")
    monkeypatch.setenv("AGENTMESH_AUTH_TIMESTAMP_WINDOW_SECONDS", "90")
    monkeypatch.setenv("AGENTMESH_TRUST_THRESHOLD", "0.75")
    configured = Settings.from_env()
    assert configured.database_url == "sqlite:///./data/custom.db"
    assert configured.agent_online_seconds == 30
    assert configured.agent_heartbeat_interval_seconds == 10
    assert configured.auth_timestamp_window_seconds == 90
    assert configured.trust_threshold == 0.75

    monkeypatch.setenv("AGENTMESH_AGENT_ONLINE_SECONDS", "not-an-int")
    with pytest.raises(ValueError, match="must be an integer"):
        Settings.from_env()

    monkeypatch.setenv("AGENTMESH_AGENT_ONLINE_SECONDS", "30")
    monkeypatch.setenv("AGENTMESH_TRUST_THRESHOLD", "not-a-number")
    with pytest.raises(ValueError, match="must be a number"):
        Settings.from_env()
    monkeypatch.setenv("AGENTMESH_TRUST_THRESHOLD", "1.5")
    with pytest.raises(ValueError, match="trust_threshold"):
        Settings.from_env()
