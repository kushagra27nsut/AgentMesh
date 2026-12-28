"""M3 tests: outcome-derived trust, bounded review influence and anti-collusion weighting."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    create_owner,
    post_review,
    register_worker,
    signed_headers,
    submit_work,
)
from sqlalchemy import select

from app.clock import now_iso
from app.db import init_db, make_engine, make_session_factory
from app.models import (
    Agent,
    Artifact,
    AuditLog,
    Owner,
    Review,
    Task,
    TaskAssignment,
)
from app.reputation import (
    BOOTSTRAP_ALPHA,
    REVIEW_INFLUENCE,
    REVIEW_SATURATION_WEIGHT,
    apply_trust_update,
    clamp_trust,
    compute_trust,
    rating_to_score,
)
from app.validators import canonical_content_json, content_sha256

TASKS_PATH = "/api/v1/tasks"
REVIEW_PERMISSIONS = ("discover", "work:read", "work:write", "review:write")
DEFAULT_PERMISSIONS = ("discover", "work:read", "work:write")


# ---------------------------------------------------------------------------
# Local helpers
# ---------------------------------------------------------------------------


def _create_task(client: TestClient, admin_headers: dict[str, str], **payload) -> dict:
    body: dict = {"title": "Reputation brief", "description": "Trust and review fixture."}
    body.update(payload)
    response = client.post(TASKS_PATH, headers=admin_headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _get_task(client: TestClient, admin_headers: dict[str, str], task_id: str) -> dict:
    response = client.get(f"{TASKS_PATH}/{task_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _row(task: dict, role: str, statuses: tuple[str, ...] = ("assigned",)) -> dict:
    matches = [
        item for item in task["assignments"] if item["role"] == role and item["status"] in statuses
    ]
    assert len(matches) == 1, task["assignments"]
    return matches[0]


def _profile(client: TestClient, admin_headers: dict[str, str], agent_id: str) -> dict:
    response = client.get(f"/api/v1/agents/{agent_id}", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()


def _protected_review_state(
    client: TestClient,
    admin_headers: dict[str, str],
    task_id: str,
    agent_ids: tuple[str, ...],
) -> dict[str, Any]:
    """Task, artifacts, reviews and agent business state without presence timestamps."""
    task_response = client.get(f"{TASKS_PATH}/{task_id}", headers=admin_headers)
    assert task_response.status_code == 200, task_response.text
    artifacts_response = client.get(
        f"{TASKS_PATH}/{task_id}/artifacts", headers=admin_headers
    )
    assert artifacts_response.status_code == 200, artifacts_response.text
    reviews_response = client.get(
        f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers
    )
    assert reviews_response.status_code == 200, reviews_response.text
    agents = {}
    for agent_id in agent_ids:
        profile = _profile(client, admin_headers, agent_id)
        agents[agent_id] = {
            key: value
            for key, value in profile.items()
            if key not in {"online", "last_seen_at"}
        }
    return {
        "task": task_response.json(),
        "artifacts": artifacts_response.json(),
        "reviews": reviews_response.json(),
        "agents": agents,
    }


def _task_audit(client: TestClient, admin_headers: dict[str, str], task_id: str) -> list[dict]:
    response = client.get("/api/v1/audit", headers=admin_headers, params={"task_id": task_id})
    assert response.status_code == 200
    return response.json()["items"]


def _verify_chain(client: TestClient, admin_headers: dict[str, str]) -> None:
    body = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert body["valid"] is True, body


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


def _submit(client: TestClient, agent: RegisteredAgent, assignment_id: str, content: dict) -> dict:
    response = submit_work(client, agent, assignment_id, content)
    assert response.status_code == 200, response.text
    return response.json()


def _run_workflow(
    client: TestClient,
    task: dict,
    scout: RegisteredAgent,
    scribe: RegisteredAgent,
    auditor: RegisteredAgent,
    *,
    suffix: str = "one",
) -> dict:
    """Run Scout -> Scribe -> Auditor -> awaiting_acceptance; returns artifact ids."""
    scout_row = _row(task, "scout")
    scribe_row = _row(task, "scribe")
    auditor_row = _row(task, "auditor")
    research = _research(suffix)
    research_body = _submit(client, scout, scout_row["id"], research)
    assert research_body["accepted"] is True
    synthesis_body = _submit(
        client, scribe, scribe_row["id"], _synthesis(research, suffix=suffix)
    )
    assert synthesis_body["accepted"] is True
    synthesis_artifact = synthesis_body["artifact"]
    verification_body = _submit(
        client, auditor, auditor_row["id"], _verification(research, synthesis_artifact)
    )
    assert verification_body["accepted"] is True
    assert verification_body["task_status"] == "awaiting_acceptance"
    return {
        "research": research_body["artifact"],
        "synthesis": synthesis_artifact,
        "verification": verification_body["artifact"],
    }


def _complete_manually(client: TestClient, admin_headers: dict[str, str], task_id: str) -> dict:
    """M2-style operator PATCH completion without any submitted artifact."""
    task = _get_task(client, admin_headers, task_id)
    for row in task["assignments"]:
        if row["status"] == "assigned":
            response = client.patch(
                f"{TASKS_PATH}/{task_id}/assignments/{row['id']}",
                headers=admin_headers,
                json={"status": "in_progress"},
            )
            assert response.status_code == 200, response.text
        response = client.patch(
            f"{TASKS_PATH}/{task_id}/assignments/{row['id']}",
            headers=admin_headers,
            json={"status": "completed"},
        )
        assert response.status_code == 200, response.text
    return _get_task(client, admin_headers, task_id)


# ---------------------------------------------------------------------------
# Trust from verified outcomes and the operator bootstrap anchor
# ---------------------------------------------------------------------------


def test_trust_is_outcome_derived_and_operator_updates_move_the_bootstrap_prior(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    scout = register_worker(
        client, admin_headers, owner["id"], "Outcome Scout", capabilities=("research",),
        trust_score=0.8,
    )
    scribe = register_worker(
        client, admin_headers, owner["id"], "Outcome Scribe", capabilities=("synthesis",),
        trust_score=0.8,
    )
    auditor = register_worker(
        client, admin_headers, owner["id"], "Outcome Auditor", capabilities=("verification",),
        trust_score=0.8,
    )
    initial = _profile(client, admin_headers, scout.agent_id)
    assert initial["trust_score"] == 0.8
    assert initial["bootstrap_trust_score"] == 0.8
    assert initial["reputation"] == {
        "bootstrap_trust_score": 0.8,
        "successes": 0,
        "failures": 0,
        "outcome_score": 0.8,
        "review_count": 0,
        "review_weight": 0.0,
        "review_score": None,
        "review_confidence": 0.0,
        "review_adjustment": 0.0,
    }

    # 1. M2-style manual completion (operator PATCH, no artifacts) is neutral:
    #    it never changes trust because no work was verified.
    manual = _create_task(client, admin_headers, title="Manual completion")
    assert manual["status"] == "assigned"
    completed = _complete_manually(client, admin_headers, manual["id"])
    assert completed["status"] == "completed"
    for member in (scout, scribe, auditor):
        profile = _profile(client, admin_headers, member.agent_id)
        assert profile["trust_score"] == 0.8
        assert profile["reputation"]["successes"] == 0
        assert profile["reputation"]["failures"] == 0
        assert profile["reputation"]["outcome_score"] == 0.8
    assert not any(
        entry["action"] == "trust.updated"
        for entry in _task_audit(client, admin_headers, manual["id"])
    )

    # 2. Verified accepted work raises trust: (1 + 2*0.8) / (1 + 0 + 2) = 0.866667.
    first = _create_task(client, admin_headers, title="Outcome task one")
    assert first["status"] == "assigned"
    research = _research("outcome")
    scout_body = _submit(client, scout, _row(first, "scout")["id"], research)
    assert scout_body["accepted"] is True
    scout_profile = _profile(client, admin_headers, scout.agent_id)
    assert scout_profile["trust_score"] == 0.866667
    assert scout_profile["bootstrap_trust_score"] == 0.8
    assert scout_profile["reputation"] == {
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

    # 3. A validator-rejected submission is a verified failure: (0 + 2*0.8) / 3 = 0.533333.
    rejected_body = _submit(
        client, scribe, _row(first, "scribe")["id"], _synthesis(research, suffix="outcome", findings_used=[])
    )
    assert rejected_body["accepted"] is False
    assert rejected_body["task_status"] == "open"  # no backup scribe to rematch
    scribe_profile = _profile(client, admin_headers, scribe.agent_id)
    assert scribe_profile["trust_score"] == 0.533333
    assert scribe_profile["reputation"]["successes"] == 0
    assert scribe_profile["reputation"]["failures"] == 1
    # (0 + 2*0.8)/3 = 0.533333: the bootstrap prior is the only positive signal.
    assert scribe_profile["reputation"]["outcome_score"] == 0.533333
    # Unchanged: the failed scribe is excluded only from this task; research/verification
    # agents remain busy on it, so a fresh auditor is needed for the second task.
    assert _profile(client, admin_headers, auditor.agent_id)["trust_score"] == 0.8

    # The original auditor is still actively assigned to the first task. Register
    # a second auditor so the next task can be assigned atomically.
    fresh_auditor = register_worker(
        client, admin_headers, owner["id"], "Outcome Auditor Two",
        capabilities=("verification",), trust_score=0.8,
    )
    second = _create_task(client, admin_headers, title="Outcome task two")
    assert second["status"] == "assigned"
    # The free scout (0.866667) and the failed-but-free scribe are picked: a failure
    # excludes the scribe from that task only, never from unrelated work.
    assert _row(second, "scout")["agent_id"] == scout.agent_id
    assert _row(second, "scribe")["agent_id"] == scribe.agent_id
    assert _row(second, "auditor")["agent_id"] == fresh_auditor.agent_id

    research_two = _research("outcome-two")
    assert _submit(client, scout, _row(second, "scout")["id"], research_two)["accepted"] is True
    synthesis_two = _submit(
        client, scribe, _row(second, "scribe")["id"], _synthesis(research_two, suffix="outcome-two")
    )
    assert synthesis_two["accepted"] is True
    # One success and one failure: (1 + 2*0.8) / (1 + 1 + 2) = 2.6 / 4 = 0.65.
    scribe_profile = _profile(client, admin_headers, scribe.agent_id)
    assert scribe_profile["trust_score"] == 0.65
    assert scribe_profile["reputation"]["successes"] == 1
    assert scribe_profile["reputation"]["failures"] == 1
    assert scribe_profile["reputation"]["outcome_score"] == 0.65

    # 4. Operator trust_score updates now set the bootstrap prior and re-derive trust.
    patched = client.patch(
        f"/api/v1/agents/{scribe.agent_id}",
        headers=admin_headers,
        json={"trust_score": 0.5},
    )
    assert patched.status_code == 200, patched.text
    patched_body = patched.json()
    assert patched_body["bootstrap_trust_score"] == 0.5
    # (1 + 2*0.5) / 4 = 0.5
    assert patched_body["trust_score"] == 0.5
    assert patched_body["reputation"]["outcome_score"] == 0.5
    assert patched_body["reputation"]["bootstrap_trust_score"] == 0.5
    assert patched_body["reputation"]["successes"] == 1
    assert patched_body["reputation"]["failures"] == 1
    update_events = client.get(
        "/api/v1/audit",
        headers=admin_headers,
        params={"action": "agent.updated", "limit": 10},
    ).json()["items"]
    scribe_updates = [
        entry
        for entry in update_events
        if entry["entity_id"] == scribe.agent_id and "changes" in entry["data"]
    ]
    latest = scribe_updates[-1]
    assert latest["data"]["changes"] == {
        "bootstrap_trust_score": {"from": 0.8, "to": 0.5},
        "trust_score": {"from": 0.65, "to": 0.5},
    }

    patched_two = client.patch(
        f"/api/v1/agents/{scribe.agent_id}",
        headers=admin_headers,
        json={"trust_score": 0.9},
    )
    assert patched_two.status_code == 200, patched_two.text
    body_two = patched_two.json()
    assert body_two["bootstrap_trust_score"] == 0.9
    # (1 + 2*0.9) / 4 = 0.7
    assert body_two["trust_score"] == 0.7
    assert body_two["reputation"]["outcome_score"] == 0.7

    # Re-sending the same bootstrap value is a no-op and is not audited.
    audit_count_before = len(client.get("/api/v1/audit", headers=admin_headers).json()["items"])
    same = client.patch(
        f"/api/v1/agents/{scribe.agent_id}",
        headers=admin_headers,
        json={"trust_score": 0.9},
    )
    assert same.status_code == 200, same.text
    assert same.json()["trust_score"] == 0.7
    audit_count_after = len(client.get("/api/v1/audit", headers=admin_headers).json()["items"])
    assert audit_count_after == audit_count_before

    # 5. Cancelling a live task keeps completed verified outcomes intact.
    cancelled = client.post(
        f"{TASKS_PATH}/{second['id']}/cancel", headers=admin_headers, json={}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    after_cancel = _profile(client, admin_headers, scribe.agent_id)
    assert after_cancel["trust_score"] == 0.7
    assert after_cancel["reputation"]["successes"] == 1
    assert after_cancel["reputation"]["failures"] == 1

    # Registration with an explicit trust score is still honoured as the bootstrap.
    registered = register_worker(
        client, admin_headers, owner["id"], "Custom Bootstrap", capabilities=("research",),
        trust_score=0.37,
    )
    assert registered.public["trust_score"] == 0.37
    assert registered.public["bootstrap_trust_score"] == 0.37
    assert registered.public["reputation"]["outcome_score"] == 0.37
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Review eligibility, validation, listing and permissions
# ---------------------------------------------------------------------------


def test_task_linked_review_eligibility_validation_listing_and_permissions(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    owner_b = create_owner(client, admin_headers, "Owner Two")
    owner_c = create_owner(client, admin_headers, "Owner Three")
    owner_d = create_owner(client, admin_headers, "Owner Four")

    scout = register_worker(
        client, admin_headers, owner["id"], "Review Scout", capabilities=("research",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    scribe = register_worker(
        client, admin_headers, owner_b["id"], "Review Scribe", capabilities=("synthesis",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    auditor = register_worker(
        client, admin_headers, owner_c["id"], "Review Auditor", capabilities=("verification",),
        trust_score=0.8, permissions=DEFAULT_PERMISSIONS,  # deliberately no review:write
    )
    outsider = register_worker(
        client, admin_headers, owner_d["id"], "Review Outsider", capabilities=("coordination",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )

    task = _create_task(client, admin_headers, title="Reviewable brief")
    task_id = task["id"]
    review_path = f"/api/v1/agent/tasks/{task_id}/reviews"

    # Reviews are rejected before the task is completed.
    early = post_review(
        client, scout, task_id, {"reviewee_agent_id": scribe.agent_id, "rating": 5}
    )
    error = assert_error(early, 409, "task_not_completed")
    assert error["details"] == {"status": "assigned"}

    research = _research("review")
    _submit(client, scout, _row(task, "scout")["id"], research)
    synthesis = _submit(client, scribe, _row(task, "scribe")["id"], _synthesis(research, suffix="review"))
    assert synthesis["task_status"] == "in_progress"
    in_progress_review = post_review(
        client, scout, task_id, {"reviewee_agent_id": scribe.agent_id, "rating": 5}
    )
    error = assert_error(in_progress_review, 409, "task_not_completed")
    assert error["details"] == {"status": "in_progress"}

    verification = _submit(
        client, auditor, _row(task, "auditor")["id"], _verification(research, synthesis["artifact"])
    )
    assert verification["task_status"] == "awaiting_acceptance"
    awaiting_review = post_review(
        client, scout, task_id, {"reviewee_agent_id": scribe.agent_id, "rating": 5}
    )
    error = assert_error(awaiting_review, 409, "task_not_completed")
    assert error["details"] == {"status": "awaiting_acceptance"}

    accepted = client.post(f"{TASKS_PATH}/{task_id}/accept", headers=admin_headers, json={})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"

    # --- Payload validation -----------------------------------------------------
    bad_payloads = [
        {},
        {"reviewee_agent_id": scribe.agent_id},
        {"rating": 5},
        {"reviewee_agent_id": "not-a-uuid", "rating": 5},
        {"reviewee_agent_id": scribe.agent_id, "rating": 0},
        {"reviewee_agent_id": scribe.agent_id, "rating": 6},
        {"reviewee_agent_id": scribe.agent_id, "rating": -1},
        {"reviewee_agent_id": scribe.agent_id, "rating": "5"},
        {"reviewee_agent_id": scribe.agent_id, "rating": 4.5},
        {"reviewee_agent_id": scribe.agent_id, "rating": 4.0},
        {"reviewee_agent_id": scribe.agent_id, "rating": True},
        {"reviewee_agent_id": scribe.agent_id, "rating": 5, "comment": "x" * 1001},
        {"reviewee_agent_id": scribe.agent_id, "rating": 5, "extra": "nope"},
    ]
    for payload in bad_payloads:
        response = post_review(client, scout, task_id, payload)
        assert_error(response, 422, "validation_error")
    # None of the invalid attempts created a review or moved trust.
    assert client.get(f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers).json() == []
    assert _profile(client, admin_headers, scribe.agent_id)["trust_score"] == 0.866667

    # --- Eligibility ------------------------------------------------------------
    self_review = post_review(
        client, scout, task_id, {"reviewee_agent_id": scout.agent_id, "rating": 5}
    )
    error = assert_error(self_review, 403, "review_not_eligible")
    assert error["details"] == {"reason": "self_review"}

    outsider_reviewer = post_review(
        client, outsider, task_id, {"reviewee_agent_id": scout.agent_id, "rating": 5}
    )
    error = assert_error(outsider_reviewer, 403, "review_not_eligible")
    assert error["details"] == {"reason": "reviewer_not_completed_participant"}

    outsider_reviewee = post_review(
        client, scout, task_id, {"reviewee_agent_id": outsider.agent_id, "rating": 5}
    )
    error = assert_error(outsider_reviewee, 403, "review_not_eligible")
    assert error["details"] == {"reason": "reviewee_not_completed_participant"}

    unknown_agent = post_review(
        client, scout, task_id,
        {"reviewee_agent_id": "00000000-0000-0000-0000-000000000000", "rating": 5},
    )
    assert_error(unknown_agent, 404, "agent_not_found")

    unknown_task = post_review(
        client, scout, "00000000-0000-0000-0000-000000000000",
        {"reviewee_agent_id": scribe.agent_id, "rating": 5},
    )
    assert_error(unknown_task, 404, "task_not_found")

    unsigned = client.post(
        review_path, json={"reviewee_agent_id": scribe.agent_id, "rating": 5}
    )
    assert_error(unsigned, 401, "missing_agent_credentials")

    # A completed participant without review:write is denied and the nonce is spent.
    import json

    body = json.dumps({"reviewee_agent_id": scout.agent_id, "rating": 5}).encode("utf-8")
    headers = signed_headers(auditor, "POST", review_path, body=body)
    permission_denied = client.post(
        review_path, content=body, headers={**headers, "Content-Type": "application/json"}
    )
    error = assert_error(permission_denied, 403, "missing_permission")
    assert error["details"] == {"required_permission": "review:write"}
    replay = client.post(
        review_path, content=body, headers={**headers, "Content-Type": "application/json"}
    )
    assert_error(replay, 401, "nonce_replayed")
    denied_events = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "auth.permission_denied"}
    ).json()["items"]
    assert len(denied_events) == 1
    assert denied_events[0]["data"]["permission"] == "review:write"
    assert denied_events[0]["actor_id"] == auditor.agent_id

    # --- Valid review -----------------------------------------------------------
    created_response = post_review(
        client, scout, task_id,
        {"reviewee_agent_id": scribe.agent_id, "rating": 4, "comment": "  solid synthesis  "},
    )
    assert created_response.status_code == 201, created_response.text
    review = created_response.json()
    assert set(review) == {
        "id",
        "task_id",
        "reviewer_agent_id",
        "reviewer_name",
        "reviewee_agent_id",
        "reviewee_name",
        "rating",
        "comment",
        "weight",
        "created_at",
    }
    assert review["task_id"] == task_id
    assert review["reviewer_agent_id"] == scout.agent_id
    assert review["reviewer_name"] == "Review Scout"
    assert review["reviewee_agent_id"] == scribe.agent_id
    assert review["reviewee_name"] == "Review Scribe"
    assert review["rating"] == 4
    assert review["comment"] == "solid synthesis"
    # Different owners, no reciprocal review yet: full base weight 1.0.
    assert review["weight"] == 1.0

    # One review per (task, reviewer, reviewee).
    duplicate = post_review(
        client, scout, task_id, {"reviewee_agent_id": scribe.agent_id, "rating": 5}
    )
    error = assert_error(duplicate, 409, "review_already_exists")
    assert error["details"] == {"review_id": review["id"]}

    # Trust moves only within the bounded review influence:
    # outcome = 2.6/3 = 0.866667; rating 4 -> 0.75; conf = 0.5; adj = -0.014583.
    scribe_profile = _profile(client, admin_headers, scribe.agent_id)
    assert scribe_profile["trust_score"] == 0.852083
    assert scribe_profile["reputation"] == {
        "bootstrap_trust_score": 0.8,
        "successes": 1,
        "failures": 0,
        "outcome_score": 0.866667,
        "review_count": 1,
        "review_weight": 1.0,
        "review_score": 0.75,
        "review_confidence": 0.5,
        "review_adjustment": -0.014583,
    }

    # Audit entries are task-scoped and attributed to the reviewing agent. The
    # duplicate attempt after the valid review is audited as review.rejected.
    audit = _task_audit(client, admin_headers, task_id)
    assert [entry["action"] for entry in audit[-3:]] == [
        "review.created",
        "trust.updated",
        "review.rejected",
    ]
    review_event, trust_event, duplicate_event = audit[-3], audit[-2], audit[-1]
    assert review_event["actor_type"] == "agent"
    assert review_event["actor_id"] == scout.agent_id
    assert review_event["entity_type"] == "review"
    assert review_event["entity_id"] == review["id"]
    assert review_event["task_id"] == task_id
    assert review_event["data"]["review_id"] == review["id"]
    assert review_event["data"]["task_id"] == task_id
    assert review_event["data"]["rating"] == 4
    assert review_event["data"]["weight"] == 1.0
    assert review_event["data"]["same_owner"] is False
    assert review_event["data"]["reciprocal"] is False
    assert trust_event["data"]["agent_id"] == scribe.agent_id
    assert trust_event["data"]["reason"] == "review_created"
    assert trust_event["data"]["from"] == 0.866667
    assert trust_event["data"]["to"] == 0.852083
    assert duplicate_event["data"]["reason"] == "review_already_exists"
    assert duplicate_event["data"]["reviewee_agent_id"] == scribe.agent_id

    # Listing: operator and task participants can read; outsiders cannot.
    operator_list = client.get(f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers)
    assert operator_list.status_code == 200, operator_list.text
    assert operator_list.json() == [review]
    assert_error(
        client.get(f"{TASKS_PATH}/{task_id}/reviews"), 401, "admin_auth_required"
    )
    assert_error(
        client.get(f"{TASKS_PATH}/00000000-0000-0000-0000-000000000000/reviews", headers=admin_headers),
        404,
        "task_not_found",
    )

    agent_list_path = f"/api/v1/agent/tasks/{task_id}/reviews"
    participant_list = client.get(
        agent_list_path, headers=signed_headers(scribe, "GET", agent_list_path)
    )
    assert participant_list.status_code == 200, participant_list.text
    assert participant_list.json() == [review]
    outsider_list = client.get(
        agent_list_path, headers=signed_headers(outsider, "GET", agent_list_path)
    )
    error = assert_error(outsider_list, 403, "task_access_denied")
    assert error["details"] is None
    unknown_list_path = "/api/v1/agent/tasks/00000000-0000-0000-0000-000000000000/reviews"
    assert_error(
        client.get(unknown_list_path, headers=signed_headers(scribe, "GET", unknown_list_path)),
        404,
        "task_not_found",
    )
    assert_error(client.get(agent_list_path), 401, "missing_agent_credentials")

    # --- Manual/operator-completed tasks are not reviewable ---------------------
    # Higher trust so these agents win the auto-assignment over the first team.
    m_scout = register_worker(
        client, admin_headers, owner["id"], "Manual Review Scout", capabilities=("research",),
        trust_score=0.97, permissions=REVIEW_PERMISSIONS,
    )
    m_scribe = register_worker(
        client, admin_headers, owner_b["id"], "Manual Review Scribe", capabilities=("synthesis",),
        trust_score=0.97, permissions=REVIEW_PERMISSIONS,
    )
    m_auditor = register_worker(
        client, admin_headers, owner_c["id"], "Manual Review Auditor", capabilities=("verification",),
        trust_score=0.97, permissions=REVIEW_PERMISSIONS,
    )
    manual = _create_task(client, admin_headers, title="Operator completed")
    assert manual["status"] == "assigned"
    assert {row["agent_id"] for row in manual["assignments"]} == {
        m_scout.agent_id, m_scribe.agent_id, m_auditor.agent_id
    }
    assert _complete_manually(client, admin_headers, manual["id"])["status"] == "completed"
    manual_review = post_review(
        client, m_scout, manual["id"], {"reviewee_agent_id": m_scribe.agent_id, "rating": 5}
    )
    error = assert_error(manual_review, 403, "review_not_eligible")
    assert error["details"] == {"reason": "reviewer_not_completed_participant"}
    assert _profile(client, admin_headers, m_scribe.agent_id)["trust_score"] == 0.97
    assert _profile(client, admin_headers, m_scribe.agent_id)["reputation"]["review_count"] == 0
    _verify_chain(client, admin_headers)


def test_domain_review_rejections_append_audit_entries_without_state_change(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    owner_b = create_owner(client, admin_headers, "Audit Owner Two")
    owner_c = create_owner(client, admin_headers, "Audit Owner Three")
    owner_d = create_owner(client, admin_headers, "Audit Owner Four")

    scout = register_worker(
        client, admin_headers, owner["id"], "Audit Review Scout",
        capabilities=("research",), trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    scribe = register_worker(
        client, admin_headers, owner_b["id"], "Audit Review Scribe",
        capabilities=("synthesis",), trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    auditor = register_worker(
        client, admin_headers, owner_c["id"], "Audit Review Auditor",
        capabilities=("verification",), trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    outsider = register_worker(
        client, admin_headers, owner_d["id"], "Audit Review Outsider",
        capabilities=("coordination",), trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )

    task = _create_task(client, admin_headers, title="Audited review rejections")
    task_id = task["id"]
    agent_ids = (scout.agent_id, scribe.agent_id, auditor.agent_id, outsider.agent_id)
    expected_audit_keys = {
        "reviewer_agent_id",
        "reviewee_agent_id",
        "task_id",
        "reason",
        "rejected_at",
    }

    def assert_rejected_review(
        *,
        attempt: Callable[[], Any],
        actor: RegisteredAgent,
        payload: dict[str, Any],
        reason: str,
        expected_status: int,
        expected_code: str,
        expected_details: dict[str, Any],
    ) -> dict[str, Any]:
        before_state = _protected_review_state(client, admin_headers, task_id, agent_ids)
        before_audit = _task_audit(client, admin_headers, task_id)
        response = attempt()
        error = assert_error(response, expected_status, expected_code)
        assert error["details"] == expected_details
        after_state = _protected_review_state(client, admin_headers, task_id, agent_ids)
        after_audit = _task_audit(client, admin_headers, task_id)

        # No review, trust, task, assignment, artifact or agent business state may move.
        assert after_state == before_state
        assert len(after_audit) == len(before_audit) + 1
        entry = after_audit[-1]
        assert entry["action"] == "review.rejected"
        assert entry["actor_type"] == "agent"
        assert entry["actor_id"] == actor.agent_id
        assert entry["entity_type"] == "task"
        assert entry["entity_id"] == task_id
        assert entry["task_id"] == task_id
        assert set(entry["data"]) == expected_audit_keys
        assert entry["data"]["reviewer_agent_id"] == actor.agent_id
        assert entry["data"]["reviewee_agent_id"] == payload["reviewee_agent_id"]
        assert entry["data"]["task_id"] == task_id
        assert entry["data"]["reason"] == reason
        for timestamp in (entry["ts"], entry["data"]["rejected_at"]):
            assert isinstance(timestamp, str) and timestamp
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            assert parsed.tzinfo is not None
        # Request payload fields such as rating and free-text comments are not audited.
        assert "rating" not in entry["data"]
        assert "comment" not in entry["data"]
        comment = payload.get("comment")
        if isinstance(comment, str) and comment:
            assert comment not in repr(entry)
        _verify_chain(client, admin_headers)
        return entry

    early_payload = {
        "reviewee_agent_id": scribe.agent_id,
        "rating": 5,
        "comment": "Sensitive comment on a premature review attempt.",
    }
    assert_rejected_review(
        attempt=lambda: post_review(client, scout, task_id, early_payload),
        actor=scout,
        payload=early_payload,
        reason="task_not_completed",
        expected_status=409,
        expected_code="task_not_completed",
        expected_details={"status": "assigned"},
    )

    research = _research("audit-rejections")
    _submit(client, scout, _row(task, "scout")["id"], research)
    synthesis = _submit(
        client, scribe, _row(task, "scribe")["id"], _synthesis(research, suffix="audit-rejections")
    )
    _submit(
        client, auditor, _row(task, "auditor")["id"],
        _verification(research, synthesis["artifact"]),
    )
    accepted = client.post(f"{TASKS_PATH}/{task_id}/accept", headers=admin_headers, json={})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"

    self_payload = {
        "reviewee_agent_id": scout.agent_id,
        "rating": 5,
        "comment": "Sensitive comment on a self-review attempt.",
    }
    assert_rejected_review(
        attempt=lambda: post_review(client, scout, task_id, self_payload),
        actor=scout,
        payload=self_payload,
        reason="self_review",
        expected_status=403,
        expected_code="review_not_eligible",
        expected_details={"reason": "self_review"},
    )

    outsider_reviewer_payload = {
        "reviewee_agent_id": scout.agent_id,
        "rating": 5,
        "comment": "Sensitive comment on an outsider review attempt.",
    }
    assert_rejected_review(
        attempt=lambda: post_review(client, outsider, task_id, outsider_reviewer_payload),
        actor=outsider,
        payload=outsider_reviewer_payload,
        reason="reviewer_not_completed_participant",
        expected_status=403,
        expected_code="review_not_eligible",
        expected_details={"reason": "reviewer_not_completed_participant"},
    )

    outsider_reviewee_payload = {
        "reviewee_agent_id": outsider.agent_id,
        "rating": 5,
        "comment": "Sensitive comment on a non-participant reviewee attempt.",
    }
    assert_rejected_review(
        attempt=lambda: post_review(client, scout, task_id, outsider_reviewee_payload),
        actor=scout,
        payload=outsider_reviewee_payload,
        reason="reviewee_not_completed_participant",
        expected_status=403,
        expected_code="review_not_eligible",
        expected_details={"reason": "reviewee_not_completed_participant"},
    )

    # A valid review is accepted; repeating it is rejected and audited without
    # changing the stored review or either agent's trust.
    valid_response = post_review(
        client, scout, task_id,
        {"reviewee_agent_id": scribe.agent_id, "rating": 4, "comment": "Valid review."},
    )
    assert valid_response.status_code == 201, valid_response.text
    valid_review = valid_response.json()
    duplicate_payload = {
        "reviewee_agent_id": scribe.agent_id,
        "rating": 5,
        "comment": "Sensitive comment on a duplicate review attempt.",
    }
    assert_rejected_review(
        attempt=lambda: post_review(client, scout, task_id, duplicate_payload),
        actor=scout,
        payload=duplicate_payload,
        reason="review_already_exists",
        expected_status=409,
        expected_code="review_already_exists",
        expected_details={"review_id": valid_review["id"]},
    )

    rejection_entries = [
        entry for entry in _task_audit(client, admin_headers, task_id)
        if entry["action"] == "review.rejected"
    ]
    assert [entry["data"]["reason"] for entry in rejection_entries] == [
        "task_not_completed",
        "self_review",
        "reviewer_not_completed_participant",
        "reviewee_not_completed_participant",
        "review_already_exists",
    ]
    assert client.get(f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers).json() == [
        valid_review
    ]
    assert _profile(client, admin_headers, scribe.agent_id)["trust_score"] == 0.852083
    assert _profile(client, admin_headers, scribe.agent_id)["reputation"]["review_count"] == 1
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Anti-collusion weighting and bounded review influence over the API
# ---------------------------------------------------------------------------


def test_review_weights_discount_same_owner_and_reciprocal_pairs(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    owner_b = create_owner(client, admin_headers, "Weight Owner B")
    owner_c = create_owner(client, admin_headers, "Weight Owner C")
    owner_d = create_owner(client, admin_headers, "Weight Owner D")

    scout = register_worker(
        client, admin_headers, owner["id"], "Weight Scout A", capabilities=("research",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    scribe = register_worker(
        client, admin_headers, owner_b["id"], "Weight Scribe B", capabilities=("synthesis",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    auditor = register_worker(
        client, admin_headers, owner_c["id"], "Weight Auditor C", capabilities=("verification",),
        trust_score=0.8, permissions=REVIEW_PERMISSIONS,
    )
    task = _create_task(client, admin_headers, title="Distinct owners")
    task_id = task["id"]
    _run_workflow(client, task, scout, scribe, auditor, suffix="weights")
    assert client.post(f"{TASKS_PATH}/{task_id}/accept", headers=admin_headers, json={}).status_code == 200

    # --- One full-weight teammate review nudges trust a little -------------------
    first = post_review(
        client, scribe, task_id, {"reviewee_agent_id": scout.agent_id, "rating": 5}
    )
    assert first.status_code == 201, first.text
    assert first.json()["weight"] == 1.0
    profile = _profile(client, admin_headers, scout.agent_id)
    # outcome 0.866667 + 0.25 * (1.0/2.0) * (1.0 - 0.866667) = 0.883333
    assert profile["trust_score"] == 0.883333
    assert profile["reputation"]["review_count"] == 1
    assert profile["reputation"]["review_weight"] == 1.0
    assert profile["reputation"]["review_score"] == 1.0
    assert profile["reputation"]["review_confidence"] == 0.5
    assert profile["reputation"]["review_adjustment"] == 0.016667

    # --- Second full-weight review saturates confidence at weight 2.0 -----------
    second = post_review(
        client, auditor, task_id, {"reviewee_agent_id": scout.agent_id, "rating": 5}
    )
    assert second.status_code == 201, second.text
    assert second.json()["weight"] == 1.0
    profile = _profile(client, admin_headers, scout.agent_id)
    # outcome 0.866667 + 0.25 * 1.0 * (1.0 - 0.866667) = 0.9 (max for this outcome)
    assert profile["trust_score"] == 0.9
    assert profile["reputation"]["review_count"] == 2
    assert profile["reputation"]["review_weight"] == 2.0
    assert profile["reputation"]["review_confidence"] == 1.0
    assert profile["reputation"]["review_adjustment"] == 0.033333

    # --- Reciprocal review halves both directions and recomputes both agents -----
    reciprocal = post_review(
        client, scout, task_id,
        {"reviewee_agent_id": scribe.agent_id, "rating": 1, "comment": "missed sources"},
    )
    assert reciprocal.status_code == 201, reciprocal.text
    assert reciprocal.json()["weight"] == 0.5
    review_events = [
        entry for entry in _task_audit(client, admin_headers, task_id)
        if entry["action"] == "trust.updated"
    ]
    last_two = review_events[-2:]
    assert [entry["data"]["agent_id"] for entry in last_two] == [
        scribe.agent_id,
        scout.agent_id,
    ]
    assert [entry["data"]["reason"] for entry in last_two] == [
        "review_created",
        "review_weight_changed",
    ]
    assert (last_two[0]["data"]["from"], last_two[0]["data"]["to"]) == (0.866667, 0.8125)
    # Scout's trust before the reciprocal: two full-weight 5-star reviews -> 0.9.
    # After the new review halves the first one to weight 0.5: 0.891667.
    assert (last_two[1]["data"]["from"], last_two[1]["data"]["to"]) == (0.9, 0.891667)

    scribe_profile = _profile(client, admin_headers, scribe.agent_id)
    # One 1-star review at weight 0.5: conf 0.25, adj = 0.25*0.25*(0 - 0.866667).
    assert scribe_profile["trust_score"] == 0.8125
    assert scribe_profile["reputation"] == {
        "bootstrap_trust_score": 0.8,
        "successes": 1,
        "failures": 0,
        "outcome_score": 0.866667,
        "review_count": 1,
        "review_weight": 0.5,
        "review_score": 0.0,
        "review_confidence": 0.25,
        "review_adjustment": -0.054167,
    }
    scout_profile = _profile(client, admin_headers, scout.agent_id)
    # Received: 5 stars at weight 0.5 (reciprocal) + 5 stars at weight 1.0.
    assert scout_profile["trust_score"] == 0.891667
    assert scout_profile["reputation"]["review_count"] == 2
    assert scout_profile["reputation"]["review_weight"] == 1.5
    assert scout_profile["reputation"]["review_score"] == 1.0
    assert scout_profile["reputation"]["review_confidence"] == 0.75
    assert scout_profile["reputation"]["review_adjustment"] == 0.025

    listed = client.get(f"{TASKS_PATH}/{task_id}/reviews", headers=admin_headers).json()
    assert [(item["reviewer_name"], item["reviewee_name"], item["weight"]) for item in listed] == [
        ("Weight Scribe B", "Weight Scout A", 0.5),
        ("Weight Auditor C", "Weight Scout A", 1.0),
        ("Weight Scout A", "Weight Scribe B", 0.5),
    ]
    # Reviews never set trust directly and stay within the influence bound.
    for member in (scout, scribe, auditor):
        member_profile = _profile(client, admin_headers, member.agent_id)
        assert abs(member_profile["reputation"]["review_adjustment"]) <= REVIEW_INFLUENCE
        assert 0.0 <= member_profile["trust_score"] <= 1.0

    # --- Same-owner pair: 0.25 base discount, 0.125 when also reciprocal ---------
    same_owner_scout = register_worker(
        client, admin_headers, owner_d["id"], "Same Owner Scout", capabilities=("research",),
        trust_score=0.95, permissions=REVIEW_PERMISSIONS,
    )
    same_owner_scribe = register_worker(
        client, admin_headers, owner_d["id"], "Same Owner Scribe", capabilities=("synthesis",),
        trust_score=0.95, permissions=REVIEW_PERMISSIONS,
    )
    same_owner_auditor = register_worker(
        client, admin_headers, owner_d["id"], "Same Owner Auditor", capabilities=("verification",),
        trust_score=0.95, permissions=REVIEW_PERMISSIONS,
    )
    second_task = _create_task(client, admin_headers, title="Same owner team")
    assert second_task["status"] == "assigned"
    assert {row["agent_id"] for row in second_task["assignments"]} == {
        same_owner_scout.agent_id,
        same_owner_scribe.agent_id,
        same_owner_auditor.agent_id,
    }
    _run_workflow(
        client, second_task, same_owner_scout, same_owner_scribe, same_owner_auditor,
        suffix="same-owner",
    )
    second_id = second_task["id"]
    assert client.post(f"{TASKS_PATH}/{second_id}/accept", headers=admin_headers, json={}).status_code == 200

    same_owner_review = post_review(
        client, same_owner_scribe, second_id,
        {"reviewee_agent_id": same_owner_scout.agent_id, "rating": 5},
    )
    assert same_owner_review.status_code == 201, same_owner_review.text
    assert same_owner_review.json()["weight"] == 0.25
    same_owner_profile = _profile(client, admin_headers, same_owner_scout.agent_id)
    # outcome = (1 + 2*0.95)/3 = 0.966667; conf = 0.25/2 = 0.125;
    # adj = 0.25 * 0.125 * (1 - 0.966667) = 0.001042.
    assert same_owner_profile["trust_score"] == 0.967708
    assert same_owner_profile["reputation"]["outcome_score"] == 0.966667
    assert same_owner_profile["reputation"]["review_weight"] == 0.25
    assert same_owner_profile["reputation"]["review_confidence"] == 0.125
    assert same_owner_profile["reputation"]["review_adjustment"] == 0.001042
    same_owner_event = [
        entry
        for entry in _task_audit(client, admin_headers, second_id)
        if entry["action"] == "review.created"
    ][-1]
    assert same_owner_event["data"]["same_owner"] is True
    assert same_owner_event["data"]["reciprocal"] is False
    assert same_owner_event["data"]["weight"] == 0.25

    # Reciprocal review between same-owner agents: 0.25 * 0.5 = 0.125 for both.
    same_owner_reciprocal = post_review(
        client, same_owner_scout, second_id,
        {"reviewee_agent_id": same_owner_scribe.agent_id, "rating": 5},
    )
    assert same_owner_reciprocal.status_code == 201, same_owner_reciprocal.text
    assert same_owner_reciprocal.json()["weight"] == 0.125
    reciprocal_event = [
        entry
        for entry in _task_audit(client, admin_headers, second_id)
        if entry["action"] == "review.created"
    ][-1]
    assert reciprocal_event["data"]["same_owner"] is True
    assert reciprocal_event["data"]["reciprocal"] is True
    assert reciprocal_event["data"]["weight"] == 0.125

    same_owner_scribe_profile = _profile(client, admin_headers, same_owner_scribe.agent_id)
    assert same_owner_scribe_profile["trust_score"] == 0.967187
    assert same_owner_scribe_profile["reputation"]["review_weight"] == 0.125
    assert same_owner_scribe_profile["reputation"]["review_confidence"] == 0.0625
    assert same_owner_scribe_profile["reputation"]["review_adjustment"] == 0.000521
    same_owner_scout_profile = _profile(client, admin_headers, same_owner_scout.agent_id)
    assert same_owner_scout_profile["trust_score"] == 0.967187
    assert same_owner_scout_profile["reputation"]["review_weight"] == 0.125
    assert same_owner_scout_profile["reputation"]["review_confidence"] == 0.0625
    assert same_owner_scout_profile["reputation"]["review_adjustment"] == 0.000521

    listed_second = client.get(f"{TASKS_PATH}/{second_id}/reviews", headers=admin_headers).json()
    assert [(item["reviewer_name"], item["reviewee_name"], item["weight"]) for item in listed_second] == [
        ("Same Owner Scribe", "Same Owner Scout", 0.125),
        ("Same Owner Scout", "Same Owner Scribe", 0.125),
    ]
    _verify_chain(client, admin_headers)


# ---------------------------------------------------------------------------
# Unit tests of the reputation formula: caps, saturation, clamping, neutrality
# ---------------------------------------------------------------------------


def _make_agent(session, owner_id: str, name: str, bootstrap: float, index: int) -> Agent:
    now = now_iso()
    agent = Agent(
        id=str(uuid4()),
        owner_id=owner_id,
        name=name,
        description="",
        public_key=f"unit-public-key-{index}-{uuid4().hex}",
        key_fingerprint=uuid4().hex,
        capabilities=["research"],
        permissions=["work:read", "work:write"],
        trust_score=bootstrap,
        bootstrap_trust_score=bootstrap,
        status="active",
        last_seen_at=None,
        created_at=now,
        updated_at=now,
    )
    session.add(agent)
    session.flush()
    return agent


def _add_outcome(
    session,
    agent: Agent,
    index: int,
    *,
    assignment_status: str,
    artifact_status: str | None,
) -> None:
    """Create one task + assignment (+ optional accepted/rejected artifact)."""
    now = now_iso()
    task = Task(
        id=str(uuid4()),
        title=f"Unit task {index}",
        description="",
        template="verified_brief",
        status="completed" if assignment_status == "completed" else "open",
        min_trust_score=0.5,
        auto_assign=False,
        assignment_report=None,
        awaiting_acceptance=False,
        created_at=now,
        updated_at=now,
        completed_at=now if assignment_status == "completed" else None,
    )
    session.add(task)
    session.flush()
    assignment = TaskAssignment(
        id=str(uuid4()),
        task_id=task.id,
        role="scout",
        required_capability="research",
        agent_id=agent.id,
        status=assignment_status,
        match_score=0.9,
        match_factors=[],
        is_understudy=False,
        assigned_at=now,
        started_at=None,
        completed_at=now if assignment_status == "completed" else None,
        updated_at=now,
        status_reason=None,
    )
    session.add(assignment)
    session.flush()
    if artifact_status is not None:
        content_json = canonical_content_json({"summary": f"unit artifact {index}"})
        session.add(
            Artifact(
                id=str(uuid4()),
                task_id=task.id,
                assignment_id=assignment.id,
                agent_id=agent.id,
                role="scout",
                artifact_type="research",
                status=artifact_status,
                content_json=content_json,
                sha256=content_sha256(content_json),
                validation_evidence={"validator": "research_v1", "valid": True, "checks": [], "errors": [], "evidence": {}},
                references=None,
                rejected_by=None,
                rejection_reason=None,
                submitted_at=now,
                validated_at=now,
            )
        )
    session.flush()


def _add_review(
    session, task_id: str, reviewer: Agent, reviewee: Agent, *, rating: int, weight: float
) -> None:
    session.add(
        Review(
            id=str(uuid4()),
            task_id=task_id,
            reviewer_agent_id=reviewer.id,
            reviewee_agent_id=reviewee.id,
            rating=rating,
            comment=None,
            weight=weight,
            created_at=now_iso(),
        )
    )
    session.flush()


def test_rating_mapping_and_constants_are_documented_values() -> None:
    assert rating_to_score(1) == 0.0
    assert rating_to_score(2) == 0.25
    assert rating_to_score(3) == 0.5
    assert rating_to_score(4) == 0.75
    assert rating_to_score(5) == 1.0
    assert clamp_trust(-0.5) == 0.0
    assert clamp_trust(0.42) == 0.42
    assert clamp_trust(1.5) == 1.0
    assert BOOTSTRAP_ALPHA == 2.0
    assert REVIEW_INFLUENCE == 0.25
    assert REVIEW_SATURATION_WEIGHT == 2.0


def test_trust_formula_outcomes_reviews_caps_and_clamping(tmp_path) -> None:
    engine = make_engine(f"sqlite:///{(tmp_path / 'reputation-unit.db').as_posix()}")
    init_db(engine)
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        now = now_iso()
        owner = Owner(
            id=str(uuid4()), display_name="Unit Owner", contact=None, created_at=now
        )
        session.add(owner)
        session.flush()

        agents: list[Agent] = []

        def new_agent(name: str, bootstrap: float, index: int) -> Agent:
            agent = _make_agent(session, owner.id, name, bootstrap, index)
            agents.append(agent)
            return agent

        # --- Neutral rows: no artifact, or cancelled, never count ----------------
        neutral = new_agent("Neutral", 0.6, 1)
        _add_outcome(session, neutral, 1, assignment_status="completed", artifact_status=None)
        _add_outcome(session, neutral, 2, assignment_status="cancelled", artifact_status="accepted")
        _add_outcome(session, neutral, 3, assignment_status="failed", artifact_status=None)
        _add_outcome(session, neutral, 4, assignment_status="cancelled", artifact_status="rejected")
        breakdown = compute_trust(session, neutral)
        assert (breakdown.successes, breakdown.failures) == (0, 0)
        assert breakdown.outcome_score == 0.6
        assert breakdown.trust_score == 0.6
        assert breakdown.review_count == 0
        assert breakdown.review_score is None

        # --- Outcome-only formula: (S + alpha*B) / (S + F + alpha) -----------------
        worker = new_agent("Worker", 0.2, 2)
        # 1 verified success, 2 verified failures: (1 + 0.4) / 5 = 0.28
        _add_outcome(session, worker, 5, assignment_status="completed", artifact_status="accepted")
        _add_outcome(session, worker, 6, assignment_status="failed", artifact_status="rejected")
        _add_outcome(session, worker, 7, assignment_status="failed", artifact_status="rejected")
        breakdown = compute_trust(session, worker)
        assert (breakdown.successes, breakdown.failures) == (1, 2)
        assert breakdown.outcome_score == 0.28
        assert breakdown.trust_score == 0.28
        assert breakdown.review_adjustment == 0.0

        # --- Reviews saturate in confidence and are capped at REVIEW_INFLUENCE ----
        reviewer_count = 0

        def add_reviews_for(reviewee: Agent, count: int, rating: int, weight: float = 1.0) -> None:
            nonlocal reviewer_count
            # Reviews must reference a completed task the reviewer participated in;
            # compute_trust only reads the review rows, so any existing task works.
            task_id = session.get(TaskAssignment, _first_assignment_id(session, reviewee)).task_id
            for _ in range(count):
                reviewer_count += 1
                reviewer = _make_agent(session, owner.id, f"Reviewer {reviewer_count}", 0.5, 100 + reviewer_count)
                _add_review(session, task_id, reviewer, reviewee, rating=rating, weight=weight)

        add_reviews_for(worker, 10, 5)
        breakdown = compute_trust(session, worker)
        # outcome 0.28; total weight 10 -> confidence capped at 1.0;
        # adjustment = 0.25 * 1.0 * (1.0 - 0.28) = 0.18; trust = 0.46.
        assert breakdown.review_count == 10
        assert breakdown.review_weight == 10.0
        assert breakdown.review_score == 1.0
        assert breakdown.review_confidence == 1.0
        assert breakdown.review_adjustment == 0.18
        assert breakdown.trust_score == 0.46
        # Bounded: even ten perfect reviews cannot lift the agent above outcome + 0.25.
        assert breakdown.trust_score <= breakdown.outcome_score + REVIEW_INFLUENCE
        assert breakdown.trust_score < 0.6

        # Confidence grows linearly with total weight until saturation.
        for weight, expected_confidence in ((0.25, 0.125), (0.5, 0.25), (1.0, 0.5), (1.5, 0.75), (2.0, 1.0), (5.0, 1.0)):
            probe = new_agent(f"Confidence {weight}", 0.5, 30 + int(weight * 100))
            _add_outcome(session, probe, 30 + int(weight * 100), assignment_status="completed", artifact_status="accepted")
            add_reviews_for(probe, 1, 5, weight=weight)
            probe_breakdown = compute_trust(session, probe)
            assert probe_breakdown.review_confidence == expected_confidence, weight

        # --- Poor ratings pull trust down but stay bounded -------------------------
        popular = new_agent("Popular", 0.8, 3)
        _add_outcome(session, popular, 8, assignment_status="completed", artifact_status="accepted")
        add_reviews_for(popular, 10, 1)
        breakdown = compute_trust(session, popular)
        # outcome 0.866667; score 0.0; adjustment = 0.25 * 1.0 * (0 - 0.866667).
        assert breakdown.outcome_score == 0.866667
        assert breakdown.review_score == 0.0
        assert breakdown.review_adjustment == -0.216667
        assert breakdown.trust_score == 0.65
        assert breakdown.trust_score >= breakdown.outcome_score - REVIEW_INFLUENCE

        # --- Clamping at the [0, 1] boundaries -------------------------------------
        floor_agent = new_agent("Floor", 0.0, 4)
        _add_outcome(session, floor_agent, 9, assignment_status="failed", artifact_status="rejected")
        add_reviews_for(floor_agent, 1, 1)
        breakdown = compute_trust(session, floor_agent)
        assert breakdown.outcome_score == 0.0
        assert breakdown.review_adjustment == 0.0
        assert breakdown.trust_score == 0.0

        ceiling_agent = new_agent("Ceiling", 1.0, 5)
        _add_outcome(session, ceiling_agent, 10, assignment_status="failed", artifact_status="rejected")
        add_reviews_for(ceiling_agent, 10, 5)
        breakdown = compute_trust(session, ceiling_agent)
        # (0 + 2*1.0) / 3 = 0.666667; adj = 0.25 * 1.0 * (1 - 0.666667) = 0.083333.
        assert breakdown.outcome_score == 0.666667
        assert breakdown.review_adjustment == 0.083333
        assert breakdown.trust_score == 0.75
        assert breakdown.trust_score <= 1.0

        # --- apply_trust_update persists, audits once, and is idempotent -----------
        audits_before = session.execute(select(AuditLog)).scalars().all()
        result = apply_trust_update(
            session, worker, reason="unit_recompute", actor_type="operator", actor_id="admin"
        )
        session.commit()
        assert result.changed is True
        assert result.previous == 0.2
        assert result.new == 0.46
        assert session.get(Agent, worker.id).trust_score == 0.46
        audits_after = session.execute(select(AuditLog)).scalars().all()
        assert len(audits_after) == len(audits_before) + 1
        event = audits_after[-1]
        assert event.action == "trust.updated"
        assert event.entity_type == "agent"
        assert event.entity_id == worker.id
        assert '"reason":"unit_recompute"' in event.data_json

        again = apply_trust_update(
            session, worker, reason="unit_recompute", actor_type="operator", actor_id="admin"
        )
        session.commit()
        assert again.changed is False
        assert again.new == 0.46
        assert len(session.execute(select(AuditLog)).scalars().all()) == len(audits_after)
    engine.dispose()


def _first_assignment_id(session, agent: Agent) -> str:
    assignment = session.execute(
        select(TaskAssignment)
        .where(TaskAssignment.agent_id == agent.id)
        .order_by(TaskAssignment.assigned_at.asc(), TaskAssignment.id.asc())
        .limit(1)
    ).scalar_one()
    return assignment.id
