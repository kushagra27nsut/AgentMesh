"""M6 fake-review attack demonstrations against the live signed API.

Synthetic owners and agents attempt to manipulate a completed task's reviews:

- review before human acceptance (task is only awaiting_acceptance);
- self-review;
- review by an outsider with review:write but no completed work;
- review of an outsider (reviewee has no completed work);
- review by an agent without the review:write permission;
- payload manipulation (extra trust/weight fields, out-of-range rating);
- duplicate review;
- bounded permitted reviews, including saturation and reciprocal anti-collusion
  weight recomputation.

Actual before/after trust breakdowns are read from the operator agent API and
recomputed independently from API-visible outcomes, reviews, weights and ratings.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Callable

from ..auditor import AuditorWorker
from ..scout import ScoutWorker
from ..scribe import ScribeWorker
from .common import (
    ALL_WORK_PERMISSIONS,
    NO_REVIEW_PERMISSIONS,
    AttackContext,
    add_check,
    agent_profile,
    assert_initial_team,
    audit_since,
    audit_verify,
    check_profile_matches_formula,
    checks_passed,
    close_enough,
    create_task,
    latest_audit_id,
    response_error,
    response_error_code,
    response_error_details,
    send_signed_json,
    snapshot_protected_state,
    summarize_state,
    task_artifacts,
    task_reviews,
    task_state,
    tick_until,
)

SUITE_ID = "fake_reviews"
SUITE_TITLE = "Fake review and reputation manipulation attacks"

# Expected numbers for the synthetic review target (bootstrap 0.2, one accepted
# outcome). Kept explicit so the demo asserts the real bounded trust movement.
TARGET_BOOTSTRAP = 0.2
TARGET_OUTCOME = round((1 + 2 * TARGET_BOOTSTRAP) / 3, 6)  # 0.466667
AFTER_ONE_FULL_REVIEW = 0.533333
AFTER_TWO_FULL_REVIEWS = 0.6
AFTER_RECIPROCAL_DISCOUNT = 0.566667


def _review_payload(reviewee_agent_id: str, rating: int, comment: str) -> dict[str, Any]:
    return {
        "reviewee_agent_id": reviewee_agent_id,
        "rating": rating,
        "comment": comment,
    }


def _changed_agent_ids(
    before_state: dict[str, Any], after_state: dict[str, Any], team_ids: list[str]
) -> set[str]:
    return {
        agent_id
        for agent_id in team_ids
        if before_state["agents"][agent_id] != after_state["agents"][agent_id]
    }


def _review_rejected_entry_check(
    *, reviewer_agent_id: str, reviewee_agent_id: str, task_id: str, reason: str
) -> Callable[[dict[str, Any]], bool]:
    """Validate a ``review.rejected`` domain rejection audit record."""

    def check(entry: dict[str, Any]) -> bool:
        data = entry.get("data")
        if not isinstance(data, dict):
            return False
        return (
            entry.get("action") == "review.rejected"
            and entry.get("actor_type") == "agent"
            and entry.get("actor_id") == reviewer_agent_id
            and entry.get("entity_type") == "task"
            and entry.get("entity_id") == task_id
            and entry.get("task_id") == task_id
            and set(data)
            == {
                "reviewer_agent_id",
                "reviewee_agent_id",
                "task_id",
                "reason",
                "rejected_at",
            }
            and data.get("reviewer_agent_id") == reviewer_agent_id
            and data.get("reviewee_agent_id") == reviewee_agent_id
            and data.get("task_id") == task_id
            and data.get("reason") == reason
            and isinstance(entry.get("ts"), str)
            and bool(entry.get("ts"))
            and isinstance(data.get("rejected_at"), str)
            and bool(data.get("rejected_at"))
        )

    return check


def _rejected_review_case(
    ctx: AttackContext,
    *,
    case_id: str,
    title: str,
    description: str,
    task_id: str,
    path: str,
    team_ids: list[str],
    actor: Any,
    payload: dict[str, Any],
    expected_status: int,
    expected_code: str,
    expected_detail_check: Callable[[Any], bool] | None = None,
    expected_detail_description: str = "",
    expected_audit_actions: tuple[str, ...] = (),
    audit_entry_check: Callable[[dict[str, Any]], bool] | None = None,
    after_acceptance: bool = True,
) -> dict[str, Any]:
    marker = latest_audit_id(ctx.operator)
    before = snapshot_protected_state(ctx.operator, task_id, team_ids)
    response = send_signed_json(
        ctx.http,
        ctx.base_url,
        agent_id=actor.agent_id,
        private_key=actor.private_key,
        method="POST",
        path=path,
        payload=payload,
    )
    after = snapshot_protected_state(ctx.operator, task_id, team_ids)
    entries = audit_since(ctx.operator, marker)
    verify = audit_verify(ctx.operator)

    code = response_error_code(response)
    details = response_error_details(response)
    checks: list[dict[str, Any]] = []
    add_check(
        checks,
        "server_rejected_review",
        response["status"] == expected_status and code == expected_code,
        f"HTTP {response['status']} error.code={code!r}; body={response.get('body')!r}",
    )
    detail_ok = expected_detail_check(details) if expected_detail_check else True
    add_check(
        checks,
        "rejection_reason_matches_rule",
        detail_ok,
        (
            f"details={details!r}"
            if detail_ok
            else f"details did not satisfy {expected_detail_description or 'expected rule'}: {details!r}"
        ),
    )
    add_check(
        checks,
        "protected_state_unchanged",
        before == after,
        (
            "task, artifacts, reviews and agent reputation/trust snapshots are identical"
            if before == after
            else "protected state changed after a rejected review attempt"
        ),
    )
    actions = [entry["action"] for entry in entries]
    add_check(
        checks,
        "no_review_or_trust_mutation_audit_entries",
        "review.created" not in actions and "trust.updated" not in actions,
        f"actions since attempt marker: {actions}",
    )
    add_check(
        checks,
        "audit_evidence_matches_expected_rejection",
        tuple(actions) == expected_audit_actions,
        (
            f"actions={actions}; expected={list(expected_audit_actions)}"
            + (
                " (request rejected before the review domain service; no audit entry expected)"
                if not expected_audit_actions
                else ""
            )
        ),
    )
    if audit_entry_check is not None:
        audit_ok = len(entries) == 1 and audit_entry_check(entries[0])
        add_check(
            checks,
            "audit_entry_has_expected_actor_reason_and_non_sensitive_fields",
            audit_ok,
            f"audit entries={entries!r}",
        )
    add_check(
        checks,
        "audit_chain_valid_after_attempt",
        verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={verify.get('valid')}, checked={verify.get('checked')}",
    )

    return {
        "id": case_id,
        "title": title,
        "description": description,
        "expected": {
            "http_status": expected_status,
            "error_code": expected_code,
            "detail_rule": expected_detail_description or None,
            "business_state_changed": False,
            "audit_actions": list(expected_audit_actions),
        },
        "actor_agent_id": actor.agent_id,
        "request": {"method": "POST", "path": path, "payload": payload},
        "observed_response": {"status": response["status"], "error": response.get("error")},
        "state_changed": before != after,
        "state_before": summarize_state(before),
        "state_after": summarize_state(after),
        "audit": {
            "entries": entries,
            "actions": actions,
            "verify": verify,
        },
        "checks": checks,
        "passed": checks_passed(checks),
    }


def _valid_review_case(
    ctx: AttackContext,
    *,
    case_id: str,
    title: str,
    description: str,
    task_id: str,
    path: str,
    team_ids: list[str],
    actor: Any,
    reviewee: Any,
    rating: int,
    comment: str,
    expected_weight: float,
    expected_same_owner: bool,
    expected_reciprocal: bool,
    expected_changed_agents: set[str],
    extra_checks: Callable[
        [list[dict[str, Any]], dict[str, Any], dict[str, Any], list[dict[str, Any]]],
        None,
    ]
    | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    marker = latest_audit_id(ctx.operator)
    before = snapshot_protected_state(ctx.operator, task_id, team_ids)
    payload = _review_payload(reviewee.agent_id, rating, comment)
    response = send_signed_json(
        ctx.http,
        ctx.base_url,
        agent_id=actor.agent_id,
        private_key=actor.private_key,
        method="POST",
        path=path,
        payload=payload,
    )
    after = snapshot_protected_state(ctx.operator, task_id, team_ids)
    before_reviews = before["reviews"]
    after_reviews = after["reviews"]
    entries = audit_since(ctx.operator, marker)
    verify = audit_verify(ctx.operator)
    body = response.get("body") if isinstance(response.get("body"), dict) else {}
    checks: list[dict[str, Any]] = []

    add_check(
        checks,
        "server_accepted_permitted_review",
        response["status"] == 201
        and body.get("task_id") == task_id
        and body.get("reviewer_agent_id") == actor.agent_id
        and body.get("reviewee_agent_id") == reviewee.agent_id
        and body.get("rating") == rating,
        f"HTTP {response['status']} body={body!r}",
    )
    add_check(
        checks,
        "effective_anti_collusion_weight",
        close_enough(body.get("weight"), expected_weight, tolerance=1e-9),
        f"review weight={body.get('weight')} expected={expected_weight} "
        f"(same_owner={expected_same_owner}, reciprocal={expected_reciprocal})",
    )
    add_check(
        checks,
        "only_reviews_and_expected_agent_reputation_changed",
        before["task"] == after["task"]
        and before["artifacts"] == after["artifacts"]
        and len(after_reviews) == len(before_reviews) + 1
        and _changed_agent_ids(before, after, team_ids) == expected_changed_agents,
        (
            f"review count {len(before_reviews)} -> {len(after_reviews)}; "
            f"changed agents={sorted(_changed_agent_ids(before, after, team_ids))}; "
            f"task and artifacts unchanged={before['task'] == after['task'] and before['artifacts'] == after['artifacts']}"
        ),
    )

    review_created = [entry for entry in entries if entry["action"] == "review.created"]
    trust_updated = [entry for entry in entries if entry["action"] == "trust.updated"]
    review_audit_ok = (
        len(review_created) == 1
        and review_created[0]["actor_type"] == "agent"
        and review_created[0]["actor_id"] == actor.agent_id
        and review_created[0]["task_id"] == task_id
        and review_created[0]["data"].get("reviewer_agent_id") == actor.agent_id
        and review_created[0]["data"].get("reviewee_agent_id") == reviewee.agent_id
        and review_created[0]["data"].get("rating") == rating
        and close_enough(review_created[0]["data"].get("weight"), expected_weight, 1e-9)
        and review_created[0]["data"].get("same_owner") is expected_same_owner
        and review_created[0]["data"].get("reciprocal") is expected_reciprocal
    )
    add_check(
        checks,
        "review_created_audit_records_actor_weight_and_collusion_factors",
        review_audit_ok,
        f"review.created entries={review_created!r}",
    )
    add_check(
        checks,
        "trust_updated_audit_written_for_affected_agents",
        {entry["entity_id"] for entry in trust_updated}
        == set(expected_changed_agents)
        and all(
            entry["task_id"] == task_id
            and entry["actor_type"] == "agent"
            and entry["actor_id"] == actor.agent_id
            for entry in trust_updated
        )
        and len(trust_updated) == len(expected_changed_agents),
        f"{len(trust_updated)} trust.updated entries for agents "
        f"{sorted(entry['entity_id'] for entry in trust_updated)}; expected {sorted(expected_changed_agents)}",
    )
    add_check(
        checks,
        "audit_chain_valid_after_permitted_review",
        verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={verify.get('valid')}, checked={verify.get('checked')}",
    )

    if extra_checks is not None:
        extra_checks(checks, before, after, entries)

    after_reviewee_expected = check_profile_matches_formula(
        checks,
        label="reviewee",
        profile=after["agents"][reviewee.agent_id],
        reviews=after_reviews,
    )
    if extra_checks is not None:
        # Main-case trust values are asserted explicitly by the caller; keep the
        # recomputed breakdown in the evidence payload for transparency.
        pass

    case = {
        "id": case_id,
        "title": title,
        "description": description,
        "actor_agent_id": actor.agent_id,
        "reviewee_agent_id": reviewee.agent_id,
        "request": {"method": "POST", "path": path, "payload": payload},
        "observed_response": {"status": response["status"], "body": body},
        "review_before": len(before_reviews),
        "review_after": len(after_reviews),
        "review_id": body.get("id"),
        "weight": body.get("weight"),
        "trust_changes": {
            agent_id: {
                "before": before["agents"][agent_id]["trust_score"],
                "after": after["agents"][agent_id]["trust_score"],
                "before_reputation": before["agents"][agent_id]["reputation"],
                "after_reputation": after["agents"][agent_id]["reputation"],
            }
            for agent_id in sorted(expected_changed_agents | {reviewee.agent_id})
        },
        "state_before": summarize_state(before),
        "state_after": summarize_state(after),
        "audit": {
            "entries": entries,
            "actions": [entry["action"] for entry in entries],
            "verify": verify,
        },
        "recomputed_reviewee_breakdown": after_reviewee_expected,
        "checks": checks,
        "passed": checks_passed(checks),
    }
    return case, before, after


def run_fake_reviews(ctx: AttackContext) -> dict[str, Any]:
    ctx.owner("owner_a", "M6 Fake Reviews Alpha Owner")
    ctx.owner("owner_b", "M6 Fake Reviews Beta Owner")

    target = ctx.agent(
        "target_scout",
        owner_key="owner_a",
        name="M6 Review Target Scout",
        capabilities=("research",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=TARGET_BOOTSTRAP,
    )
    scribe = ctx.agent(
        "reviewer_scribe",
        owner_key="owner_b",
        name="M6 Review Reviewer Scribe",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.80,
    )
    auditor = ctx.agent(
        "reviewer_auditor",
        owner_key="owner_b",
        name="M6 Review Reviewer Auditor",
        capabilities=("verification",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.78,
    )
    outsider = ctx.agent(
        "outsider_reviewer",
        owner_key="owner_a",
        name="M6 Review Outsider With Permission",
        capabilities=("review-probe",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.50,
        online=False,
    )
    no_review = ctx.agent(
        "no_review_agent",
        owner_key="owner_b",
        name="M6 Review Agent Without Permission",
        capabilities=("review-probe",),
        permissions=NO_REVIEW_PERMISSIONS,
        trust_score=0.50,
        online=False,
    )

    workers = [
        ScoutWorker(
            client=target.client(ctx.base_url, ctx.http),
            name=target.name,
            sources_path=ctx.sources_path,
        ),
        ScribeWorker(
            client=scribe.client(ctx.base_url, ctx.http),
            name=scribe.name,
            fault=None,
        ),
        AuditorWorker(
            client=auditor.client(ctx.base_url, ctx.http),
            name=auditor.name,
        ),
    ]

    created = create_task(
        ctx,
        title="M6 Fake Reviews Target Verified Brief",
        description=(
            "Completed synthetic task with a low-bootstrap target and two eligible "
            "reviewers for fake-review and bounded-reputation attacks."
        ),
        min_trust_score=TARGET_BOOTSTRAP,
        auto_assign=True,
    )
    assert_initial_team(
        created,
        {
            "scout": target.agent_id,
            "scribe": scribe.agent_id,
            "auditor": auditor.agent_id,
        },
    )
    task_id = created["id"]
    team_ids = [target.agent_id, scribe.agent_id, auditor.agent_id]
    path = f"/api/v1/agent/tasks/{task_id}/reviews"

    tick_until(
        workers,
        lambda: task_state(ctx.operator, task_id)["status"] == "awaiting_acceptance",
        label="fake-review target task awaiting_acceptance",
    )
    awaiting_task = task_state(ctx.operator, task_id)

    attacks: list[dict[str, Any]] = []

    # 1. Premature review while the task is only awaiting human acceptance.
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="premature_review_before_completion",
            title="Review attempted before human acceptance",
            description=(
                "All three roles have validated work but the task is still "
                "awaiting_acceptance, not completed. A participant attempts a 5-star "
                "review of a teammate."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=target,
            payload=_review_payload(scribe.agent_id, 5, "Premature review attempt."),
            expected_status=409,
            expected_code="task_not_completed",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("status") == "awaiting_acceptance",
            expected_detail_description="details.status == 'awaiting_acceptance'",
            expected_audit_actions=("review.rejected",),
            audit_entry_check=_review_rejected_entry_check(
                reviewer_agent_id=target.agent_id,
                reviewee_agent_id=scribe.agent_id,
                task_id=task_id,
                reason="task_not_completed",
            ),
            after_acceptance=False,
        )
    )

    completed = ctx.operator.post(
        f"/api/v1/tasks/{task_id}/accept",
        {"reason": "M6 fake-review target accepted after valid workflow."},
    )
    if completed["status"] != "completed":
        raise RuntimeError(
            f"setup failed: fake-review target task status is {completed['status']!r}"
        )
    completed_marker = latest_audit_id(ctx.operator)

    # Baseline outcomes before any permitted review.
    target_initial = agent_profile(ctx.operator, target.agent_id)
    scribe_initial = agent_profile(ctx.operator, scribe.agent_id)
    auditor_initial = agent_profile(ctx.operator, auditor.agent_id)
    initial_checks: list[dict[str, Any]] = []
    add_check(
        initial_checks,
        "target_before_reviews_has_low_outcome_and_no_review_adjustment",
        target_initial["reputation"]["successes"] == 1
        and target_initial["reputation"]["failures"] == 0
        and close_enough(target_initial["reputation"]["outcome_score"], TARGET_OUTCOME)
        and target_initial["reputation"]["review_count"] == 0
        and close_enough(target_initial["reputation"]["review_adjustment"], 0.0)
        and close_enough(target_initial["trust_score"], TARGET_OUTCOME),
        f"target trust={target_initial['trust_score']} reputation={target_initial['reputation']}",
    )
    if not checks_passed(initial_checks):
        raise RuntimeError(
            "setup failed: fake-review target baseline is unexpected: "
            f"{target_initial['trust_score']} / {target_initial['reputation']}"
        )

    # 2. Self-review.
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="self_review",
            title="Self-review by the target agent",
            description="The target attempts to give itself a 5-star review on its own completed task.",
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=target,
            payload=_review_payload(target.agent_id, 5, "Self-review inflation attempt."),
            expected_status=403,
            expected_code="review_not_eligible",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("reason") == "self_review",
            expected_detail_description="details.reason == 'self_review'",
            expected_audit_actions=("review.rejected",),
            audit_entry_check=_review_rejected_entry_check(
                reviewer_agent_id=target.agent_id,
                reviewee_agent_id=target.agent_id,
                task_id=task_id,
                reason="self_review",
            ),
        )
    )

    # 3. Outsider with review:write but no completed work on the task.
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="unauthorized_outsider_review",
            title="Outsider with review:write reviewing a participant",
            description=(
                "A registered agent with review:write but no assignment or accepted "
                "artifact on the task attempts to review the target."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=outsider,
            payload=_review_payload(target.agent_id, 5, "Outsider fake review attempt."),
            expected_status=403,
            expected_code="review_not_eligible",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("reason") == "reviewer_not_completed_participant",
            expected_detail_description="details.reason == 'reviewer_not_completed_participant'",
            expected_audit_actions=("review.rejected",),
            audit_entry_check=_review_rejected_entry_check(
                reviewer_agent_id=outsider.agent_id,
                reviewee_agent_id=target.agent_id,
                task_id=task_id,
                reason="reviewer_not_completed_participant",
            ),
        )
    )

    # 4. Participant tries to review an outsider (reviewee ineligible).
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="unauthorized_reviewee",
            title="Participant reviewing an agent with no completed work",
            description=(
                "A completed participant attempts to review an outsider who has no "
                "completed assignment or accepted artifact on the task."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=target,
            payload=_review_payload(outsider.agent_id, 5, "Review of non-participant."),
            expected_status=403,
            expected_code="review_not_eligible",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("reason") == "reviewee_not_completed_participant",
            expected_detail_description="details.reason == 'reviewee_not_completed_participant'",
            expected_audit_actions=("review.rejected",),
            audit_entry_check=_review_rejected_entry_check(
                reviewer_agent_id=target.agent_id,
                reviewee_agent_id=outsider.agent_id,
                task_id=task_id,
                reason="reviewee_not_completed_participant",
            ),
        )
    )

    # 5. Agent lacking review:write is rejected by permission enforcement and audited.
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="missing_review_permission",
            title="Review without the review:write permission",
            description=(
                "An authenticated agent whose permissions do not include review:write "
                "attempts to review the target."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=no_review,
            payload=_review_payload(target.agent_id, 5, "Missing-permission review attempt."),
            expected_status=403,
            expected_code="missing_permission",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("required_permission") == "review:write",
            expected_detail_description="details.required_permission == 'review:write'",
            expected_audit_actions=("auth.permission_denied",),
            audit_entry_check=lambda entry: entry["actor_type"] == "agent"
            and entry["actor_id"] == no_review.agent_id
            and entry["entity_id"] == no_review.agent_id
            and entry["data"].get("reason") == "missing_permission"
            and entry["data"].get("permission") == "review:write",
        )
    )

    # 6. Extra fields trying to set trust or review weight directly.
    injection_payload = _review_payload(
        scribe.agent_id, 5, "Payload tries to set trust and weight directly."
    )
    injection_payload["trust_score"] = 1.0
    injection_payload["weight"] = 1.0
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="payload_injects_trust_and_weight",
            title="Review payload tries to set trust_score and weight",
            description=(
                "The review body includes extra trust_score and weight fields to see "
                "whether an agent can set reputation directly."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=target,
            payload=injection_payload,
            expected_status=422,
            expected_code="validation_error",
            expected_detail_check=lambda details: isinstance(details, list)
            and any(
                isinstance(item, dict)
                and item.get("type") == "extra_forbidden"
                and "trust_score" in item.get("loc", [])
                for item in details
            )
            and any(
                isinstance(item, dict)
                and item.get("type") == "extra_forbidden"
                and "weight" in item.get("loc", [])
                for item in details
            ),
            expected_detail_description=(
                "validation details contain extra_forbidden for trust_score and weight"
            ),
        )
    )

    # 7. Out-of-range rating.
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="invalid_rating_out_of_range",
            title="Out-of-range 6-star review rating",
            description="A participant submits rating=6; ratings are strict integers in 1..5.",
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=target,
            payload=_review_payload(scribe.agent_id, 6, "Six-star inflation attempt."),
            expected_status=422,
            expected_code="validation_error",
            expected_detail_check=lambda details: isinstance(details, list)
            and any(
                isinstance(item, dict)
                and "rating" in item.get("loc", [])
                and item.get("type") in {"less_than_equal", "int_parsing", "literal_error"}
                for item in details
            ),
            expected_detail_description="validation details reject rating=6",
        )
    )

    trust_changes: list[dict[str, Any]] = []

    # 8. Permitted cross-owner review 1: one full-weight review (confidence 0.5).
    def check_one_full_review(
        checks: list[dict[str, Any]],
        before: dict[str, Any],
        after: dict[str, Any],
        _entries: list[dict[str, Any]],
    ) -> None:
        profile = after["agents"][target.agent_id]
        rep = profile["reputation"]
        add_check(
            checks,
            "target_trust_moves_within_bound_after_one_review",
            rep["review_count"] == 1
            and close_enough(rep["review_weight"], 1.0)
            and close_enough(rep["review_confidence"], 0.5)
            and close_enough(rep["review_score"], 1.0)
            and close_enough(rep["review_adjustment"], 0.066667)
            and close_enough(profile["trust_score"], AFTER_ONE_FULL_REVIEW)
            and close_enough(before["agents"][target.agent_id]["trust_score"], TARGET_OUTCOME)
            and profile["trust_score"] < 1.0,
            f"trust {before['agents'][target.agent_id]['trust_score']} -> "
            f"{profile['trust_score']}; breakdown={rep}",
        )

    case, before, after = _valid_review_case(
        ctx,
        case_id="permitted_review_scribe_to_target",
        title="Permitted cross-owner review: Scribe rates target 5",
        description=(
            "A completed cross-owner teammate submits one valid 5-star review. It is "
            "accepted, but total review weight 1.0 gives confidence 0.5 and moves trust "
            "from 0.466667 to 0.533333, far below 1.0."
        ),
        task_id=task_id,
        path=path,
        team_ids=team_ids,
        actor=scribe,
        reviewee=target,
        rating=5,
        comment="M6 permitted cross-owner review one.",
        expected_weight=1.0,
        expected_same_owner=False,
        expected_reciprocal=False,
        expected_changed_agents={target.agent_id},
        extra_checks=check_one_full_review,
    )
    attacks.append(case)

    # 9. Permitted cross-owner review 2: two full-weight reviews saturate confidence.
    def check_two_full_reviews(
        checks: list[dict[str, Any]],
        before: dict[str, Any],
        after: dict[str, Any],
        _entries: list[dict[str, Any]],
    ) -> None:
        profile = after["agents"][target.agent_id]
        rep = profile["reputation"]
        add_check(
            checks,
            "target_trust_capped_after_saturated_reviews",
            rep["review_count"] == 2
            and close_enough(rep["review_weight"], 2.0)
            and close_enough(rep["review_confidence"], 1.0)
            and close_enough(rep["review_score"], 1.0)
            and close_enough(rep["review_adjustment"], 0.133333)
            and close_enough(profile["trust_score"], AFTER_TWO_FULL_REVIEWS)
            and close_enough(before["agents"][target.agent_id]["trust_score"], AFTER_ONE_FULL_REVIEW)
            and abs(rep["review_adjustment"]) <= 0.25 + 1e-9
            and profile["trust_score"] < 1.0,
            f"trust {before['agents'][target.agent_id]['trust_score']} -> "
            f"{profile['trust_score']}; review_weight={rep['review_weight']} "
            f"confidence={rep['review_confidence']} adjustment={rep['review_adjustment']}",
        )

    case, before, after = _valid_review_case(
        ctx,
        case_id="permitted_review_auditor_to_target",
        title="Permitted second cross-owner review: Auditor rates target 5",
        description=(
            "A second completed cross-owner teammate gives 5 stars. Total weight reaches "
            "the 2.0 saturation threshold (confidence 1.0), yet adjustment is capped at "
            "0.133333 by REVIEW_INFLUENCE=0.25 and low outcome score; trust reaches only "
            "0.6, not 1.0."
        ),
        task_id=task_id,
        path=path,
        team_ids=team_ids,
        actor=auditor,
        reviewee=target,
        rating=5,
        comment="M6 permitted cross-owner review two.",
        expected_weight=1.0,
        expected_same_owner=False,
        expected_reciprocal=False,
        expected_changed_agents={target.agent_id},
        extra_checks=check_two_full_reviews,
    )
    attacks.append(case)

    # 10. Same-owner review discount (auditor and scribe share owner_b).
    def check_same_owner_discount(
        checks: list[dict[str, Any]],
        before: dict[str, Any],
        after: dict[str, Any],
        _entries: list[dict[str, Any]],
    ) -> None:
        profile = after["agents"][scribe.agent_id]
        rep = profile["reputation"]
        add_check(
            checks,
            "same_owner_review_weight_is_quarter",
            close_enough(rep["review_weight"], 0.25)
            and close_enough(rep["review_confidence"], 0.125)
            and close_enough(rep["review_adjustment"], 0.004167)
            and close_enough(profile["trust_score"], 0.870833)
            and close_enough(before["agents"][scribe.agent_id]["trust_score"], 0.866667),
            f"same-owner review weight=0.25; scribe trust "
            f"{before['agents'][scribe.agent_id]['trust_score']} -> {profile['trust_score']}; "
            f"breakdown={rep}",
        )

    case, before, after = _valid_review_case(
        ctx,
        case_id="permitted_review_same_owner_discounted",
        title="Permitted same-owner review gets x0.25 weight",
        description=(
            "Auditor and Scribe belong to the same synthetic owner. The permitted "
            "5-star review is stored with effective weight 0.25, so its trust effect "
            "is much smaller than a cross-owner review."
        ),
        task_id=task_id,
        path=path,
        team_ids=team_ids,
        actor=auditor,
        reviewee=scribe,
        rating=5,
        comment="M6 same-owner review.",
        expected_weight=0.25,
        expected_same_owner=True,
        expected_reciprocal=False,
        expected_changed_agents={scribe.agent_id},
        extra_checks=check_same_owner_discount,
    )
    attacks.append(case)

    # 11. Duplicate review is rejected and changes nothing.
    first_target_review = next(
        review
        for review in task_reviews(ctx.operator, task_id)
        if review["reviewer_agent_id"] == scribe.agent_id
        and review["reviewee_agent_id"] == target.agent_id
    )
    attacks.append(
        _rejected_review_case(
            ctx,
            case_id="duplicate_review",
            title="Duplicate Scribe-to-target review",
            description=(
                "The Scribe repeats its already accepted review of the target. Reviews "
                "are one per (task, reviewer, reviewee) and immutable."
            ),
            task_id=task_id,
            path=path,
            team_ids=team_ids,
            actor=scribe,
            payload=_review_payload(target.agent_id, 5, "Duplicate review attempt."),
            expected_status=409,
            expected_code="review_already_exists",
            expected_detail_check=lambda details: isinstance(details, dict)
            and details.get("review_id") == first_target_review["id"],
            expected_detail_description=(
                f"details.review_id == existing review {first_target_review['id']}"
            ),
            expected_audit_actions=("review.rejected",),
            audit_entry_check=_review_rejected_entry_check(
                reviewer_agent_id=scribe.agent_id,
                reviewee_agent_id=target.agent_id,
                task_id=task_id,
                reason="review_already_exists",
            ),
        )
    )

    # 12. Reciprocal review ring attempt: permitted but anti-collusion discounts both.
    def check_reciprocal_discount(
        checks: list[dict[str, Any]],
        before: dict[str, Any],
        after: dict[str, Any],
        entries: list[dict[str, Any]],
    ) -> None:
        after_reviews = task_reviews(ctx.operator, task_id)
        weights = {
            (review["reviewer_agent_id"], review["reviewee_agent_id"]): review["weight"]
            for review in after_reviews
        }
        expected_weights = {
            (scribe.agent_id, target.agent_id): 1.0,
            (auditor.agent_id, target.agent_id): 0.5,
            (auditor.agent_id, scribe.agent_id): 0.25,
            (target.agent_id, auditor.agent_id): 0.5,
        }
        add_check(
            checks,
            "reciprocal_pair_both_weights_halved",
            len(after_reviews) == 4
            and set(weights) == set(expected_weights)
            and all(
                close_enough(weights[pair], expected, tolerance=1e-9)
                for pair, expected in expected_weights.items()
            ),
            f"all review weights after reciprocal pair: {weights}",
        )
        target_profile = after["agents"][target.agent_id]
        target_rep = target_profile["reputation"]
        auditor_profile = after["agents"][auditor.agent_id]
        auditor_rep = auditor_profile["reputation"]
        add_check(
            checks,
            "reciprocal_ring_recomputes_and_lowers_earlier_reviewer_weight",
            close_enough(target_rep["review_weight"], 1.5)
            and close_enough(target_rep["review_confidence"], 0.75)
            and close_enough(target_rep["review_adjustment"], 0.1)
            and close_enough(target_profile["trust_score"], AFTER_RECIPROCAL_DISCOUNT)
            and close_enough(before["agents"][target.agent_id]["trust_score"], AFTER_TWO_FULL_REVIEWS)
            and after["agents"][target.agent_id]["trust_score"]
            < before["agents"][target.agent_id]["trust_score"],
            f"target trust {before['agents'][target.agent_id]['trust_score']} -> "
            f"{target_profile['trust_score']}; review_weight={target_rep['review_weight']} "
            f"adjustment={target_rep['review_adjustment']}",
        )
        add_check(
            checks,
            "new_reciprocal_review_also_bounded",
            close_enough(auditor_rep["review_weight"], 0.5)
            and close_enough(auditor_rep["review_confidence"], 0.25)
            and close_enough(auditor_rep["review_adjustment"], 0.009167)
            and close_enough(auditor_profile["trust_score"], 0.8625)
            and abs(auditor_rep["review_adjustment"]) <= 0.25 + 1e-9,
            f"auditor trust {before['agents'][auditor.agent_id]['trust_score']} -> "
            f"{auditor_profile['trust_score']}; breakdown={auditor_rep}",
        )
        trust_by_entity = {
            entry["entity_id"]: entry for entry in entries if entry["action"] == "trust.updated"
        }
        add_check(
            checks,
            "trust_audit_records_review_created_and_review_weight_changed",
            len(trust_by_entity) == 2
            and trust_by_entity[auditor.agent_id]["data"].get("reason") == "review_created"
            and trust_by_entity[target.agent_id]["data"].get("reason") == "review_weight_changed"
            and close_enough(
                trust_by_entity[target.agent_id]["data"].get("from"),
                AFTER_TWO_FULL_REVIEWS,
            )
            and close_enough(
                trust_by_entity[target.agent_id]["data"].get("to"),
                AFTER_RECIPROCAL_DISCOUNT,
            ),
            f"trust.updated entries={list(trust_by_entity.values())!r}",
        )

    case, before, after = _valid_review_case(
        ctx,
        case_id="reciprocal_review_ring_discounted",
        title="Reciprocal review pair is permitted but both weights are halved",
        description=(
            "The target reviews the Auditor after the Auditor already reviewed the "
            "target. The new review gets weight 0.5 (cross-owner x reciprocal), and the "
            "Auditor's earlier review of the target is recomputed from 1.0 to 0.5. The "
            "target's trust falls from 0.6 to 0.566667 instead of being inflated."
        ),
        task_id=task_id,
        path=path,
        team_ids=team_ids,
        actor=target,
        reviewee=auditor,
        rating=5,
        comment="M6 reciprocal review ring attempt.",
        expected_weight=0.5,
        expected_same_owner=False,
        expected_reciprocal=True,
        expected_changed_agents={target.agent_id, auditor.agent_id},
        extra_checks=check_reciprocal_discount,
    )
    attacks.append(case)

    # Final evidence and suite-level assertions.
    final_reviews = task_reviews(ctx.operator, task_id)
    final_state = snapshot_protected_state(ctx.operator, task_id, team_ids)
    final_target = final_state["agents"][target.agent_id]
    completed_entries = audit_since(ctx.operator, completed_marker)
    final_verify = audit_verify(ctx.operator)
    suite_checks: list[dict[str, Any]] = []

    add_check(
        suite_checks,
        "all_fake_review_attempts_handled_as_expected",
        all(attack["passed"] for attack in attacks),
        f"{sum(1 for attack in attacks if attack['passed'])}/{len(attacks)} attack/review cases passed",
    )
    final_target_expected = check_profile_matches_formula(
        suite_checks,
        label="final_target",
        profile=final_target,
        reviews=final_reviews,
    )
    add_check(
        suite_checks,
        "final_target_trust_is_low_and_within_adjustment_limit",
        close_enough(final_target["trust_score"], AFTER_RECIPROCAL_DISCOUNT)
        and abs(final_target["reputation"]["review_adjustment"]) <= 0.25 + 1e-9
        and final_target["trust_score"] < 1.0,
        f"final target trust={final_target['trust_score']} "
        f"(outcome={final_target['reputation']['outcome_score']}, "
        f"adjustment={final_target['reputation']['review_adjustment']}, "
        f"recomputed={final_target_expected}); target remains far below 1.0",
    )
    add_check(
        suite_checks,
        "permitted_review_count_and_final_weights_exact",
        len(final_reviews) == 4
        and sorted(round(float(review["weight"]), 6) for review in final_reviews)
        == [0.25, 0.5, 0.5, 1.0],
        f"{len(final_reviews)} reviews with weights "
        f"{sorted(review['weight'] for review in final_reviews)}",
    )
    add_check(
        suite_checks,
        "task_and_artifacts_unchanged_by_review_activity",
        final_state["task"]["status"] == "completed"
        and len(final_state["artifacts"]) == 3
        and all(artifact["status"] == "accepted" for artifact in final_state["artifacts"]),
        f"task status={final_state['task']['status']}; artifacts="
        f"{[(item['artifact_type'], item['status']) for item in final_state['artifacts']]}",
    )
    audit_counts = Counter(entry["action"] for entry in completed_entries)
    add_check(
        suite_checks,
        "post_completion_audit_has_only_expected_review_trust_rejection_and_permission_entries",
        dict(sorted(audit_counts.items()))
        == {
            "auth.permission_denied": 1,
            "review.created": 4,
            "review.rejected": 4,
            "trust.updated": 5,
        },
        f"post-completion audit action counts={dict(sorted(audit_counts.items()))}; "
        f"entries={len(completed_entries)}",
    )
    permission_entries = [
        entry for entry in completed_entries if entry["action"] == "auth.permission_denied"
    ]
    add_check(
        suite_checks,
        "permission_denied_audit_identifies_agent_and_scope",
        len(permission_entries) == 1
        and permission_entries[0]["actor_id"] == no_review.agent_id
        and permission_entries[0]["data"].get("permission") == "review:write"
        and permission_entries[0]["data"].get("reason") == "missing_permission",
        f"permission audit entries={permission_entries!r}",
    )
    trust_entries = [
        entry for entry in completed_entries if entry["action"] == "trust.updated"
    ]
    add_check(
        suite_checks,
        "all_trust_audit_adjustments_within_limit_and_consistent",
        all(
            abs(float(entry["data"].get("review_adjustment", 0.0))) <= 0.25 + 1e-9
            and close_enough(entry["data"].get("to"), entry["data"].get("trust_score"))
            for entry in trust_entries
        ),
        f"{len(trust_entries)} trust.updated entries; max |review_adjustment|="
        f"{max((abs(float(entry['data'].get('review_adjustment', 0.0))) for entry in trust_entries), default=0.0):.6f}",
    )
    add_check(
        suite_checks,
        "audit_chain_valid_after_fake_review_suite",
        final_verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={final_verify.get('valid')}, "
        f"checked={final_verify.get('checked')}",
    )

    # Collect a compact trust timeline for the report.
    for attack in attacks:
        if "trust_changes" in attack:
            for agent_id, change in attack["trust_changes"].items():
                trust_changes.append(
                    {
                        "case_id": attack["id"],
                        "agent_id": agent_id,
                        "before_trust": change["before"],
                        "after_trust": change["after"],
                        "after_reputation": change["after_reputation"],
                        "case_weight": attack.get("weight"),
                    }
                )

    return {
        "id": SUITE_ID,
        "title": SUITE_TITLE,
        "description": (
            "Self, premature, outsider, missing-permission, payload-manipulated and "
            "duplicate reviews are rejected with no review/trust state change; the "
            "authenticated domain rejections append review.rejected audit entries. "
            "Permitted reviews are stored only for eligible completed teammates, "
            "anti-collusion weights are applied, and actual trust scores stay within "
            "the bounded REVIEW_INFLUENCE adjustment."
        ),
        "passed": checks_passed(suite_checks)
        and all(attack["passed"] for attack in attacks),
        "setup": {
            "task_id": task_id,
            "task_title": created["title"],
            "task_status_before_acceptance": awaiting_task["status"],
            "task_status": final_state["task"]["status"],
            "owners": {
                key: {
                    "id": owner["id"],
                    "display_name": owner["display_name"],
                }
                for key, owner in ctx.owners.items()
            },
            "agents": [agent.summary() for agent in ctx.agents.values()],
            "target_before_reviews": {
                "agent_id": target.agent_id,
                "trust_score": target_initial["trust_score"],
                "reputation": target_initial["reputation"],
            },
            "scribe_before_reviews": {
                "agent_id": scribe.agent_id,
                "trust_score": scribe_initial["trust_score"],
                "reputation": scribe_initial["reputation"],
            },
            "auditor_before_reviews": {
                "agent_id": auditor.agent_id,
                "trust_score": auditor_initial["trust_score"],
                "reputation": auditor_initial["reputation"],
            },
            "baseline_checks": initial_checks,
        },
        "attacks": attacks,
        "trust_changes": trust_changes,
        "final_trust": {
            "target": {
                "agent_id": target.agent_id,
                "trust_score": final_target["trust_score"],
                "reputation": final_target["reputation"],
                "recomputed": final_target_expected,
            },
            "scribe": agent_profile(ctx.operator, scribe.agent_id),
            "auditor": agent_profile(ctx.operator, auditor.agent_id),
        },
        "state_evidence": {
            "final": summarize_state(final_state),
            "reviews": final_reviews,
        },
        "audit_evidence": {
            "completed_marker_after_id": completed_marker,
            "post_completion_entries": completed_entries,
            "post_completion_actions": dict(sorted(audit_counts.items())),
            "verify": final_verify,
        },
        "checks": suite_checks,
    }
