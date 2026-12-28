"""M4 tests: signed agent client, workers, understudy recovery, e-stop stop and demo."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.validators import (
    canonical_content_json,
    content_sha256,
    validate_research,
    validate_synthesis,
    validate_verification,
)
from helpers import (
    RegisteredAgent,
    assert_error,
    create_owner,
    register_worker,
    signed_headers,
)
from workers.auditor import AuditorWorker
from workers.base import BaseWorker
from workers.client import (
    AgentAPIError,
    SignedAgentClient,
    build_signing_bytes,
    serialize_json_body,
)
from workers.content import (
    build_research_content,
    build_synthesis_content,
    build_verification_content,
    load_sources,
)
from workers.demo.orchestrator import run_demo
from workers.demo.seed import deterministic_demo_private_key, seed_demo
from workers.demo.sources import synthetic_documents, write_sources
from workers.keys import (
    encode_private_key_b64,
    fingerprint_public_key,
    load_private_key_b64,
    public_key_b64,
)
from workers.scout import ScoutWorker
from workers.scribe import ScribeWorker
from workers.understudy import UnderstudyScribeWorker

TASKS_PATH = "/api/v1/tasks"
AGENT_TASKS_PATH = "/api/v1/agent/tasks"
TEST_BASE_URL = "http://testserver"
ALL_PERMISSIONS = ("discover", "review:write", "work:read", "work:write")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _signed_client(client: TestClient, agent: RegisteredAgent) -> SignedAgentClient:
    return SignedAgentClient(
        base_url=TEST_BASE_URL,
        agent_id=agent.agent_id,
        private_key=agent.key.private_key,
        http_client=client,
    )


def _register_team(
    client: TestClient,
    admin_headers: dict[str, str],
    owner_id: str,
    *,
    understudy_owner_id: str | None = None,
    permissions: tuple[str, ...] = ALL_PERMISSIONS,
) -> dict[str, RegisteredAgent]:
    return {
        "scout": register_worker(
            client, admin_headers, owner_id, "Atlas Test Scout",
            capabilities=("research",), trust_score=0.82, permissions=permissions,
        ),
        "scribe": register_worker(
            client, admin_headers, owner_id, "Quill Test Primary",
            capabilities=("synthesis",), trust_score=0.90, permissions=permissions,
        ),
        "understudy": register_worker(
            client, admin_headers, understudy_owner_id or owner_id, "Quill Test Understudy",
            capabilities=("synthesis",), trust_score=0.60, permissions=permissions,
        ),
        "auditor": register_worker(
            client, admin_headers, owner_id, "Verity Test Auditor",
            capabilities=("verification",), trust_score=0.84, permissions=permissions,
        ),
    }


def _create_task(client: TestClient, admin_headers: dict[str, str], **overrides: Any) -> dict:
    payload: dict[str, Any] = {
        "title": "Test verified brief",
        "description": "Exercise signed workers end to end.",
        "template": "verified_brief",
        "auto_assign": True,
    }
    payload.update(overrides)
    response = client.post(TASKS_PATH, headers=admin_headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _get_task(client: TestClient, admin_headers: dict[str, str], task_id: str) -> dict:
    response = client.get(f"{TASKS_PATH}/{task_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _rows(task: dict, role: str) -> list[dict]:
    return [item for item in task["assignments"] if item["role"] == role]


def _set_estop(
    client: TestClient,
    admin_headers: dict[str, str],
    active: bool,
    reason: str | None = None,
) -> None:
    """Flip the e-stop through the real operator HTTP endpoints."""
    if active:
        response = client.post(
            "/api/v1/system/estop",
            headers=admin_headers,
            json={"reason": reason or "operator drill"},
        )
    else:
        response = client.post(
            "/api/v1/system/estop/reset",
            headers=admin_headers,
            json={"reason": "operator reset"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["estop_active"] is active


def _artifact_stub(
    artifact_id: str,
    content: dict[str, Any],
    *,
    artifact_type: str,
    status: str = "accepted",
    sha256: str | None = None,
) -> dict[str, Any]:
    canonical = canonical_content_json(content)
    return {
        "id": artifact_id,
        "artifact_type": artifact_type,
        "status": status,
        "hash_valid": True,
        "sha256": sha256 or content_sha256(canonical),
        "content": content,
        "submitted_at": "2026-01-01T00:00:00Z",
    }


class _RecordingHTTP:
    """httpx-compatible stub capturing the exact signed requests sent."""

    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
    ) -> httpx.Response:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "content": content,
            }
        )
        return self.response


def _verify_signed_call(
    call: dict[str, Any], public_key: Ed25519PrivateKey
) -> bytes:
    """Independently rebuild and verify the signature over one captured call."""
    from urllib.parse import urlsplit

    parts = urlsplit(call["url"])
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    headers = call["headers"]
    message = (
        "agentmesh-agent-request-v1\n"
        f"{call['method'].upper()}\n"
        f"{target}\n"
        f"{hashlib.sha256(call['content']).hexdigest()}\n"
        f"{headers['X-Timestamp']}\n"
        f"{headers['X-Nonce']}"
    ).encode("utf-8")
    public_key.public_key().verify(
        base64.b64decode(headers["X-Signature"]), message
    )
    return message


# ---------------------------------------------------------------------------
# Signed HTTP client (independent of server auth helpers)
# ---------------------------------------------------------------------------


def test_signed_client_signs_exact_documented_bytes_with_fresh_nonces() -> None:
    private_key = deterministic_demo_private_key("unit-client")
    nonces = iter(["nonce-aaaaaaaa", "nonce-bbbbbbbb"])
    http = _RecordingHTTP(httpx.Response(200, json={"ok": True}))
    client = SignedAgentClient(
        base_url="http://mesh.test/",
        agent_id="agent-xyz",
        private_key=private_key,
        http_client=http,
        clock=lambda: 1700000100,
        nonce_factory=lambda: next(nonces),
    )

    assert client.discover("synthesis", min_trust_score=0.5, limit=5) == {"ok": True}
    assert client.submit("assignment-1", {"z": 1, "a": "héllo"}) == {"ok": True}
    assert len(http.calls) == 2

    first, second = http.calls
    # GET: empty body, raw query must be signed exactly as sent.
    assert first["method"] == "GET"
    assert first["url"] == (
        "http://mesh.test/api/v1/agent/discover"
        "?capability=synthesis&min_trust_score=0.5&limit=5"
    )
    assert first["content"] == b""
    assert first["headers"]["X-Agent-Id"] == "agent-xyz"
    assert first["headers"]["X-Timestamp"] == "1700000100"
    assert first["headers"]["X-Nonce"] == "nonce-aaaaaaaa"
    first_message = _verify_signed_call(first, private_key)
    assert first_message == (
        "agentmesh-agent-request-v1\n"
        "GET\n"
        "/api/v1/agent/discover?capability=synthesis&min_trust_score=0.5&limit=5\n"
        + hashlib.sha256(b"").hexdigest()
        + "\n1700000100\nnonce-aaaaaaaa"
    ).encode("utf-8")

    # POST: deterministic sorted JSON bytes are signed and sent unchanged.
    assert second["method"] == "POST"
    assert second["url"] == "http://mesh.test/api/v1/agent/assignments/assignment-1/submissions"
    expected_body = (
        '{"content":{"a":"h\xe9llo","z":1}}'.encode("utf-8")
    )
    assert second["content"] == expected_body
    assert serialize_json_body({"content": {"z": 1, "a": "héllo"}}) == expected_body
    assert second["headers"]["Content-Type"] == "application/json"
    assert second["headers"]["X-Nonce"] == "nonce-bbbbbbbb"
    assert second["headers"]["X-Nonce"] != first["headers"]["X-Nonce"]
    _verify_signed_call(second, private_key)
    assert build_signing_bytes(
        method="post",
        path="/api/v1/agent/assignments/assignment-1/submissions",
        query="",
        body=expected_body,
        timestamp="1700000100",
        nonce="nonce-bbbbbbbb",
    ) == (
        "agentmesh-agent-request-v1\n"
        "POST\n"
        "/api/v1/agent/assignments/assignment-1/submissions\n"
        + hashlib.sha256(expected_body).hexdigest()
        + "\n1700000100\nnonce-bbbbbbbb"
    ).encode("utf-8")


def test_signed_client_maps_error_envelopes_and_estop_failure() -> None:
    private_key = deterministic_demo_private_key("unit-error")
    http = _RecordingHTTP(
        httpx.Response(
            423,
            json={
                "error": {
                    "code": "emergency_stop_active",
                    "message": "Emergency stop is active.",
                    "details": {"reason": "operator drill"},
                }
            },
        )
    )
    client = SignedAgentClient(
        base_url="http://mesh.test",
        agent_id="agent-xyz",
        private_key=private_key,
        http_client=http,
    )
    with pytest.raises(AgentAPIError) as estop:
        client.heartbeat()
    assert estop.value.status_code == 423
    assert estop.value.code == "emergency_stop_active"
    assert estop.value.message == "Emergency stop is active."
    assert estop.value.details == {"reason": "operator drill"}
    assert estop.value.is_estop is True

    for status_code, code, expected_estop in (
        (409, "assignment_not_active", False),
        (404, "task_not_found", False),
        (423, "some_other_code", True),
    ):
        http.response = httpx.Response(
            status_code, json={"error": {"code": code, "message": "nope", "details": None}}
        )
        with pytest.raises(AgentAPIError) as captured:
            client.list_my_tasks()
        assert captured.value.code == code
        assert captured.value.is_estop is expected_estop

    # Non-JSON failure bodies still surface as AgentAPIError.
    http.response = httpx.Response(502, text="gateway down")
    with pytest.raises(AgentAPIError) as bad_gateway:
        client.get_me()
    assert bad_gateway.value.status_code == 502
    assert bad_gateway.value.code == "http_error"
    assert "gateway down" in bad_gateway.value.message

    # All calls used distinct nonces and signed the real request.
    assert len({call["headers"]["X-Nonce"] for call in http.calls}) == len(http.calls)
    for call in http.calls:
        _verify_signed_call(call, private_key)


def test_signed_client_talks_to_real_api_signature_nonce_and_query(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _register_team(client, admin_headers, owner["id"])
    scout = _signed_client(client, team["scout"])

    heartbeat = scout.heartbeat()
    assert heartbeat["agent_id"] == team["scout"].agent_id
    assert heartbeat["estop_active"] is False
    assert heartbeat["heartbeat_interval_seconds"] == 5
    assert scout.get_me()["id"] == team["scout"].agent_id
    assert scout.list_my_tasks() == []

    discovered = scout.discover("synthesis", limit=5)
    assert discovered["capability"] == "synthesis"
    candidate_ids = [candidate["agent_id"] for candidate in discovered["candidates"]]
    assert candidate_ids == [team["scribe"].agent_id, team["understudy"].agent_id]
    assert discovered["candidates"][0]["trust_score"] == 0.9

    # Replaying the same nonce is rejected by the server.
    path = "/api/v1/agent/heartbeat"
    headers = signed_headers(team["scout"], "POST", path, nonce="replay-nonce-12345678")
    assert client.post(path, headers=headers).status_code == 200
    replay = client.post(path, headers=headers)
    assert_error(replay, 401, "nonce_replayed")

    # A wrong signing key fails against the real server.
    wrong_key = Ed25519PrivateKey.generate()
    wrong = SignedAgentClient(
        base_url=TEST_BASE_URL,
        agent_id=team["scout"].agent_id,
        private_key=wrong_key,
        http_client=client,
    )
    with pytest.raises(AgentAPIError) as invalid:
        wrong.heartbeat()
    assert invalid.value.status_code == 401
    assert invalid.value.code == "invalid_signature"


def test_demo_key_helpers_round_trip_and_validate() -> None:
    first = deterministic_demo_private_key("scout")
    second = deterministic_demo_private_key("scout")
    other = deterministic_demo_private_key("understudy")
    assert public_key_b64(first) == public_key_b64(second)
    assert fingerprint_public_key(public_key_b64(first)) == fingerprint_public_key(
        public_key_b64(second)
    )
    assert public_key_b64(first) != public_key_b64(other)
    encoded = encode_private_key_b64(first)
    restored = load_private_key_b64(encoded)
    assert public_key_b64(restored) == public_key_b64(first)
    for bad in ("not base64!!", base64.b64encode(b"short").decode("ascii")):
        with pytest.raises(ValueError):
            load_private_key_b64(bad)


# ---------------------------------------------------------------------------
# Deterministic offline content builders
# ---------------------------------------------------------------------------


def test_content_builders_are_deterministic_and_satisfy_server_validators(
    tmp_path: Path,
) -> None:
    documents = synthetic_documents()
    assert [document.source_id for document in documents] == [
        "SRC-001",
        "SRC-002",
        "SRC-003",
    ]

    # Order of local inputs never changes the output.
    research = build_research_content(documents)
    assert research == build_research_content(list(reversed(documents)))
    research_result = validate_research(research)
    assert research_result.valid is True, research_result.errors
    for document in documents:
        assert document.citation() in research["sources"]
        assert document.exact_quotation in document.citation()
        assert document.finding in research["findings"]
        assert document.source_id in document.finding

    research_artifact = _artifact_stub("research-1", research, artifact_type="research")
    good = build_synthesis_content(research_artifact)
    assert good == build_synthesis_content(research_artifact)
    research_sha = research_artifact["sha256"]
    synthesis_result = validate_synthesis(
        good,
        research_content=research,
        research_artifact_id="research-1",
        research_sha256=research_sha,
    )
    assert synthesis_result.valid is True, synthesis_result.errors
    assert good["citations"] == research["sources"]
    assert good["findings_used"] == [0, 1, 2]
    assert good["research_artifact_id"] == "research-1"
    assert good["research_sha256"] == research_sha
    section_text = " ".join(section["body"] for section in good["sections"])
    for document in documents:
        assert document.exact_quotation in section_text
        assert document.source_id in section_text

    # Deterministic demo faults are caught by the real synthesis validator.
    for fault, expected_error in (
        ("omit_citation", "citations.coverage"),
        ("omit_finding", "findings.coverage"),
    ):
        faulty = build_synthesis_content(research_artifact, fault=fault)
        faulty_result = validate_synthesis(
            faulty,
            research_content=research,
            research_artifact_id="research-1",
            research_sha256=research_sha,
        )
        assert faulty_result.valid is False
        assert faulty_result.errors == [expected_error]
    with pytest.raises(ValueError):
        build_synthesis_content(research_artifact, fault="unknown")

    # Rejected, wrong-type or tampered upstream artifacts are refused.
    rejected_research = _artifact_stub(
        "research-1", research, artifact_type="research", status="rejected"
    )
    with pytest.raises(ValueError):
        build_synthesis_content(rejected_research)
    with pytest.raises(ValueError):
        build_synthesis_content(
            _artifact_stub("research-1", research, artifact_type="verification")
        )

    synthesis_sha = content_sha256(canonical_content_json(good))
    synthesis_artifact = _artifact_stub(
        "synthesis-1", good, artifact_type="synthesis", sha256=synthesis_sha
    )
    verification = build_verification_content(research_artifact, synthesis_artifact)
    assert verification == build_verification_content(
        research_artifact, synthesis_artifact
    )
    verification_result = validate_verification(
        verification,
        synthesis_artifact_id="synthesis-1",
        synthesis_sha256=synthesis_sha,
        synthesis_content_json=canonical_content_json(good),
        synthesis_content=good,
        research_content=research,
    )
    assert verification_result.valid is True, verification_result.errors
    assert verification["artifact_id"] == "synthesis-1"
    assert verification["artifact_sha256"] == synthesis_sha
    assert verification["research_artifact_id"] == "research-1"
    assert verification["research_sha256"] == research_sha
    assert [check["name"] for check in verification["checks"]] == [
        "source_coverage",
        "claim_support",
        "hash_integrity",
    ]
    assert verification["checks"][0]["sources"] == research["sources"]
    assert verification["checks"][1]["findings"] == research["findings"]

    # Content no longer matching its stored sha256 must never be verified.
    tampered = _artifact_stub(
        "synthesis-1", good, artifact_type="synthesis", sha256="0" * 64
    )
    with pytest.raises(ValueError):
        build_verification_content(research_artifact, tampered)

    # sources.json round-trips through load_sources.
    written = write_sources(tmp_path / "sources", documents)
    assert load_sources(written) == documents


# ---------------------------------------------------------------------------
# Worker loop: signed heartbeat, polling, stage gating, submissions
# ---------------------------------------------------------------------------


def test_workers_complete_verified_brief_through_signed_http(
    client: TestClient, admin_headers: dict[str, str], owner: dict, tmp_path: Path
) -> None:
    team = _register_team(client, admin_headers, owner["id"])
    task = _create_task(client, admin_headers)
    task_id = task["id"]
    assert _rows(task, "scribe")[0]["agent_id"] == team["scribe"].agent_id

    sources_path = write_sources(tmp_path / "sources")
    scout_client = _signed_client(client, team["scout"])
    scribe_client = _signed_client(client, team["scribe"])
    auditor_client = _signed_client(client, team["auditor"])
    scout = ScoutWorker(
        client=scout_client, sources_path=sources_path, name=team["scout"].name
    )
    scribe = ScribeWorker(client=scribe_client, name=team["scribe"].name)
    auditor = AuditorWorker(client=auditor_client, name=team["auditor"].name)

    # Stage gating through the real signed API: downstream workers wait.
    auditor_wait = auditor.tick()
    assert auditor_wait.stopped is False
    assert auditor_wait.handled == [
        {
            "assignment_id": _rows(task, "auditor")[0]["id"],
            "task_id": task_id,
            "role": "auditor",
            "status": "waiting",
            "reason": "research_not_ready",
        }
    ]
    scribe_wait = scribe.tick()
    assert scribe_wait.handled[0]["status"] == "waiting"
    assert scribe_wait.handled[0]["reason"] == "research_not_ready"
    # Waiting is idempotent and logged once per (task, assignment, reason).
    assert scribe.tick().handled[0]["status"] == "waiting"
    assert len([e for e in scribe.events if e["event"] == "assignment.waiting"]) == 1
    assert _get_task(client, admin_headers, task_id)["status"] == "assigned"

    # Scout: heartbeat -> poll -> signed discovery -> signed submission.
    scout_outcome = scout.tick()
    assert scout_outcome.heartbeat["agent_id"] == team["scout"].agent_id
    assert scout_outcome.heartbeat["estop_active"] is False
    assert scout_outcome.polled == 1
    assert scout_outcome.active_assignments == 1
    assert len(scout_outcome.handled) == 1
    research_handled = scout_outcome.handled[0]
    assert research_handled["status"] == "accepted"
    assert research_handled["artifact_type"] == "research"
    research_id = research_handled["artifact_id"]
    discovery_events = [e for e in scout.events if e["event"] == "discovery.completed"]
    assert len(discovery_events) == 1
    assert discovery_events[0]["capability"] == "synthesis"
    # The already-assigned primary Scribe is busy; the free understudy is the
    # only eligible synthesis candidate at that moment.
    assert [c["agent_id"] for c in discovery_events[0]["candidates"]] == [
        team["understudy"].agent_id
    ]
    excluded = {
        item["agent_id"]: item["reasons"] for item in discovery_events[0]["excluded"]
    }
    assert "agent_busy" in excluded[team["scribe"].agent_id]
    assert "agent_busy" in excluded[team["auditor"].agent_id]

    # Scribe: reads accepted research artifact over signed HTTP and cites it.
    scribe_outcome = scribe.tick()
    assert scribe_outcome.handled[0]["status"] == "accepted"
    assert scribe_outcome.handled[0]["artifact_type"] == "synthesis"
    synthesis_id = scribe_outcome.handled[0]["artifact_id"]
    accepted_artifacts = scout_client.list_task_artifacts(task_id)
    assert [a["artifact_type"] for a in accepted_artifacts] == ["research", "synthesis"]
    synthesis_artifact = scout_client.get_artifact(synthesis_id)
    assert synthesis_artifact["content"]["research_artifact_id"] == research_id
    assert synthesis_artifact["content"]["research_sha256"] == (
        research_handled["sha256"]
    )
    assert len(synthesis_artifact["content"]["citations"]) == 3
    assert synthesis_artifact["references"] == {
        "research_artifact_id": research_id,
        "research_sha256": research_handled["sha256"],
    }

    # Auditor: reads both upstream artifacts, verifies id + sha + checks.
    auditor_outcome = auditor.tick()
    assert auditor_outcome.handled[0]["status"] == "accepted"
    verification_id = auditor_outcome.handled[0]["artifact_id"]
    verification_artifact = auditor_client.get_artifact(verification_id)
    assert verification_artifact["content"]["artifact_id"] == synthesis_id
    assert verification_artifact["content"]["artifact_sha256"] == (
        scribe_outcome.handled[0]["sha256"]
    )
    assert [check["name"] for check in verification_artifact["content"]["checks"]] == [
        "source_coverage",
        "claim_support",
        "hash_integrity",
    ]
    task_after_work = _get_task(client, admin_headers, task_id)
    assert task_after_work["status"] == "awaiting_acceptance"
    assert all(
        row["status"] == "completed"
        for row in task_after_work["assignments"]
        if row["role"] in ("scout", "scribe", "auditor")
    )

    # Completed assignments are no longer active: later ticks do no work.
    for worker in (scout, scribe, auditor):
        idle = worker.tick()
        assert idle.stopped is False
        assert idle.polled == 1
        assert idle.active_assignments == 0
        assert idle.handled == []
    assert len(scout_client.list_task_artifacts(task_id)) == 3

    # Operator accept and post-completion review through signed HTTP.
    accepted = client.post(
        f"{TASKS_PATH}/{task_id}/accept",
        headers=admin_headers,
        json={"reason": "Validated brief accepted."},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"
    review = auditor_client.create_review(
        task_id, team["scout"].agent_id, 5, "Clear, fully sourced research."
    )
    assert review["rating"] == 5
    assert review["weight"] == 0.25  # same owner -> anti-collusion weight
    assert auditor_client.list_reviews(task_id) == [review]
    # Non-participants cannot read artifacts, but participants can.
    outsider = register_worker(
        client, admin_headers, owner["id"], "Outside Agent",
        capabilities=("research",), trust_score=0.80, permissions=ALL_PERMISSIONS,
    )
    with pytest.raises(AgentAPIError) as denied:
        _signed_client(client, outsider).list_task_artifacts(task_id)
    assert denied.value.status_code == 403
    assert denied.value.code == "task_access_denied"
    with pytest.raises(AgentAPIError) as not_found:
        scout_client.list_task_artifacts("00000000-0000-0000-0000-000000000000")
    assert not_found.value.status_code == 404
    assert not_found.value.code == "task_not_found"

    verify = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verify["valid"] is True


# ---------------------------------------------------------------------------
# Primary Scribe failure and automatic Understudy recovery
# ---------------------------------------------------------------------------


def test_primary_scribe_fault_is_rejected_and_understudy_recovers(
    client: TestClient, admin_headers: dict[str, str], owner: dict, tmp_path: Path
) -> None:
    understudy_owner = create_owner(client, admin_headers, "Understudy Owner", "under@test")
    team = _register_team(
        client, admin_headers, owner["id"], understudy_owner_id=understudy_owner["id"]
    )
    # Separate identity, owner and keypair for the understudy.
    assert team["understudy"].owner_id != team["scribe"].owner_id
    assert team["understudy"].agent_id != team["scribe"].agent_id
    assert team["understudy"].key.fingerprint != team["scribe"].key.fingerprint
    assert team["understudy"].key.private_key.private_bytes_raw() != (
        team["scribe"].key.private_key.private_bytes_raw()
    )

    task = _create_task(client, admin_headers, title="Understudy recovery brief")
    task_id = task["id"]
    assert _rows(task, "scribe")[0]["agent_id"] == team["scribe"].agent_id
    assert _rows(task, "scribe")[0]["is_understudy"] is False

    sources_path = write_sources(tmp_path / "sources")
    scout = ScoutWorker(
        client=_signed_client(client, team["scout"]),
        sources_path=sources_path,
        name=team["scout"].name,
    )
    primary = ScribeWorker(
        client=_signed_client(client, team["scribe"]),
        name=team["scribe"].name,
        fault="omit_citation",
    )
    understudy = UnderstudyScribeWorker(
        client=_signed_client(client, team["understudy"]),
        name=team["understudy"].name,
    )
    auditor = AuditorWorker(
        client=_signed_client(client, team["auditor"]), name=team["auditor"].name
    )
    assert primary.client.agent_id != understudy.client.agent_id

    for _ in range(4):
        for worker in (scout, primary, understudy, auditor):
            outcome = worker.tick()
            assert outcome.stopped is False
        if _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance":
            break
    else:  # pragma: no cover - diagnostic for a failed flow
        raise AssertionError("workers did not reach awaiting_acceptance")

    # Primary Scribe was rejected deterministically and told about the rematch.
    rejected_events = [e for e in primary.events if e["event"] == "work.rejected"]
    assert len(rejected_events) == 1
    rejection = rejected_events[0]
    assert rejection["errors"] == ["citations.coverage"]
    assert rejection["reason"] == "validation_failed:synthesis_v1:citations.coverage"
    assert rejection["rematch"]["feasible"] is True
    assert rejection["rematch"]["assignments"] == [
        {
            "assignment_id": rejection["rematch"]["assignments"][0]["assignment_id"],
            "role": "scribe",
            "agent_id": team["understudy"].agent_id,
            "is_understudy": True,
        }
    ]
    # A rejected assignment is no longer active; the primary never submits again.
    assert [e for e in primary.events if e["event"] == "work.submitted"] == []
    assert primary.tick().handled == []

    # Understudy received the reassigned scribe row flagged is_understudy=true.
    receipt = [
        e for e in understudy.events if e["event"] == "understudy.assignment_received"
    ]
    assert len(receipt) == 1
    assert receipt[0]["is_understudy"] is True
    assert receipt[0]["agent_id"] == team["understudy"].agent_id
    submitted = [e for e in understudy.events if e["event"] == "work.submitted"]
    assert len(submitted) == 1
    assert submitted[0]["artifact_type"] == "synthesis"
    assert submitted[0]["is_understudy"] is True
    assert submitted[0]["errors"] == []
    understudy_synthesis_id = submitted[0]["artifact_id"]

    # Artifacts: research accepted, primary synthesis rejected, understudy
    # synthesis accepted, verification accepted (bound to understudy synthesis).
    artifacts = _signed_client(client, team["scout"]).list_task_artifacts(task_id)
    assert [(a["artifact_type"], a["status"]) for a in artifacts] == [
        ("research", "accepted"),
        ("synthesis", "rejected"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]
    rejected_artifact, accepted_synthesis, verification = artifacts[1:]
    assert rejected_artifact["agent_id"] == team["scribe"].agent_id
    assert rejected_artifact["rejected_by"] == "validator"
    assert rejected_artifact["validation"]["errors"] == ["citations.coverage"]
    assert accepted_synthesis["agent_id"] == team["understudy"].agent_id
    assert accepted_synthesis["content"]["citations"] == (
        artifacts[0]["content"]["sources"]
    )
    assert accepted_synthesis["content"]["findings_used"] == [0, 1, 2]
    assert verification["content"]["artifact_id"] == understudy_synthesis_id
    assert verification["content"]["artifact_sha256"] == accepted_synthesis["sha256"]
    assert verification["agent_id"] == team["auditor"].agent_id

    final_task = _get_task(client, admin_headers, task_id)
    assert final_task["status"] == "awaiting_acceptance"
    scribe_rows = _rows(final_task, "scribe")
    assert [(row["agent_id"], row["status"], row["is_understudy"]) for row in scribe_rows] == [
        (team["scribe"].agent_id, "failed", False),
        (team["understudy"].agent_id, "completed", True),
    ]

    # Trust moved in the right directions from verified outcomes only.
    primary_profile = client.get(
        f"/api/v1/agents/{team['scribe'].agent_id}", headers=admin_headers
    ).json()
    understudy_profile = client.get(
        f"/api/v1/agents/{team['understudy'].agent_id}", headers=admin_headers
    ).json()
    assert primary_profile["trust_score"] == 0.6
    assert primary_profile["reputation"]["successes"] == 0
    assert primary_profile["reputation"]["failures"] == 1
    assert understudy_profile["trust_score"] == 0.733333
    assert understudy_profile["reputation"]["successes"] == 1
    assert understudy_profile["reputation"]["failures"] == 0
    verify = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verify["valid"] is True


# ---------------------------------------------------------------------------
# Emergency-stop awareness: workers stop before polling/submitting
# ---------------------------------------------------------------------------


class _FakeAgentClient:
    """Minimal signed-client double used to test loop control without a server."""

    def __init__(self, agent_id: str = "fake-agent-id") -> None:
        self.agent_id = agent_id
        self.heartbeats = 0
        self.polls = 0

    def heartbeat(self) -> dict[str, Any]:
        self.heartbeats += 1
        return {
            "agent_id": self.agent_id,
            "server_time": "2026-01-01T00:00:00Z",
            "estop_active": False,
            "heartbeat_interval_seconds": 5,
        }

    def list_my_tasks(self) -> list[dict[str, Any]]:
        self.polls += 1
        return []


class _NoopWorker(BaseWorker):
    role = "scout"


def test_base_worker_run_loop_stops_immediately_when_heartbeat_reports_estop() -> None:
    class EstopHeartbeatClient(_FakeAgentClient):
        def heartbeat(self) -> dict[str, Any]:
            self.heartbeats += 1
            return {
                "agent_id": self.agent_id,
                "server_time": "2026-01-01T00:00:00Z",
                "estop_active": True,
                "heartbeat_interval_seconds": 5,
            }

    fake = EstopHeartbeatClient()
    worker = _NoopWorker(client=fake, name="Fake Scout")
    sleeps: list[float] = []
    outcomes = worker.run(max_iterations=5, idle_sleep=10.0, sleep=sleeps.append)
    assert len(outcomes) == 1
    assert outcomes[0].stopped is True
    assert outcomes[0].stop_reason == "emergency_stop"
    assert outcomes[0].heartbeat["estop_active"] is True
    assert outcomes[0].polled == 0
    assert outcomes[0].handled == []
    assert fake.heartbeats == 1
    assert fake.polls == 0
    assert sleeps == []
    assert worker.stopped is True
    assert worker.stop_reason == "emergency_stop"
    assert worker.events[-1]["event"] == "worker.stopped"
    assert worker.events[-1]["estop_active"] is True

    # A stopped worker never resumes on its own or sends more traffic.
    events_before = len(worker.events)
    assert worker.run(max_iterations=3) == []
    assert worker.tick().stopped is True
    assert fake.heartbeats == 1
    assert fake.polls == 0
    assert len(worker.events) == events_before


def test_base_worker_stops_on_423_emergency_stop_from_heartbeat_poll_or_submit() -> None:
    class EstopHeartbeatClient(_FakeAgentClient):
        def heartbeat(self) -> dict[str, Any]:
            self.heartbeats += 1
            raise AgentAPIError(423, "emergency_stop_active", "Emergency stop is active.")

    heartbeat_worker = _NoopWorker(client=EstopHeartbeatClient(), name="Heartbeat Stop")
    heartbeat_outcome = heartbeat_worker.tick()
    assert heartbeat_outcome.stopped is True
    assert heartbeat_outcome.stop_reason == "emergency_stop"
    assert heartbeat_worker.stopped is True

    class EstopPollClient(_FakeAgentClient):
        def list_my_tasks(self) -> list[dict[str, Any]]:
            self.polls += 1
            raise AgentAPIError(423, "emergency_stop_active", "Emergency stop is active.")

    poll_fake = EstopPollClient()
    poll_worker = _NoopWorker(client=poll_fake, name="Poll Stop")
    poll_outcome = poll_worker.tick()
    assert poll_outcome.stopped is True
    assert poll_outcome.stop_reason == "emergency_stop"
    assert poll_fake.heartbeats == 1
    assert poll_fake.polls == 1
    assert poll_worker.stopped is True

    class EstopSubmitClient(_FakeAgentClient):
        def list_my_tasks(self) -> list[dict[str, Any]]:
            self.polls += 1
            return [
                {
                    "assignment_id": "assignment-1",
                    "task_id": "task-1",
                    "role": "scout",
                    "assignment_status": "assigned",
                    "task_status": "assigned",
                    "is_understudy": False,
                }
            ]

        def submit(self, assignment_id: str, content: dict[str, Any]) -> dict[str, Any]:
            raise AgentAPIError(423, "emergency_stop_active", "Emergency stop is active.")

    class SubmittingWorker(BaseWorker):
        role = "scout"

        def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
            return self._submit(assignment, {"summary": "work that must not land"})

    submit_fake = EstopSubmitClient()
    submit_worker = SubmittingWorker(client=submit_fake, name="Submit Stop")
    submit_outcome = submit_worker.tick()
    assert submit_outcome.stopped is True
    assert submit_outcome.stop_reason == "emergency_stop"
    assert submit_outcome.handled == []
    assert submit_worker.stopped is True
    assert [e for e in submit_worker.events if e["event"] == "work.submitted"] == []


def test_active_estop_flag_halts_workers_before_any_mutation_and_restart_resumes(
    client: TestClient, admin_headers: dict[str, str], owner: dict, tmp_path: Path
) -> None:
    team = _register_team(client, admin_headers, owner["id"])
    task = _create_task(client, admin_headers, title="E-stop halt brief")
    task_id = task["id"]
    sources_path = write_sources(tmp_path / "sources")

    def build_workers() -> tuple[ScoutWorker, ScribeWorker, AuditorWorker]:
        return (
            ScoutWorker(
                client=_signed_client(client, team["scout"]),
                sources_path=sources_path,
                name=team["scout"].name,
            ),
            ScribeWorker(
                client=_signed_client(client, team["scribe"]), name=team["scribe"].name
            ),
            AuditorWorker(
                client=_signed_client(client, team["auditor"]), name=team["auditor"].name
            ),
        )

    scout, scribe, auditor = build_workers()
    # One accepted submission happens before the switch is thrown.
    assert scout.tick().handled[0]["status"] == "accepted"

    _set_estop(client, admin_headers, True, "operator drill")
    assert client.get("/api/v1/system/status").json()["estop_active"] is True

    for worker in (scout, scribe, auditor):
        outcome = worker.tick()
        assert outcome.stopped is True
        assert outcome.stop_reason == "emergency_stop"
        assert outcome.heartbeat["estop_active"] is True
        assert outcome.polled == 0
        assert outcome.active_assignments == 0
        assert outcome.handled == []
        assert worker.stopped is True
        assert worker.events[-1]["event"] == "worker.stopped"
        assert worker.events[-1]["estop_active"] is True

    # Scribe never submitted even though accepted research existed; the task
    # and artifact ledger are exactly as they were before the flag was set.
    task_while_stopped = _get_task(client, admin_headers, task_id)
    assert task_while_stopped["status"] != "awaiting_acceptance"
    assert [
        row["status"] for row in task_while_stopped["assignments"] if row["role"] == "scribe"
    ] == ["assigned"]
    artifacts_while_stopped = client.get(
        f"{TASKS_PATH}/{task_id}/artifacts", headers=admin_headers
    ).json()
    assert [(a["artifact_type"], a["status"]) for a in artifacts_while_stopped] == [
        ("research", "accepted")
    ]
    # An active worker leaves the e-stop alone too: additional ticks are inert.
    for worker in (scout, scribe, auditor):
        assert worker.tick().stopped is True
        assert worker.run(max_iterations=3) == []

    # After the operator clears the flag, freshly started workers observe
    # estop_active=false and finish the remaining stages.
    _set_estop(client, admin_headers, False)
    assert client.get("/api/v1/system/status").json()["estop_active"] is False
    restarted_scout, restarted_scribe, restarted_auditor = build_workers()
    for worker in (restarted_scout, restarted_scribe, restarted_auditor):
        outcome = worker.tick()
        assert outcome.stopped is False
        assert outcome.heartbeat["estop_active"] is False
    final_task = _get_task(client, admin_headers, task_id)
    assert final_task["status"] == "awaiting_acceptance"
    final_artifacts = client.get(
        f"{TASKS_PATH}/{task_id}/artifacts", headers=admin_headers
    ).json()
    assert [(a["artifact_type"], a["status"]) for a in final_artifacts] == [
        ("research", "accepted"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]
    assert client.get("/api/v1/audit/verify", headers=admin_headers).json()["valid"] is True


# ---------------------------------------------------------------------------
# Demo seed and orchestrator (injected TestClient, then embedded live server)
# ---------------------------------------------------------------------------


def test_demo_seed_registers_six_agents_and_writes_sources_and_manifest(
    client: TestClient, admin_headers: dict[str, str], tmp_path: Path
) -> None:
    admin_token = client.app.state.settings.admin_token
    seed = seed_demo(
        base_url=TEST_BASE_URL,
        admin_token=admin_token,
        output_dir=tmp_path,
        http_client=client,
    )

    assert set(seed.owners) == {"civic", "understudy", "night", "trial"}
    assert list(seed.agents) == [
        "scout",
        "scribe",
        "understudy",
        "auditor",
        "offline_decoy",
        "low_trust_decoy",
    ]
    assert seed.worker_slugs() == ["scout", "scribe", "understudy", "auditor"]

    # files
    sources_text = (tmp_path / "sources.json").read_text(encoding="utf-8")
    sources = json.loads(sources_text)
    assert [item["source_id"] for item in sources] == ["SRC-001", "SRC-002", "SRC-003"]
    assert all(item["exact_quotation"] for item in sources)
    assert load_sources(tmp_path / "sources.json") == seed.documents
    manifest_text = (tmp_path / "seed.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert "Synthetic demo identities" in manifest["warning"]
    assert set(manifest["agents"]) == set(seed.agents)
    assert admin_token not in manifest_text
    assert manifest["agents"]["understudy"]["private_key_b64"] == (
        encode_private_key_b64(deterministic_demo_private_key("understudy"))
    )

    # Registered server state via the operator API.
    profiles = client.get("/api/v1/agents", headers=admin_headers).json()
    by_id = {profile["id"]: profile for profile in profiles}
    for slug, agent in seed.agents.items():
        profile = by_id[agent.agent_id]
        assert profile["name"] == agent.name
        assert profile["owner_id"] == agent.owner_id
        assert profile["trust_score"] == pytest.approx(agent.trust_score)
        assert profile["key_fingerprint"] == agent.key_fingerprint
        assert profile["online"] is agent.online
        assert profile["capabilities"] == agent.capabilities
        assert profile["permissions"] == agent.permissions
        assert manifest["agents"][slug]["agent_id"] == agent.agent_id

    # Decoys demonstrate explainability; primary and understudy are separate.
    assert seed.agent("offline_decoy").online is False
    assert seed.agent("offline_decoy").trust_score == 0.95
    assert seed.agent("low_trust_decoy").trust_score == 0.3
    assert seed.agent("scribe").owner_id != seed.agent("understudy").owner_id
    assert seed.agent("scribe").key_fingerprint != seed.agent("understudy").key_fingerprint
    assert public_key_b64(seed.agent("scribe").private_key()) == seed.agent("scribe").public_key

    # Each seeded online worker can authenticate with its own key.
    for slug in ("scout", "scribe", "understudy", "auditor"):
        agent = seed.agent(slug)
        signed = agent.client(TEST_BASE_URL, http_client=client)
        assert signed.get_me()["id"] == agent.agent_id
        assert signed.list_my_tasks() == []


def test_demo_orchestrator_end_to_end_with_injected_test_client(
    client: TestClient, tmp_path: Path
) -> None:
    admin_token = client.app.state.settings.admin_token
    report = run_demo(
        output_dir=tmp_path,
        base_url=TEST_BASE_URL,
        admin_token=admin_token,
        http_client_factory=lambda: client,
        max_rounds=6,
    )

    # Core end state
    assert report["server"]["mode"] == "test-client"
    task = report["task"]
    assert task["status"] == "completed"
    assert task["title"] == "Heat-Wave Resilience Verified Brief"
    assert report["task_created"]["status"] == "assigned"

    seed_agents = {entry["slug"]: entry for entry in report["seed_agents"]}
    assert seed_agents["scribe"]["agent_id"] != seed_agents["understudy"]["agent_id"]
    assert seed_agents["scribe"]["owner_id"] != seed_agents["understudy"]["owner_id"]
    assert seed_agents["scribe"]["key_fingerprint"] != seed_agents["understudy"]["key_fingerprint"]

    # All provenance checks passed and are individually named.
    checks = {check["name"]: check for check in report["provenance_checks"]}
    assert list(checks) == [
        "team_auto_assigned",
        "artifact_chain_complete",
        "primary_scribe_rejected",
        "understudy_recovered",
        "exact_quotes_preserved",
        "artifact_references_pinned",
        "artifact_hashes_valid",
        "human_accepted",
        "bounded_reviews_applied",
        "audit_chain_valid",
    ]
    assert all(check["passed"] for check in checks.values()), checks

    # Initial auto-assignment chose the primary Scribe; the backend rematch
    # chose the understudy after the deterministic validation failure.
    by_role: dict[str, list[dict]] = {}
    for row in task["assignments"]:
        by_role.setdefault(row["role"], []).append(row)
    assert [(row["agent_id"], row["status"], row["is_understudy"]) for row in by_role["scribe"]] == [
        (seed_agents["scribe"]["agent_id"], "failed", False),
        (seed_agents["understudy"]["agent_id"], "completed", True),
    ]
    assert by_role["scout"][0]["status"] == "completed"
    assert by_role["auditor"][0]["status"] == "completed"

    # Artifact ledger and independent hash recomputation of the content.
    artifacts = report["artifacts"]
    assert [(a["artifact_type"], a["status"]) for a in artifacts] == [
        ("research", "accepted"),
        ("synthesis", "rejected"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]
    accepted_research, rejected_primary, accepted_synthesis, accepted_verification = artifacts
    assert rejected_primary["agent_id"] == seed_agents["scribe"]["agent_id"]
    assert rejected_primary["validation"]["errors"] == ["citations.coverage"]
    assert accepted_synthesis["agent_id"] == seed_agents["understudy"]["agent_id"]
    assert accepted_synthesis["sha256"] == content_sha256(
        canonical_content_json(accepted_synthesis["content"])
    )
    assert accepted_verification["sha256"] == content_sha256(
        canonical_content_json(accepted_verification["content"])
    )
    assert accepted_synthesis["references"]["research_artifact_id"] == accepted_research["id"]
    assert accepted_verification["references"]["synthesis_artifact_id"] == accepted_synthesis["id"]
    assert all(artifact["hash_valid"] is True for artifact in artifacts)

    # Sources, IDs and exact quotations survived to the accepted synthesis and
    # verification evidence.
    synthesis_content = accepted_synthesis["content"]
    section_text = " ".join(section["body"] for section in synthesis_content["sections"])
    for document in synthetic_documents():
        assert document.citation() in accepted_research["content"]["sources"]
        assert document.citation() in synthesis_content["citations"]
        assert document.exact_quotation in section_text
    verification_checks = {
        check["name"]: check for check in accepted_verification["content"]["checks"]
    }
    assert verification_checks["source_coverage"]["sources"] == accepted_research["content"]["sources"]
    assert verification_checks["claim_support"]["findings"] == accepted_research["content"]["findings"]

    # Reviews and trust outcomes
    assert len(report["reviews"]) == 2
    assert sorted(review["weight"] for review in report["reviews"]) == [0.25, 1.0]
    before = {agent["id"]: agent for agent in report["agents_before_reviews"]}
    final = {agent["id"]: agent for agent in report["agents"]}
    primary_id = seed_agents["scribe"]["agent_id"]
    understudy_id = seed_agents["understudy"]["agent_id"]
    auditor_id = seed_agents["auditor"]["agent_id"]
    assert before[primary_id]["trust_score"] == 0.6
    assert final[primary_id]["trust_score"] == 0.6
    assert final[primary_id]["reputation"]["failures"] == 1
    assert before[understudy_id]["trust_score"] == 0.733333
    assert final[understudy_id]["trust_score"] > before[understudy_id]["trust_score"]
    assert final[understudy_id]["reputation"]["review_weight"] == 1.0
    assert final[auditor_id]["reputation"]["review_weight"] == 0.25
    assert final[auditor_id]["trust_score"] < before[auditor_id]["trust_score"]  # rating 4 < outcome

    # Audit chain verified, with the whole task story represented.
    verify = report["audit"]["verify"]
    assert verify["valid"] is True
    assert verify["checked"] >= 30
    actions = [entry["action"] for entry in report["audit"]["task_entries"]]
    for expected_action in (
        "task.created",
        "task.assigned",
        "submission.accepted",
        "submission.rejected",
        "trust.updated",
        "task.accepted",
        "review.created",
    ):
        assert expected_action in actions
    assert actions.count("submission.rejected") == 1
    assert actions.count("submission.accepted") == 3
    assert actions.count("task.accepted") == 1

    # Worker evidence: signed discovery and submissions, understudy receipt.
    events = report["workers"]["events"]
    assert all(event["event"] != "worker.stopped" for event in events)
    rejected_events = [event for event in events if event["event"] == "work.rejected"]
    assert len(rejected_events) == 1
    assert rejected_events[0]["agent"] == "Quill Primary"
    assert rejected_events[0]["errors"] == ["citations.coverage"]
    accepted_events = [event for event in events if event["event"] == "work.submitted"]
    assert [(event["role"], event["agent"]) for event in accepted_events] == [
        ("scout", "Atlas Scout"),
        ("scribe", "Quill Understudy"),
        ("auditor", "Verity Auditor"),
    ]
    receipts = [event for event in events if event["event"] == "understudy.assignment_received"]
    assert len(receipts) == 1 and receipts[0]["is_understudy"] is True
    discovery_events = [event for event in events if event["event"] == "discovery.completed"]
    assert len(discovery_events) == 4
    # Discovery evidence is explainable (decoys and busy agents have reasons).
    scout_discovery = discovery_events[0]
    excluded_reasons = {
        item["name"]: item["reasons"] for item in scout_discovery["excluded"]
    }
    assert excluded_reasons["Night Owl Scribe"] == ["agent_offline"]
    assert "trust_below_threshold:0.3<0.5" in excluded_reasons["Provisional Scribe"]
    assert "agent_busy" in excluded_reasons["Quill Primary"]

    # Output files exist and the Markdown brief carries the provenance.
    expected_files = [
        "sources.json",
        "seed.json",
        "task_created.json",
        "task_final.json",
        "artifacts.json",
        "reviews.json",
        "agents.json",
        "audit.json",
        "workers.json",
        "verified_brief.json",
        "verified_brief.md",
    ]
    for name in expected_files:
        assert (tmp_path / name).is_file(), name
    assert json.loads((tmp_path / "verified_brief.json").read_text(encoding="utf-8")) == report
    markdown = (tmp_path / "verified_brief.md").read_text(encoding="utf-8")
    assert "## Provenance checks" in markdown
    assert "PASS" in markdown and "FAIL" not in markdown
    assert "Primary Scribe failure" in markdown
    assert "is_understudy=true" in markdown
    for document in synthetic_documents():
        assert document.source_id in markdown
        assert document.exact_quotation in markdown
    assert accepted_research["sha256"] in markdown
    assert accepted_synthesis["sha256"] in markdown
    assert accepted_verification["sha256"] in markdown
    assert "citations.coverage" in markdown
    assert "valid=True" in markdown

    # Two runs on separate fresh databases produce identical artifact content
    # hashes (IDs differ because artifacts are keyed per run).
    from app.config import Settings
    from app.main import create_app

    other_settings = Settings(
        admin_token=admin_token,
        database_url=f"sqlite:///{(tmp_path / 'second-run.db').as_posix()}",
    )
    with TestClient(create_app(other_settings)) as second_client:
        second_report = run_demo(
            output_dir=tmp_path / "second-run",
            base_url=TEST_BASE_URL,
            admin_token=admin_token,
            http_client_factory=lambda: second_client,
            max_rounds=6,
        )
    assert all(check["passed"] for check in second_report["provenance_checks"])

    def accepted(report_data: dict, artifact_type: str, *, status: str = "accepted") -> dict:
        return next(
            a
            for a in report_data["artifacts"]
            if a["artifact_type"] == artifact_type and a["status"] == status
        )

    # The Scout's research artifact has no upstream IDs in its content, so its
    # bytes and SHA-256 are identical across independent fresh runs. Synthesis
    # and verification pin the per-run artifact UUIDs, so their hashes differ
    # while their structure and citations stay deterministic.
    research_first = accepted(report, "research")
    research_second = accepted(second_report, "research")
    assert research_first["sha256"] == research_second["sha256"]
    assert research_first["content"] == research_second["content"]
    synthesis_first = accepted(report, "synthesis")
    synthesis_second = accepted(second_report, "synthesis")
    assert synthesis_first["id"] != synthesis_second["id"]
    assert synthesis_first["sha256"] != synthesis_second["sha256"]
    assert synthesis_first["content"]["citations"] == synthesis_second["content"]["citations"]
    assert synthesis_first["content"]["findings_used"] == synthesis_second["content"]["findings_used"]
    assert [section["heading"] for section in synthesis_first["content"]["sections"]] == [
        section["heading"] for section in synthesis_second["content"]["sections"]
    ]
    verification_second = accepted(second_report, "verification")
    assert verification_second["content"]["artifact_sha256"] == synthesis_second["sha256"]
    assert accepted(second_report, "synthesis", status="rejected")["validation"]["errors"] == [
        "citations.coverage"
    ]


def test_embedded_live_server_demo_runs_end_to_end_and_stops(tmp_path: Path) -> None:
    report = run_demo(output_dir=tmp_path, max_rounds=6, startup_timeout=25.0)
    assert report["server"]["mode"] == "embedded"
    assert report["server"]["base_url"].startswith("http://127.0.0.1:")
    assert report["task"]["status"] == "completed"
    assert all(check["passed"] for check in report["provenance_checks"])
    assert report["audit"]["verify"]["valid"] is True
    assert (tmp_path / "verified_brief.md").is_file()
    assert (tmp_path / "verified_brief.json").is_file()
    assert (tmp_path / "server.log").is_file()
    parsed = json.loads((tmp_path / "verified_brief.json").read_text(encoding="utf-8"))
    assert parsed["task"]["id"] == report["task"]["id"]
    assert parsed["server"]["mode"] == "embedded"
    # The orchestrator stopped its embedded server before returning.
    port = int(report["server"]["base_url"].rsplit(":", 1)[1])
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        assert sock.connect_ex(("127.0.0.1", port)) != 0
