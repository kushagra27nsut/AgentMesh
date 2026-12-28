"""M3 work workflow: validated submissions, rejection/rematching and acceptance.

Flow for the ``verified_brief`` template:

    Scout (research) -> Scribe (synthesis) -> Auditor (verification)
        -> awaiting_acceptance -> operator accept (completed) or reject (rematch)

A signed agent submits JSON content for its own active assignment. The
deterministic validator for that role runs immediately. Accepted work stores an
accepted artifact and completes the assignment. Rejected work stores a rejected
artifact for evidence, fails the assignment, lowers the agent's outcome-derived
trust and (for ``auto_assign`` tasks) rematches the unfilled roles atomically;
agents that already had any assignment on the task are never reused on it. A
replacement scribe is flagged as the understudy fallback.

When all three roles have completed through validated submissions the task
waits in ``awaiting_acceptance`` for a human decision. Accepting completes the
task and unblocks dependents. Rejecting fails the Scribe's completed work,
invalidates (cancels) the Auditor's verification, stores the human rejection
on the synthesis artifact and rematches both roles.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .config import Settings
from .errors import APIError
from .models import Agent, Artifact, Task, TaskAssignment
from .reputation import apply_trust_update
from .schemas import (
    ArtifactRead,
    RematchAssignmentRead,
    RematchSummary,
    SubmissionResponse,
    ValidationRead,
)
from .tasks import (
    ACTIVE_ASSIGNMENT_STATUSES,
    AttemptResult,
    RematchOutcome,
    recompute_task_status,
    rematch_task,
    roles_for_template,
    task_assignments,
    unblock_dependents,
)
from .validators import (
    RESEARCH_VALIDATOR,
    SYNTHESIS_VALIDATOR,
    VERIFICATION_VALIDATOR,
    ValidationResult,
    canonical_content_json,
    content_sha256,
    validate_research,
    validate_synthesis,
    validate_verification,
)

ROLE_ARTIFACT_TYPE: dict[str, str] = {
    "scout": "research",
    "scribe": "synthesis",
    "auditor": "verification",
}
ROLE_VALIDATOR: dict[str, str] = {
    "scout": RESEARCH_VALIDATOR,
    "scribe": SYNTHESIS_VALIDATOR,
    "auditor": VERIFICATION_VALIDATOR,
}
MAX_ARTIFACT_BYTES = 65536


@dataclass
class SubmissionOutcome:
    artifact: Artifact
    assignment: TaskAssignment
    task: Task
    rematch: RematchOutcome


@dataclass
class RejectionOutcome:
    rejected_assignment_ids: list[str]
    superseded_assignment_ids: list[str]
    rejected_artifact_id: str | None
    rematch: RematchOutcome


# ---------------------------------------------------------------------------
# Artifact helpers
# ---------------------------------------------------------------------------


def artifact_read(artifact: Artifact) -> ArtifactRead:
    """Build the API view of an artifact, recomputing its content hash on read."""
    hash_valid = content_sha256(artifact.content_json) == artifact.sha256
    try:
        parsed = json.loads(artifact.content_json)
        content = parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        content = {}
    return ArtifactRead(
        id=artifact.id,
        task_id=artifact.task_id,
        assignment_id=artifact.assignment_id,
        agent_id=artifact.agent_id,
        role=artifact.role,  # type: ignore[arg-type]
        artifact_type=artifact.artifact_type,  # type: ignore[arg-type]
        status=artifact.status,  # type: ignore[arg-type]
        sha256=artifact.sha256,
        hash_valid=hash_valid,
        content=content,
        references=artifact.references,
        validation=ValidationRead.model_validate(artifact.validation_evidence),
        rejected_by=artifact.rejected_by,
        rejection_reason=artifact.rejection_reason,
        submitted_at=artifact.submitted_at,
        validated_at=artifact.validated_at,
    )


def current_completed_assignment(db: Session, task_id: str, role: str) -> TaskAssignment | None:
    """The blocking ``completed`` assignment currently holding ``role`` on a task."""
    return db.execute(
        select(TaskAssignment)
        .where(
            TaskAssignment.task_id == task_id,
            TaskAssignment.role == role,
            TaskAssignment.status == "completed",
        )
        .order_by(TaskAssignment.assigned_at.desc(), TaskAssignment.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def current_completed_artifact(db: Session, task_id: str, role: str) -> Artifact | None:
    """The accepted artifact produced by the role's current completed assignment."""
    assignment = current_completed_assignment(db, task_id, role)
    if assignment is None:
        return None
    return db.execute(
        select(Artifact).where(
            Artifact.assignment_id == assignment.id,
            Artifact.status == "accepted",
        )
    ).scalar_one_or_none()


def is_task_participant(db: Session, task_id: str, agent_id: str) -> bool:
    """True when the agent has ever been assigned to the task (any status)."""
    return (
        db.execute(
            select(TaskAssignment.id)
            .where(
                TaskAssignment.task_id == task_id,
                TaskAssignment.agent_id == agent_id,
            )
            .limit(1)
        ).first()
        is not None
    )


def task_artifacts(db: Session, task_id: str) -> list[Artifact]:
    return list(
        db.execute(
            select(Artifact)
            .where(Artifact.task_id == task_id)
            .order_by(Artifact.submitted_at.asc(), Artifact.id.asc())
        )
        .scalars()
        .all()
    )


def _append_assignment_update_audit(
    db: Session,
    *,
    task: Task,
    assignment: TaskAssignment,
    from_status: str,
    to_status: str,
    reason: str | None,
    cause: str,
    actor_type: str,
    actor_id: str,
    task_status_from: str,
    task_status_to: str,
    artifact_id: str | None = None,
) -> None:
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="assignment.updated",
        entity_type="assignment",
        entity_id=assignment.id,
        task_id=task.id,
        data={
            "assignment_id": assignment.id,
            "role": assignment.role,
            "agent_id": assignment.agent_id,
            "from": from_status,
            "to": to_status,
            "reason": reason,
            "cause": cause,
            "artifact_id": artifact_id,
            "task_status_from": task_status_from,
            "task_status_to": task_status_to,
        },
    )


def _append_task_status_changed(
    db: Session,
    *,
    task: Task,
    from_status: str,
    to_status: str,
    cause: str,
    actor_type: str,
    actor_id: str,
    assignment_id: str | None = None,
    artifact_id: str | None = None,
) -> None:
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="task.status_changed",
        entity_type="task",
        entity_id=task.id,
        task_id=task.id,
        data={
            "from": from_status,
            "to": to_status,
            "cause": cause,
            "assignment_id": assignment_id,
            "artifact_id": artifact_id,
        },
    )


def _validation_reason(role: str, result: ValidationResult) -> str:
    validator = ROLE_VALIDATOR[role]
    failed = ",".join(result.errors) or "invalid"
    return f"validation_failed:{validator}:{failed}"[:300]


def _apply_outcome_trust(
    db: Session,
    *,
    agent_id: str,
    task_id: str,
    reason: str,
    actor_type: str,
    actor_id: str,
) -> None:
    agent = db.get(Agent, agent_id)
    if agent is None:  # pragma: no cover - assignments always reference a registered agent
        return
    apply_trust_update(
        db,
        agent,
        reason=reason,
        actor_type=actor_type,
        actor_id=actor_id,
        task_id=task_id,
    )


def _validate_for_role(
    db: Session, task: Task, assignment: TaskAssignment, content: Any
) -> tuple[ValidationResult, dict[str, Any] | None]:
    role = assignment.role
    if role == "scout":
        return validate_research(content), None

    research = current_completed_artifact(db, task.id, "scout")
    if research is None:
        raise APIError(
            409,
            "previous_stage_incomplete",
            "The research stage must be accepted before this work can be submitted.",
            details={"role": role, "required_role": "scout"},
        )
    research_content = json.loads(research.content_json)

    if role == "scribe":
        result = validate_synthesis(
            content,
            research_content=research_content,
            research_artifact_id=research.id,
            research_sha256=research.sha256,
        )
        return result, {
            "research_artifact_id": research.id,
            "research_sha256": research.sha256,
        }

    synthesis = current_completed_artifact(db, task.id, "scribe")
    if synthesis is None:
        raise APIError(
            409,
            "previous_stage_incomplete",
            "The synthesis stage must be accepted before verification can be submitted.",
            details={"role": "auditor", "required_role": "scribe"},
        )
    result = validate_verification(
        content,
        synthesis_artifact_id=synthesis.id,
        synthesis_sha256=synthesis.sha256,
        synthesis_content_json=synthesis.content_json,
        synthesis_content=json.loads(synthesis.content_json),
        research_content=research_content,
    )
    return result, {
        "research_artifact_id": research.id,
        "research_sha256": research.sha256,
        "synthesis_artifact_id": synthesis.id,
        "synthesis_sha256": synthesis.sha256,
    }


# ---------------------------------------------------------------------------
# Agent submission
# ---------------------------------------------------------------------------


def submit_work(
    db: Session,
    *,
    task: Task,
    assignment: TaskAssignment,
    content: Any,
    actor_type: str,
    actor_id: str,
    settings: Settings,
    now_text: str,
) -> SubmissionOutcome:
    """Validate one work submission and apply its accept/reject consequences."""
    if task.status == "cancelled":
        raise APIError(409, "task_cancelled", "Cancelled tasks do not accept submissions.")
    if assignment.status not in ACTIVE_ASSIGNMENT_STATUSES:
        raise APIError(
            409,
            "assignment_not_active",
            "Only assigned or in-progress assignments accept submissions.",
            details={"status": assignment.status},
        )

    try:
        content_json = canonical_content_json(content)
    except (TypeError, ValueError) as exc:
        raise APIError(
            422,
            "validation_error",
            "Artifact content must be finite JSON.",
            details=[{"loc": ["body", "content"], "msg": str(exc), "type": "value_error"}],
        ) from exc
    size_bytes = len(content_json.encode("utf-8"))
    if size_bytes > MAX_ARTIFACT_BYTES:
        raise APIError(
            413,
            "artifact_too_large",
            f"Artifact content exceeds {MAX_ARTIFACT_BYTES} bytes.",
            details={"size_bytes": size_bytes, "max_bytes": MAX_ARTIFACT_BYTES},
        )

    role = assignment.role
    result, references = _validate_for_role(db, task, assignment, content)
    sha256 = content_sha256(content_json)
    old_assignment_status = assignment.status
    old_task_status = task.status

    artifact = Artifact(
        id=str(uuid4()),
        task_id=task.id,
        assignment_id=assignment.id,
        agent_id=assignment.agent_id,
        role=role,
        artifact_type=ROLE_ARTIFACT_TYPE[role],
        status="accepted" if result.valid else "rejected",
        content_json=content_json,
        sha256=sha256,
        validation_evidence=result.as_dict(),
        references=references,
        rejected_by=None if result.valid else "validator",
        rejection_reason=(
            None
            if result.valid
            else _validation_reason(role, result)
        ),
        submitted_at=now_text,
        validated_at=now_text,
    )
    db.add(artifact)

    assignment.started_at = assignment.started_at or now_text
    assignment.updated_at = now_text
    assignment.completed_at = None

    if result.valid:
        assignment.status = "completed"
        assignment.completed_at = now_text
        assignment.status_reason = None
        db.flush()

        roles = roles_for_template(task.template)
        current = task_assignments(db, task.id)
        if all(
            any(a.role == requirement.role and a.status == "completed" for a in current)
            for requirement in roles
        ):
            task.awaiting_acceptance = True
        _, new_task_status = recompute_task_status(db, task, now_text, current)
        task.updated_at = now_text
        db.flush()

        _append_assignment_update_audit(
            db,
            task=task,
            assignment=assignment,
            from_status=old_assignment_status,
            to_status="completed",
            reason=None,
            cause="submission",
            actor_type=actor_type,
            actor_id=actor_id,
            task_status_from=old_task_status,
            task_status_to=new_task_status,
            artifact_id=artifact.id,
        )
        append_audit(
            db,
            actor_type=actor_type,
            actor_id=actor_id,
            action="submission.accepted",
            entity_type="artifact",
            entity_id=artifact.id,
            task_id=task.id,
            data={
                "artifact_id": artifact.id,
                "assignment_id": assignment.id,
                "role": role,
                "agent_id": assignment.agent_id,
                "artifact_type": artifact.artifact_type,
                "sha256": sha256,
                "validator": result.validator,
                "checks": [check.as_dict() for check in result.checks],
                "evidence": result.evidence,
                "references": references,
            },
        )
        _apply_outcome_trust(
            db,
            agent_id=assignment.agent_id,
            task_id=task.id,
            reason="submission_accepted",
            actor_type=actor_type,
            actor_id=actor_id,
        )
        if new_task_status != old_task_status:
            _append_task_status_changed(
                db,
                task=task,
                from_status=old_task_status,
                to_status=new_task_status,
                cause="submission_accepted",
                actor_type=actor_type,
                actor_id=actor_id,
                assignment_id=assignment.id,
                artifact_id=artifact.id,
            )
        return SubmissionOutcome(
            artifact=artifact,
            assignment=assignment,
            task=task,
            rematch=RematchOutcome(attempted=False),
        )

    # Rejected work: fail the assignment, keep the rejected artifact as
    # evidence, recompute trust and rematch unfilled roles when auto_assign.
    reason = artifact.rejection_reason or _validation_reason(role, result)
    assignment.status = "failed"
    assignment.completed_at = None
    assignment.status_reason = reason
    db.flush()

    _, new_task_status = recompute_task_status(db, task, now_text, task_assignments(db, task.id))
    task.updated_at = now_text
    db.flush()

    _append_assignment_update_audit(
        db,
        task=task,
        assignment=assignment,
        from_status=old_assignment_status,
        to_status="failed",
        reason=reason,
        cause="submission",
        actor_type=actor_type,
        actor_id=actor_id,
        task_status_from=old_task_status,
        task_status_to=new_task_status,
        artifact_id=artifact.id,
    )
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="submission.rejected",
        entity_type="artifact",
        entity_id=artifact.id,
        task_id=task.id,
        data={
            "artifact_id": artifact.id,
            "assignment_id": assignment.id,
            "role": role,
            "agent_id": assignment.agent_id,
            "artifact_type": artifact.artifact_type,
            "sha256": sha256,
            "validator": result.validator,
            "errors": result.errors,
            "checks": [check.as_dict() for check in result.checks],
            "evidence": result.evidence,
            "reason": reason,
        },
    )
    _apply_outcome_trust(
        db,
        agent_id=assignment.agent_id,
        task_id=task.id,
        reason="submission_rejected",
        actor_type=actor_type,
        actor_id=actor_id,
    )
    if new_task_status != old_task_status:
        _append_task_status_changed(
            db,
            task=task,
            from_status=old_task_status,
            to_status=new_task_status,
            cause="submission_rejected",
            actor_type=actor_type,
            actor_id=actor_id,
            assignment_id=assignment.id,
            artifact_id=artifact.id,
        )
    rematch = rematch_task(db, task, settings=settings, now_text=now_text)
    return SubmissionOutcome(
        artifact=artifact,
        assignment=assignment,
        task=task,
        rematch=rematch,
    )


def build_rematch_summary(outcome: RematchOutcome) -> RematchSummary:
    if not outcome.attempted or outcome.result is None:
        return RematchSummary(attempted=outcome.attempted)
    result: AttemptResult = outcome.result
    return RematchSummary(
        attempted=True,
        feasible=result.report.feasible,
        assignments=[
            RematchAssignmentRead(
                assignment_id=assignment.id,
                role=assignment.role,  # type: ignore[arg-type]
                agent_id=assignment.agent_id,
                is_understudy=bool(assignment.is_understudy),
            )
            for assignment in result.assignments
        ],
        unfilled_roles=list(result.report.unfilled_roles),  # type: ignore[arg-type]
        summary=result.report.summary,
    )


def submission_response(outcome: SubmissionOutcome) -> SubmissionResponse:
    return SubmissionResponse(
        accepted=outcome.artifact.status == "accepted",
        task_id=outcome.task.id,
        assignment_id=outcome.assignment.id,
        role=outcome.assignment.role,  # type: ignore[arg-type]
        assignment_status=outcome.assignment.status,  # type: ignore[arg-type]
        artifact=artifact_read(outcome.artifact),
        task_status=outcome.task.status,  # type: ignore[arg-type]
        rematch=build_rematch_summary(outcome.rematch),
    )


# ---------------------------------------------------------------------------
# Human acceptance and rejection
# ---------------------------------------------------------------------------


def accept_task_work(
    db: Session,
    task: Task,
    *,
    reason: str | None,
    actor_type: str,
    actor_id: str,
    settings: Settings,
    now_text: str,
) -> None:
    """Human acceptance: awaiting_acceptance -> completed, then unblock dependents."""
    old_status = task.status
    task.awaiting_acceptance = False
    _, new_status = recompute_task_status(
        db, task, now_text, task_assignments(db, task.id)
    )
    task.updated_at = now_text
    db.flush()
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="task.accepted",
        entity_type="task",
        entity_id=task.id,
        task_id=task.id,
        data={"from": old_status, "to": new_status, "reason": reason},
    )
    if new_status != old_status:
        _append_task_status_changed(
            db,
            task=task,
            from_status=old_status,
            to_status=new_status,
            cause="human_accepted",
            actor_type=actor_type,
            actor_id=actor_id,
        )
    if new_status == "completed" and old_status != "completed":
        unblock_dependents(
            db,
            task,
            actor_type=actor_type,
            actor_id=actor_id,
            settings=settings,
            now_text=now_text,
        )


def reject_task_work(
    db: Session,
    task: Task,
    *,
    reason: str,
    actor_type: str,
    actor_id: str,
    settings: Settings,
    now_text: str,
) -> RejectionOutcome:
    """Human rejection: reject the Scribe's deliverable, supersede the Auditor, rematch."""
    old_status = task.status
    synthesis_artifact = current_completed_artifact(db, task.id, "scribe")
    current = task_assignments(db, task.id)
    scribe_row = next(
        (a for a in current if a.role == "scribe" and a.status == "completed"), None
    )
    auditor_row = next(
        (a for a in current if a.role == "auditor" and a.status == "completed"), None
    )
    if scribe_row is None or auditor_row is None:  # pragma: no cover - awaiting implies completed
        raise APIError(
            409,
            "invalid_task_transition",
            "Only tasks with completed synthesis and verification can be rejected.",
            details={"from": old_status, "action": "reject"},
        )

    task.awaiting_acceptance = False
    rejected_assignment_ids: list[str] = []
    superseded_assignment_ids: list[str] = []
    rejected_artifact_id: str | None = None

    scribe_reason = f"human_rejected:{reason}"[:300]
    scribe_row.status = "failed"
    scribe_row.status_reason = scribe_reason
    scribe_row.updated_at = now_text
    rejected_assignment_ids.append(scribe_row.id)

    if synthesis_artifact is not None:
        synthesis_artifact.status = "rejected"
        synthesis_artifact.rejected_by = "human"
        synthesis_artifact.rejection_reason = reason
        rejected_artifact_id = synthesis_artifact.id

    auditor_reason = f"superseded:human_rejected:{reason}"[:300]
    auditor_row.status = "cancelled"
    auditor_row.status_reason = auditor_reason
    auditor_row.updated_at = now_text
    superseded_assignment_ids.append(auditor_row.id)
    db.flush()

    _, new_status = recompute_task_status(db, task, now_text, task_assignments(db, task.id))
    task.updated_at = now_text
    db.flush()

    _append_assignment_update_audit(
        db,
        task=task,
        assignment=scribe_row,
        from_status="completed",
        to_status="failed",
        reason=scribe_reason,
        cause="human_rejected",
        actor_type=actor_type,
        actor_id=actor_id,
        task_status_from=old_status,
        task_status_to=new_status,
        artifact_id=rejected_artifact_id,
    )
    _append_assignment_update_audit(
        db,
        task=task,
        assignment=auditor_row,
        from_status="completed",
        to_status="cancelled",
        reason=auditor_reason,
        cause="human_rejected",
        actor_type=actor_type,
        actor_id=actor_id,
        task_status_from=old_status,
        task_status_to=new_status,
    )
    _apply_outcome_trust(
        db,
        agent_id=scribe_row.agent_id,
        task_id=task.id,
        reason="human_rejected",
        actor_type=actor_type,
        actor_id=actor_id,
    )
    _apply_outcome_trust(
        db,
        agent_id=auditor_row.agent_id,
        task_id=task.id,
        reason="human_rejection_superseded",
        actor_type=actor_type,
        actor_id=actor_id,
    )
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="task.rejected",
        entity_type="task",
        entity_id=task.id,
        task_id=task.id,
        data={
            "from": old_status,
            "to": new_status,
            "reason": reason,
            "rejected_assignment_ids": rejected_assignment_ids,
            "superseded_assignment_ids": superseded_assignment_ids,
            "rejected_artifact_id": rejected_artifact_id,
        },
    )
    if new_status != old_status:
        _append_task_status_changed(
            db,
            task=task,
            from_status=old_status,
            to_status=new_status,
            cause="human_rejected",
            actor_type=actor_type,
            actor_id=actor_id,
            artifact_id=rejected_artifact_id,
        )
    rematch = rematch_task(db, task, settings=settings, now_text=now_text)
    return RejectionOutcome(
        rejected_assignment_ids=rejected_assignment_ids,
        superseded_assignment_ids=superseded_assignment_ids,
        rejected_artifact_id=rejected_artifact_id,
        rematch=rematch,
    )
