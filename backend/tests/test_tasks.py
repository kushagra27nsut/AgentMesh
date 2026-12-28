"""M2 tests: tasks, dependencies, discovery-driven assignment and state transitions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    create_owner,
    register_worker,
    signed_headers,
)
from sqlalchemy import select

from app.config import Settings
from app.main import create_app
from app.models import TaskAssignment

TASKS_PATH = "/api/v1/tasks"
AGENT_TASKS_PATH = "/api/v1/agent/tasks"


def _team(
    client: TestClient,
    admin_headers: dict[str, str],
    owner_id: str,
    prefix: str,
    *,
    trust: float = 0.8,
    online: bool = True,
    permissions: tuple[str, ...] = ("discover", "work:read", "work:write"),
) -> dict[str, RegisteredAgent]:
    return {
        "scout": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Scout",
            capabilities=("research",),
            trust_score=trust,
            permissions=permissions,
            online=online,
        ),
        "scribe": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Scribe",
            capabilities=("synthesis",),
            trust_score=trust,
            permissions=permissions,
            online=online,
        ),
        "auditor": register_worker(
            client,
            admin_headers,
            owner_id,
            f"{prefix} Auditor",
            capabilities=("verification",),
            trust_score=trust,
            permissions=permissions,
            online=online,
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


def _assignment(task: dict, role: str, statuses: tuple[str, ...] | None = None) -> dict:
    matches = [
        item
        for item in task["assignments"]
        if item["role"] == role and (statuses is None or item["status"] in statuses)
    ]
    assert len(matches) == 1, task["assignments"]
    return matches[0]


def _transition(
    client: TestClient,
    admin_headers: dict[str, str],
    task_id: str,
    assignment_id: str,
    new_status: str,
    *,
    reason: str | None = None,
):
    payload: dict = {"status": new_status}
    if reason is not None:
        payload["reason"] = reason
    return client.patch(
        f"{TASKS_PATH}/{task_id}/assignments/{assignment_id}",
        headers=admin_headers,
        json=payload,
    )


def _complete_task(client: TestClient, admin_headers: dict[str, str], task_id: str) -> dict:
    task = _get_task(client, admin_headers, task_id)
    assignment_ids = [
        item["id"]
        for item in task["assignments"]
        if item["status"] in ("assigned", "in_progress")
    ]
    for assignment_id in assignment_ids:
        current = _get_task(client, admin_headers, task_id)
        row = next(item for item in current["assignments"] if item["id"] == assignment_id)
        if row["status"] == "assigned":
            response = _transition(
                client, admin_headers, task_id, assignment_id, "in_progress"
            )
            assert response.status_code == 200, response.text
        response = _transition(client, admin_headers, task_id, assignment_id, "completed")
        assert response.status_code == 200, response.text
    return _get_task(client, admin_headers, task_id)


def _verify_chain(client: TestClient, admin_headers: dict[str, str]) -> dict:
    response = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["valid"] is True, body
    return body


def _task_audit(client: TestClient, admin_headers: dict[str, str], task_id: str) -> list[dict]:
    response = client.get(
        "/api/v1/audit", headers=admin_headers, params={"task_id": task_id}
    )
    assert response.status_code == 200
    return response.json()["items"]


def test_create_task_auto_assigns_three_distinct_agents_with_explanations(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Primary", trust=0.8)

    task = _create_task(client, admin_headers)
    assert task["status"] == "assigned"
    assert task["title"] == "Verified brief"
    assert task["template"] == "verified_brief"
    assert task["min_trust_score"] == 0.5
    assert task["auto_assign"] is True
    assert task["depends_on"] == []
    assert task["blocked_by"] == []
    assert task["completed_at"] is None
    assert [item["role"] for item in task["assignments"]] == ["scout", "scribe", "auditor"]
    assert [item["required_capability"] for item in task["assignments"]] == [
        "research",
        "synthesis",
        "verification",
    ]
    assigned_agents = {}
    for role in ("scout", "scribe", "auditor"):
        row = _assignment(task, role)
        assert row["status"] == "assigned"
        assert row["agent_id"] == team[role].agent_id
        assigned_agents[role] = row["agent_id"]
        assert row["started_at"] is None
        assert row["completed_at"] is None
        assert row["status_reason"] is None
        assert row["match_score"] > 0
        assert [factor["name"] for factor in row["match_factors"]] == [
            "trust",
            "presence_freshness",
        ]
        assert [factor["weight"] for factor in row["match_factors"]] == [0.8, 0.2]
        assert round(sum(factor["contribution"] for factor in row["match_factors"]), 6) == row[
            "match_score"
        ]
    assert len(set(assigned_agents.values())) == 3

    report = task["assignment_report"]
    assert report is not None
    assert report["feasible"] is True
    assert report["unfilled_roles"] == []
    assert report["min_trust_score"] == 0.5
    assert report["required_permissions"] == ["work:read", "work:write"]
    assert "3 distinct agents" in report["summary"]
    for role in ("scout", "scribe", "auditor"):
        role_report = _role_report(task, role)
        assert role_report["capability"] == {
            "scout": "research",
            "scribe": "synthesis",
            "auditor": "verification",
        }[role]
        assert role_report["selected_agent_id"] == team[role].agent_id
        assert len(role_report["candidates"]) == 1
        candidate = role_report["candidates"][0]
        assert candidate["rank"] == 1
        assert candidate["agent_id"] == team[role].agent_id
        assert candidate["online"] is True
        assert candidate["available"] is True
        assert candidate["heartbeat_age_seconds"] >= 0
        assert candidate["score"] == _assignment(task, role)["match_score"]
        assert "capability:" + role_report["capability"] in candidate["reasons"]
        assert "availability:free" in candidate["reasons"]
        assert "permission:work:read" in candidate["reasons"]
        assert "permission:work:write" in candidate["reasons"]
        other_roles = [name for name in ("scout", "scribe", "auditor") if name != role]
        for other in other_roles:
            reasons = _excluded_reasons(role_report, team[other].agent_id)
            assert f"missing_capability:{role_report['capability']}" in reasons

    assert _get_task(client, admin_headers, task["id"]) == task
    listed = client.get(TASKS_PATH, headers=admin_headers)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [task["id"]]

    audit = _task_audit(client, admin_headers, task["id"])
    assert [item["action"] for item in audit] == ["task.created", "task.assigned"]
    assert audit[0]["task_id"] == task["id"]
    assert audit[0]["data"]["template"] == "verified_brief"
    assert audit[0]["data"]["min_trust_score"] == 0.5
    assert len(audit[1]["data"]["assignments"]) == 3
    assert audit[1]["data"]["report"]["feasible"] is True
    _verify_chain(client, admin_headers)


def test_auto_assignment_is_all_or_nothing_when_three_distinct_agents_are_impossible(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    # Two capable agents cannot cover three distinct roles, even though every
    # role individually has candidates.
    first = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Generalist One",
        capabilities=("research", "synthesis", "verification"),
        trust_score=0.9,
    )
    second = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Generalist Two",
        capabilities=("research", "synthesis", "verification"),
        trust_score=0.8,
    )

    task = _create_task(client, admin_headers, title="Not enough distinct agents")
    assert task["status"] == "open"
    assert task["assignments"] == []
    report = task["assignment_report"]
    assert report is not None
    assert report["feasible"] is False
    assert report["unfilled_roles"] == ["scout", "scribe", "auditor"]
    assert "0 of 3 roles" in report["summary"]
    for role in ("scout", "scribe", "auditor"):
        role_report = _role_report(task, role)
        assert [c["agent_id"] for c in role_report["candidates"]] == [
            first.agent_id,
            second.agent_id,
        ]
        assert role_report["selected_agent_id"] is None
    audit = _task_audit(client, admin_headers, task["id"])
    assert [item["action"] for item in audit] == ["task.created", "task.assignment_failed"]
    assert audit[1]["data"]["unfilled_roles"] == ["scout", "scribe", "auditor"]

    failed = client.post(f"{TASKS_PATH}/{task['id']}/assign", headers=admin_headers)
    error = assert_error(failed, 409, "assignment_failed")
    assert error["details"]["unfilled_roles"] == ["scout", "scribe", "auditor"]
    still_open = _get_task(client, admin_headers, task["id"])
    assert still_open["status"] == "open"
    assert still_open["assignments"] == []
    assert still_open["assignment_report"]["feasible"] is False
    _verify_chain(client, admin_headers)


def test_assignment_backtracks_so_three_agents_stay_distinct(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    flexible = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Flexible High",
        capabilities=("research", "synthesis"),
        trust_score=0.95,
    )
    scout_backup = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Scout Backup",
        capabilities=("research",),
        trust_score=0.6,
    )
    auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Only Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )

    task = _create_task(client, admin_headers)
    assert task["status"] == "assigned"
    assert _assignment(task, "scout")["agent_id"] == scout_backup.agent_id
    assert _assignment(task, "scribe")["agent_id"] == flexible.agent_id
    assert _assignment(task, "auditor")["agent_id"] == auditor.agent_id
    assert len({item["agent_id"] for item in task["assignments"]}) == 3

    scout_report = _role_report(task, "scout")
    # Flexible is the top-ranked scout, but is the only scribe candidate, so the
    # solver gives scribe to Flexible and backtracks scout to the backup.
    assert [c["agent_id"] for c in scout_report["candidates"]] == [
        flexible.agent_id,
        scout_backup.agent_id,
    ]
    assert scout_report["candidates"][0]["score"] > scout_report["candidates"][1]["score"]
    assert scout_report["selected_agent_id"] == scout_backup.agent_id
    scribe_report = _role_report(task, "scribe")
    assert [c["agent_id"] for c in scribe_report["candidates"]] == [flexible.agent_id]
    assert scribe_report["selected_agent_id"] == flexible.agent_id
    _verify_chain(client, admin_headers)


def test_trust_threshold_is_inclusive_configurable_per_task_and_explained(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    low = _team(client, admin_headers, owner["id"], "Low", trust=0.49)
    high = _team(client, admin_headers, owner["id"], "High", trust=0.9)

    default_task = _create_task(client, admin_headers)
    assert default_task["min_trust_score"] == 0.5
    assert default_task["status"] == "assigned"
    for role in ("scout", "scribe", "auditor"):
        assert _assignment(default_task, role)["agent_id"] == high[role].agent_id
        reasons = _excluded_reasons(_role_report(default_task, role), low[role].agent_id)
        assert "trust_below_threshold:0.49<0.5" in reasons
    _complete_task(client, admin_headers, default_task["id"])

    # Threshold is inclusive: trust 0.9 passes min_trust_score 0.9.
    boundary_task = _create_task(client, admin_headers, min_trust_score=0.9)
    assert boundary_task["min_trust_score"] == 0.9
    assert boundary_task["status"] == "assigned"
    for role in ("scout", "scribe", "auditor"):
        assert _assignment(boundary_task, role)["agent_id"] == high[role].agent_id
    _complete_task(client, admin_headers, boundary_task["id"])

    strict_task = _create_task(client, admin_headers, min_trust_score=0.95)
    assert strict_task["status"] == "open"
    assert strict_task["assignments"] == []
    assert strict_task["min_trust_score"] == 0.95
    report = strict_task["assignment_report"]
    assert report is not None
    assert report["feasible"] is False
    assert report["unfilled_roles"] == ["scout", "scribe", "auditor"]
    for role in ("scout", "scribe", "auditor"):
        role_report = _role_report(strict_task, role)
        assert role_report["selected_agent_id"] is None
        assert role_report["candidates"] == []
        assert "trust_below_threshold:0.9<0.95" in _excluded_reasons(
            role_report, high[role].agent_id
        )
    audit = _task_audit(client, admin_headers, strict_task["id"])
    assert [item["action"] for item in audit] == ["task.created", "task.assignment_failed"]
    assert audit[1]["data"]["unfilled_roles"] == ["scout", "scribe", "auditor"]
    _verify_chain(client, admin_headers)


def test_permission_suspension_offline_and_capability_filters_are_explained(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    good_scout = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Good Scout",
        capabilities=("research",),
        trust_score=0.8,
    )
    suspended = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Suspended Scout",
        capabilities=("research",),
        trust_score=0.95,
    )
    assert (
        client.patch(
            f"/api/v1/agents/{suspended.agent_id}",
            headers=admin_headers,
            json={"status": "suspended"},
        ).status_code
        == 200
    )
    offline = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Offline Scout",
        capabilities=("research",),
        trust_score=0.95,
        online=False,
    )
    no_write = register_worker(
        client,
        admin_headers,
        owner["id"],
        "No Write Scout",
        capabilities=("research",),
        trust_score=0.95,
        permissions=("discover", "work:read"),
    )
    no_read = register_worker(
        client,
        admin_headers,
        owner["id"],
        "No Read Scout",
        capabilities=("research",),
        trust_score=0.95,
        permissions=("discover", "work:write"),
    )
    wrong_capability = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Coordinator Only",
        capabilities=("coordination",),
        trust_score=0.95,
    )
    scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Good Scribe",
        capabilities=("synthesis",),
        trust_score=0.8,
    )
    auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Good Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )

    task = _create_task(client, admin_headers)
    assert task["status"] == "assigned"
    # The high-trust but ineligible scouts never outrank the eligible one.
    assert _assignment(task, "scout")["agent_id"] == good_scout.agent_id
    assert _assignment(task, "scribe")["agent_id"] == scribe.agent_id
    assert _assignment(task, "auditor")["agent_id"] == auditor.agent_id

    scout_report = _role_report(task, "scout")
    assert [c["agent_id"] for c in scout_report["candidates"]] == [good_scout.agent_id]
    assert "agent_suspended" in _excluded_reasons(scout_report, suspended.agent_id)
    assert "agent_offline" in _excluded_reasons(scout_report, offline.agent_id)
    assert "missing_permission:work:write" in _excluded_reasons(scout_report, no_write.agent_id)
    assert "missing_permission:work:read" in _excluded_reasons(scout_report, no_read.agent_id)
    assert "missing_capability:research" in _excluded_reasons(
        scout_report, wrong_capability.agent_id
    )
    _verify_chain(client, admin_headers)


def test_busy_agent_is_excluded_and_available_again_after_task_completion(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Busy Team", trust=0.8)
    first = _create_task(client, admin_headers, title="First task")
    assert first["status"] == "assigned"

    second = _create_task(client, admin_headers, title="Second task")
    assert second["status"] == "open"
    assert second["assignments"] == []
    report = second["assignment_report"]
    assert report is not None and report["feasible"] is False
    for role in ("scout", "scribe", "auditor"):
        scout_role = _role_report(second, role)
        assert scout_role["candidates"] == []
        assert "agent_busy" in _excluded_reasons(scout_role, team[role].agent_id)

    failed = client.post(f"{TASKS_PATH}/{second['id']}/assign", headers=admin_headers)
    error = assert_error(failed, 409, "assignment_failed")
    assert error["details"]["task_id"] == second["id"]
    assert error["details"]["unfilled_roles"] == ["scout", "scribe", "auditor"]
    assert error["details"]["report"]["feasible"] is False
    # Failure is reported but the task and its explainable report remain persisted.
    open_task = _get_task(client, admin_headers, second["id"])
    assert open_task["status"] == "open"
    assert open_task["assignments"] == []
    assert [item["action"] for item in _task_audit(client, admin_headers, second["id"])] == [
        "task.created",
        "task.assignment_failed",
        "task.assignment_failed",
    ]

    completed = _complete_task(client, admin_headers, first["id"])
    assert completed["status"] == "completed"
    assert completed["completed_at"] is not None

    reassigned = client.post(f"{TASKS_PATH}/{second['id']}/assign", headers=admin_headers)
    assert reassigned.status_code == 200, reassigned.text
    body = reassigned.json()
    assert body["status"] == "assigned"
    for role in ("scout", "scribe", "auditor"):
        assert _assignment(body, role)["agent_id"] == team[role].agent_id
    assert body["assignment_report"]["feasible"] is True
    actions = [item["action"] for item in _task_audit(client, admin_headers, second["id"])]
    assert actions == [
        "task.created",
        "task.assignment_failed",
        "task.assignment_failed",
        "task.assigned",
    ]
    _verify_chain(client, admin_headers)


def test_explicit_assignment_when_auto_assign_is_disabled(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Manual", trust=0.8)
    task = _create_task(client, admin_headers, auto_assign=False)
    assert task["status"] == "open"
    assert task["assignments"] == []
    assert task["assignment_report"] is None
    assert [item["action"] for item in _task_audit(client, admin_headers, task["id"])] == [
        "task.created"
    ]

    assigned = client.post(f"{TASKS_PATH}/{task['id']}/assign", headers=admin_headers)
    assert assigned.status_code == 200, assigned.text
    body = assigned.json()
    assert body["status"] == "assigned"
    assert {item["agent_id"] for item in body["assignments"]} == {
        team["scout"].agent_id,
        team["scribe"].agent_id,
        team["auditor"].agent_id,
    }
    assert body["assignment_report"]["feasible"] is True

    again = client.post(f"{TASKS_PATH}/{task['id']}/assign", headers=admin_headers)
    error = assert_error(again, 409, "task_already_assigned")
    assert error["details"] == {"status": "assigned"}
    _verify_chain(client, admin_headers)


def test_assignment_state_machine_and_task_status_transitions(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    _team(client, admin_headers, owner["id"], "Lifecycle", trust=0.8)
    task = _create_task(client, admin_headers)
    task_id = task["id"]
    scout = _assignment(task, "scout")
    scribe = _assignment(task, "scribe")
    auditor = _assignment(task, "auditor")

    missing_task = _transition(client, admin_headers, "00000000-0000-0000-0000-000000000000", scout["id"], "in_progress")
    assert_error(missing_task, 404, "task_not_found")
    missing_assignment = _transition(client, admin_headers, task_id, "00000000-0000-0000-0000-000000000000", "in_progress")
    assert_error(missing_assignment, 404, "assignment_not_found")

    skipped = _transition(client, admin_headers, task_id, scout["id"], "completed")
    error = assert_error(skipped, 409, "invalid_assignment_transition")
    assert error["details"] == {
        "from": "assigned",
        "to": "completed",
        "allowed": ["in_progress", "failed", "cancelled"],
    }

    started = _transition(client, admin_headers, task_id, scout["id"], "in_progress")
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "in_progress"
    scout_row = next(item for item in body["assignments"] if item["id"] == scout["id"])
    assert scout_row["status"] == "in_progress"
    assert scout_row["started_at"] is not None
    assert scout_row["completed_at"] is None

    same_again = _transition(client, admin_headers, task_id, scout["id"], "in_progress")
    error = assert_error(same_again, 409, "invalid_assignment_transition")
    assert error["details"]["allowed"] == ["completed", "failed", "cancelled"]

    completed = _transition(client, admin_headers, task_id, scout["id"], "completed")
    assert completed.status_code == 200, completed.text
    body = completed.json()
    assert body["status"] == "in_progress"
    scout_row = next(item for item in body["assignments"] if item["id"] == scout["id"])
    assert scout_row["status"] == "completed"
    assert scout_row["completed_at"] is not None
    assert body["completed_at"] is None

    terminal = _transition(client, admin_headers, task_id, scout["id"], "failed")
    error = assert_error(terminal, 409, "invalid_assignment_transition")
    assert error["details"]["allowed"] == []

    for row in (scribe, auditor):
        started = _transition(client, admin_headers, task_id, row["id"], "in_progress")
        assert started.status_code == 200, started.text
    # Two roles are in progress; one is completed.
    assert _get_task(client, admin_headers, task_id)["status"] == "in_progress"

    for row in (scribe, auditor):
        completed = _transition(client, admin_headers, task_id, row["id"], "completed")
        assert completed.status_code == 200, completed.text
    final = completed.json()
    assert final["status"] == "completed"
    assert final["completed_at"] is not None
    assert all(item["status"] == "completed" for item in final["assignments"])
    assert all(item["completed_at"] is not None for item in final["assignments"])

    audit = _task_audit(client, admin_headers, task_id)
    actions = [item["action"] for item in audit]
    assert actions.count("assignment.updated") == 6
    status_changes = [item for item in audit if item["action"] == "task.status_changed"]
    assert [(item["data"]["from"], item["data"]["to"]) for item in status_changes] == [
        ("assigned", "in_progress"),
        ("in_progress", "completed"),
    ]
    assignment_events = [item for item in audit if item["action"] == "assignment.updated"]
    assert [(item["data"]["from"], item["data"]["to"]) for item in assignment_events[:2]] == [
        ("assigned", "in_progress"),
        ("in_progress", "completed"),
    ]

    cancel_completed = client.post(
        f"{TASKS_PATH}/{task_id}/cancel", headers=admin_headers, json={}
    )
    assert_error(cancel_completed, 409, "task_completed")
    _verify_chain(client, admin_headers)


def test_failed_assignment_frees_role_and_reassignment_keeps_agents_distinct(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    primary = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Primary Scout",
        capabilities=("research", "synthesis"),
        trust_score=0.95,
    )
    primary_scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Primary Scribe",
        capabilities=("synthesis",),
        trust_score=0.85,
    )
    backup_scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Backup Scribe",
        capabilities=("synthesis",),
        trust_score=0.7,
    )
    auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Primary Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )

    task = _create_task(client, admin_headers)
    task_id = task["id"]
    scout_row = _assignment(task, "scout")
    scribe_row = _assignment(task, "scribe")
    auditor_row = _assignment(task, "auditor")
    assert scout_row["agent_id"] == primary.agent_id
    assert scribe_row["agent_id"] == primary_scribe.agent_id
    assert auditor_row["agent_id"] == auditor.agent_id

    # Complete scout so the best synthesis-capable agent has already served.
    assert _transition(client, admin_headers, task_id, scout_row["id"], "in_progress").status_code == 200
    assert _transition(client, admin_headers, task_id, scout_row["id"], "completed").status_code == 200
    # Scribe starts then fails; the role is freed and the task returns to open.
    assert _transition(client, admin_headers, task_id, scribe_row["id"], "in_progress").status_code == 200
    failed = _transition(
        client, admin_headers, task_id, scribe_row["id"], "failed", reason="stalled"
    )
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert body["status"] == "open"
    failed_row = next(item for item in body["assignments"] if item["id"] == scribe_row["id"])
    assert failed_row["status"] == "failed"
    assert failed_row["status_reason"] == "stalled"
    assert failed_row["started_at"] is not None
    assert failed_row["completed_at"] is None

    # The failed agent is suspended so the retry goes to the backup scribe.
    assert (
        client.patch(
            f"/api/v1/agents/{primary_scribe.agent_id}",
            headers=admin_headers,
            json={"status": "suspended"},
        ).status_code
        == 200
    )

    retried = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    assert retried.status_code == 200, retried.text
    body = retried.json()
    # Scout completed, auditor still assigned, scribe newly assigned => in_progress.
    assert body["status"] == "in_progress"
    assert len(body["assignments"]) == 4
    active_scribe = _assignment(body, "scribe", ("assigned",))
    assert active_scribe["agent_id"] == backup_scribe.agent_id
    assert _assignment(body, "scribe", ("failed",))["agent_id"] == primary_scribe.agent_id
    assert _assignment(body, "scout", ("completed",))["agent_id"] == primary.agent_id
    assert _assignment(body, "auditor", ("assigned",))["agent_id"] == auditor.agent_id
    assert len(
        {
            item["agent_id"]
            for item in body["assignments"]
            if item["status"] in ("assigned", "in_progress", "completed")
        }
    ) == 3

    report = body["assignment_report"]
    assert report is not None
    assert report["feasible"] is True
    assert [role["role"] for role in report["roles"]] == ["scribe"]
    role_report = report["roles"][0]
    assert role_report["selected_agent_id"] == backup_scribe.agent_id
    # The high-trust scout is blocked from taking a second role on the same task.
    assert "agent_already_assigned_to_task" in _excluded_reasons(
        role_report, primary.agent_id
    )
    assert "agent_suspended" in _excluded_reasons(role_report, primary_scribe.agent_id)
    assert "agent_failed_on_task" in _excluded_reasons(role_report, primary_scribe.agent_id)
    assert [c["agent_id"] for c in role_report["candidates"]] == [backup_scribe.agent_id]

    final = _complete_task(client, admin_headers, task_id)
    assert final["status"] == "completed"
    _verify_chain(client, admin_headers)


def test_failed_agent_is_excluded_from_same_task_but_eligible_for_other_tasks(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    """Regression: a failed agent is never reused on that task, yet stays free elsewhere."""
    primary_scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Primary Scribe",
        capabilities=("synthesis",),
        trust_score=0.95,
    )
    backup_scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Backup Scribe",
        capabilities=("synthesis",),
        trust_score=0.7,
    )
    scout = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Scout",
        capabilities=("research",),
        trust_score=0.8,
    )
    auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )
    caller = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Caller",
        capabilities=("coordination",),
        trust_score=0.8,
        permissions=("discover", "work:read"),
    )

    task = _create_task(client, admin_headers)
    task_id = task["id"]
    scribe_row = _assignment(task, "scribe")
    assert scribe_row["agent_id"] == primary_scribe.agent_id

    # Fail the scribe via the operator path WITHOUT suspending it. It stays the
    # highest-trust synthesis candidate and is no longer busy.
    assert _transition(client, admin_headers, task_id, scribe_row["id"], "in_progress").status_code == 200
    failed = _transition(client, admin_headers, task_id, scribe_row["id"], "failed", reason="stalled")
    assert failed.status_code == 200, failed.text

    retried = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    assert retried.status_code == 200, retried.text
    body = retried.json()
    new_scribe = _assignment(body, "scribe", ("assigned",))
    assert new_scribe["agent_id"] == backup_scribe.agent_id
    assert _assignment(body, "scribe", ("failed",))["agent_id"] == primary_scribe.agent_id

    role_report = body["assignment_report"]["roles"][0]
    assert role_report["role"] == "scribe"
    assert [c["agent_id"] for c in role_report["candidates"]] == [backup_scribe.agent_id]
    failed_reasons = _excluded_reasons(role_report, primary_scribe.agent_id)
    assert "agent_failed_on_task" in failed_reasons
    assert "agent_already_assigned_to_task" not in failed_reasons
    assert "agent_busy" not in failed_reasons

    # The failed agent is free again: discovery lists it for synthesis, not as busy.
    discover_path = "/api/v1/agent/discover"
    query = "capability=synthesis"
    discovered = client.get(
        f"{discover_path}?{query}",
        headers=signed_headers(caller, "GET", discover_path, query=query),
    )
    assert discovered.status_code == 200, discovered.text
    discover_body = discovered.json()
    assert [c["agent_id"] for c in discover_body["candidates"]] == [primary_scribe.agent_id]
    assert "availability:free" in discover_body["candidates"][0]["reasons"]
    busy_candidates = {item["agent_id"]: item for item in discover_body["excluded"]}
    assert "agent_busy" in busy_candidates[backup_scribe.agent_id]["exclusion_reasons"]

    # An unrelated task can assign the failed agent again.
    unrelated_scout = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Unrelated Scout",
        capabilities=("research",),
        trust_score=0.8,
    )
    unrelated_auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Unrelated Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )
    unrelated = _create_task(client, admin_headers, title="Unrelated task")
    assert unrelated["status"] == "assigned"
    assert _assignment(unrelated, "scout")["agent_id"] == unrelated_scout.agent_id
    assert _assignment(unrelated, "scribe")["agent_id"] == primary_scribe.agent_id
    assert _assignment(unrelated, "auditor")["agent_id"] == unrelated_auditor.agent_id
    assert _assignment(unrelated, "scribe")["is_understudy"] is False
    # Busy on the unrelated task now, but the first task still holds scout+auditor.
    assert _assignment(body, "scout")["agent_id"] == scout.agent_id
    assert _assignment(body, "auditor")["agent_id"] == auditor.agent_id
    _verify_chain(client, admin_headers)


def test_task_dependencies_block_until_completed_then_unblock_and_auto_assign(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Chain", trust=0.8)
    task_a = _create_task(client, admin_headers, title="Task A")
    assert task_a["status"] == "assigned"

    task_b = _create_task(client, admin_headers, title="Task B", depends_on=[task_a["id"]])
    assert task_b["status"] == "blocked"
    assert task_b["depends_on"] == [task_a["id"]]
    assert task_b["blocked_by"] == [task_a["id"]]
    assert task_b["assignments"] == []
    assert task_b["assignment_report"] is None
    assert [item["action"] for item in _task_audit(client, admin_headers, task_b["id"])] == [
        "task.created"
    ]
    assert [item["id"] for item in client.get(TASKS_PATH, headers=admin_headers, params={"status": "blocked"}).json()] == [task_b["id"]]

    task_c = _create_task(client, admin_headers, title="Task C", depends_on=[task_b["id"]])
    assert task_c["status"] == "blocked"
    assert task_c["blocked_by"] == [task_b["id"]]

    blocked_assign = client.post(f"{TASKS_PATH}/{task_b['id']}/assign", headers=admin_headers)
    error = assert_error(blocked_assign, 409, "task_blocked")
    assert error["details"] == {"blocked_by": [task_a["id"]]}

    # Completing A frees its agents and unblocks B, which auto-assigns them.
    completed_a = _complete_task(client, admin_headers, task_a["id"])
    assert completed_a["status"] == "completed"
    unblocked_b = _get_task(client, admin_headers, task_b["id"])
    assert unblocked_b["status"] == "assigned"
    assert unblocked_b["blocked_by"] == []
    assert {item["agent_id"] for item in unblocked_b["assignments"]} == {
        team["scout"].agent_id,
        team["scribe"].agent_id,
        team["auditor"].agent_id,
    }
    assert [item["action"] for item in _task_audit(client, admin_headers, task_b["id"])] == [
        "task.created",
        "task.unblocked",
        "task.assigned",
    ]

    still_blocked_c = _get_task(client, admin_headers, task_c["id"])
    assert still_blocked_c["status"] == "blocked"
    assert still_blocked_c["blocked_by"] == [task_b["id"]]

    completed_b = _complete_task(client, admin_headers, task_b["id"])
    assert completed_b["status"] == "completed"
    unblocked_c = _get_task(client, admin_headers, task_c["id"])
    assert unblocked_c["status"] == "assigned"
    assert unblocked_c["blocked_by"] == []
    assert unblocked_c["assignment_report"]["feasible"] is True
    assert [item["action"] for item in _task_audit(client, admin_headers, task_c["id"])] == [
        "task.created",
        "task.unblocked",
        "task.assigned",
    ]
    assert client.get(TASKS_PATH, headers=admin_headers, params={"status": "blocked"}).json() == []
    _verify_chain(client, admin_headers)


def test_dependency_validation_and_task_cancellation(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    unknown_id = "00000000-0000-0000-0000-000000000000"
    missing = client.post(
        TASKS_PATH,
        headers=admin_headers,
        json={"title": "Bad dependency", "depends_on": [unknown_id]},
    )
    error = assert_error(missing, 404, "dependency_not_found")
    assert error["details"] == {"missing_task_ids": [unknown_id]}

    for bad_depends_on in (
        ["not-a-uuid"],
        [unknown_id, unknown_id],
        "not-a-list",
    ):
        invalid = client.post(
            TASKS_PATH,
            headers=admin_headers,
            json={"title": "Invalid dependencies", "depends_on": bad_depends_on},
        )
        assert_error(invalid, 422, "validation_error")

    for bad_payload in (
        {"title": "   "},
        {"description": "Missing title"},
        {"title": "Bad template", "template": "other"},
        {"title": "Bad trust", "min_trust_score": 1.2},
        {"title": "Bool trust", "min_trust_score": True},
        {"title": "Extra", "unexpected": 1},
    ):
        invalid = client.post(TASKS_PATH, headers=admin_headers, json=bad_payload)
        assert_error(invalid, 422, "validation_error")

    _team(client, admin_headers, owner["id"], "Cancel", trust=0.8)
    assigned = _create_task(client, admin_headers, title="Cancel me")
    cancelled = client.post(
        f"{TASKS_PATH}/{assigned['id']}/cancel",
        headers=admin_headers,
        json={"reason": "  no longer needed  "},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert all(item["status"] == "cancelled" for item in body["assignments"])
    assert all(item["status_reason"] == "no longer needed" for item in body["assignments"])
    audit = _task_audit(client, admin_headers, assigned["id"])
    assert audit[-1]["action"] == "task.cancelled"
    assert audit[-1]["data"]["from"] == "assigned"
    assert audit[-1]["data"]["reason"] == "no longer needed"
    assert len(audit[-1]["data"]["cancelled_assignment_ids"]) == 3

    assert_error(
        client.post(f"{TASKS_PATH}/{assigned['id']}/cancel", headers=admin_headers, json={}),
        409,
        "task_cancelled",
    )
    assert_error(
        client.post(f"{TASKS_PATH}/{assigned['id']}/assign", headers=admin_headers),
        409,
        "task_cancelled",
    )
    first_assignment = body["assignments"][0]["id"]
    assert_error(
        _transition(client, admin_headers, assigned["id"], first_assignment, "in_progress"),
        409,
        "task_cancelled",
    )
    assert_error(
        client.post(f"{TASKS_PATH}/{unknown_id}/cancel", headers=admin_headers, json={}),
        404,
        "task_not_found",
    )

    dependent = client.post(
        TASKS_PATH,
        headers=admin_headers,
        json={"title": "Depends on cancelled", "depends_on": [assigned["id"]]},
    )
    error = assert_error(dependent, 409, "dependency_cancelled")
    assert error["details"] == {"cancelled_task_ids": [assigned["id"]]}

    open_task = _create_task(client, admin_headers, title="Cancel open", auto_assign=False)
    assert open_task["status"] == "open"
    cancelled_open = client.post(
        f"{TASKS_PATH}/{open_task['id']}/cancel", headers=admin_headers
    )
    assert cancelled_open.status_code == 200, cancelled_open.text
    assert cancelled_open.json()["status"] == "cancelled"
    _verify_chain(client, admin_headers)


def test_task_and_agent_task_retrieval_permissions_and_nonce_reuse(
    client: TestClient, admin_headers: dict[str, str], agent: RegisteredAgent, owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Signed", trust=0.8)
    task = _create_task(client, admin_headers, title="Signed task", description="Readable by assignees")
    observer = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Observer",
        capabilities=("coordination",),
        trust_score=0.8,
    )

    assert_error(client.get(TASKS_PATH), 401, "admin_auth_required")
    assert_error(client.post(TASKS_PATH, json={"title": "No auth"}), 401, "admin_auth_required")
    assert_error(client.get(f"{TASKS_PATH}/00000000-0000-0000-0000-000000000000", headers=admin_headers), 404, "task_not_found")
    signed_admin_forbidden = signed_headers(team["scout"], "GET", TASKS_PATH)
    assert_error(client.get(TASKS_PATH, headers=signed_admin_forbidden), 401, "admin_auth_required")

    scout_headers = signed_headers(team["scout"], "GET", AGENT_TASKS_PATH)
    response = client.get(AGENT_TASKS_PATH, headers=scout_headers)
    assert response.status_code == 200, response.text
    items = response.json()
    assert len(items) == 1
    item = items[0]
    assert item["task_id"] == task["id"]
    assert item["title"] == "Signed task"
    assert item["description"] == "Readable by assignees"
    assert item["task_status"] == "assigned"
    assert item["role"] == "scout"
    assert item["required_capability"] == "research"
    assert item["assignment_status"] == "assigned"
    assert item["depends_on"] == []
    assert item["blocked_by"] == []
    assert item["match_score"] > 0
    assert [factor["name"] for factor in item["match_factors"]] == ["trust", "presence_freshness"]

    # Reusing the exact signed headers spends the nonce once.
    replay = client.get(AGENT_TASKS_PATH, headers=scout_headers)
    assert_error(replay, 401, "nonce_replayed")

    other_agent_headers = signed_headers(observer, "GET", AGENT_TASKS_PATH)
    other = client.get(AGENT_TASKS_PATH, headers=other_agent_headers)
    assert other.status_code == 200
    assert other.json() == []

    # The default fixture agent lacks work:write but has work:read; remove work:read
    # and confirm the scope denial still spends the nonce.
    assert (
        client.patch(
            f"/api/v1/agents/{agent.agent_id}",
            headers=admin_headers,
            json={"permissions": ["discover"]},
        ).status_code
        == 200
    )
    denied_headers = signed_headers(agent, "GET", AGENT_TASKS_PATH)
    denied = client.get(AGENT_TASKS_PATH, headers=denied_headers)
    error = assert_error(denied, 403, "missing_permission")
    assert error["details"] == {"required_permission": "work:read"}
    assert_error(client.get(AGENT_TASKS_PATH, headers=denied_headers), 401, "nonce_replayed")

    denied_events = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "auth.permission_denied"}
    ).json()["items"]
    assert len(denied_events) == 1
    assert denied_events[0]["actor_id"] == agent.agent_id
    assert denied_events[0]["data"]["permission"] == "work:read"
    _verify_chain(client, admin_headers)


def test_concurrent_task_creation_never_double_assigns_an_agent(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    team = _team(client, admin_headers, owner["id"], "Concurrent", trust=0.8)
    assert len(team) == 3
    baseline_audit = len(client.get("/api/v1/audit", headers=admin_headers).json()["items"])

    def create(index: int):
        return client.post(
            TASKS_PATH,
            headers=admin_headers,
            json={"title": f"Concurrent task {index}"},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(create, range(4)))

    assert all(response.status_code == 201 for response in responses), [
        response.text for response in responses if response.status_code != 201
    ]
    bodies = [response.json() for response in responses]
    statuses = sorted(body["status"] for body in bodies)
    assert statuses == ["assigned", "open", "open", "open"]
    assigned_task = next(body for body in bodies if body["status"] == "assigned")
    assert len({item["agent_id"] for item in assigned_task["assignments"]}) == 3

    session_factory = client.app.state.session_factory
    with session_factory() as session:
        active_rows = (
            session.execute(
                select(TaskAssignment).where(
                    TaskAssignment.status.in_(("assigned", "in_progress"))
                )
            )
            .scalars()
            .all()
        )
    assert len(active_rows) == 3
    assert len({row.agent_id for row in active_rows}) == 3
    verified = _verify_chain(client, admin_headers)
    # 4 task.created + 1 task.assigned + 3 task.assignment_failed
    assert verified["checked"] == baseline_audit + 4 + 1 + 3


def test_configured_trust_threshold_is_the_default_for_tasks_and_discovery(tmp_path) -> None:
    token = "threshold-admin-token-0123456789abcdef"
    headers = {"Authorization": f"Bearer {token}"}
    settings = Settings(
        admin_token=token,
        database_url=f"sqlite:///{(tmp_path / 'threshold.db').as_posix()}",
        trust_threshold=0.85,
    )
    with TestClient(create_app(settings)) as custom_client:
        owner = create_owner(custom_client, headers, "Threshold Owner")
        caller = register_worker(
            custom_client,
            headers,
            owner["id"],
            "Caller",
            capabilities=("coordination",),
            trust_score=0.9,
            permissions=("discover", "work:read"),
        )
        team = _team(
            custom_client, headers, owner["id"], "Threshold", trust=0.85
        )
        below = register_worker(
            custom_client,
            headers,
            owner["id"],
            "Below Threshold",
            capabilities=("research",),
            trust_score=0.84,
        )

        discover_path = "/api/v1/agent/discover"
        query = "capability=research"
        discovered = custom_client.get(
            f"{discover_path}?{query}",
            headers=signed_headers(caller, "GET", discover_path, query=query),
        )
        assert discovered.status_code == 200, discovered.text
        body = discovered.json()
        assert body["min_trust_score"] == 0.85
        # 0.85 is inclusive; 0.84 is excluded at the default from settings.
        assert [item["agent_id"] for item in body["candidates"]] == [
            team["scout"].agent_id
        ]
        assert "trust_below_threshold:0.84<0.85" in _excluded_reasons(
            body, below.agent_id
        )

        task = _create_task(custom_client, headers, title="Threshold from settings")
        assert task["min_trust_score"] == 0.85
        assert task["status"] == "assigned"
        for role in ("scout", "scribe", "auditor"):
            assert _assignment(task, role)["agent_id"] == team[role].agent_id
        _verify_chain(custom_client, headers)
