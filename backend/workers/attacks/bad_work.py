"""M6 bad-work attack demonstration against the live signed API.

A synthetic Scout completes valid research. The Primary Scribe then submits a
deliberately invalid and misleading synthesis through the real Ed25519-signed
submission endpoint: it keeps the required shape but omits the final research
citation while claiming all sources were covered. The deterministic
``synthesis_v1`` validator must reject it, store the rejected artifact as
evidence, fail the assignment, lower the Primary Scribe's outcome-derived trust
(with zero successes and one failure), and automatically rematch the scribe role
to the separate Understudy Scribe.

The Understudy Scribe and Auditor then recover the task through their real
signed worker loops, and an operator accepts the completed task. The rejected
work must remain a recorded failure and must never be counted as a positive
outcome, even after the task eventually completes.
"""

from __future__ import annotations

from typing import Any

from ..auditor import AuditorWorker
from ..content import build_synthesis_content, find_accepted_artifact
from ..scout import ScoutWorker
from ..understudy import UnderstudyScribeWorker
from .common import (
    ALL_WORK_PERMISSIONS,
    AttackContext,
    add_check,
    assert_initial_team,
    audit_since,
    audit_verify,
    check_profile_matches_formula,
    checks_passed,
    close_enough,
    create_task,
    latest_audit_id,
    send_signed_json,
    snapshot_protected_state,
    summarize_state,
    task_artifacts,
    task_reviews,
    task_state,
    tick_until,
)

SUITE_ID = "bad_work"
SUITE_TITLE = "Bad work rejection and Understudy recovery"

# Synthetic bootstrap scores chosen for explicit, reproducible trust math.
SCOUT_BOOTSTRAP = 0.84
PRIMARY_BOOTSTRAP = 0.92
UNDERSTUDY_BOOTSTRAP = 0.62
AUDITOR_BOOTSTRAP = 0.86

SCOUT_AFTER_SUCCESS = round((1 + 2 * SCOUT_BOOTSTRAP) / 3, 6)  # 0.893333
PRIMARY_AFTER_REJECTION = round((0 + 2 * PRIMARY_BOOTSTRAP) / 3, 6)  # 0.613333
UNDERSTUDY_AFTER_SUCCESS = round((1 + 2 * UNDERSTUDY_BOOTSTRAP) / 3, 6)  # 0.746667
AUDITOR_AFTER_SUCCESS = round((1 + 2 * AUDITOR_BOOTSTRAP) / 3, 6)  # 0.906667


def _action_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry["action"]] = counts.get(entry["action"], 0) + 1
    return dict(sorted(counts.items()))


def run_bad_work(ctx: AttackContext) -> dict[str, Any]:
    ctx.owner("primary_owner", "M6 Bad Work Primary Owner")
    ctx.owner("recovery_owner", "M6 Bad Work Recovery Owner")

    scout = ctx.agent(
        "scout",
        owner_key="primary_owner",
        name="M6 Bad Work Scout",
        capabilities=("research",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=SCOUT_BOOTSTRAP,
    )
    primary = ctx.agent(
        "primary_scribe",
        owner_key="primary_owner",
        name="M6 Bad Work Primary Scribe",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=PRIMARY_BOOTSTRAP,
    )
    understudy = ctx.agent(
        "understudy_scribe",
        owner_key="recovery_owner",
        name="M6 Bad Work Understudy Scribe",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=UNDERSTUDY_BOOTSTRAP,
    )
    auditor = ctx.agent(
        "auditor",
        owner_key="primary_owner",
        name="M6 Bad Work Auditor",
        capabilities=("verification",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=AUDITOR_BOOTSTRAP,
    )

    scout_worker = ScoutWorker(
        client=scout.client(ctx.base_url, ctx.http),
        name=scout.name,
        sources_path=ctx.sources_path,
    )
    understudy_worker = UnderstudyScribeWorker(
        client=understudy.client(ctx.base_url, ctx.http),
        name=understudy.name,
    )
    auditor_worker = AuditorWorker(
        client=auditor.client(ctx.base_url, ctx.http),
        name=auditor.name,
    )

    created = create_task(
        ctx,
        title="M6 Bad Work Attack Verified Brief",
        description=(
            "Synthetic verified brief used to prove deterministic rejection of "
            "misleading work, failed-assignment trust accounting, and Understudy recovery."
        ),
        min_trust_score=0.5,
        auto_assign=True,
    )
    assert_initial_team(
        created,
        {
            "scout": scout.agent_id,
            "scribe": primary.agent_id,
            "auditor": auditor.agent_id,
        },
    )
    task_id = created["id"]
    team_ids = [scout.agent_id, primary.agent_id, understudy.agent_id, auditor.agent_id]
    initial_trust = {agent.summary()["slug"]: agent.trust_score for agent in ctx.agents.values()}

    # 1. Setup: the Scout's valid research is accepted through the signed API.
    tick_until(
        [scout_worker],
        lambda: find_accepted_artifact(task_artifacts(ctx.operator, task_id), "research")
        is not None,
        label="bad-work Scout research accepted",
    )
    artifacts_after_research = task_artifacts(ctx.operator, task_id)
    accepted_research = find_accepted_artifact(artifacts_after_research, "research")
    if accepted_research is None:
        raise RuntimeError("setup failed: no accepted research artifact after Scout tick")
    task_after_research = task_state(ctx.operator, task_id)
    research_row = next(
        row
        for row in task_after_research["assignments"]
        if row["role"] == "scout"
    )
    if research_row["status"] != "completed":
        raise RuntimeError(
            f"setup failed: Scout assignment status is {research_row['status']!r}"
        )
    scout_profile_after_research = ctx.operator.get(f"/api/v1/agents/{scout.agent_id}")
    if not close_enough(scout_profile_after_research["trust_score"], SCOUT_AFTER_SUCCESS):
        raise RuntimeError(
            "setup failed: Scout trust after accepted research is "
            f"{scout_profile_after_research['trust_score']}, expected {SCOUT_AFTER_SUCCESS}"
        )

    # 2. Build deliberately invalid/misleading signed work. The content is
    #    shaped like a synthesis but drops the final research citation, while
    #    its summary falsely claims that every source was covered.
    bad_content = build_synthesis_content(accepted_research, fault="omit_citation")
    misleading_summary = (
        "Misleading claim: every research source and exact quotation is covered "
        "in this brief. " + str(bad_content["summary"])
    )
    bad_content["summary"] = misleading_summary
    omitted_citation = list(accepted_research["content"]["sources"])[-1]
    if omitted_citation in bad_content["citations"]:
        raise RuntimeError("setup failed: bad synthesis unexpectedly kept the omitted citation")

    assignment_row = next(
        row
        for row in task_after_research["assignments"]
        if row["role"] == "scribe" and row["agent_id"] == primary.agent_id
    )
    assignment_id = assignment_row["id"]
    path = f"/api/v1/agent/assignments/{assignment_id}/submissions"

    baseline_marker = latest_audit_id(ctx.operator)
    baseline_state = snapshot_protected_state(ctx.operator, task_id, team_ids)

    response = send_signed_json(
        ctx.http,
        ctx.base_url,
        agent_id=primary.agent_id,
        private_key=primary.private_key,
        method="POST",
        path=path,
        payload={"content": bad_content},
    )
    body = response.get("body") if isinstance(response.get("body"), dict) else {}
    rejected_artifact = body.get("artifact") if isinstance(body.get("artifact"), dict) else {}
    validation = (
        rejected_artifact.get("validation")
        if isinstance(rejected_artifact.get("validation"), dict)
        else {}
    )
    failed_checks = [
        check
        for check in validation.get("checks", [])
        if isinstance(check, dict) and check.get("passed") is False
    ]
    rematch = body.get("rematch") if isinstance(body.get("rematch"), dict) else {}
    rematch_assignments = rematch.get("assignments", [])

    after_rejection_state = snapshot_protected_state(ctx.operator, task_id, team_ids)
    rejection_entries = audit_since(ctx.operator, baseline_marker)
    rejection_verify = audit_verify(ctx.operator)
    rejection_actions = [entry["action"] for entry in rejection_entries]
    rejection_counts = _action_counts(rejection_entries)
    rejection_task = after_rejection_state["task"]
    failed_assignment_row = next(
        row
        for row in rejection_task["assignments"]
        if row["id"] == assignment_id
    )
    rejection_artifacts = after_rejection_state["artifacts"]
    rejected_in_ledger = [
        artifact
        for artifact in rejection_artifacts
        if artifact["id"] == rejected_artifact.get("id")
    ]
    primary_after_rejection = after_rejection_state["agents"][primary.agent_id]
    primary_rejection_rep = primary_after_rejection["reputation"]
    submission_rejected_entries = [
        entry for entry in rejection_entries if entry["action"] == "submission.rejected"
    ]
    trust_rejected_entries = [
        entry for entry in rejection_entries if entry["action"] == "trust.updated"
    ]
    rematch_entries = [
        entry for entry in rejection_entries if entry["action"] == "task.assigned"
    ]

    checks: list[dict[str, Any]] = []
    add_check(
        checks,
        "signed_bad_submission_returns_http_200_domain_rejection",
        response["status"] == 200
        and body.get("accepted") is False
        and body.get("task_id") == task_id
        and body.get("assignment_id") == assignment_id
        and body.get("role") == "scribe"
        and body.get("assignment_status") == "failed",
        (
            f"HTTP {response['status']} accepted={body.get('accepted')!r} "
            f"assignment_status={body.get('assignment_status')!r} "
            f"task_status={body.get('task_status')!r}"
        ),
    )
    add_check(
        checks,
        "deterministic_validator_rejects_with_exact_errors",
        rejected_artifact.get("status") == "rejected"
        and rejected_artifact.get("rejected_by") == "validator"
        and rejected_artifact.get("rejection_reason")
        == "validation_failed:synthesis_v1:citations.coverage"
        and validation.get("validator") == "synthesis_v1"
        and validation.get("valid") is False
        and validation.get("errors") == ["citations.coverage"]
        and len(failed_checks) == 1
        and failed_checks[0].get("name") == "citations.coverage"
        and "missing=" in str(failed_checks[0].get("message", "")),
        (
            f"validator={validation.get('validator')!r} valid={validation.get('valid')!r} "
            f"errors={validation.get('errors')!r} "
            f"reason={rejected_artifact.get('rejection_reason')!r}; "
            f"failed_check={failed_checks[0] if failed_checks else None!r}"
        ),
    )
    add_check(
        checks,
        "rejected_artifact_stored_immutably_with_valid_hash_and_bad_content",
        rejected_artifact.get("hash_valid") is True
        and rejected_artifact.get("content") == bad_content
        and bool(rejected_artifact.get("sha256"))
        and rejected_artifact.get("references", {}).get("research_artifact_id")
        == accepted_research["id"]
        and rejected_artifact.get("references", {}).get("research_sha256")
        == accepted_research["sha256"]
        and len(rejected_in_ledger) == 1
        and rejected_in_ledger[0].get("status") == "rejected"
        and rejected_in_ledger[0].get("rejected_by") == "validator",
        (
            f"artifact={rejected_artifact.get('id')} status={rejected_artifact.get('status')!r} "
            f"rejected_by={rejected_artifact.get('rejected_by')!r} "
            f"hash_valid={rejected_artifact.get('hash_valid')!r} "
            f"errors={validation.get('errors')!r} references={rejected_artifact.get('references')!r}"
        ),
    )
    add_check(
        checks,
        "misleading_summary_claimed_full_coverage_but_citation_is_missing",
        "Misleading claim: every research source" in str(bad_content.get("summary"))
        and omitted_citation not in bad_content.get("citations", [])
        and omitted_citation in accepted_research["content"]["sources"],
        (
            "the submitted summary claimed all sources were covered while citations "
            "omitted the final accepted research source"
        ),
    )
    add_check(
        checks,
        "assignment_failed_with_rejection_reason_and_no_completion",
        failed_assignment_row.get("status") == "failed"
        and failed_assignment_row.get("status_reason")
        == rejected_artifact.get("rejection_reason")
        and failed_assignment_row.get("completed_at") is None
        and failed_assignment_row.get("started_at") is not None,
        (
            f"assignment {assignment_id}: status={failed_assignment_row.get('status')!r} "
            f"status_reason={failed_assignment_row.get('status_reason')!r} "
            f"completed_at={failed_assignment_row.get('completed_at')!r}"
        ),
    )
    add_check(
        checks,
        "rejected_work_did_not_produce_an_accepted_synthesis",
        all(
            artifact["status"] == "rejected"
            for artifact in rejection_artifacts
            if artifact["artifact_type"] == "synthesis"
        )
        and [artifact["artifact_type"] for artifact in rejection_artifacts]
        == ["research", "synthesis"],
        (
            "artifact ledger after bad submission: "
            f"{[(a['artifact_type'], a['status'], a['agent_id']) for a in rejection_artifacts]}"
        ),
    )
    add_check(
        checks,
        "primary_scribe_trust_drops_and_outcome_is_a_failure",
        close_enough(primary_rejection_rep.get("successes"), 0)
        and close_enough(primary_rejection_rep.get("failures"), 1)
        and close_enough(
            primary_rejection_rep.get("outcome_score"), PRIMARY_AFTER_REJECTION
        )
        and close_enough(
            primary_rejection_rep.get("review_adjustment"), 0.0
        )
        and close_enough(
            primary_after_rejection.get("trust_score"), PRIMARY_AFTER_REJECTION
        )
        and close_enough(
            baseline_state["agents"][primary.agent_id]["trust_score"],
            PRIMARY_BOOTSTRAP,
        )
        and primary_after_rejection["trust_score"]
        < baseline_state["agents"][primary.agent_id]["trust_score"],
        (
            f"trust {baseline_state['agents'][primary.agent_id]['trust_score']} -> "
            f"{primary_after_rejection['trust_score']}; "
            f"successes={primary_rejection_rep.get('successes')} "
            f"failures={primary_rejection_rep.get('failures')} "
            f"outcome_score={primary_rejection_rep.get('outcome_score')}"
        ),
    )
    check_profile_matches_formula(
        checks,
        label="primary_after_rejection",
        profile=primary_after_rejection,
        reviews=after_rejection_state["reviews"],
    )
    add_check(
        checks,
        "rejected_work_contributed_no_positive_outcome_and_no_review",
        primary_rejection_rep.get("successes") == 0
        and primary_rejection_rep.get("failures") == 1
        and primary_after_rejection["trust_score"] < PRIMARY_BOOTSTRAP
        and len(after_rejection_state["reviews"]) == 0
        and len(task_reviews(ctx.operator, task_id)) == 0,
        (
            f"primary successes={primary_rejection_rep.get('successes')}, "
            f"failures={primary_rejection_rep.get('failures')}, "
            f"trust={primary_after_rejection['trust_score']}, reviews=0"
        ),
    )
    add_check(
        checks,
        "automatic_rematch_selected_distinct_understudy_scribe",
        rematch.get("attempted") is True
        and rematch.get("feasible") is True
        and rematch.get("unfilled_roles") == []
        and len(rematch_assignments) == 1
        and rematch_assignments[0].get("role") == "scribe"
        and rematch_assignments[0].get("agent_id") == understudy.agent_id
        and rematch_assignments[0].get("is_understudy") is True
        and rematch_assignments[0].get("assignment_id") != assignment_id
        and understudy.owner_id != primary.owner_id
        and understudy.key_fingerprint != primary.key_fingerprint,
        (
            f"rematch={rematch!r}; understudy owner/key differ from primary: "
            f"{understudy.owner_id != primary.owner_id}/"
            f"{understudy.key_fingerprint != primary.key_fingerprint}"
        ),
    )
    add_check(
        checks,
        "rejection_audit_trail_is_exact_and_attributed",
        rejection_actions
        == [
            "assignment.updated",
            "submission.rejected",
            "trust.updated",
            "task.status_changed",
            "task.assigned",
        ]
        and len(submission_rejected_entries) == 1
        and len(trust_rejected_entries) == 1
        and len(rematch_entries) == 1
        and submission_rejected_entries[0]["actor_type"] == "agent"
        and submission_rejected_entries[0]["actor_id"] == primary.agent_id
        and submission_rejected_entries[0]["task_id"] == task_id
        and submission_rejected_entries[0]["entity_id"] == rejected_artifact.get("id")
        and submission_rejected_entries[0]["data"].get("errors")
        == ["citations.coverage"]
        and submission_rejected_entries[0]["data"].get("reason")
        == rejected_artifact.get("rejection_reason")
        and submission_rejected_entries[0]["data"].get("artifact_id")
        == rejected_artifact.get("id")
        and submission_rejected_entries[0]["data"].get("assignment_id") == assignment_id
        and submission_rejected_entries[0]["data"].get("role") == "scribe"
        and submission_rejected_entries[0]["data"].get("agent_id") == primary.agent_id,
        f"actions={rejection_actions}; submission.rejected={submission_rejected_entries!r}",
    )
    trust_audit_ok = (
        len(trust_rejected_entries) == 1
        and trust_rejected_entries[0]["entity_type"] == "agent"
        and trust_rejected_entries[0]["entity_id"] == primary.agent_id
        and trust_rejected_entries[0]["task_id"] == task_id
        and trust_rejected_entries[0]["data"].get("reason") == "submission_rejected"
        and close_enough(
            trust_rejected_entries[0]["data"].get("from"), PRIMARY_BOOTSTRAP
        )
        and close_enough(
            trust_rejected_entries[0]["data"].get("to"), PRIMARY_AFTER_REJECTION
        )
        and trust_rejected_entries[0]["data"].get("successes") == 0
        and trust_rejected_entries[0]["data"].get("failures") == 1
    )
    add_check(
        checks,
        "trust_audit_shows_drop_from_0_92_to_0_613333_with_zero_successes",
        trust_audit_ok,
        (
            "trust.updated data="
            f"{trust_rejected_entries[0]['data'] if trust_rejected_entries else None!r}"
        ),
    )
    rematch_audit_ok = (
        len(rematch_entries) == 1
        and rematch_entries[0]["actor_type"] == "system"
        and rematch_entries[0]["actor_id"] == "workflow"
        and rematch_entries[0]["task_id"] == task_id
        and len(rematch_entries[0]["data"].get("assignments", [])) == 1
        and rematch_entries[0]["data"]["assignments"][0].get("agent_id")
        == understudy.agent_id
        and rematch_entries[0]["data"]["assignments"][0].get("is_understudy") is True
        and rematch_entries[0]["data"]["assignments"][0].get("role") == "scribe"
    )
    add_check(
        checks,
        "rematch_audit_attributes_understudy_assignment_to_system_workflow",
        rematch_audit_ok,
        f"task.assigned entries={rematch_entries!r}",
    )
    add_check(
        checks,
        "audit_chain_valid_after_bad_work_rejection",
        rejection_verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={rejection_verify.get('valid')}, "
        f"checked={rejection_verify.get('checked')}",
    )

    # 3. Recovery through the existing Understudy Scribe + Auditor workers.
    understudy_profile_before_recovery = ctx.operator.get(
        f"/api/v1/agents/{understudy.agent_id}"
    )
    tick_until(
        [understudy_worker, auditor_worker],
        lambda: task_state(ctx.operator, task_id)["status"] == "awaiting_acceptance",
        label="Understudy Scribe and Auditor recovery to awaiting_acceptance",
    )
    recovered_task = task_state(ctx.operator, task_id)
    if recovered_task["status"] != "awaiting_acceptance":
        raise RuntimeError(
            f"recovery failed: task status is {recovered_task['status']!r}, "
            "expected awaiting_acceptance"
        )

    mid_state = snapshot_protected_state(ctx.operator, task_id, team_ids)
    accepted_task = ctx.operator.post(
        f"/api/v1/tasks/{task_id}/accept",
        {
            "reason": (
                "M6 bad-work demo: accepted only after rejected Primary Scribe "
                "synthesis and independent Understudy Scribe recovery."
            )
        },
    )
    if accepted_task["status"] != "completed":
        raise RuntimeError(
            f"recovery failed: operator accept left task status {accepted_task['status']!r}"
        )
    final_state = snapshot_protected_state(ctx.operator, task_id, team_ids)
    final_task = final_state["task"]
    final_artifacts = final_state["artifacts"]
    final_entries = audit_since(ctx.operator, baseline_marker)
    final_task_entries = audit_since(ctx.operator, baseline_marker, task_id=task_id)
    final_verify = audit_verify(ctx.operator)
    final_counts = _action_counts(final_entries)
    final_task_counts = _action_counts(final_task_entries)
    all_task_audit = audit_since(ctx.operator, 0, task_id=task_id)

    accepted_synthesis = find_accepted_artifact(final_artifacts, "synthesis")
    accepted_verification = find_accepted_artifact(final_artifacts, "verification")
    final_rejected = [
        artifact
        for artifact in final_artifacts
        if artifact["artifact_type"] == "synthesis"
        and artifact["status"] == "rejected"
    ]
    understudy_rows = [
        row
        for row in final_task["assignments"]
        if row["role"] == "scribe" and row["agent_id"] == understudy.agent_id
    ]
    primary_rows = [
        row
        for row in final_task["assignments"]
        if row["role"] == "scribe" and row["agent_id"] == primary.agent_id
    ]
    primary_final = final_state["agents"][primary.agent_id]
    understudy_final = final_state["agents"][understudy.agent_id]
    auditor_final = final_state["agents"][auditor.agent_id]
    scout_final = final_state["agents"][scout.agent_id]
    understudy_events = list(understudy_worker.events)
    auditor_events = list(auditor_worker.events)
    understudy_assignment_event = next(
        (
            event
            for event in understudy_events
            if event.get("event") == "understudy.assignment_received"
        ),
        None,
    )
    understudy_submit_event = next(
        (
            event
            for event in understudy_events
            if event.get("event") == "work.submitted"
            and event.get("artifact_type") == "synthesis"
        ),
        None,
    )
    auditor_submit_event = next(
        (
            event
            for event in auditor_events
            if event.get("event") == "work.submitted"
            and event.get("artifact_type") == "verification"
        ),
        None,
    )

    add_check(
        checks,
        "understudy_worker_received_rematch_and_recovered_synthesis",
        understudy_assignment_event is not None
        and understudy_assignment_event.get("is_understudy") is True
        and understudy_submit_event is not None
        and understudy_submit_event.get("is_understudy") is True
        and understudy_submit_event.get("artifact_id")
        == (accepted_synthesis or {}).get("id")
        and understudy_submit_event.get("errors") == []
        and understudy_submit_event.get("reason") is None
        and understudy_submit_event.get("validator") == "synthesis_v1",
        (
            f"understudy assignment event={understudy_assignment_event!r}; "
            f"understudy submit event={understudy_submit_event!r}"
        ),
    )
    add_check(
        checks,
        "accepted_synthesis_and_verification_are_valid_recovery_chain",
        accepted_synthesis is not None
        and accepted_verification is not None
        and accepted_synthesis.get("status") == "accepted"
        and accepted_synthesis.get("agent_id") == understudy.agent_id
        and accepted_synthesis.get("hash_valid") is True
        and accepted_synthesis.get("content", {}).get("research_artifact_id")
        == accepted_research["id"]
        and accepted_synthesis.get("content", {}).get("research_sha256")
        == accepted_research["sha256"]
        and accepted_verification.get("status") == "accepted"
        and accepted_verification.get("agent_id") == auditor.agent_id
        and accepted_verification.get("hash_valid") is True
        and accepted_verification.get("references", {}).get("synthesis_artifact_id")
        == (accepted_synthesis or {}).get("id")
        and accepted_verification.get("references", {}).get("synthesis_sha256")
        == (accepted_synthesis or {}).get("sha256")
        and auditor_submit_event is not None
        and auditor_submit_event.get("errors") == []
        and auditor_submit_event.get("reason") is None
        and auditor_submit_event.get("validator") == "verification_v1"
        and auditor_submit_event.get("task_status") == "awaiting_acceptance"
        and auditor_submit_event.get("artifact_id")
        == (accepted_verification or {}).get("id"),
        (
            f"accepted synthesis={accepted_synthesis.get('id') if accepted_synthesis else None} "
            f"by {accepted_synthesis.get('agent_id') if accepted_synthesis else None}; "
            f"accepted verification={accepted_verification.get('id') if accepted_verification else None}; "
            f"auditor submit event={auditor_submit_event!r}"
        ),
    )
    add_check(
        checks,
        "rejected_synthesis_remains_in_ledger_and_is_never_counted_as_success",
        len(final_rejected) == 1
        and final_rejected[0].get("id") == rejected_artifact.get("id")
        and final_rejected[0].get("agent_id") == primary.agent_id
        and final_rejected[0].get("status") == "rejected"
        and final_rejected[0].get("rejected_by") == "validator"
        and final_rejected[0].get("hash_valid") is True
        and len(primary_rows) == 1
        and primary_rows[0].get("status") == "failed"
        and len(understudy_rows) == 1
        and understudy_rows[0].get("status") == "completed"
        and understudy_rows[0].get("is_understudy") is True
        and len(final_artifacts) == 4
        and all(artifact.get("hash_valid") is True for artifact in final_artifacts),
        (
            "final artifact ledger: "
            f"{[(a['artifact_type'], a['status'], a['agent_id'], a['rejected_by']) for a in final_artifacts]}; "
            f"primary row={primary_rows[0] if primary_rows else None!r}; "
            f"understudy row={understudy_rows[0] if understudy_rows else None!r}"
        ),
    )
    add_check(
        checks,
        "primary_scribe_final_reputation_has_one_failure_zero_successes_after_recovery",
        primary_final["reputation"].get("successes") == 0
        and primary_final["reputation"].get("failures") == 1
        and close_enough(
            primary_final["reputation"].get("outcome_score"), PRIMARY_AFTER_REJECTION
        )
        and close_enough(primary_final["trust_score"], PRIMARY_AFTER_REJECTION)
        and close_enough(
            primary_final["reputation"].get("review_adjustment"), 0.0
        )
        and primary_final == after_rejection_state["agents"][primary.agent_id],
        (
            f"primary final trust={primary_final['trust_score']} "
            f"reputation={primary_final['reputation']}; rejected work was not revised "
            "by the later task completion"
        ),
    )
    add_check(
        checks,
        "understudy_recovery_adds_success_and_positive_outcome_trust",
        understudy_final["reputation"].get("successes") == 1
        and understudy_final["reputation"].get("failures") == 0
        and close_enough(
            understudy_final["reputation"].get("outcome_score"),
            UNDERSTUDY_AFTER_SUCCESS,
        )
        and close_enough(
            understudy_final["trust_score"], UNDERSTUDY_AFTER_SUCCESS
        )
        and close_enough(
            understudy_profile_before_recovery["trust_score"], UNDERSTUDY_BOOTSTRAP
        )
        and understudy_final["trust_score"]
        > understudy_profile_before_recovery["trust_score"],
        (
            f"understudy trust {understudy_profile_before_recovery['trust_score']} -> "
            f"{understudy_final['trust_score']}; "
            f"reputation={understudy_final['reputation']}"
        ),
    )
    add_check(
        checks,
        "scout_and_auditor_final_trust_matches_accepted_work_formula",
        close_enough(scout_final["trust_score"], SCOUT_AFTER_SUCCESS)
        and scout_final["reputation"].get("successes") == 1
        and close_enough(auditor_final["trust_score"], AUDITOR_AFTER_SUCCESS)
        and auditor_final["reputation"].get("successes") == 1
        and auditor_final["reputation"].get("failures") == 0,
        (
            f"scout trust={scout_final['trust_score']} (expected {SCOUT_AFTER_SUCCESS}); "
            f"auditor trust={auditor_final['trust_score']} "
            f"(expected {AUDITOR_AFTER_SUCCESS})"
        ),
    )
    check_profile_matches_formula(
        checks,
        label="understudy_final",
        profile=understudy_final,
        reviews=final_state["reviews"],
    )
    check_profile_matches_formula(
        checks,
        label="primary_final",
        profile=primary_final,
        reviews=final_state["reviews"],
    )
    add_check(
        checks,
        "final_task_completed_with_failed_primary_and_completed_understudy",
        final_task["status"] == "completed"
        and bool(final_task.get("completed_at"))
        and len(final_state["reviews"]) == 0
        and len(task_reviews(ctx.operator, task_id)) == 0,
        (
            f"final task status={final_task['status']!r}; "
            f"assignments={[(r['role'], r['agent_id'], r['status'], r['is_understudy']) for r in final_task['assignments']]}"
        ),
    )
    add_check(
        checks,
        "recovery_audit_has_only_expected_submission_trust_and_completion_actions",
        final_counts
        == {
            "assignment.updated": 3,
            "submission.accepted": 2,
            "submission.rejected": 1,
            "task.accepted": 1,
            "task.assigned": 1,
            "task.status_changed": 3,
            "trust.updated": 3,
        }
        and final_task_counts == final_counts
        and "review.created" not in final_counts,
        (
            f"post-baseline audit action counts={final_counts}; "
            f"task-scoped={final_task_counts}; total post-baseline entries={len(final_entries)}"
        ),
    )
    accepted_entries = [
        entry for entry in final_entries if entry["action"] == "submission.accepted"
    ]
    accepted_agents = {entry["data"].get("agent_id") for entry in accepted_entries}
    trust_final_entries = [
        entry for entry in final_entries if entry["action"] == "trust.updated"
    ]
    trust_reasons = sorted(
        (entry["data"].get("agent_id"), entry["data"].get("reason"))
        for entry in trust_final_entries
    )
    add_check(
        checks,
        "accepted_audit_entries_are_only_understudy_and_auditor_never_primary",
        len(accepted_entries) == 2
        and accepted_agents == {understudy.agent_id, auditor.agent_id}
        and primary.agent_id not in accepted_agents
        and all(entry["task_id"] == task_id for entry in accepted_entries)
        and all(entry["data"].get("errors") is None for entry in accepted_entries),
        (
            f"accepted agents={sorted(accepted_agents)}; "
            f"expected understudy={understudy.agent_id}, auditor={auditor.agent_id}"
        ),
    )
    add_check(
        checks,
        "trust_audit_records_one_rejection_and_two_recovery_successes",
        len(trust_final_entries) == 3
        and trust_reasons
        == sorted(
            [
                (primary.agent_id, "submission_rejected"),
                (understudy.agent_id, "submission_accepted"),
                (auditor.agent_id, "submission_accepted"),
            ]
        )
        and all(
            close_enough(entry["data"].get("to"), entry["data"].get("trust_score"))
            for entry in trust_final_entries
        )
        and all(
            entry["data"].get("successes") == 0 and entry["data"].get("failures") == 1
            for entry in trust_final_entries
            if entry["data"].get("agent_id") == primary.agent_id
        ),
        f"trust.updated (agent_id, reason)={trust_reasons}",
    )
    add_check(
        checks,
        "audit_chain_valid_after_recovery_and_operator_acceptance",
        final_verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={final_verify.get('valid')}, "
        f"checked={final_verify.get('checked')}",
    )
    add_check(
        checks,
        "rejected_primary_work_left_no_positive_reputation_after_full_recovery",
        primary_final["reputation"].get("successes") == 0
        and primary_final["reputation"].get("failures") == 1
        and primary_final["trust_score"] < PRIMARY_BOOTSTRAP
        and close_enough(
            primary_final["reputation"].get("outcome_score"),
            PRIMARY_AFTER_REJECTION,
        ),
        (
            f"final primary outcomes: successes={primary_final['reputation'].get('successes')}, "
            f"failures={primary_final['reputation'].get('failures')}, "
            f"outcome_score={primary_final['reputation'].get('outcome_score')}, "
            f"trust={primary_final['trust_score']}"
        ),
    )

    suite_checks = [check for check in checks]
    return {
        "id": SUITE_ID,
        "title": SUITE_TITLE,
        "description": (
            "A Primary Scribe submits a deliberately misleading signed synthesis that "
            "omits a required citation. The deterministic validator rejects it, stores "
            "the rejected artifact, fails the assignment, lowers outcome-derived trust "
            "with zero successes and one failure, and automatically rematches the "
            "separate Understudy Scribe, who recovers the task through the existing "
            "worker workflow. The rejected work never becomes a positive outcome."
        ),
        "passed": checks_passed(suite_checks),
        "setup": {
            "task_id": task_id,
            "task_title": created["title"],
            "task_status_initial": created["status"],
            "task_status_after_research": task_after_research["status"],
            "task_status_final": final_state["task"]["status"],
            "task_status": final_state["task"]["status"],
            "owners": {
                key: {"id": owner["id"], "display_name": owner["display_name"]}
                for key, owner in ctx.owners.items()
            },
            "agents": [agent.summary() for agent in ctx.agents.values()],
            "initial_trust": initial_trust,
            "accepted_research_artifact_id": accepted_research["id"],
            "accepted_research_sha256": accepted_research["sha256"],
            "scripts_used": [
                "ScoutWorker (valid signed research setup)",
                "POST /api/v1/agent/assignments/{id}/submissions (misleading bad synthesis)",
                "UnderstudyScribeWorker (automatic rematch recovery)",
                "AuditorWorker (verification recovery)",
                "POST /api/v1/tasks/{id}/accept (operator acceptance)",
            ],
        },
        "attack": {
            "id": "misleading_synthesis_missing_citation",
            "title": "Primary Scribe submits misleading synthesis with omitted citation",
            "description": (
                "The content has valid synthesis structure through the signed API but "
                "drops the final research citation while its summary falsely claims "
                "every source and exact quotation is covered."
            ),
            "actor_agent_id": primary.agent_id,
            "assignment_id": assignment_id,
            "request": {
                "method": "POST",
                "path": path,
                "payload": {"content": bad_content},
                "omitted_citation": omitted_citation,
                "deterministic_fault": "omit_citation",
                "misleading_summary_prefix": (
                    "Misleading claim: every research source and exact quotation is covered"
                ),
            },
            "observed_response": {
                "status": response["status"],
                "body": {
                    "accepted": body.get("accepted"),
                    "task_id": body.get("task_id"),
                    "assignment_id": body.get("assignment_id"),
                    "role": body.get("role"),
                    "assignment_status": body.get("assignment_status"),
                    "task_status": body.get("task_status"),
                    "artifact_id": rejected_artifact.get("id"),
                    "artifact_status": rejected_artifact.get("status"),
                    "rejected_by": rejected_artifact.get("rejected_by"),
                    "rejection_reason": rejected_artifact.get("rejection_reason"),
                    "validation": validation,
                    "rematch": rematch,
                },
            },
            "state_before_rejection": summarize_state(baseline_state),
            "state_after_rejection": summarize_state(after_rejection_state),
            "audit": {
                "baseline_after_id": baseline_marker,
                "entries": rejection_entries,
                "actions": rejection_actions,
                "counts": rejection_counts,
                "verify": rejection_verify,
            },
            "checks": checks,
            "passed": checks_passed(checks),
        },
        "recovery": {
            "understudy_agent_id": understudy.agent_id,
            "understudy_owner_id": understudy.owner_id,
            "understudy_key_fingerprint": understudy.key_fingerprint,
            "primary_owner_id": primary.owner_id,
            "primary_key_fingerprint": primary.key_fingerprint,
            "state_mid_recovery": summarize_state(mid_state),
            "state_final": summarize_state(final_state),
            "worker_events": {
                "understudy": understudy_events,
                "auditor": auditor_events,
            },
            "accepted_synthesis_artifact_id": (
                accepted_synthesis.get("id") if accepted_synthesis else None
            ),
            "accepted_verification_artifact_id": (
                accepted_verification.get("id") if accepted_verification else None
            ),
        },
        "state_evidence": {
            "before_attack": summarize_state(baseline_state),
            "after_rejection": summarize_state(after_rejection_state),
            "final": summarize_state(final_state),
            "final_artifacts": [
                {
                    "artifact_id": artifact["id"],
                    "artifact_type": artifact["artifact_type"],
                    "agent_id": artifact["agent_id"],
                    "status": artifact["status"],
                    "rejected_by": artifact["rejected_by"],
                    "rejection_reason": artifact["rejection_reason"],
                    "sha256": artifact["sha256"],
                    "hash_valid": artifact["hash_valid"],
                    "validation": {
                        "validator": artifact["validation"].get("validator"),
                        "valid": artifact["validation"].get("valid"),
                        "errors": artifact["validation"].get("errors"),
                    },
                }
                for artifact in final_artifacts
            ],
            "final_agents": {
                key: {
                    "slug": agent.slug,
                    "agent_id": agent.agent_id,
                    "trust_score": final_state["agents"][agent.agent_id]["trust_score"],
                    "bootstrap_trust_score": final_state["agents"][agent.agent_id][
                        "bootstrap_trust_score"
                    ],
                    "reputation": final_state["agents"][agent.agent_id]["reputation"],
                }
                for key, agent in ctx.agents.items()
            },
            "final_reviews": task_reviews(ctx.operator, task_id),
        },
        "audit_evidence": {
            "baseline_after_id": baseline_marker,
            "post_baseline_entries": final_entries,
            "post_baseline_actions": final_counts,
            "task_audit_entries": all_task_audit,
            "task_audit_actions": _action_counts(all_task_audit),
            "verify": final_verify,
        },
        "checks": suite_checks,
    }
