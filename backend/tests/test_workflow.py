"""M3 API tests: validated submissions, artifacts, rematching and human acceptance."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    post_review,
    register_worker,
    signed_headers,
    submit_work,
)

from app.models import Artifact
from app.validators import canonical_content_json, content_sha256

TASKS_PATH = "/api/v1/tasks"
AGENT_TASKS_PATH = "/api/v1/agent/tasks"
REVIEW_PERMISSIONS = ("discover", "work:read", "work:write", "review:write")
DEFAULT_PERMISSIONS = ("discover", "work:read", "work:write")


# ---------------------------------------------------------------------------
# Local helpers
# ---------------------------------------------------------------------------


def _team(
    client: TestClient,
    admin_headers: dict[str, str],
    owner_id: str,
    prefix: str,
    *,
    trust: float = 0.8,
    permissions: tuple[str, ...] = DEFAULT_PERMISSIONS,
) -> dict[str, RegisteredAgent]:
    return {
        "scout": register_worker(
            client, admin_headers, owner_id, f"{prefix} Scout",
            capabilities=("research",), trust_score=trust, permissions=permissions,
        ),
        "scribe": register_worker(
            client, admin_headers, owner_id, f"{prefix} Scribe",
            capabilities=("synthesis",), trust_score=trust, permissions=permissions,
        ),
        "auditor": register_worker(
            client, admin_headers, owner_id, f"{prefix} Auditor",
            capabilities=("verification",), trust_score=trust, permissions=permissions,
        ),
    }


def _create_task(client: TestClient, admin_headers: dict[str, str], **payload) -> dict:
    body: dict = {"title": "Verified brief", "description": "Produce and verify a brief."}
    body.update(payload)
    response = client.post(TASKS_PATH, headers=admin_headers, json=body)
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


def _role_report(task: dict, role: str) -> dict:
    report = task["assignment_report"]
    assert report is not None
    matches = [item for item in report["roles"] if item["role"] == role]
    assert len(matches) == 1, report["roles"]
    return matches[0]


def _excluded_reasons(role_report: dict, agent_id: str) -> list[str]:
    for item in role_report["excluded"]:
        if item["agent_id"] == agent_id:
            return item["exclusion_reasons"]
    raise AssertionError(f"{agent_id} not in excluded: {role_report['excluded']}")


def _task_audit(client: TestClient, admin_headers: dict[str, str], task_id: str) -> list[dict]:
    response = client.get("/api/v1/audit", headers=admin_headers, params={"task_id": task_id})
    assert response.status_code == 200
    return response.json()["items"]


def _actions(entries: list[dict]) -> list[str]:
    return [entry["action"] for entry in entries]


def _verify_chain(client: TestClient, admin_headers: dict[str, str]) -> None:
    body = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert body["valid"] is True, body


def _agent_profile(client: TestClient, admin_headers: dict[str, str], agent_id: str) -> dict:
    response = client.get(f"/api/v1/agents/{agent_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _research(suffix: str = "one") -> dict:
    return {
        "summary": f"Research summary {suffix}: primary sources establish the key facts of the brief.",
        "findings": [
            f"Finding A {suffix}: signed evidence shows a measurable baseline signal.",
            f"Finding B {suffix}: independent evidence corroborates the baseline signal.",
        ],
        "sources": [
            f"https://example.test/source-{suffix}-a",
            f"https://example.test/source-{suffix}-b",
        ],
    }


def _synthesis(research: dict, *, suffix: str = "one", **overrides) -> dict:
    content = {
        "summary": f"Synthesis {suffix}: combining the findings yields a grounded, fully cited brief.",
        "sections": [
            {
                "heading": f"Context {suffix}",
                "body": "The brief frames the question using the evidence gathered by the scout.",
            },
            {
                "heading": f"Conclusions {suffix}",
                "body": "The brief answers the question with explicitly cited support for each claim.",
            },
        ],
        "citations": list(research["sources"]),
        "findings_used": list(range(len(research["findings"]))),
    }
    content.update(overrides)
    return content


def _verification(research: dict, synthesis_artifact: dict, **overrides) -> dict:
    content = {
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
    content.update(overrides)
    return content


def _submit_ok(
    client: TestClient, agent: RegisteredAgent, assignment_id: str, content: dict
) -> dict:
    response = submit_work(client, agent, assignment_id, content)
    assert response.status_code == 200, response.text
    return response.json()


def _list_artifacts(client: TestClient, admin_headers: dict[str, str], task_id: str) -> list[dict]:
    response = client.get(f"{TASKS_PATH}/{task_id}/artifacts", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _accept(client: TestClient, admin_headers: dict[str, str], task_id: str, **payload):
    return client.post(f"{TASKS_PATH}/{task_id}/accept", headers=admin_headers, json=payload)


def _reject(client: TestClient, admin_headers: dict[str, str], task_id: str, payload: dict):
    return client.post(f"{TASKS_PATH}/{task_id}/reject", headers=admin_headers, json=payload)


def _complete_full_workflow(
    client: TestClient,
    task: dict,
    scout: RegisteredAgent,
    scribe: RegisteredAgent,
    auditor: RegisteredAgent,
    *,
    suffix: str = "one",
) -> tuple[dict, dict, dict, dict, dict]:
    """Scout -> Scribe -> Auditor all accepted; returns (task, research, r_art, s_art, v_art)."""
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))
    research = _research(suffix)
    scout_body = _submit_ok(client, scout, scout_row["id"], research)
    assert scout_body["accepted"] is True
    research_artifact = scout_body["artifact"]
    synthesis = _synthesis(research, suffix=suffix)
    scribe_body = _submit_ok(client, scribe, scribe_row["id"], synthesis)
    assert scribe_body["accepted"] is True
    synthesis_artifact = scribe_body["artifact"]
    verification = _verification(research, synthesis_artifact)
    auditor_body = _submit_ok(client, auditor, auditor_row["id"], verification)
    assert auditor_body["accepted"] is True
    return (
        auditor_body,
        research,
        research_artifact,
        synthesis_artifact,
        auditor_body["artifact"],
    )


# ---------------------------------------------------------------------------
# Happy path: validated artifacts -> awaiting acceptance -> human acceptance
# ---------------------------------------------------------------------------


def test_validated_workflow_stores_artifacts_awaits_human_acceptance_and_unblocks(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Flow", trust=0.8)
    task = _create_task(client, admin_headers, title="Verified brief")
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))
    assert scout_row["is_understudy"] is False
    assert scribe_row["is_understudy"] is False
    assert auditor_row["is_understudy"] is False

    dependent = _create_task(
        client, admin_headers, title="Dependent brief", depends_on=[task_id]
    )
    assert dependent["status"] == "blocked"

    # --- Scout submits research ------------------------------------------------
    research = _research("one")
    scout_response = submit_work(client, team["scout"], scout_row["id"], research)
    assert scout_response.status_code == 200, scout_response.text
    scout_body = scout_response.json()
    assert scout_body["accepted"] is True
    assert scout_body["task_id"] == task_id
    assert scout_body["assignment_id"] == scout_row["id"]
    assert scout_body["role"] == "scout"
    assert scout_body["assignment_status"] == "completed"
    assert scout_body["task_status"] == "in_progress"
    assert scout_body["rematch"] == {
        "attempted": False,
        "feasible": None,
        "assignments": [],
        "unfilled_roles": [],
        "summary": None,
    }
    research_artifact = scout_body["artifact"]
    assert research_artifact["artifact_type"] == "research"
    assert research_artifact["status"] == "accepted"
    assert research_artifact["content"] == research
    assert research_artifact["hash_valid"] is True
    assert research_artifact["references"] is None
    assert research_artifact["rejected_by"] is None
    assert research_artifact["rejection_reason"] is None
    # sha256 is over the exact canonical JSON UTF-8 bytes of the submitted content.
    import hashlib

    canonical = canonical_content_json(research)
    expected_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert research_artifact["sha256"] == expected_sha
    assert research_artifact["sha256"] == content_sha256(canonical)
    validation = research_artifact["validation"]
    assert validation["validator"] == "research_v1"
    assert validation["valid"] is True
    assert validation["errors"] == []
    assert [check["name"] for check in validation["checks"]] == [
        "summary",
        "findings.count",
        "findings.item",
        "findings.unique",
        "sources.count",
        "sources.item",
        "sources.unique",
    ]
    assert all(check["passed"] is True for check in validation["checks"])
    assert validation["evidence"]["finding_count"] == 2
    assert validation["evidence"]["source_count"] == 2

    after_scout = _get_task(client, admin_headers, task_id)
    assert after_scout["status"] == "in_progress"
    row = _one(after_scout, "scout", ("completed",))
    assert row["started_at"] is not None
    assert row["completed_at"] is not None
    assert _one(after_scout, "scribe")["status"] == "assigned"
    assert _one(after_scout, "auditor")["status"] == "assigned"

    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit) == [
        "task.created",
        "task.assigned",
        "assignment.updated",
        "submission.accepted",
        "trust.updated",
        "task.status_changed",
    ]
    assert audit[2]["data"]["from"] == "assigned"
    assert audit[2]["data"]["to"] == "completed"
    assert audit[2]["data"]["cause"] == "submission"
    assert audit[2]["data"]["artifact_id"] == research_artifact["id"]
    assert audit[3]["data"]["sha256"] == research_artifact["sha256"]
    assert audit[3]["data"]["validator"] == "research_v1"
    assert audit[4]["data"]["agent_id"] == team["scout"].agent_id
    assert audit[4]["data"]["from"] == 0.8
    assert audit[4]["data"]["to"] == 0.866667
    assert audit[4]["data"]["reason"] == "submission_accepted"
    assert audit[4]["data"]["successes"] == 1
    assert (audit[5]["data"]["from"], audit[5]["data"]["to"]) == ("assigned", "in_progress")
    assert audit[5]["data"]["cause"] == "submission_accepted"

    # Artifact retrieval: participants can read, outsiders cannot.
    artifact_path = f"/api/v1/agent/artifacts/{research_artifact['id']}"
    participant = client.get(
        artifact_path, headers=signed_headers(team["scribe"], "GET", artifact_path)
    )
    assert participant.status_code == 200, participant.text
    assert participant.json() == research_artifact
    auditor_side = client.get(
        artifact_path, headers=signed_headers(team["auditor"], "GET", artifact_path)
    )
    assert auditor_side.status_code == 200, auditor_side.text
    outsider = register_worker(
        client, admin_headers, owner["id"], "Outsider",
        capabilities=("coordination",), trust_score=0.8,
        permissions=("discover", "work:read"),
    )
    denied = client.get(
        artifact_path, headers=signed_headers(outsider, "GET", artifact_path)
    )
    error = assert_error(denied, 403, "task_access_denied")
    assert error["details"] is None
    missing_path = "/api/v1/agent/artifacts/00000000-0000-0000-0000-000000000000"
    assert_error(
        client.get(missing_path, headers=signed_headers(outsider, "GET", missing_path)),
        404,
        "artifact_not_found",
    )
    assert_error(client.get(artifact_path), 401, "missing_agent_credentials")
    assert _list_artifacts(client, admin_headers, task_id) == [research_artifact]

    # --- Scribe submits synthesis ---------------------------------------------
    synthesis = _synthesis(research, suffix="one")
    scribe_body = _submit_ok(client, team["scribe"], scribe_row["id"], synthesis)
    assert scribe_body["accepted"] is True
    assert scribe_body["assignment_status"] == "completed"
    assert scribe_body["task_status"] == "in_progress"
    synthesis_artifact = scribe_body["artifact"]
    assert synthesis_artifact["artifact_type"] == "synthesis"
    assert synthesis_artifact["references"] == {
        "research_artifact_id": research_artifact["id"],
        "research_sha256": research_artifact["sha256"],
    }
    assert synthesis_artifact["validation"]["validator"] == "synthesis_v1"
    assert synthesis_artifact["validation"]["valid"] is True
    assert synthesis_artifact["validation"]["evidence"]["research_artifact_id"] == research_artifact["id"]
    assert synthesis_artifact["validation"]["evidence"]["missing_sources"] == []
    assert synthesis_artifact["validation"]["evidence"]["unknown_sources"] == []

    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit)[6:] == [
        "assignment.updated",
        "submission.accepted",
        "trust.updated",
    ]
    assert audit[-1]["data"]["agent_id"] == team["scribe"].agent_id
    assert audit[-1]["data"]["to"] == 0.866667

    # --- Auditor submits verification -----------------------------------------
    verification = _verification(research, synthesis_artifact)
    auditor_body = _submit_ok(client, team["auditor"], auditor_row["id"], verification)
    assert auditor_body["accepted"] is True
    assert auditor_body["assignment_status"] == "completed"
    assert auditor_body["task_status"] == "awaiting_acceptance"
    verification_artifact = auditor_body["artifact"]
    assert verification_artifact["artifact_type"] == "verification"
    assert verification_artifact["references"] == {
        "research_artifact_id": research_artifact["id"],
        "research_sha256": research_artifact["sha256"],
        "synthesis_artifact_id": synthesis_artifact["id"],
        "synthesis_sha256": synthesis_artifact["sha256"],
    }
    assert verification_artifact["validation"]["validator"] == "verification_v1"
    assert verification_artifact["validation"]["valid"] is True
    evidence = verification_artifact["validation"]["evidence"]
    assert evidence["synthesis_artifact_id"] == synthesis_artifact["id"]
    assert evidence["synthesis_sha256"] == synthesis_artifact["sha256"]
    assert evidence["recomputed_sha256"] == synthesis_artifact["sha256"]
    assert evidence["artifact_hash_matches"] is True
    assert evidence["checks_present"] == ["claim_support", "hash_integrity", "source_coverage"]

    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit)[9:] == [
        "assignment.updated",
        "submission.accepted",
        "trust.updated",
        "task.status_changed",
    ]
    assert (audit[-1]["data"]["from"], audit[-1]["data"]["to"]) == (
        "in_progress",
        "awaiting_acceptance",
    )
    assert audit[-1]["data"]["cause"] == "submission_accepted"

    waiting = _get_task(client, admin_headers, task_id)
    assert waiting["status"] == "awaiting_acceptance"
    assert waiting["completed_at"] is None
    assert all(item["status"] == "completed" for item in waiting["assignments"])
    assert len(_list_artifacts(client, admin_headers, task_id)) == 3
    # Agents are no longer busy, but the task already holds all roles.
    again = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    error = assert_error(again, 409, "task_already_assigned")
    assert error["details"] == {"status": "awaiting_acceptance"}
    # The dependent task is still blocked behind the pending acceptance.
    assert _get_task(client, admin_headers, dependent["id"])["status"] == "blocked"
    assert all(
        _agent_profile(client, admin_headers, team[role].agent_id)["trust_score"] == 0.866667
        for role in ("scout", "scribe", "auditor")
    )
    for role in ("scout", "scribe", "auditor"):
        reputation = _agent_profile(client, admin_headers, team[role].agent_id)["reputation"]
        assert reputation == {
            "bootstrap_trust_score": 0.8,
            "successes": 1,
            "failures": 0,
            "outcome_score": 0.866667,
            "review_count": 0,
            "review_weight": 0.0,
            "review_score": None,
            "review_confidence": 0.0,
            "review_adjustment": 0.0,
        }

    # --- Human acceptance ------------------------------------------------------
    accepted = _accept(client, admin_headers, task_id, reason="  Looks good  ")
    assert accepted.status_code == 200, accepted.text
    completed = accepted.json()
    assert completed["status"] == "completed"
    assert completed["completed_at"] is not None
    assert all(item["status"] == "completed" for item in completed["assignments"])

    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit)[13:] == ["task.accepted", "task.status_changed"]
    assert audit[-2]["data"] == {
        "from": "awaiting_acceptance",
        "to": "completed",
        "reason": "Looks good",
    }
    assert audit[-1]["data"]["cause"] == "human_accepted"

    # Acceptance completes the task and unblocks + auto-assigns its dependent.
    unblocked = _get_task(client, admin_headers, dependent["id"])
    assert unblocked["status"] == "assigned"
    assert unblocked["blocked_by"] == []
    assert {item["agent_id"] for item in unblocked["assignments"]} == {
        team[role].agent_id for role in ("scout", "scribe", "auditor")
    }
    assert _actions(_task_audit(client, admin_headers, dependent["id"])) == [
        "task.created",
        "task.unblocked",
        "task.assigned",
    ]
    assert _task_audit(client, admin_headers, dependent["id"])[1]["actor_type"] == "operator"

    # Completed tasks reject every further decision.
    assert_error(_accept(client, admin_headers, task_id), 409, "task_completed")
    assert_error(_reject(client, admin_headers, task_id, {"reason": "late"}), 409, "task_completed")
    assert_error(
        client.post(f"{TASKS_PATH}/{task_id}/cancel", headers=admin_headers, json={}),
        409,
        "task_completed",
    )
    # Trust is not changed again by acceptance itself.
    for role in ("scout", "scribe", "auditor"):
        assert _agent_profile(client, admin_headers, team[role].agent_id)["trust_score"] == 0.866667
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Stage gating, request validation and permissions on submissions
# ---------------------------------------------------------------------------


def test_submission_stage_gating_permissions_and_request_validation(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Gate", trust=0.8)
    task = _create_task(client, admin_headers)
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))

    research = _research("gate")
    synthesis = _synthesis(research, suffix="gate")
    bogus_verification = {"artifact_id": "x", "artifact_sha256": "y", "checks": []}

    # Work cannot skip ahead: Scribe and Auditor both need accepted research first.
    early_scribe = submit_work(client, team["scribe"], scribe_row["id"], synthesis)
    error = assert_error(early_scribe, 409, "previous_stage_incomplete")
    assert error["details"] == {"role": "scribe", "required_role": "scout"}
    early_auditor = submit_work(client, team["auditor"], auditor_row["id"], bogus_verification)
    error = assert_error(early_auditor, 409, "previous_stage_incomplete")
    assert error["details"] == {"role": "auditor", "required_role": "scout"}

    # The early requests did not change any assignment state.
    unchanged = _get_task(client, admin_headers, task_id)
    assert unchanged["status"] == "assigned"
    assert all(item["status"] == "assigned" for item in unchanged["assignments"])

    scout_body = _submit_ok(client, team["scout"], scout_row["id"], research)
    assert scout_body["accepted"] is True

    # After research is accepted the Auditor still needs accepted synthesis.
    early_auditor = submit_work(client, team["auditor"], auditor_row["id"], bogus_verification)
    error = assert_error(early_auditor, 409, "previous_stage_incomplete")
    assert error["details"] == {"role": "auditor", "required_role": "scribe"}

    # Another agent cannot submit for someone else's assignment (no existence leak).
    wrong_owner = submit_work(client, team["scout"], scribe_row["id"], synthesis)
    assert_error(wrong_owner, 404, "assignment_not_found")
    unknown_assignment = submit_work(
        client, team["scribe"], "00000000-0000-0000-0000-000000000000", synthesis
    )
    assert_error(unknown_assignment, 404, "assignment_not_found")
    path = f"/api/v1/agent/assignments/{scribe_row['id']}/submissions"
    assert_error(
        client.post(path, json={"content": synthesis}), 401, "missing_agent_credentials"
    )

    # Missing work:write scope is a 403 and spends the nonce.
    assert (
        client.patch(
            f"/api/v1/agents/{team['scribe'].agent_id}",
            headers=admin_headers,
            json={"permissions": ["discover", "work:read"]},
        ).status_code
        == 200
    )
    denied_headers = signed_headers(
        team["scribe"], "POST", path, body=json.dumps({"content": synthesis}).encode()
    )
    declined = client.post(
        path,
        content=json.dumps({"content": synthesis}).encode(),
        headers={**denied_headers, "Content-Type": "application/json"},
    )
    error = assert_error(declined, 403, "missing_permission")
    assert error["details"] == {"required_permission": "work:write"}
    replay = client.post(
        path,
        content=json.dumps({"content": synthesis}).encode(),
        headers={**denied_headers, "Content-Type": "application/json"},
    )
    assert_error(replay, 401, "nonce_replayed")
    assert (
        client.patch(
            f"/api/v1/agents/{team['scribe'].agent_id}",
            headers=admin_headers,
            json={"permissions": list(DEFAULT_PERMISSIONS)},
        ).status_code
        == 200
    )
    denied_events = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "auth.permission_denied"}
    ).json()["items"]
    assert len(denied_events) == 1
    assert denied_events[0]["data"]["permission"] == "work:write"

    # Malformed bodies are 422 validation errors.
    for bad_body in (
        {},
        {"content": "not an object"},
        {"content": [1, 2, 3]},
        {"content": synthesis, "extra": "nope"},
        {"content": None},
    ):
        bad = client.post(
            path,
            content=json.dumps(bad_body).encode(),
            headers={
                **signed_headers(
                    team["scribe"], "POST", path, body=json.dumps(bad_body).encode()
                ),
                "Content-Type": "application/json",
            },
        )
        assert_error(bad, 422, "validation_error")

    # Non-finite numbers are rejected as non-canonical JSON.
    nan_body = b'{"content":{"summary": NaN}}'
    nan = client.post(
        path,
        content=nan_body,
        headers={
            **signed_headers(team["scribe"], "POST", path, body=nan_body),
            "Content-Type": "application/json",
        },
    )
    error = assert_error(nan, 422, "validation_error")
    assert error["details"][0]["loc"] == ["body", "content"]

    # Oversize content is rejected before validation and leaves the assignment active.
    huge = submit_work(
        client, team["scribe"], scribe_row["id"], {"summary": "x" * 70000}
    )
    error = assert_error(huge, 413, "artifact_too_large")
    assert error["details"]["max_bytes"] == 65536
    assert error["details"]["size_bytes"] > 65536

    still_active = _get_task(client, admin_headers, task_id)
    assert _one(still_active, "scribe")["status"] == "assigned"
    assert _one(still_active, "auditor")["status"] == "assigned"
    assert len(_list_artifacts(client, admin_headers, task_id)) == 1

    # --- Normal completion of the remaining stages ----------------------------
    scribe_body = _submit_ok(client, team["scribe"], scribe_row["id"], synthesis)
    assert scribe_body["accepted"] is True
    synthesis_artifact = scribe_body["artifact"]

    # A terminal assignment never accepts another submission.
    duplicate = submit_work(client, team["scribe"], scribe_row["id"], synthesis)
    error = assert_error(duplicate, 409, "assignment_not_active")
    assert error["details"] == {"status": "completed"}

    verification = _verification(research, synthesis_artifact)
    auditor_body = _submit_ok(client, team["auditor"], auditor_row["id"], verification)
    assert auditor_body["task_status"] == "awaiting_acceptance"
    duplicate_auditor = submit_work(
        client, team["auditor"], auditor_row["id"], verification
    )
    assert_error(duplicate_auditor, 409, "assignment_not_active")

    accepted = _accept(client, admin_headers, task_id)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"

    # Cancelled tasks reject submissions even from still-active assignments.
    cancel_task = _create_task(client, admin_headers, title="To be cancelled")
    cancel_task_id = cancel_task["id"]
    assert cancel_task["status"] == "assigned"  # the team is free again
    cancelled = client.post(
        f"{TASKS_PATH}/{cancel_task_id}/cancel", headers=admin_headers, json={}
    )
    assert cancelled.status_code == 200, cancelled.text
    cancelled_scout_row = _one(cancel_task, "scout", ("assigned",))
    on_cancelled = submit_work(
        client, team["scout"], cancelled_scout_row["id"], _research("cancelled")
    )
    assert_error(on_cancelled, 409, "task_cancelled")

    # A cancelled assignment on a live task is not active either.
    manual = _create_task(client, admin_headers, title="Manual", auto_assign=False)
    assert manual["status"] == "open"
    assigned = client.post(f"{TASKS_PATH}/{manual['id']}/assign", headers=admin_headers)
    assert assigned.status_code == 200, assigned.text
    manual_body = assigned.json()
    manual_scout = _one(manual_body, "scout", ("assigned",))
    cancel_assignment = client.patch(
        f"{TASKS_PATH}/{manual['id']}/assignments/{manual_scout['id']}",
        headers=admin_headers,
        json={"status": "cancelled", "reason": "reassigned by operator"},
    )
    assert cancel_assignment.status_code == 200, cancel_assignment.text
    assert cancel_assignment.json()["status"] == "open"
    stale = submit_work(client, team["scout"], manual_scout["id"], _research("stale"))
    error = assert_error(stale, 409, "assignment_not_active")
    assert error["details"] == {"status": "cancelled"}
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Rejection, automatic rematching and the understudy Scribe fallback
# ---------------------------------------------------------------------------


def test_rejected_work_fails_assignment_rematches_with_understudy_scribe(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    permissions = REVIEW_PERMISSIONS
    scout = register_worker(
        client, admin_headers, owner["id"], "Scout", capabilities=("research",),
        trust_score=0.8, permissions=permissions,
    )
    primary_scribe = register_worker(
        client, admin_headers, owner["id"], "Primary Scribe", capabilities=("synthesis",),
        trust_score=0.95, permissions=permissions,
    )
    backup_scribe = register_worker(
        client, admin_headers, owner["id"], "Backup Scribe", capabilities=("synthesis",),
        trust_score=0.8, permissions=permissions,
    )
    auditor = register_worker(
        client, admin_headers, owner["id"], "Auditor", capabilities=("verification",),
        trust_score=0.8, permissions=permissions,
    )
    caller = register_worker(
        client, admin_headers, owner["id"], "Caller", capabilities=("coordination",),
        trust_score=0.8, permissions=("discover", "work:read"),
    )

    task = _create_task(client, admin_headers)
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))
    assert scribe_row["agent_id"] == primary_scribe.agent_id

    research = _research("reject")
    scout_body = _submit_ok(client, scout, scout_row["id"], research)
    assert scout_body["task_status"] == "in_progress"

    # Primary Scribe submits a synthesis that drops one research source.
    bad_synthesis = _synthesis(
        research, suffix="reject", citations=[research["sources"][0]]
    )
    rejected_response = submit_work(client, primary_scribe, scribe_row["id"], bad_synthesis)
    assert rejected_response.status_code == 200, rejected_response.text
    body = rejected_response.json()
    assert body["accepted"] is False
    assert body["role"] == "scribe"
    assert body["assignment_id"] == scribe_row["id"]
    assert body["assignment_status"] == "failed"
    assert body["task_status"] == "in_progress"
    artifact = body["artifact"]
    assert isinstance(artifact["id"], str) and artifact["id"]
    assert artifact["status"] == "rejected"
    assert artifact["rejected_by"] == "validator"
    assert artifact["rejection_reason"] == "validation_failed:synthesis_v1:citations.coverage"
    assert artifact["hash_valid"] is True
    assert artifact["content"] == bad_synthesis
    assert artifact["validation"]["valid"] is False
    assert artifact["validation"]["errors"] == ["citations.coverage"]
    failed_check = next(
        check for check in artifact["validation"]["checks"] if check["name"] == "citations.coverage"
    )
    assert failed_check["passed"] is False
    assert "missing=" in failed_check["message"]
    # The rejected artifact still points at the accepted research it was built from.
    assert artifact["references"]["research_artifact_id"] == scout_body["artifact"]["id"]

    rematch = body["rematch"]
    assert rematch["attempted"] is True
    assert rematch["feasible"] is True
    assert rematch["unfilled_roles"] == []
    assert len(rematch["assignments"]) == 1
    replacement = rematch["assignments"][0]
    assert replacement["role"] == "scribe"
    assert replacement["agent_id"] == backup_scribe.agent_id
    assert replacement["is_understudy"] is True
    assert replacement["assignment_id"] != scribe_row["id"]

    after = _get_task(client, admin_headers, task_id)
    assert after["status"] == "in_progress"
    failed_rows = _rows(after, "scribe", "failed")
    assert len(failed_rows) == 1
    assert failed_rows[0]["agent_id"] == primary_scribe.agent_id
    assert failed_rows[0]["status_reason"] == artifact["rejection_reason"]
    assert failed_rows[0]["completed_at"] is None
    assert failed_rows[0]["started_at"] is not None
    active_scribe = _one(after, "scribe", ("assigned",))
    assert active_scribe["agent_id"] == backup_scribe.agent_id
    assert active_scribe["is_understudy"] is True
    assert _one(after, "scout", ("completed",))["agent_id"] == scout.agent_id
    assert _one(after, "auditor", ("assigned",))["agent_id"] == auditor.agent_id

    role_report = _role_report(after, "scribe")
    assert role_report["role"] == "scribe"
    # The report describes the successful rematch: only the backup was eligible.
    assert [c["agent_id"] for c in role_report["candidates"]] == [backup_scribe.agent_id]
    assert role_report["selected_agent_id"] == backup_scribe.agent_id
    failed_reasons = _excluded_reasons(role_report, primary_scribe.agent_id)
    assert "agent_failed_on_task" in failed_reasons
    assert after["assignment_report"]["feasible"] is True
    assert after["assignment_report"]["unfilled_roles"] == []

    # Audit: failure, trust drop, rematch under the system actor, then acceptance.
    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit) == [
        "task.created",
        "task.assigned",
        "assignment.updated",
        "submission.accepted",
        "trust.updated",
        "task.status_changed",
        "assignment.updated",
        "submission.rejected",
        "trust.updated",
        "task.status_changed",
        "task.assigned",
    ]
    rejected_event = audit[7]
    assert rejected_event["actor_type"] == "agent"
    assert rejected_event["actor_id"] == primary_scribe.agent_id
    assert rejected_event["task_id"] == task_id
    assert rejected_event["data"]["errors"] == ["citations.coverage"]
    assert rejected_event["data"]["artifact_id"] == artifact["id"]
    trust_event = audit[8]
    assert trust_event["action"] == "trust.updated"
    assert trust_event["data"]["agent_id"] == primary_scribe.agent_id
    assert trust_event["data"]["from"] == 0.95
    assert trust_event["data"]["to"] == 0.633333
    assert trust_event["data"]["reason"] == "submission_rejected"
    assert trust_event["data"]["successes"] == 0
    assert trust_event["data"]["failures"] == 1
    assert (audit[9]["data"]["from"], audit[9]["data"]["to"]) == ("in_progress", "open")
    rematch_event = audit[10]
    assert (rematch_event["actor_type"], rematch_event["actor_id"]) == ("system", "workflow")
    assert rematch_event["data"]["assignments"][0]["agent_id"] == backup_scribe.agent_id
    assert rematch_event["data"]["assignments"][0]["is_understudy"] is True
    assert rematch_event["data"]["report"]["feasible"] is True
    # The rematch moved the task from open back to in_progress.
    assert after["status"] == "in_progress"
    assert len(audit) == 11

    # Trust for the failed agent reflects the verified failure.
    failed_profile = _agent_profile(client, admin_headers, primary_scribe.agent_id)
    assert failed_profile["trust_score"] == 0.633333
    assert failed_profile["reputation"]["successes"] == 0
    assert failed_profile["reputation"]["failures"] == 1
    assert failed_profile["reputation"]["outcome_score"] == 0.633333

    # The failed agent sees its failed assignment and reason in its task list.
    my_tasks_path = AGENT_TASKS_PATH
    my_tasks = client.get(
        my_tasks_path, headers=signed_headers(primary_scribe, "GET", my_tasks_path)
    )
    assert my_tasks.status_code == 200, my_tasks.text
    assert len(my_tasks.json()) == 1
    assert my_tasks.json()[0]["assignment_status"] == "failed"
    assert my_tasks.json()[0]["status_reason"] == artifact["rejection_reason"]

    # Failed on this task, still eligible for an unrelated task.
    discover_path = "/api/v1/agent/discover"
    query = "capability=synthesis&min_trust_score=0.6"
    discovered = client.get(
        f"{discover_path}?{query}",
        headers=signed_headers(caller, "GET", discover_path, query=query),
    )
    assert discovered.status_code == 200, discovered.text
    assert [c["agent_id"] for c in discovered.json()["candidates"]] == [primary_scribe.agent_id]
    assert "availability:free" in discovered.json()["candidates"][0]["reasons"]
    excluded_map = {item["agent_id"]: item for item in discovered.json()["excluded"]}
    assert "agent_busy" in excluded_map[backup_scribe.agent_id]["exclusion_reasons"]

    other_scout = register_worker(
        client, admin_headers, owner["id"], "Other Scout", capabilities=("research",),
        trust_score=0.8,
    )
    other_auditor = register_worker(
        client, admin_headers, owner["id"], "Other Auditor", capabilities=("verification",),
        trust_score=0.8,
    )
    unrelated = _create_task(client, admin_headers, title="Unrelated brief")
    assert unrelated["status"] == "assigned"
    unrelated_scribe = _one(unrelated, "scribe", ("assigned",))
    assert unrelated_scribe["agent_id"] == primary_scribe.agent_id
    assert unrelated_scribe["is_understudy"] is False
    # Whether the free original scout (higher trust now) or the new one wins the
    # ranking, the failed scribe is a normal, non-understudy candidate elsewhere.
    assert _one(unrelated, "scout", ("assigned",))["agent_id"] in {
        scout.agent_id,
        other_scout.agent_id,
    }
    assert _one(unrelated, "auditor", ("assigned",))["agent_id"] == other_auditor.agent_id

    # Backup Scribe (understudy) finishes the work; Auditor verifies it.
    good_synthesis = _synthesis(research, suffix="reject")
    backup_body = _submit_ok(client, backup_scribe, active_scribe["id"], good_synthesis)
    assert backup_body["accepted"] is True
    backup_synthesis = backup_body["artifact"]
    verification = _verification(research, backup_synthesis)
    auditor_body = _submit_ok(client, auditor, auditor_row["id"], verification)
    assert auditor_body["task_status"] == "awaiting_acceptance"
    final = _accept(client, admin_headers, task_id)
    assert final.status_code == 200, final.text
    assert final.json()["status"] == "completed"

    assert _agent_profile(client, admin_headers, backup_scribe.agent_id)["trust_score"] == 0.866667
    assert _agent_profile(client, admin_headers, scout.agent_id)["trust_score"] == 0.866667
    assert _agent_profile(client, admin_headers, auditor.agent_id)["trust_score"] == 0.866667
    # A failed outcome is not erased by the task's eventual success.
    assert _agent_profile(client, admin_headers, primary_scribe.agent_id)["trust_score"] == 0.633333
    artifacts = _list_artifacts(client, admin_headers, task_id)
    assert [item["status"] for item in artifacts] == ["accepted", "rejected", "accepted", "accepted"]
    assert [item["artifact_type"] for item in artifacts] == [
        "research",
        "synthesis",
        "synthesis",
        "verification",
    ]

    # Reviews: only agents with completed, accepted work on the task participate.
    failed_reviewer = post_review(
        client, primary_scribe, task_id,
        {"reviewee_agent_id": backup_scribe.agent_id, "rating": 5},
    )
    error = assert_error(failed_reviewer, 403, "review_not_eligible")
    assert error["details"] == {"reason": "reviewer_not_completed_participant"}
    failed_reviewee = post_review(
        client, backup_scribe, task_id,
        {"reviewee_agent_id": primary_scribe.agent_id, "rating": 5},
    )
    error = assert_error(failed_reviewee, 403, "review_not_eligible")
    assert error["details"] == {"reason": "reviewee_not_completed_participant"}
    valid_review = post_review(
        client, backup_scribe, task_id,
        {"reviewee_agent_id": scout.agent_id, "rating": 4, "comment": "clear sources"},
    )
    assert valid_review.status_code == 201, valid_review.text
    _verify_chain(client, admin_headers)


def test_rematch_fails_atomically_when_no_alternative_agent_and_recovers(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    scout = register_worker(
        client, admin_headers, owner["id"], "Only Scout", capabilities=("research",),
        trust_score=0.8,
    )
    scribe = register_worker(
        client, admin_headers, owner["id"], "Only Scribe", capabilities=("synthesis",),
        trust_score=0.9,
    )
    auditor = register_worker(
        client, admin_headers, owner["id"], "Only Auditor", capabilities=("verification",),
        trust_score=0.8,
    )
    task = _create_task(client, admin_headers, title="No backup scribe")
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))

    research = _research("solo")
    _submit_ok(client, scout, scout_row["id"], research)

    bad = _synthesis(research, suffix="solo", findings_used=[0])
    body = _submit_ok(client, scribe, scribe_row["id"], bad)
    assert body["accepted"] is False
    assert body["task_status"] == "open"
    rematch = body["rematch"]
    assert rematch["attempted"] is True
    assert rematch["feasible"] is False
    assert rematch["assignments"] == []
    assert rematch["unfilled_roles"] == ["scribe"]
    assert rematch["summary"] == (
        "Could not fill all open roles atomically: found a distinct eligible "
        "agent for 0 of 1 roles."
    )

    after = _get_task(client, admin_headers, task_id)
    assert after["status"] == "open"
    assert len(_rows(after, "scribe", "failed")) == 1
    assert _rows(after, "scribe", "assigned") == []
    report = after["assignment_report"]
    assert report["feasible"] is False
    assert report["unfilled_roles"] == ["scribe"]
    assert [item["role"] for item in report["roles"]] == ["scribe"]
    role_report = _role_report(after, "scribe")
    assert role_report["candidates"] == []
    assert "agent_failed_on_task" in _excluded_reasons(role_report, scribe.agent_id)
    audit = _task_audit(client, admin_headers, task_id)
    assert _actions(audit)[-2:] == ["task.status_changed", "task.assignment_failed"]
    assert (audit[-2]["data"]["from"], audit[-2]["data"]["to"]) == ("in_progress", "open")
    assert audit[-1]["actor_type"] == "system"
    assert audit[-1]["data"]["unfilled_roles"] == ["scribe"]

    # Manual retry cannot reuse the failed or busy agents and keeps the task open.
    retry = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    error = assert_error(retry, 409, "assignment_failed")
    assert error["details"]["unfilled_roles"] == ["scribe"]
    assert error["details"]["report"]["feasible"] is False
    assert _get_task(client, admin_headers, task_id)["status"] == "open"

    # Registering a fresh Scribe makes an explicit retry succeed with understudy flag.
    fresh_scribe = register_worker(
        client, admin_headers, owner["id"], "Fresh Scribe", capabilities=("synthesis",),
        trust_score=0.8,
    )
    recovered = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    assert recovered.status_code == 200, recovered.text
    recovered_body = recovered.json()
    assert recovered_body["status"] == "in_progress"
    new_row = _one(recovered_body, "scribe", ("assigned",))
    assert new_row["agent_id"] == fresh_scribe.agent_id
    assert new_row["is_understudy"] is True
    assert _one(recovered_body, "scout", ("completed",))["agent_id"] == scout.agent_id
    assert _one(recovered_body, "auditor", ("assigned",))["agent_id"] == auditor.agent_id
    last_assigned = _task_audit(client, admin_headers, task_id)[-1]
    assert last_assigned["action"] == "task.assigned"
    assert last_assigned["actor_type"] == "operator"
    assert last_assigned["data"]["assignments"][0]["is_understudy"] is True

    # --- auto_assign disabled: rejection fails the assignment without rematching
    # Trust is chosen so these manual-task agents outrank the free earlier agents.
    scout_m = register_worker(
        client, admin_headers, owner["id"], "Manual Scout", capabilities=("research",),
        trust_score=0.95,
    )
    scribe_m1 = register_worker(
        client, admin_headers, owner["id"], "Manual Scribe One", capabilities=("synthesis",),
        trust_score=0.99,
    )
    scribe_m2 = register_worker(
        client, admin_headers, owner["id"], "Manual Scribe Two", capabilities=("synthesis",),
        trust_score=0.7,
    )
    auditor_m = register_worker(
        client, admin_headers, owner["id"], "Manual Auditor", capabilities=("verification",),
        trust_score=0.95,
    )
    manual = _create_task(client, admin_headers, title="Manual", auto_assign=False)
    manual_id = manual["id"]
    assert manual["status"] == "open"
    assigned = client.post(f"{TASKS_PATH}/{manual_id}/assign", headers=admin_headers)
    assert assigned.status_code == 200, assigned.text
    manual_body = assigned.json()
    m_scout = _one(manual_body, "scout", ("assigned",))
    m_scribe = _one(manual_body, "scribe", ("assigned",))
    m_auditor = _one(manual_body, "auditor", ("assigned",))
    assert m_scribe["agent_id"] == scribe_m1.agent_id
    m_research = _research("manual")
    _submit_ok(client, scout_m, m_scout["id"], m_research)

    rejected = _submit_ok(
        client, scribe_m1, m_scribe["id"], _synthesis(m_research, suffix="manual", findings_used=[])
    )
    assert rejected["accepted"] is False
    assert rejected["task_status"] == "open"
    assert rejected["rematch"] == {
        "attempted": False,
        "feasible": None,
        "assignments": [],
        "unfilled_roles": [],
        "summary": None,
    }
    manual_after = _get_task(client, admin_headers, manual_id)
    assert manual_after["status"] == "open"
    assert _rows(manual_after, "scribe", "assigned") == []
    assert len(_rows(manual_after, "scribe", "failed")) == 1
    assert "task.assignment_failed" not in _actions(
        _task_audit(client, admin_headers, manual_id)
    )
    manual_retry = client.post(f"{TASKS_PATH}/{manual_id}/assign", headers=admin_headers)
    assert manual_retry.status_code == 200, manual_retry.text
    retry_body = manual_retry.json()
    assert retry_body["status"] == "in_progress"
    retry_scribe = _one(retry_body, "scribe", ("assigned",))
    assert retry_scribe["agent_id"] == scribe_m2.agent_id
    assert retry_scribe["is_understudy"] is True
    assert _one(retry_body, "auditor", ("assigned",))["agent_id"] == auditor_m.agent_id
    _verify_chain(client, admin_headers)


def test_accept_works_without_request_body_and_reject_requires_a_body(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Bodyless", trust=0.8)
    task = _create_task(client, admin_headers, title="Bodyless decision")
    task_id = task["id"]
    _complete_full_workflow(
        client, task, team["scout"], team["scribe"], team["auditor"], suffix="bodyless"
    )
    assert _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance"

    # Reject has a required reason, so an empty body is a 422 validation error.
    missing_body = client.post(f"{TASKS_PATH}/{task_id}/reject", headers=admin_headers)
    assert_error(missing_body, 422, "validation_error")
    assert _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance"

    # Accept takes an optional body: no body and no Content-Type header is valid.
    accepted = client.post(f"{TASKS_PATH}/{task_id}/accept", headers=admin_headers)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"
    decision = _task_audit(client, admin_headers, task_id)[-2]
    assert decision["action"] == "task.accepted"
    assert decision["data"]["reason"] is None
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Human rejection: fail Scribe, supersede Auditor, rematch and finish
# ---------------------------------------------------------------------------


def test_human_rejection_fails_scribe_supersedes_auditor_and_rematches(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    permissions = REVIEW_PERMISSIONS
    scout = register_worker(
        client, admin_headers, owner["id"], "Scout", capabilities=("research",),
        trust_score=0.8, permissions=permissions,
    )
    primary_scribe = register_worker(
        client, admin_headers, owner["id"], "Primary Scribe", capabilities=("synthesis",),
        trust_score=0.9, permissions=permissions,
    )
    backup_scribe = register_worker(
        client, admin_headers, owner["id"], "Backup Scribe", capabilities=("synthesis",),
        trust_score=0.8, permissions=permissions,
    )
    primary_auditor = register_worker(
        client, admin_headers, owner["id"], "Primary Auditor", capabilities=("verification",),
        trust_score=0.9, permissions=permissions,
    )
    backup_auditor = register_worker(
        client, admin_headers, owner["id"], "Backup Auditor", capabilities=("verification",),
        trust_score=0.8, permissions=permissions,
    )
    task = _create_task(client, admin_headers, title="Human review brief")
    task_id = task["id"]

    auditor_body, research, research_artifact, synthesis_artifact, verification_artifact = (
        _complete_full_workflow(
            client, task, scout, primary_scribe, primary_auditor, suffix="human"
        )
    )
    assert auditor_body["task_status"] == "awaiting_acceptance"
    assert _agent_profile(client, admin_headers, primary_scribe.agent_id)["trust_score"] == 0.933333
    assert _agent_profile(client, admin_headers, primary_auditor.agent_id)["trust_score"] == 0.933333
    before = _get_task(client, admin_headers, task_id)
    assert before["status"] == "awaiting_acceptance"
    audit_before = _task_audit(client, admin_headers, task_id)

    # Rejection payload validation.
    assert_error(_reject(client, admin_headers, task_id, {}), 422, "validation_error")
    assert_error(_reject(client, admin_headers, task_id, {"reason": "   "}), 422, "validation_error")
    assert_error(
        _reject(client, admin_headers, task_id, {"reason": "x" * 301}), 422, "validation_error"
    )
    assert_error(
        _reject(client, admin_headers, task_id, {"reason": "ok", "extra": 1}),
        422,
        "validation_error",
    )
    assert _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance"

    rejected = _reject(
        client, admin_headers, task_id, {"reason": "  Sources are off-topic  "}
    )
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["status"] == "in_progress"
    assert body["completed_at"] is None

    scout_row = _one(body, "scout", ("completed",))
    scribe_failed = _rows(body, "scribe", "failed")
    assert len(scribe_failed) == 1
    assert scribe_failed[0]["agent_id"] == primary_scribe.agent_id
    assert scribe_failed[0]["status_reason"] == "human_rejected:Sources are off-topic"
    auditor_cancelled = _rows(body, "auditor", "cancelled")
    assert len(auditor_cancelled) == 1
    assert auditor_cancelled[0]["agent_id"] == primary_auditor.agent_id
    assert auditor_cancelled[0]["status_reason"] == "superseded:human_rejected:Sources are off-topic"
    new_scribe = _one(body, "scribe", ("assigned",))
    assert new_scribe["agent_id"] == backup_scribe.agent_id
    assert new_scribe["is_understudy"] is True
    new_auditor = _one(body, "auditor", ("assigned",))
    assert new_auditor["agent_id"] == backup_auditor.agent_id
    assert new_auditor["is_understudy"] is False
    assert len(body["assignments"]) == 5
    assert scout_row["agent_id"] == scout.agent_id

    report = body["assignment_report"]
    assert report["feasible"] is True
    assert [item["role"] for item in report["roles"]] == ["scribe", "auditor"]
    assert _role_report(body, "scribe")["selected_agent_id"] == backup_scribe.agent_id
    assert _role_report(body, "auditor")["selected_agent_id"] == backup_auditor.agent_id
    # The failed Scribe gets the failure-specific reason; the superseded
    # (cancelled) Auditor stays excluded as a former participant.
    assert "agent_failed_on_task" in _excluded_reasons(
        _role_report(body, "scribe"), primary_scribe.agent_id
    )
    assert "agent_already_assigned_to_task" in _excluded_reasons(
        _role_report(body, "auditor"), primary_auditor.agent_id
    )
    assert "agent_failed_on_task" not in _excluded_reasons(
        _role_report(body, "auditor"), primary_auditor.agent_id
    )

    artifacts = _list_artifacts(client, admin_headers, task_id)
    assert [item["id"] for item in artifacts] == [
        research_artifact["id"],
        synthesis_artifact["id"],
        verification_artifact["id"],
    ]
    stored_research, stored_synthesis, stored_verification = artifacts
    assert stored_research["status"] == "accepted"
    assert stored_synthesis["status"] == "rejected"
    assert stored_synthesis["rejected_by"] == "human"
    assert stored_synthesis["rejection_reason"] == "Sources are off-topic"
    assert stored_synthesis["hash_valid"] is True
    assert stored_synthesis["content"] == synthesis_artifact["content"]
    # The superseded verification stays as immutable validation evidence of the old synthesis.
    assert stored_verification["status"] == "accepted"

    # Trust after rejection: Scribe has one failure; Auditor's success is revoked.
    scribe_profile = _agent_profile(client, admin_headers, primary_scribe.agent_id)
    assert scribe_profile["trust_score"] == 0.6
    assert scribe_profile["reputation"]["successes"] == 0
    assert scribe_profile["reputation"]["failures"] == 1
    assert scribe_profile["reputation"]["outcome_score"] == 0.6
    auditor_profile = _agent_profile(client, admin_headers, primary_auditor.agent_id)
    assert auditor_profile["trust_score"] == 0.9
    assert auditor_profile["reputation"]["successes"] == 0
    assert auditor_profile["reputation"]["failures"] == 0
    assert auditor_profile["reputation"]["outcome_score"] == 0.9

    audit_after_reject = _task_audit(client, admin_headers, task_id)[len(audit_before):]
    assert _actions(audit_after_reject) == [
        "assignment.updated",
        "assignment.updated",
        "trust.updated",
        "trust.updated",
        "task.rejected",
        "task.status_changed",
        "task.assigned",
    ]
    assert audit_after_reject[0]["data"]["from"] == "completed"
    assert audit_after_reject[0]["data"]["to"] == "failed"
    assert audit_after_reject[0]["data"]["cause"] == "human_rejected"
    assert audit_after_reject[0]["data"]["artifact_id"] == synthesis_artifact["id"]
    assert audit_after_reject[1]["data"]["from"] == "completed"
    assert audit_after_reject[1]["data"]["to"] == "cancelled"
    assert audit_after_reject[2]["data"]["from"] == 0.933333
    assert audit_after_reject[2]["data"]["to"] == 0.6
    assert audit_after_reject[3]["data"]["from"] == 0.933333
    assert audit_after_reject[3]["data"]["to"] == 0.9
    assert audit_after_reject[4]["data"]["reason"] == "Sources are off-topic"
    assert audit_after_reject[4]["data"]["rejected_assignment_ids"] == [scribe_failed[0]["id"]]
    assert audit_after_reject[4]["data"]["superseded_assignment_ids"] == [
        auditor_cancelled[0]["id"]
    ]
    assert audit_after_reject[4]["data"]["rejected_artifact_id"] == synthesis_artifact["id"]
    assert (audit_after_reject[5]["data"]["from"], audit_after_reject[5]["data"]["to"]) == (
        "awaiting_acceptance",
        "open",
    )
    assert (audit_after_reject[6]["actor_type"], audit_after_reject[6]["actor_id"]) == (
        "system",
        "workflow",
    )
    assert [
        (item["role"], item["agent_id"], item["is_understudy"])
        for item in audit_after_reject[6]["data"]["assignments"]
    ] == [
        ("scribe", backup_scribe.agent_id, True),
        ("auditor", backup_auditor.agent_id, False),
    ]
    assert audit_after_reject[6]["data"]["report"]["feasible"] is True
    assert body["status"] == "in_progress"

    # Replacement agents redo synthesis and verification against the same research.
    replacement_synthesis = _submit_ok(
        client, backup_scribe, new_scribe["id"], _synthesis(research, suffix="human-v2")
    )
    assert replacement_synthesis["accepted"] is True
    new_synthesis_artifact = replacement_synthesis["artifact"]
    assert new_synthesis_artifact["id"] != synthesis_artifact["id"]
    assert replacement_synthesis["assignment_status"] == "completed"
    assert replacement_synthesis["task_status"] == "in_progress"

    # The superseded Auditor can no longer submit (assignment cancelled).
    stale = submit_work(
        client, primary_auditor, auditor_cancelled[0]["id"],
        _verification(research, new_synthesis_artifact),
    )
    error = assert_error(stale, 409, "assignment_not_active")
    assert error["details"] == {"status": "cancelled"}

    replacement_verification = _submit_ok(
        client, backup_auditor, new_auditor["id"],
        _verification(research, new_synthesis_artifact),
    )
    assert replacement_verification["accepted"] is True
    assert replacement_verification["task_status"] == "awaiting_acceptance"
    assert replacement_verification["artifact"]["references"]["synthesis_artifact_id"] == (
        new_synthesis_artifact["id"]
    )

    final = _accept(client, admin_headers, task_id)
    assert final.status_code == 200, final.text
    assert final.json()["status"] == "completed"
    assert _agent_profile(client, admin_headers, scout.agent_id)["trust_score"] == 0.866667
    assert _agent_profile(client, admin_headers, backup_scribe.agent_id)["trust_score"] == 0.866667
    assert _agent_profile(client, admin_headers, backup_auditor.agent_id)["trust_score"] == 0.866667
    assert _agent_profile(client, admin_headers, primary_scribe.agent_id)["trust_score"] == 0.6
    assert _agent_profile(client, admin_headers, primary_auditor.agent_id)["trust_score"] == 0.9

    # On the completed task only the current completed participants can review.
    stale_reviewer = post_review(
        client, primary_scribe, task_id,
        {"reviewee_agent_id": backup_scribe.agent_id, "rating": 5},
    )
    assert_error(stale_reviewer, 403, "review_not_eligible")
    stale_reviewee = post_review(
        client, backup_scribe, task_id,
        {"reviewee_agent_id": primary_auditor.agent_id, "rating": 5},
    )
    assert_error(stale_reviewee, 403, "review_not_eligible")
    assert post_review(
        client, backup_auditor, task_id,
        {"reviewee_agent_id": backup_scribe.agent_id, "rating": 5},
    ).status_code == 201
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Verification evidence must bind to the current, untampered synthesis bytes
# ---------------------------------------------------------------------------


def test_verification_must_reference_current_synthesis_artifact_and_hash(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    scout = register_worker(
        client, admin_headers, owner["id"], "Scout", capabilities=("research",), trust_score=0.8,
    )
    scribe = register_worker(
        client, admin_headers, owner["id"], "Scribe", capabilities=("synthesis",), trust_score=0.8,
    )
    auditor_one = register_worker(
        client, admin_headers, owner["id"], "Auditor One", capabilities=("verification",),
        trust_score=0.9,
    )
    auditor_two = register_worker(
        client, admin_headers, owner["id"], "Auditor Two", capabilities=("verification",),
        trust_score=0.8,
    )
    task = _create_task(client, admin_headers, title="Evidence binding")
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))
    assert auditor_row["agent_id"] == auditor_one.agent_id

    research = _research("bind")
    research_artifact = _submit_ok(client, scout, scout_row["id"], research)["artifact"]
    synthesis_artifact = _submit_ok(
        client, scribe, scribe_row["id"], _synthesis(research, suffix="bind")
    )["artifact"]

    # Auditor One cites the wrong artifact id and a hash that matches nothing.
    wrong_verification = _verification(
        research,
        synthesis_artifact,
        artifact_id="00000000-0000-0000-0000-000000000000",
        artifact_sha256="a" * 64,
    )
    rejected = _submit_ok(client, auditor_one, auditor_row["id"], wrong_verification)
    assert rejected["accepted"] is False
    assert rejected["task_status"] == "in_progress"
    artifact = rejected["artifact"]
    assert artifact["status"] == "rejected"
    assert artifact["validation"]["errors"] == ["artifact.reference", "artifact.hash"]
    assert artifact["validation"]["evidence"]["artifact_hash_matches"] is False
    assert artifact["validation"]["evidence"]["recomputed_sha256"] == synthesis_artifact["sha256"]
    assert artifact["validation"]["evidence"]["synthesis_artifact_id"] == synthesis_artifact["id"]
    assert artifact["references"] == {
        "research_artifact_id": research_artifact["id"],
        "research_sha256": research_artifact["sha256"],
        "synthesis_artifact_id": synthesis_artifact["id"],
        "synthesis_sha256": synthesis_artifact["sha256"],
    }
    rematch = rejected["rematch"]
    assert rematch["attempted"] is True
    assert rematch["feasible"] is True
    assert rematch["assignments"][0]["role"] == "auditor"
    assert rematch["assignments"][0]["agent_id"] == auditor_two.agent_id
    assert rematch["assignments"][0]["is_understudy"] is False

    # Auditor Two cites the current artifact and its hash correctly.
    good = _submit_ok(
        client, auditor_two, rematch["assignments"][0]["assignment_id"],
        _verification(research, synthesis_artifact),
    )
    assert good["accepted"] is True
    assert good["task_status"] == "awaiting_acceptance"
    assert _accept(client, admin_headers, task_id).status_code == 200
    _verify_chain(client, admin_headers)


def test_tampered_stored_synthesis_is_detected_and_cannot_be_verified(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    scout = register_worker(
        client, admin_headers, owner["id"], "Scout", capabilities=("research",), trust_score=0.8,
    )
    scribe = register_worker(
        client, admin_headers, owner["id"], "Scribe", capabilities=("synthesis",), trust_score=0.8,
    )
    auditor = register_worker(
        client, admin_headers, owner["id"], "Auditor", capabilities=("verification",),
        trust_score=0.8,
    )
    task = _create_task(client, admin_headers, title="Tamper evidence")
    task_id = task["id"]
    scout_row = _one(task, "scout", ("assigned",))
    scribe_row = _one(task, "scribe", ("assigned",))
    auditor_row = _one(task, "auditor", ("assigned",))

    research = _research("tamper")
    _submit_ok(client, scout, scout_row["id"], research)
    synthesis = _synthesis(research, suffix="tamper")
    synthesis_artifact = _submit_ok(client, scribe, scribe_row["id"], synthesis)["artifact"]

    # Simulate an attacker with database write access editing stored content in place.
    tampered = dict(synthesis)
    tampered["summary"] = synthesis["summary"] + " TAMPERED AFTER VALIDATION"
    tampered_json = canonical_content_json(tampered)
    session_factory = client.app.state.session_factory
    with session_factory() as session:
        row = session.get(Artifact, synthesis_artifact["id"])
        assert row is not None
        row.content_json = tampered_json
        session.commit()

    listed = {item["id"]: item for item in _list_artifacts(client, admin_headers, task_id)}
    stored = listed[synthesis_artifact["id"]]
    assert stored["hash_valid"] is False
    assert stored["sha256"] == synthesis_artifact["sha256"]
    assert stored["content"]["summary"] == tampered["summary"]
    assert stored["status"] == "accepted"  # immutable status; evidence flags the tamper

    # The Auditor's honest verification of the original bytes is now rejected:
    # the recomputed hash of the stored bytes no longer matches the stored digest.
    honest = _verification(research, synthesis_artifact)
    rejected = _submit_ok(client, auditor, auditor_row["id"], honest)
    assert rejected["accepted"] is False
    assert rejected["artifact"]["validation"]["errors"] == ["artifact.hash"]
    evidence = rejected["artifact"]["validation"]["evidence"]
    assert evidence["synthesis_sha256"] == synthesis_artifact["sha256"]
    assert evidence["recomputed_sha256"] != synthesis_artifact["sha256"]
    assert evidence["recomputed_sha256"] == content_sha256(tampered_json)
    assert evidence["artifact_hash_matches"] is False
    # No other auditor exists: rematch fails and the task is left open, not completed.
    assert rejected["task_status"] == "open"
    assert rejected["rematch"]["attempted"] is True
    assert rejected["rematch"]["feasible"] is False
    assert rejected["rematch"]["unfilled_roles"] == ["auditor"]
    assert _accept(client, admin_headers, task_id).status_code == 409
    assert _get_task(client, admin_headers, task_id)["status"] == "open"
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Human decision endpoints: auth, state guards and cancellation
# ---------------------------------------------------------------------------


def test_accept_and_reject_require_admin_and_valid_state(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    permissions = REVIEW_PERMISSIONS
    team = _team(
        client, admin_headers, owner["id"], "Decide", trust=0.8, permissions=permissions
    )
    unknown_id = "00000000-0000-0000-0000-000000000000"
    task = _create_task(client, admin_headers, title="Decision guards")
    task_id = task["id"]

    # Admin authentication is required; agent signatures never grant operator rights.
    assert_error(
        client.post(f"{TASKS_PATH}/{task_id}/accept", json={}), 401, "admin_auth_required"
    )
    assert_error(
        client.post(f"{TASKS_PATH}/{task_id}/reject", json={"reason": "x"}),
        401,
        "admin_auth_required",
    )
    signed_admin = signed_headers(team["scout"], "POST", f"{TASKS_PATH}/{task_id}/accept")
    assert_error(
        client.post(
            f"{TASKS_PATH}/{task_id}/accept", headers=signed_admin, json={}
        ),
        401,
        "admin_auth_required",
    )
    assert_error(
        _accept(client, admin_headers, unknown_id), 404, "task_not_found"
    )
    assert_error(
        _reject(client, admin_headers, unknown_id, {"reason": "nope"}),
        404,
        "task_not_found",
    )

    # Assigned / in-progress / open tasks cannot be accepted or rejected.
    for payload in ({"reason": "x"},):
        error = assert_error(_accept(client, admin_headers, task_id), 409, "invalid_task_transition")
        assert error["details"] == {"from": "assigned", "action": "accept"}
        error = assert_error(
            _reject(client, admin_headers, task_id, payload), 409, "invalid_task_transition"
        )
        assert error["details"] == {"from": "assigned", "action": "reject"}

    open_task = _create_task(client, admin_headers, title="Open manual", auto_assign=False)
    error = assert_error(_accept(client, admin_headers, open_task["id"]), 409, "invalid_task_transition")
    assert error["details"] == {"from": "open", "action": "accept"}
    error = assert_error(
        _reject(client, admin_headers, open_task["id"], {"reason": "x"}),
        409,
        "invalid_task_transition",
    )
    assert error["details"] == {"from": "open", "action": "reject"}

    # Walk the first task to awaiting_acceptance.
    _complete_full_workflow(
        client, task, team["scout"], team["scribe"], team["auditor"], suffix="decide"
    )
    awaiting = _get_task(client, admin_headers, task_id)
    assert awaiting["status"] == "awaiting_acceptance"
    # Extra field and overlong reason are rejected before the handler runs.
    assert_error(
        _accept(client, admin_headers, task_id, unexpected=1), 422, "validation_error"
    )
    assert_error(
        _accept(client, admin_headers, task_id, reason="x" * 301), 422, "validation_error"
    )
    assert _get_task(client, admin_headers, task_id)["status"] == "awaiting_acceptance"

    # Operator artifact and review listings validate task existence.
    assert_error(
        client.get(f"{TASKS_PATH}/{unknown_id}/artifacts", headers=admin_headers),
        404,
        "task_not_found",
    )
    assert_error(
        client.get(f"{TASKS_PATH}/{unknown_id}/reviews", headers=admin_headers),
        404,
        "task_not_found",
    )

    # Cancelling a task that waits for acceptance is allowed and clears the pending decision.
    cancelled = client.post(
        f"{TASKS_PATH}/{task_id}/cancel",
        headers=admin_headers,
        json={"reason": "superseded by newer brief"},
    )
    assert cancelled.status_code == 200, cancelled.text
    cancelled_body = cancelled.json()
    assert cancelled_body["status"] == "cancelled"
    assert all(item["status"] == "completed" for item in cancelled_body["assignments"])
    cancel_audit = _task_audit(client, admin_headers, task_id)[-1]
    assert cancel_audit["action"] == "task.cancelled"
    assert cancel_audit["data"]["from"] == "awaiting_acceptance"
    assert cancel_audit["data"]["cancelled_assignment_ids"] == []

    assert_error(_accept(client, admin_headers, task_id), 409, "task_cancelled")
    assert_error(
        _reject(client, admin_headers, task_id, {"reason": "x"}), 409, "task_cancelled"
    )
    assert_error(
        client.post(f"{TASKS_PATH}/{task_id}/cancel", headers=admin_headers, json={}),
        409,
        "task_cancelled",
    )
    assert_error(
        client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers),
        409,
        "task_cancelled",
    )
    # Cancelling after validated completion left trust from the accepted artifacts intact.
    for role in ("scout", "scribe", "auditor"):
        assert _agent_profile(client, admin_headers, team[role].agent_id)["trust_score"] == 0.866667
    # Reviews are not accepted on a cancelled task.
    review = post_review(
        client, team["scribe"], task_id,
        {"reviewee_agent_id": team["scout"].agent_id, "rating": 5},
    )
    error = assert_error(review, 409, "task_not_completed")
    assert error["details"] == {"status": "cancelled"}
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# M4: signed participant artifact listing (enables artifact-driven workers)
# ---------------------------------------------------------------------------


def _signed_get(client: TestClient, agent: RegisteredAgent, path: str):
    return client.get(path, headers=signed_headers(agent, "GET", path))


def test_participant_can_list_all_task_artifacts_including_rejected_attempts(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    permissions = REVIEW_PERMISSIONS
    scout = register_worker(
        client, admin_headers, owner["id"], "Listing Scout",
        capabilities=("research",), trust_score=0.82, permissions=permissions,
    )
    primary = register_worker(
        client, admin_headers, owner["id"], "Listing Primary Scribe",
        capabilities=("synthesis",), trust_score=0.90, permissions=permissions,
    )
    understudy = register_worker(
        client, admin_headers, owner["id"], "Listing Understudy Scribe",
        capabilities=("synthesis",), trust_score=0.60, permissions=permissions,
    )
    auditor = register_worker(
        client, admin_headers, owner["id"], "Listing Auditor",
        capabilities=("verification",), trust_score=0.84, permissions=permissions,
    )
    outsider = register_worker(
        client, admin_headers, owner["id"], "Listing Outsider",
        capabilities=("research",), trust_score=0.80, permissions=permissions,
    )
    task = _create_task(client, admin_headers, title="Artifact listing")
    task_id = task["id"]
    assert _one(task, "scribe", ("assigned",))["agent_id"] == primary.agent_id

    # No artifacts yet: participants get an empty list, not an error.
    path = f"{AGENT_TASKS_PATH}/{task_id}/artifacts"
    assert _signed_get(client, scout, path).status_code == 200
    assert _signed_get(client, scout, path).json() == []

    research = _research("listing")
    scout_row = _one(task, "scout", ("assigned",))
    assert _submit_ok(client, scout, scout_row["id"], research)["accepted"] is True

    # Primary drops a citation -> validator rejects -> understudy rematched.
    primary_row = _one(task, "scribe", ("assigned",))
    faulty = _synthesis(research, suffix="listing", citations=list(research["sources"])[:-1])
    rejected = _submit_ok(client, primary, primary_row["id"], faulty)
    assert rejected["accepted"] is False
    assert rejected["artifact"]["status"] == "rejected"
    assert rejected["artifact"]["validation"]["errors"] == ["citations.coverage"]
    rematch = rejected["rematch"]
    assert rematch["feasible"] is True
    assert rematch["assignments"] == [
        {
            "assignment_id": rematch["assignments"][0]["assignment_id"],
            "role": "scribe",
            "agent_id": understudy.agent_id,
            "is_understudy": True,
        }
    ]
    understudy_assignment_id = rematch["assignments"][0]["assignment_id"]
    assert _submit_ok(
        client, understudy, understudy_assignment_id, _synthesis(research, suffix="listing")
    )["accepted"] is True

    current = _get_task(client, admin_headers, task_id)
    synthesis_artifact = _list_artifacts(client, admin_headers, task_id)[-1]
    assert synthesis_artifact["agent_id"] == understudy.agent_id
    auditor_row = _one(current, "auditor", ("assigned",))
    verification = _verification(research, synthesis_artifact)
    assert _submit_ok(client, auditor, auditor_row["id"], verification)["accepted"] is True

    # All four participants (including the failed primary Scribe) see all four
    # artifacts, including the rejected attempt; the view matches the operator view.
    operator_artifacts = _list_artifacts(client, admin_headers, task_id)
    assert [(a["artifact_type"], a["status"]) for a in operator_artifacts] == [
        ("research", "accepted"),
        ("synthesis", "rejected"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]
    for agent in (scout, primary, understudy, auditor):
        response = _signed_get(client, agent, path)
        assert response.status_code == 200, response.text
        artifacts = response.json()
        assert [item["id"] for item in artifacts] == [item["id"] for item in operator_artifacts]
        assert [item["sha256"] for item in artifacts] == [item["sha256"] for item in operator_artifacts]
        assert all(item["hash_valid"] is True for item in artifacts)
        assert artifacts[1]["rejected_by"] == "validator"
        assert artifacts[1]["assignment_id"] == primary_row["id"]
    primary_view = _signed_get(client, primary, path).json()
    assert primary_view[1]["agent_id"] == primary.agent_id
    assert primary_view[2]["agent_id"] == understudy.agent_id

    # Unassigned agents are denied; unknown tasks 404; missing auth 401; missing
    # work:read permission 403; signed agents cannot use the operator route.
    assert_error(_signed_get(client, outsider, path), 403, "task_access_denied")
    assert_error(
        client.get(f"{AGENT_TASKS_PATH}/00000000-0000-0000-0000-000000000000/artifacts"),
        401,
        "missing_agent_credentials",
    )
    assert_error(_signed_get(client, outsider, f"{AGENT_TASKS_PATH}/00000000-0000-0000-0000-000000000000/artifacts"), 404, "task_not_found")
    no_read = register_worker(
        client, admin_headers, owner["id"], "No Read",
        capabilities=("research",), trust_score=0.80, permissions=("discover",),
    )
    permission_error = assert_error(_signed_get(client, no_read, path), 403, "missing_permission")
    assert permission_error["details"] == {"required_permission": "work:read"}
    assert_error(
        _signed_get(client, scout, f"{TASKS_PATH}/{task_id}/artifacts"),
        401,
        "admin_auth_required",
    )
    _verify_chain(client, admin_headers)
