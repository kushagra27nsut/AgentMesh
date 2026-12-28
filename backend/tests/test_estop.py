"""Emergency-stop enforcement tests: guard, operator controls, exceptions and workers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    heartbeat_agent,
    new_key_material,
    post_review,
    register_worker,
    signed_headers,
    submit_work,
)

from app.models import SystemState
from workers.auditor import AuditorWorker
from workers.client import SignedAgentClient
from workers.demo.sources import write_sources
from workers.scout import ScoutWorker
from workers.scribe import ScribeWorker

TASKS_PATH = "/api/v1/tasks"
AGENT_TASKS_PATH = "/api/v1/agent/tasks"
AGENTS_PATH = "/api/v1/agents"
OWNERS_PATH = "/api/v1/owners"
ESTOP_PATH = "/api/v1/system/estop"
ESTOP_RESET_PATH = "/api/v1/system/estop/reset"
ESTOP_RESUME_PATH = "/api/v1/system/estop/resume"
TEST_BASE_URL = "http://testserver"
REVIEW_PERMISSIONS = ("discover", "work:read", "work:write", "review:write")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _activate(client: TestClient, admin_headers: dict[str, str], reason: str) -> dict:
    response = client.post(ESTOP_PATH, headers=admin_headers, json={"reason": reason})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["estop_active"] is True
    return body


def _reset(
    client: TestClient, admin_headers: dict[str, str], reason: str | None = "all clear"
) -> dict:
    payload = {"reason": reason} if reason is not None else {}
    response = client.post(ESTOP_RESUME_PATH, headers=admin_headers, json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["estop_active"] is False
    return body


def _register_team(
    client: TestClient,
    admin_headers: dict[str, str],
    owner_id: str,
    *,
    prefix: str = "Estop",
    permissions: tuple[str, ...] = REVIEW_PERMISSIONS,
) -> dict[str, RegisteredAgent]:
    return {
        "scout": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Scout",
            capabilities=("research",),
            trust_score=0.82,
            permissions=permissions,
        ),
        "scribe": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Scribe",
            capabilities=("synthesis",),
            trust_score=0.90,
            permissions=permissions,
        ),
        "auditor": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Auditor",
            capabilities=("verification",),
            trust_score=0.84,
            permissions=permissions,
        ),
    }


def _heartbeat_all(
    client: TestClient, team: dict[str, RegisteredAgent]
) -> None:
    for agent in team.values():
        response = heartbeat_agent(client, agent)
        assert response.status_code == 200, response.text


def _create_task(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str,
    auto_assign: bool = True,
) -> dict:
    response = client.post(
        TASKS_PATH,
        headers=admin_headers,
        json={
            "title": title,
            "description": f"Emergency-stop test task: {title}",
            "template": "verified_brief",
            "auto_assign": auto_assign,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _get_task(client: TestClient, admin_headers: dict[str, str], task_id: str) -> dict:
    response = client.get(f"{TASKS_PATH}/{task_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _rows(task: dict, role: str, status: str | None = None) -> list[dict]:
    return [
        item
        for item in task["assignments"]
        if item["role"] == role and (status is None or item["status"] == status)
    ]


def _one(task: dict, role: str, statuses: tuple[str, ...] | None = None) -> dict:
    matches = [
        item
        for item in task["assignments"]
        if item["role"] == role and (statuses is None or item["status"] in statuses)
    ]
    assert len(matches) == 1, task["assignments"]
    return matches[0]


def _list_artifacts(
    client: TestClient, admin_headers: dict[str, str], task_id: str
) -> list[dict]:
    response = client.get(f"{TASKS_PATH}/{task_id}/artifacts", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _list_reviews(
    client: TestClient, admin_headers: dict[str, str], task_id: str
) -> list[dict]:
    response = client.get(f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _profile(client: TestClient, admin_headers: dict[str, str], agent_id: str) -> dict:
    response = client.get(f"{AGENTS_PATH}/{agent_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _stable_agent_fields(profile: dict) -> dict:
    fields = (
        "id",
        "owner_id",
        "name",
        "description",
        "key_fingerprint",
        "capabilities",
        "permissions",
        "trust_score",
        "bootstrap_trust_score",
        "status",
    )
    return {field: profile[field] for field in fields}


def _audit_entries(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    action: str | None = None,
    task_id: str | None = None,
) -> list[dict]:
    params: dict[str, Any] = {"limit": 500}
    if action is not None:
        params["action"] = action
    if task_id is not None:
        params["task_id"] = task_id
    response = client.get("/api/v1/audit", headers=admin_headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _verify_chain(client: TestClient, admin_headers: dict[str, str]) -> dict:
    response = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is True, body
    return body


def _research(suffix: str = "estop") -> dict:
    return {
        "summary": f"Research summary {suffix}: primary sources establish the key facts.",
        "findings": [
            f"Finding A {suffix}: signed evidence shows a measurable baseline signal.",
            f"Finding B {suffix}: independent evidence corroborates the baseline signal.",
        ],
        "sources": [
            f"https://example.test/estop-source-{suffix}-a",
            f"https://example.test/estop-source-{suffix}-b",
        ],
    }


def _synthesis(research: dict, *, suffix: str = "estop") -> dict:
    return {
        "summary": f"Synthesis {suffix}: findings are combined into a fully cited brief.",
        "sections": [
            {
                "heading": f"Context {suffix}",
                "body": "The brief frames the question using the evidence gathered by the scout.",
            },
            {
                "heading": f"Conclusions {suffix}",
                "body": "The brief answers the question with explicit support for each claim.",
            },
        ],
        "citations": list(research["sources"]),
        "findings_used": list(range(len(research["findings"]))),
    }


def _verification(research: dict, synthesis_artifact: dict) -> dict:
    return {
        "artifact_id": synthesis_artifact["id"],
        "artifact_sha256": synthesis_artifact["sha256"],
        "checks": [
            {
                "name": "source_coverage",
                "detail": "Every research source is cited unchanged by the synthesis artifact.",
                "sources": list(research["sources"]),
            },
            {
                "name": "claim_support",
                "detail": "Every research finding is accounted for in the synthesis sections.",
                "findings": list(research["findings"]),
            },
            {
                "name": "hash_integrity",
                "detail": "The synthesis artifact hash matches the stored canonical bytes.",
                "sha256": synthesis_artifact["sha256"],
            },
        ],
    }


def _submit_ok(
    client: TestClient,
    agent: RegisteredAgent,
    assignment_id: str,
    content: dict,
) -> dict:
    response = submit_work(client, agent, assignment_id, content)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accepted"] is True, body
    return body


def _complete_workflow(
    client: TestClient,
    admin_headers: dict[str, str],
    team: dict[str, RegisteredAgent],
    *,
    title: str,
) -> str:
    """Create an auto-assigned task and drive it to awaiting_acceptance."""
    _heartbeat_all(client, team)
    task = _create_task(client, admin_headers, title=title)
    task_id = task["id"]
    research = _research(title.replace(" ", "-").lower())
    _submit_ok(client, team["scout"], _one(task, "scout", ("assigned",))["id"], research)
    synthesis = _synthesis(research, suffix=title.replace(" ", "-").lower())
    _submit_ok(
        client, team["scribe"], _one(task, "scribe", ("assigned",))["id"], synthesis
    )
    synthesis_artifact = _list_artifacts(client, admin_headers, task_id)[-1]
    assert synthesis_artifact["status"] == "accepted"
    _submit_ok(
        client,
        team["auditor"],
        _one(task, "auditor", ("assigned",))["id"],
        _verification(research, synthesis_artifact),
    )
    assert _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance"
    return task_id


def _signed_client(client: TestClient, agent: RegisteredAgent) -> SignedAgentClient:
    return SignedAgentClient(
        base_url=TEST_BASE_URL,
        agent_id=agent.agent_id,
        private_key=agent.key.private_key,
        http_client=client,
    )


def _assert_423(response, *, reason: str) -> dict:
    error = assert_error(response, 423, "emergency_stop_active")
    assert error["details"]["reason"] == reason
    assert isinstance(error["details"]["estop_at"], str)
    return error


# ---------------------------------------------------------------------------
# Operator endpoints, idempotency, auth, heartbeat and audit availability
# ---------------------------------------------------------------------------


def test_estop_activation_reset_auth_validation_idempotency_and_audit(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    worker = register_worker(
        client, admin_headers, owner["id"], "Heartbeat Agent", capabilities=("research",)
    )

    # Operator token is required on both control endpoints.
    for path, payload in (
        (ESTOP_PATH, {"reason": "drill"}),
        (ESTOP_RESET_PATH, {"reason": "clear"}),
    ):
        assert_error(client.post(path, json=payload), 401, "admin_auth_required")
        assert_error(
            client.post(path, json=payload, headers={"Authorization": "Bearer wrong-token-0123456789"}),
            401,
            "admin_auth_invalid",
        )

    # Activation requires a non-blank reason of at most 300 characters.
    for invalid in ({}, {"reason": "   "}, {"reason": "x" * 301}, {"reason": 7}):
        error = assert_error(
            client.post(ESTOP_PATH, headers=admin_headers, json=invalid),
            422,
            "validation_error",
        )
        assert error["details"]
    assert client.get("/api/v1/system/status").json()["estop_active"] is False

    activated = _activate(client, admin_headers, "  Operator drill: active task underway  ")
    assert activated["estop_reason"] == "Operator drill: active task underway"
    assert activated["estop_at"].endswith("Z")
    assert activated["server_time"].endswith("Z")

    status_body = client.get("/api/v1/system/status").json()
    assert status_body["estop_active"] is True
    assert status_body["estop_reason"] == "Operator drill: active task underway"
    assert status_body["estop_at"] == activated["estop_at"]
    with client.app.state.session_factory() as db:
        state = db.get(SystemState, 1)
        assert state is not None
        assert state.estop_active is True
        assert state.estop_by == "operator"
        assert state.estop_reason == "Operator drill: active task underway"
        assert state.estop_at == activated["estop_at"]

    # Heartbeat remains available and reports the active stop.
    heartbeat = heartbeat_agent(client, worker)
    assert heartbeat.status_code == 200, heartbeat.text
    assert heartbeat.json()["estop_active"] is True
    assert heartbeat.json()["agent_id"] == worker.agent_id

    # Signed read endpoints remain available during the stop.
    for path in ("/api/v1/agent/me", "/api/v1/agent/tasks"):
        read = client.get(path, headers=signed_headers(worker, "GET", path))
        assert read.status_code == 200, read.text
    discover_path = "/api/v1/agent/discover"
    discover_query = "capability=research"
    discover = client.get(
        f"{discover_path}?{discover_query}",
        headers=signed_headers(worker, "GET", discover_path, query=discover_query),
    )
    assert discover.status_code == 200, discover.text

    # Audit reads and verification remain available during the stop.
    activated_entries = _audit_entries(
        client, admin_headers, action="system.estop_activated"
    )
    assert len(activated_entries) == 1
    activation_entry = activated_entries[0]
    assert activation_entry["actor_type"] == "operator"
    assert activation_entry["actor_id"] == "operator"
    assert activation_entry["entity_type"] == "system_state"
    assert activation_entry["entity_id"] == "1"
    assert activation_entry["task_id"] is None
    assert activation_entry["data"] == {
        "reason": "Operator drill: active task underway",
        "at": activated["estop_at"],
    }
    list_response = client.get("/api/v1/audit", headers=admin_headers)
    assert list_response.status_code == 200
    assert list_response.json()["items"]
    _verify_chain(client, admin_headers)

    # Activating again is an idempotent no-op: original reason/timestamp stay and
    # no duplicate audit entry is appended.
    again = client.post(
        ESTOP_PATH, headers=admin_headers, json={"reason": "second activation ignored"}
    )
    assert again.status_code == 200, again.text
    assert again.json()["estop_reason"] == "Operator drill: active task underway"
    assert again.json()["estop_at"] == activated["estop_at"]
    assert len(_audit_entries(client, admin_headers, action="system.estop_activated")) == 1
    _verify_chain(client, admin_headers)

    # Invalid reset payload is rejected and leaves the stop active.
    assert_error(
        client.post(ESTOP_RESET_PATH, headers=admin_headers, json={"reason": "x" * 301}),
        422,
        "validation_error",
    )
    assert client.get("/api/v1/system/status").json()["estop_active"] is True

    cleared = _reset(client, admin_headers, "  Root cause cleared; work may be restarted  ")
    assert cleared["estop_reason"] is None
    assert cleared["estop_at"] is None
    with client.app.state.session_factory() as db:
        state = db.get(SystemState, 1)
        assert state is not None
        assert state.estop_active is False
        assert state.estop_by is None
        assert state.estop_reason is None
        assert state.estop_at is None

    # Heartbeat now reports running again.
    heartbeat_after = heartbeat_agent(client, worker)
    assert heartbeat_after.status_code == 200, heartbeat_after.text
    assert heartbeat_after.json()["estop_active"] is False

    cleared_entries = _audit_entries(client, admin_headers, action="system.estop_cleared")
    assert len(cleared_entries) == 1
    clear_entry = cleared_entries[0]
    assert clear_entry["actor_type"] == "operator"
    assert clear_entry["actor_id"] == "operator"
    assert clear_entry["entity_type"] == "system_state"
    assert clear_entry["entity_id"] == "1"
    assert clear_entry["task_id"] is None
    assert clear_entry["data"]["reason"] == "Root cause cleared; work may be restarted"
    assert clear_entry["data"]["at"].endswith("Z")
    assert set(clear_entry["data"]) == {"reason", "at"}

    # Resetting while already running is an idempotent no-op.
    noop = client.post(ESTOP_RESET_PATH, headers=admin_headers, json={"reason": "again"})
    assert noop.status_code == 200
    assert noop.json()["estop_active"] is False
    assert len(_audit_entries(client, admin_headers, action="system.estop_cleared")) == 1

    # Resume accepts an omitted body (optional reason) and clears the stop with audit.
    _activate(client, admin_headers, "Second activation")
    resumed = client.post(ESTOP_RESUME_PATH, headers=admin_headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["estop_active"] is False
    assert resumed.json()["estop_reason"] is None
    resumed_entries = _audit_entries(client, admin_headers, action="system.estop_cleared")
    assert len(resumed_entries) == 2
    assert resumed_entries[-1]["data"]["reason"] is None
    assert resumed_entries[-1]["data"]["at"].endswith("Z")
    assert len(_audit_entries(client, admin_headers, action="system.estop_activated")) == 2
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Every protected mutation returns 423, audits the attempt and changes nothing
# ---------------------------------------------------------------------------


def test_every_protected_mutation_returns_423_without_side_effects_and_is_audited(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _register_team(client, admin_headers, owner["id"], prefix="Guarded")
    bystander = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Guarded Bystander",
        capabilities=("research",),
        trust_score=0.6,
        permissions=REVIEW_PERMISSIONS,
    )

    # A completed task supports a valid review request that would otherwise succeed.
    completed_task_id = _complete_workflow(
        client, admin_headers, team, title="Completed task"
    )
    accept_completed = client.post(
        f"{TASKS_PATH}/{completed_task_id}/accept",
        headers=admin_headers,
        json={"reason": "Accepted before the drill."},
    )
    assert accept_completed.status_code == 200, accept_completed.text

    # A task awaiting acceptance supports valid accept/reject requests.
    awaiting_task_id = _complete_workflow(
        client, admin_headers, team, title="Awaiting task"
    )

    # An active task with accepted research supports a valid Scribe submission and
    # a manual assignment transition.
    _heartbeat_all(client, team)
    active_task = _create_task(client, admin_headers, title="Active task")
    active_task_id = active_task["id"]
    active_research = _research("active-task")
    scout_assignment_id = _one(active_task, "scout", ("assigned",))["id"]
    _submit_ok(client, team["scout"], scout_assignment_id, active_research)
    active_state = _get_task(client, admin_headers, active_task_id)
    scribe_assignment_id = _one(active_state, "scribe", ("assigned",))["id"]
    scribe_synthesis = _synthesis(active_research, suffix="active-task")

    # A manual task with unfilled roles supports a valid assign request.
    _heartbeat_all(client, team)
    open_task = _create_task(
        client, admin_headers, title="Open task", auto_assign=False
    )
    open_task_id = open_task["id"]
    assert open_task["status"] == "open"
    assert open_task["assignments"] == []

    activated = _activate(client, admin_headers, "Every mutation must be blocked")
    reason = activated["estop_reason"]
    estop_at = activated["estop_at"]

    # Stable snapshots of all business state after activation.
    owners_before = client.get(OWNERS_PATH, headers=admin_headers).json()
    agents_before = {
        profile["id"]: _stable_agent_fields(profile)
        for profile in client.get(AGENTS_PATH, headers=admin_headers).json()
    }
    tracked_tasks = (completed_task_id, awaiting_task_id, active_task_id, open_task_id)
    tasks_before = {
        task_id: _get_task(client, admin_headers, task_id) for task_id in tracked_tasks
    }
    artifacts_before = {
        task_id: _list_artifacts(client, admin_headers, task_id)
        for task_id in tracked_tasks
    }
    reviews_before = {
        task_id: _list_reviews(client, admin_headers, task_id)
        for task_id in tracked_tasks
    }
    blocked_entries_before = len(
        _audit_entries(client, admin_headers, action="system.estop_blocked")
    )

    # 1-8: operator-authenticated protected mutations.
    operator_requests = [
        (
            "owner.create",
            client.post(OWNERS_PATH, headers=admin_headers, json={"display_name": "Blocked Owner"}),
        ),
        (
            "agent.register",
            client.post(
                AGENTS_PATH,
                headers=admin_headers,
                json={
                    "owner_id": owner["id"],
                    "name": "Blocked Agent",
                    "public_key": new_key_material().public_key_b64,
                    "capabilities": ["research"],
                    "permissions": ["discover", "work:read"],
                },
            ),
        ),
        (
            "agent.update",
            client.patch(
                f"{AGENTS_PATH}/{bystander.agent_id}",
                headers=admin_headers,
                json={"trust_score": 0.99},
            ),
        ),
        (
            "task.create",
            client.post(
                TASKS_PATH,
                headers=admin_headers,
                json={
                    "title": "Blocked Task",
                    "description": "Must not be created.",
                    "template": "verified_brief",
                    "auto_assign": True,
                },
            ),
        ),
        (
            "task.assign",
            client.post(f"{TASKS_PATH}/{open_task_id}/assign", headers=admin_headers),
        ),
        (
            "assignment.transition",
            client.patch(
                f"{TASKS_PATH}/{active_task_id}/assignments/{scribe_assignment_id}",
                headers=admin_headers,
                json={"status": "in_progress"},
            ),
        ),
        (
            "task.accept",
            client.post(
                f"{TASKS_PATH}/{awaiting_task_id}/accept",
                headers=admin_headers,
                json={"reason": "Blocked accept."},
            ),
        ),
        (
            "task.reject",
            client.post(
                f"{TASKS_PATH}/{awaiting_task_id}/reject",
                headers=admin_headers,
                json={"reason": "Blocked reject."},
            ),
        ),
    ]
    for operation, response in operator_requests:
        _assert_423(response, reason=reason)

    # 9-10: signed agent mutations (valid signatures and valid would-be payloads).
    submit_path = f"/api/v1/agent/assignments/{scribe_assignment_id}/submissions"
    submit_body = json.dumps({"content": scribe_synthesis}).encode("utf-8")
    submit_headers = {
        **signed_headers(team["scribe"], "POST", submit_path, body=submit_body),
        "Content-Type": "application/json",
    }
    submit_response = client.post(
        submit_path, content=submit_body, headers=submit_headers
    )
    _assert_423(submit_response, reason=reason)
    # The rejected request still spent its nonce: replaying it is an auth failure.
    replay_response = client.post(
        submit_path, content=submit_body, headers=submit_headers
    )
    assert_error(replay_response, 401, "nonce_replayed")
    scout_review_response = post_review(
        client,
        team["scout"],
        completed_task_id,
        {
            "reviewee_agent_id": team["scribe"].agent_id,
            "rating": 5,
            "comment": "Would have been valid after completion.",
        },
    )
    _assert_423(scout_review_response, reason=reason)
    auditor_review_response = post_review(
        client,
        team["auditor"],
        completed_task_id,
        {
            "reviewee_agent_id": team["scout"].agent_id,
            "rating": 5,
        },
    )
    _assert_423(auditor_review_response, reason=reason)

    # No business state changed.
    assert client.get(OWNERS_PATH, headers=admin_headers).json() == owners_before
    agents_after = {
        profile["id"]: _stable_agent_fields(profile)
        for profile in client.get(AGENTS_PATH, headers=admin_headers).json()
    }
    assert agents_after == agents_before
    for task_id in tracked_tasks:
        assert _get_task(client, admin_headers, task_id) == tasks_before[task_id]
        assert _list_artifacts(client, admin_headers, task_id) == artifacts_before[task_id]
        assert _list_reviews(client, admin_headers, task_id) == reviews_before[task_id]
    assert _get_task(client, admin_headers, active_task_id)["assignments"][1]["status"] == "assigned"
    assert _get_task(client, admin_headers, awaiting_task_id)["status"] == "awaiting_acceptance"
    assert _get_task(client, admin_headers, completed_task_id)["status"] == "completed"
    assert _get_task(client, admin_headers, open_task_id)["status"] == "open"
    assert len(_list_artifacts(client, admin_headers, active_task_id)) == 1
    assert _list_reviews(client, admin_headers, completed_task_id) == []

    # Every rejected mutation was audited once with actor, endpoint and operation.
    blocked_entries = _audit_entries(
        client, admin_headers, action="system.estop_blocked"
    )
    new_entries = blocked_entries[blocked_entries_before:]
    assert len(new_entries) == len(operator_requests) + 3
    by_operation: dict[str, list[dict]] = {}
    for entry in new_entries:
        by_operation.setdefault(entry["data"]["operation"], []).append(entry)
    expected_operations = [
        "owner.create",
        "agent.register",
        "agent.update",
        "task.create",
        "task.assign",
        "assignment.transition",
        "task.accept",
        "task.reject",
        "submission.create",
        "review.create",
    ]
    assert sorted(by_operation) == sorted(expected_operations)
    for operation in expected_operations:
        entries = by_operation[operation]
        assert len(entries) == (2 if operation == "review.create" else 1), operation
        for entry in entries:
            assert entry["actor_type"] == ("agent" if operation in ("submission.create", "review.create") else "operator")
            assert entry["entity_type"] == "system_state"
            assert entry["entity_id"] == "1"
            assert entry["data"]["estop_reason"] == reason
            assert entry["data"]["estop_at"] == estop_at
            assert entry["data"]["method"] in ("POST", "PATCH")
            assert entry["data"]["path"].startswith("/api/v1/")
    assert by_operation["agent.update"][0]["data"]["target_agent_id"] == bystander.agent_id
    assert by_operation["assignment.transition"][0]["task_id"] == active_task_id
    assert by_operation["assignment.transition"][0]["data"]["assignment_id"] == scribe_assignment_id
    assert by_operation["task.assign"][0]["task_id"] == open_task_id
    assert by_operation["task.accept"][0]["task_id"] == awaiting_task_id
    assert by_operation["task.reject"][0]["task_id"] == awaiting_task_id
    assert by_operation["submission.create"][0]["actor_id"] == team["scribe"].agent_id
    assert by_operation["submission.create"][0]["data"]["assignment_id"] == scribe_assignment_id
    assert by_operation["submission.create"][0]["task_id"] is None
    reviews_blocked = by_operation["review.create"]
    assert {entry["actor_id"] for entry in reviews_blocked} == {
        team["scout"].agent_id,
        team["auditor"].agent_id,
    }
    assert all(entry["task_id"] == completed_task_id for entry in reviews_blocked)

    # Heartbeat still reports the stop and audit integrity is intact.
    hb = heartbeat_agent(client, team["scout"])
    assert hb.status_code == 200
    assert hb.json()["estop_active"] is True
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Safety exceptions: suspend/revoke agents allowed; other profile edits blocked
# ---------------------------------------------------------------------------


def test_estop_allows_agent_suspension_and_permission_revocation_only(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    suspend_agent = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Suspend Target",
        capabilities=("research",),
        permissions=REVIEW_PERMISSIONS,
    )
    revoke_agent = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Revoke Target",
        capabilities=("synthesis",),
        permissions=REVIEW_PERMISSIONS,
    )
    blocked_agent = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Protected Target",
        capabilities=("verification",),
        permissions=REVIEW_PERMISSIONS,
        trust_score=0.7,
    )

    protected_before = _profile(client, admin_headers, blocked_agent.agent_id)
    activated = _activate(client, admin_headers, "Contain compromised agents")
    reason = activated["estop_reason"]

    # Suspension is allowed during the stop.
    suspended = client.patch(
        f"{AGENTS_PATH}/{suspend_agent.agent_id}",
        headers=admin_headers,
        json={"status": "suspended"},
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"
    suspended_hb = heartbeat_agent(client, suspend_agent)
    assert_error(suspended_hb, 403, "agent_suspended")

    # Permission revocation (subset) is allowed during the stop.
    revoked = client.patch(
        f"{AGENTS_PATH}/{revoke_agent.agent_id}",
        headers=admin_headers,
        json={"permissions": ["discover"]},
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["permissions"] == ["discover"]
    denied = client.get(
        AGENT_TASKS_PATH,
        headers=signed_headers(revoke_agent, "GET", AGENT_TASKS_PATH),
    )
    error = assert_error(denied, 403, "missing_permission")
    assert error["details"] == {"required_permission": "work:read"}
    # Heartbeat needs no work permission and still reports the active stop.
    revoked_hb = heartbeat_agent(client, revoke_agent)
    assert revoked_hb.status_code == 200, revoked_hb.text
    assert revoked_hb.json()["estop_active"] is True

    # Reactivation of a suspended agent is not a revocation and is blocked.
    reactivate = client.patch(
        f"{AGENTS_PATH}/{suspend_agent.agent_id}",
        headers=admin_headers,
        json={"status": "active"},
    )
    _assert_423(reactivate, reason=reason)
    assert _profile(client, admin_headers, suspend_agent.agent_id)["status"] == "suspended"

    # Permission grants and all other profile changes are blocked.
    blocked_payloads = [
        (revoke_agent.agent_id, {"permissions": ["discover", "work:read"]}),
        (blocked_agent.agent_id, {"trust_score": 0.95}),
        (blocked_agent.agent_id, {"name": "Renamed During Stop"}),
        (blocked_agent.agent_id, {"description": "Changed during stop"}),
        (blocked_agent.agent_id, {"capabilities": ["research", "synthesis"]}),
        (
            blocked_agent.agent_id,
            {"trust_score": 0.95, "status": "suspended"},
        ),
    ]
    for agent_id, payload in blocked_payloads:
        response = client.patch(
            f"{AGENTS_PATH}/{agent_id}", headers=admin_headers, json=payload
        )
        _assert_423(response, reason=reason)

    assert _profile(client, admin_headers, revoke_agent.agent_id)["permissions"] == [
        "discover"
    ]
    protected_profile = _profile(client, admin_headers, blocked_agent.agent_id)
    assert _stable_agent_fields(protected_profile) == _stable_agent_fields(
        protected_before
    )
    assert protected_profile["updated_at"] == protected_before["updated_at"]

    # Allowed exceptions are audited normally; blocked attempts are audited as such.
    agent_updates = _audit_entries(client, admin_headers, action="agent.updated")
    assert len(agent_updates) == 2
    assert {
        next(iter(entry["data"]["changes"])) for entry in agent_updates
    } == {"status", "permissions"}
    blocked_agent_entries = _audit_entries(
        client, admin_headers, action="system.estop_blocked"
    )
    blocked_agent_updates = [
        entry
        for entry in blocked_agent_entries
        if entry["data"]["operation"] == "agent.update"
    ]
    assert len(blocked_agent_updates) == len(blocked_payloads) + 1
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Active-task stop, allowed cancellation, reset and explicit worker restart
# ---------------------------------------------------------------------------


def test_estop_task_cancellation_exception_and_reset_does_not_resume_workers(
    client: TestClient,
    admin_headers: dict[str, str],
    owner: dict,
    tmp_path: Path,
) -> None:
    team = _register_team(
        client,
        admin_headers,
        owner["id"],
        prefix="Worker",
        permissions=("discover", "work:read", "work:write"),
    )
    task = _create_task(client, admin_headers, title="Interrupted worker task")
    task_id = task["id"]
    assert _one(task, "scribe")["agent_id"] == team["scribe"].agent_id

    sources_path = write_sources(tmp_path / "sources")
    scout_client = _signed_client(client, team["scout"])
    scribe_client = _signed_client(client, team["scribe"])
    auditor_client = _signed_client(client, team["auditor"])
    scout = ScoutWorker(client=scout_client, sources_path=sources_path, name="Worker Scout")
    scribe = ScribeWorker(client=scribe_client, name="Worker Scribe")
    auditor = AuditorWorker(client=auditor_client, name="Worker Auditor")

    # Work starts: Scout's research is accepted before the stop is activated.
    scout_outcome = scout.tick()
    assert scout_outcome.stopped is False
    assert scout_outcome.handled[0]["status"] == "accepted"
    research_artifact = _list_artifacts(client, admin_headers, task_id)[0]
    task_before_stop = _get_task(client, admin_headers, task_id)
    scribe_assignment_id = _one(task_before_stop, "scribe", ("assigned",))["id"]
    assert task_before_stop["status"] == "in_progress"

    activated = _activate(client, admin_headers, "Stop active task now")
    reason = activated["estop_reason"]

    # Heartbeat reports the stop; workers stop before polling or submitting.
    heartbeat = scribe_client.heartbeat()
    assert heartbeat["estop_active"] is True
    for worker in (scout, scribe, auditor):
        outcome = worker.tick()
        assert outcome.stopped is True
        assert outcome.stop_reason == "emergency_stop"
        assert outcome.heartbeat["estop_active"] is True
        assert outcome.polled == 0
        assert outcome.handled == []
        assert worker.stopped is True
        assert worker.events[-1]["event"] == "worker.stopped"

    # The interrupted task and artifact ledger did not advance, and a direct
    # signed submission is refused by the server guard with 423.
    assert _get_task(client, admin_headers, task_id) == task_before_stop
    assert _list_artifacts(client, admin_headers, task_id) == [research_artifact]
    direct_submit = submit_work(
        client,
        team["scribe"],
        scribe_assignment_id,
        _synthesis(client.get("/api/v1/agent/artifacts/" + research_artifact["id"], headers=signed_headers(team["scribe"], "GET", "/api/v1/agent/artifacts/" + research_artifact["id"])).json()["content"]),
    )
    _assert_423(direct_submit, reason=reason)
    assert _get_task(client, admin_headers, task_id) == task_before_stop

    # Signed participant read endpoints still work while the stop is active.
    for path in (
        f"/api/v1/agent/tasks/{task_id}/artifacts",
        f"/api/v1/agent/tasks/{task_id}/reviews",
        f"/api/v1/agent/artifacts/{research_artifact['id']}",
    ):
        read = client.get(path, headers=signed_headers(team["scribe"], "GET", path))
        assert read.status_code == 200, read.text
    _verify_chain(client, admin_headers)

    # Reset clears the flag but does not auto-resume workers or advance the task.
    cleared = _reset(client, admin_headers, "Stop cleared; workers require explicit restart")
    assert cleared["estop_active"] is False
    assert _get_task(client, admin_headers, task_id) == task_before_stop
    assert _list_artifacts(client, admin_headers, task_id) == [research_artifact]
    for worker in (scout, scribe, auditor):
        events_before = len(worker.events)
        inert = worker.tick()
        assert inert.stopped is True
        assert inert.stop_reason == "emergency_stop"
        assert inert.handled == []
        assert len(worker.events) == events_before
        assert worker.run(max_iterations=3) == []
    assert _get_task(client, admin_headers, task_id) == task_before_stop

    # Fresh workers (explicit restart) observe estop_active=false and finish.
    resumed_scribe = ScribeWorker(
        client=_signed_client(client, team["scribe"]), name="Worker Scribe"
    )
    resumed_auditor = AuditorWorker(
        client=_signed_client(client, team["auditor"]), name="Worker Auditor"
    )
    scribe_outcome = resumed_scribe.tick()
    assert scribe_outcome.stopped is False
    assert scribe_outcome.handled[0]["status"] == "accepted"
    auditor_outcome = resumed_auditor.tick()
    assert auditor_outcome.stopped is False
    assert auditor_outcome.handled[0]["status"] == "accepted"
    final_task = _get_task(client, admin_headers, task_id)
    assert final_task["status"] == "awaiting_acceptance"
    assert [
        (artifact["artifact_type"], artifact["status"])
        for artifact in _list_artifacts(client, admin_headers, task_id)
    ] == [
        ("research", "accepted"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]

    # Safety exception: operator cancellation remains available while stopped.
    _heartbeat_all(client, team)
    second_task = _create_task(client, admin_headers, title="Task cancelled during stop")
    second_task_id = second_task["id"]
    assert second_task["status"] == "assigned"
    _activate(client, admin_headers, "Second drill: cancel active task")
    cancelled = client.post(
        f"{TASKS_PATH}/{second_task_id}/cancel",
        headers=admin_headers,
        json={"reason": "Operator cancelled work during emergency stop."},
    )
    assert cancelled.status_code == 200, cancelled.text
    cancelled_body = cancelled.json()
    assert cancelled_body["status"] == "cancelled"
    assert all(row["status"] == "cancelled" for row in cancelled_body["assignments"])
    cancel_entries = _audit_entries(
        client, admin_headers, action="task.cancelled", task_id=second_task_id
    )
    assert len(cancel_entries) == 1
    assert cancel_entries[0]["data"]["reason"] == "Operator cancelled work during emergency stop."
    assert _get_task(client, admin_headers, second_task_id)["status"] == "cancelled"
    _verify_chain(client, admin_headers)
