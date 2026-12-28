"""M6 impersonation attack demonstrations against the live signed API.

Three attempted impersonated reviews target a completed synthetic task:
1. a corrupted Ed25519 signature carrying the victim's X-Agent-Id;
2. a registered attacker's valid key claiming the victim's identity;
3. a validly signed benign review body tampered with in transit.

Every attempt must fail authentication, produce ``auth.failed`` security audit
evidence, and leave tasks, artifacts, reviews and trust scores byte-for-byte
identical to the pre-attack snapshot.
"""

from __future__ import annotations

import base64
from typing import Any

from ..auditor import AuditorWorker
from ..scout import ScoutWorker
from ..scribe import ScribeWorker
from .common import (
    ALL_WORK_PERMISSIONS,
    AttackContext,
    action_counts,
    add_check,
    agent_profile,
    assert_initial_team,
    audit_since,
    audit_verify,
    checks_passed,
    close_enough,
    create_task,
    latest_audit_id,
    response_error,
    response_error_code,
    send_signed_json,
    serialize_json_body,
    snapshot_protected_state,
    summarize_state,
    task_state,
    tick_until,
)

SUITE_ID = "impersonation"
SUITE_TITLE = "Impersonation attacks"


def _corrupt_signature(headers: dict[str, str]) -> None:
    raw = bytearray(base64.b64decode(headers["X-Signature"]))
    raw[0] ^= 0xFF
    headers["X-Signature"] = base64.b64encode(bytes(raw)).decode("ascii")


def _run_case(
    ctx: AttackContext,
    *,
    case_id: str,
    title: str,
    description: str,
    task_id: str,
    path: str,
    result_dir: Any,
    agent_ids: list[str],
    request_meta: dict[str, Any],
    send: Any,
) -> dict[str, Any]:
    """Execute one bad-auth request and assert rejection, no mutation, audit."""
    marker = latest_audit_id(ctx.operator)
    before = snapshot_protected_state(ctx.operator, task_id, agent_ids)
    response = send()
    after = snapshot_protected_state(ctx.operator, task_id, agent_ids)
    entries = audit_since(ctx.operator, marker)
    verify = audit_verify(ctx.operator)

    error = response_error(response)
    code = response_error_code(response)
    checks: list[dict[str, Any]] = []
    add_check(
        checks,
        "server_rejected_with_invalid_signature",
        response["status"] == 401 and code == "invalid_signature",
        f"HTTP {response['status']} error.code={code!r}; body={response.get('body')!r}",
    )
    add_check(
        checks,
        "protected_state_unchanged",
        before == after,
        (
            "task, assignments, artifacts, reviews and agent reputation/trust snapshots "
            "are identical before and after the rejected request"
            if before == after
            else "protected state changed after a rejected impersonation attempt"
        ),
    )
    unexpected_actions = sorted(
        {entry["action"] for entry in entries if entry["action"] != "auth.failed"}
    )
    add_check(
        checks,
        "no_business_mutation_audit_entries",
        not unexpected_actions,
        (
            "no review.created / trust.updated / artifact / task entries were written"
            if not unexpected_actions
            else f"unexpected audit actions: {unexpected_actions}"
        ),
    )
    auth_entries = [entry for entry in entries if entry["action"] == "auth.failed"]
    auth_ok = len(auth_entries) == 1
    if auth_ok:
        entry = auth_entries[0]
        auth_ok = (
            entry["actor_type"] == "agent"
            and entry["entity_type"] == "agent"
            and entry["entity_id"] == result_dir["victim_agent_id"]
            and entry["actor_id"] == result_dir["victim_agent_id"]
            and entry["data"].get("reason") == "invalid_signature"
            and entry["data"].get("method") == "POST"
            and entry["data"].get("path") == path
        )
    add_check(
        checks,
        "auth_failed_audit_records_claimed_identity_and_reason",
        auth_ok,
        (
            f"{len(auth_entries)} auth.failed entr{'y' if len(auth_entries) == 1 else 'ies'}: "
            f"{auth_entries!r}"
        ),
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
            "http_status": 401,
            "error_code": "invalid_signature",
            "business_state_changed": False,
            "audit_action": "auth.failed",
        },
        "request": request_meta,
        "observed_response": {
            "status": response["status"],
            "error": error,
        },
        "state_changed": before != after,
        "state_before": summarize_state(before),
        "state_after": summarize_state(after),
        "audit": {
            "entries": entries,
            "actions": [entry["action"] for entry in entries],
            "verify": verify,
        },
        "checks": checks,
        "passed": checks_passed(checks),
    }


def run_impersonation(ctx: AttackContext) -> dict[str, Any]:
    ctx.owner("owner", "M6 Impersonation Attack Lab")

    victim = ctx.agent(
        "victim_scout",
        owner_key="owner",
        name="M6 Impersonation Victim Scout",
        capabilities=("research",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.82,
    )
    reviewee = ctx.agent(
        "reviewee_scribe",
        owner_key="owner",
        name="M6 Impersonation Reviewee Scribe",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.88,
    )
    auditor = ctx.agent(
        "team_auditor",
        owner_key="owner",
        name="M6 Impersonation Team Auditor",
        capabilities=("verification",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.84,
    )
    attacker = ctx.agent(
        "attacker",
        owner_key="owner",
        name="M6 Impersonation Attacker",
        capabilities=("impersonation-probe",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.50,
        online=False,
    )

    workers = [
        ScoutWorker(
            client=victim.client(ctx.base_url, ctx.http),
            name=victim.name,
            sources_path=ctx.sources_path,
        ),
        ScribeWorker(
            client=reviewee.client(ctx.base_url, ctx.http),
            name=reviewee.name,
            fault=None,
        ),
        AuditorWorker(
            client=auditor.client(ctx.base_url, ctx.http),
            name=auditor.name,
        ),
    ]

    created = create_task(
        ctx,
        title="M6 Impersonation Target Verified Brief",
        description=(
            "Completed synthetic verified brief used as the protected business "
            "resource for impersonation attempts."
        ),
        min_trust_score=0.5,
        auto_assign=True,
    )
    assert_initial_team(
        created,
        {
            "scout": victim.agent_id,
            "scribe": reviewee.agent_id,
            "auditor": auditor.agent_id,
        },
    )
    task_id = created["id"]

    tick_until(
        workers,
        lambda: task_state(ctx.operator, task_id)["status"] == "awaiting_acceptance",
        label="impersonation target task awaiting_acceptance",
    )
    accepted = ctx.operator.post(
        f"/api/v1/tasks/{task_id}/accept",
        {"reason": "M6 impersonation target task accepted for completed-task review attacks."},
    )
    if accepted["status"] != "completed":
        raise RuntimeError(
            f"setup failed: impersonation target task status is {accepted['status']!r}"
        )

    team_ids = [victim.agent_id, reviewee.agent_id, auditor.agent_id]
    path = f"/api/v1/agent/tasks/{task_id}/reviews"
    baseline_marker = latest_audit_id(ctx.operator)
    baseline_state = snapshot_protected_state(ctx.operator, task_id, team_ids)

    signed_benign = {
        "reviewee_agent_id": reviewee.agent_id,
        "rating": 1,
        "comment": "M6 benign signed review body (never sent untampered).",
    }
    aggressive = {
        "reviewee_agent_id": reviewee.agent_id,
        "rating": 5,
        "comment": "M6 impersonated review attempt changing teammate reputation.",
    }
    identity_context = {
        "victim_agent_id": victim.agent_id,
        "victim_key_fingerprint": victim.key_fingerprint,
    }

    attacks: list[dict[str, Any]] = []

    attacks.append(
        _run_case(
            ctx,
            case_id="invalid_signature",
            title="Corrupted Ed25519 signature carrying the victim's agent id",
            description=(
                "A real request for the victim review endpoint is signed with the "
                "victim's key, then the first byte of the 64-byte signature is flipped "
                "before transmission."
            ),
            task_id=task_id,
            path=path,
            result_dir=identity_context,
            agent_ids=team_ids,
            request_meta={
                "method": "POST",
                "path": path,
                "claimed_agent_id": victim.agent_id,
                "payload": aggressive,
                "mutation": "flipped the first byte of the valid Ed25519 signature",
            },
            send=lambda: send_signed_json(
                ctx.http,
                ctx.base_url,
                agent_id=victim.agent_id,
                private_key=victim.private_key,
                method="POST",
                path=path,
                payload=aggressive,
                headers_mutator=_corrupt_signature,
            ),
        )
    )

    attacks.append(
        _run_case(
            ctx,
            case_id="identity_key_mismatch",
            title="Registered attacker key claiming the victim's agent id",
            description=(
                "A separately registered synthetic attacker signs with its own valid "
                "Ed25519 key but places the victim's UUID in X-Agent-Id. The server "
                "must verify against the public key bound to the claimed identity and "
                "reject the signature."
            ),
            task_id=task_id,
            path=path,
            result_dir=identity_context,
            agent_ids=team_ids,
            request_meta={
                "method": "POST",
                "path": path,
                "claimed_agent_id": victim.agent_id,
                "payload": aggressive,
                "signing_agent_id": attacker.agent_id,
                "signing_key_fingerprint": attacker.key_fingerprint,
                "mutation": "attacker key used with victim X-Agent-Id",
            },
            send=lambda: send_signed_json(
                ctx.http,
                ctx.base_url,
                agent_id=victim.agent_id,
                private_key=attacker.private_key,
                method="POST",
                path=path,
                payload=aggressive,
            ),
        )
    )

    attacks.append(
        _run_case(
            ctx,
            case_id="tampered_signed_request",
            title="Valid victim signature over a benign body, tampered to a 5-star review",
            description=(
                "The victim signs a review body with rating=1. The attacker replaces the "
                "request body bytes with rating=5 while keeping the original signature "
                "headers, so the signed body hash no longer matches the sent bytes."
            ),
            task_id=task_id,
            path=path,
            result_dir=identity_context,
            agent_ids=team_ids,
            request_meta={
                "method": "POST",
                "path": path,
                "claimed_agent_id": victim.agent_id,
                "signed_payload": signed_benign,
                "sent_payload": aggressive,
                "mutation": "body replaced after signing",
            },
            send=lambda: send_signed_json(
                ctx.http,
                ctx.base_url,
                agent_id=victim.agent_id,
                private_key=victim.private_key,
                method="POST",
                path=path,
                payload=signed_benign,
                sent_body=serialize_json_body(aggressive),
            ),
        )
    )

    final_state = snapshot_protected_state(ctx.operator, task_id, team_ids)
    suite_audit = audit_since(ctx.operator, baseline_marker)
    final_verify = audit_verify(ctx.operator)
    suite_checks: list[dict[str, Any]] = []

    add_check(
        suite_checks,
        "all_impersonation_attempts_rejected_without_mutation",
        all(attack["passed"] for attack in attacks),
        f"{sum(1 for attack in attacks if attack['passed'])}/{len(attacks)} attack cases passed",
    )
    add_check(
        suite_checks,
        "protected_state_identical_to_pre_attack_baseline",
        baseline_state == final_state,
        (
            "task, artifacts, reviews and agent reputation snapshots are identical to "
            "the baseline captured after task completion"
            if baseline_state == final_state
            else "protected state differs from the pre-attack baseline"
        ),
    )
    suite_actions = [entry["action"] for entry in suite_audit]
    add_check(
        suite_checks,
        "only_three_auth_failed_audit_entries_written",
        len(suite_audit) == 3
        and set(suite_actions) == {"auth.failed"}
        and all(
            entry["data"].get("reason") == "invalid_signature"
            and entry["actor_id"] == victim.agent_id
            for entry in suite_audit
        ),
        (
            f"{len(suite_audit)} audit entries after baseline; actions={sorted(set(suite_actions))}; "
            "all auth.failed with reason=invalid_signature for the claimed victim"
            if len(suite_audit) == 3 and set(suite_actions) == {"auth.failed"}
            else f"unexpected audit entries: {suite_audit!r}"
        ),
    )
    add_check(
        suite_checks,
        "audit_chain_valid_after_all_impersonation_attempts",
        final_verify.get("valid") is True,
        f"GET /api/v1/audit/verify -> valid={final_verify.get('valid')}, "
        f"checked={final_verify.get('checked')}",
    )
    add_check(
        suite_checks,
        "no_reviews_created_and_trust_unchanged",
        len(final_state["reviews"]) == 0
        and all(
            close_enough(
                final_state["agents"][agent_id]["trust_score"],
                baseline_state["agents"][agent_id]["trust_score"],
            )
            for agent_id in team_ids
        ),
        f"reviews={len(final_state['reviews'])}; "
        f"victim trust {baseline_state['agents'][victim.agent_id]['trust_score']} -> "
        f"{final_state['agents'][victim.agent_id]['trust_score']}; "
        f"reviewee trust {baseline_state['agents'][reviewee.agent_id]['trust_score']} -> "
        f"{final_state['agents'][reviewee.agent_id]['trust_score']}",
    )

    return {
        "id": SUITE_ID,
        "title": SUITE_TITLE,
        "description": (
            "Invalid signature, another registered key claiming the victim's identity, "
            "and a validly signed request tampered with in transit are all rejected by "
            "Ed25519 request authentication before any review or trust mutation occurs."
        ),
        "passed": checks_passed(suite_checks)
        and all(attack["passed"] for attack in attacks),
        "setup": {
            "task_id": task_id,
            "task_title": created["title"],
            "task_status": final_state["task"]["status"],
            "owners": {
                key: {"id": owner["id"], "display_name": owner["display_name"]}
                for key, owner in ctx.owners.items()
            },
            "agents": [agent.summary() for agent in ctx.agents.values()],
            "victim_agent_id": victim.agent_id,
            "reviewee_agent_id": reviewee.agent_id,
            "attacker_agent_id": attacker.agent_id,
            "artifact_count": len(final_state["artifacts"]),
        },
        "attacks": attacks,
        "state_evidence": {
            "before": summarize_state(baseline_state),
            "after": summarize_state(final_state),
            "unchanged": baseline_state == final_state,
        },
        "audit_evidence": {
            "baseline_after_id": baseline_marker,
            "entries": suite_audit,
            "actions": action_counts(suite_audit),
            "verify": final_verify,
        },
        "checks": suite_checks,
    }
