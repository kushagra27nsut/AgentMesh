"""Task template, dependency and assignment state-machine rules (M2-M3)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .config import Settings
from .discovery import RoleRequirement, build_assignment_report, load_busy_agent_ids
from .models import Task, TaskAssignment, TaskDependency
from .schemas import AssignmentReport

# Actor recorded for automatic, system-driven actions (rematching after a failed
# submission or a human rejection).
AUTO_ACTOR_TYPE = "system"
AUTO_ACTOR_ID = "workflow"

VERIFIED_BRIEF_ROLES: tuple[RoleRequirement, ...] = (
    RoleRequirement("scout", "research"),
    RoleRequirement("scribe", "synthesis"),
    RoleRequirement("auditor", "verification"),
)
TEMPLATES: dict[str, tuple[RoleRequirement, ...]] = {
    "verified_brief": VERIFIED_BRIEF_ROLES,
}
ROLE_ORDER: dict[str, int] = {
    requirement.role: index for index, requirement in enumerate(VERIFIED_BRIEF_ROLES)
}

BLOCKING_ASSIGNMENT_STATUSES: tuple[str, ...] = ("assigned", "in_progress", "completed")
ACTIVE_ASSIGNMENT_STATUSES: tuple[str, ...] = ("assigned", "in_progress")
ASSIGNMENT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "assigned": ("in_progress", "failed", "cancelled"),
    "in_progress": ("completed", "failed", "cancelled"),
    "completed": (),
    "failed": (),
    "cancelled": (),
}


@dataclass
class AttemptResult:
    report: AssignmentReport
    assignments: list[TaskAssignment]


def roles_for_template(template: str) -> tuple[RoleRequirement, ...]:
    try:
        return TEMPLATES[template]
    except KeyError as exc:  # pragma: no cover - request schemas already restrict templates
        raise ValueError(f"Unknown task template: {template}") from exc


def allowed_transition_targets(status: str) -> tuple[str, ...]:
    return ASSIGNMENT_TRANSITIONS.get(status, ())


def task_assignments(db: Session, task_id: str) -> list[TaskAssignment]:
    return list(
        db.execute(
            select(TaskAssignment)
            .where(TaskAssignment.task_id == task_id)
            .order_by(TaskAssignment.assigned_at.asc(), TaskAssignment.id.asc())
        )
        .scalars()
        .all()
    )


def dependency_ids(db: Session, task_id: str) -> list[str]:
    return list(
        db.execute(
            select(TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id == task_id)
            .order_by(TaskDependency.depends_on_task_id.asc())
        )
        .scalars()
        .all()
    )


def unmet_dependency_ids(db: Session, task_id: str) -> list[str]:
    """Dependencies of ``task_id`` that are not completed yet."""
    return list(
        db.execute(
            select(TaskDependency.depends_on_task_id)
            .join(Task, Task.id == TaskDependency.depends_on_task_id)
            .where(
                TaskDependency.task_id == task_id,
                Task.status != "completed",
            )
            .order_by(TaskDependency.depends_on_task_id.asc())
        )
        .scalars()
        .all()
    )


def unfilled_roles(
    assignments: list[TaskAssignment], roles: tuple[RoleRequirement, ...]
) -> list[RoleRequirement]:
    filled = {
        assignment.role
        for assignment in assignments
        if assignment.status in BLOCKING_ASSIGNMENT_STATUSES
    }
    return [requirement for requirement in roles if requirement.role not in filled]


def compute_task_status(
    db: Session,
    task: Task,
    assignments: list[TaskAssignment] | None = None,
) -> str:
    """Derive task status from dependencies and its assignment rows."""
    if task.status == "cancelled":
        return "cancelled"

    roles = roles_for_template(task.template)
    current = assignments if assignments is not None else task_assignments(db, task.id)
    by_role: dict[str, list[TaskAssignment]] = {requirement.role: [] for requirement in roles}
    for assignment in current:
        if assignment.role in by_role:
            by_role[assignment.role].append(assignment)

    all_completed = all(
        any(assignment.status == "completed" for assignment in by_role[requirement.role])
        for requirement in roles
    )
    deps_complete = not unmet_dependency_ids(db, task.id)
    if all_completed and deps_complete:
        # Work completed through validated agent submissions waits for a human
        # accept/reject decision. Operator-driven manual completion (M2 PATCH
        # flow) leaves ``awaiting_acceptance`` false and completes directly.
        return "awaiting_acceptance" if bool(task.awaiting_acceptance) else "completed"
    if not deps_complete:
        return "blocked"
    if any(
        not any(
            assignment.status in BLOCKING_ASSIGNMENT_STATUSES
            for assignment in by_role[requirement.role]
        )
        for requirement in roles
    ):
        return "open"
    if any(
        any(assignment.status in ("in_progress", "completed") for assignment in by_role[requirement.role])
        for requirement in roles
    ):
        return "in_progress"
    return "assigned"


def recompute_task_status(
    db: Session,
    task: Task,
    now_text: str,
    assignments: list[TaskAssignment] | None = None,
) -> tuple[str, str]:
    old_status = task.status
    new_status = compute_task_status(db, task, assignments)
    if new_status != old_status:
        task.status = new_status
        task.updated_at = now_text
        if new_status == "completed":
            task.completed_at = now_text
    return old_status, new_status


def attempt_assignment(
    db: Session,
    task: Task,
    *,
    settings: Settings,
    now_text: str,
) -> AttemptResult | None:
    """Try to assign all unfilled roles atomically with distinct eligible agents.

    Returns None when every role already has an assigned/in_progress/completed
    agent. On failure no assignments are created, the explainable report is
    stored on the task, and ``result.assignments`` is empty.
    """
    roles = roles_for_template(task.template)
    existing = task_assignments(db, task.id)
    open_roles = unfilled_roles(existing, roles)
    if not open_roles:
        return None

    busy = load_busy_agent_ids(db)
    # Agents with any earlier assignment row on this task are never reused on
    # the same task: a failed agent gets a specific exclusion reason, and
    # completed/cancelled agents stay excluded too. None of this affects their
    # eligibility for other tasks (busy state only counts active assignments).
    failed_agents = {
        assignment.agent_id for assignment in existing if assignment.status == "failed"
    }
    used_by_task: dict[str, str] = {}
    for assignment in existing:
        if assignment.agent_id in failed_agents:
            used_by_task[assignment.agent_id] = "agent_failed_on_task"
        else:
            used_by_task.setdefault(assignment.agent_id, "agent_already_assigned_to_task")
    # A new scribe assigned after an earlier scribe row on the same task is the
    # understudy fallback for that failed or rejected primary scribe.
    understudy_scribe = any(assignment.role == "scribe" for assignment in existing)
    report, selected = build_assignment_report(
        db,
        open_roles,
        min_trust_score=float(task.min_trust_score),
        settings=settings,
        now_text=now_text,
        busy_agent_ids=busy,
        extra_exclusions=used_by_task,
    )
    task.assignment_report = report.model_dump(mode="json")

    if not report.feasible:
        return AttemptResult(report=report, assignments=[])

    created: list[TaskAssignment] = []
    for requirement in open_roles:
        candidate = selected.get(requirement.role)
        if candidate is None:  # pragma: no cover - feasible report guarantees selection
            continue
        assignment = TaskAssignment(
            id=str(uuid4()),
            task_id=task.id,
            role=requirement.role,
            required_capability=requirement.capability,
            agent_id=candidate.agent_id,
            status="assigned",
            match_score=candidate.score,
            match_factors=[factor.model_dump(mode="json") for factor in candidate.factors],
            is_understudy=bool(requirement.role == "scribe" and understudy_scribe),
            assigned_at=now_text,
            started_at=None,
            completed_at=None,
            updated_at=now_text,
            status_reason=None,
        )
        db.add(assignment)
        created.append(assignment)
    db.flush()
    return AttemptResult(report=report, assignments=created)


def run_auto_assignment(
    db: Session,
    task: Task,
    *,
    settings: Settings,
    now_text: str,
) -> AttemptResult | None:
    """Attempt assignment, store its report and refresh the derived task status."""
    result = attempt_assignment(db, task, settings=settings, now_text=now_text)
    if result is None:
        return None
    if result.assignments:
        recompute_task_status(db, task, now_text, task_assignments(db, task.id))
    else:
        task.updated_at = now_text
    return result


# ---------------------------------------------------------------------------
# Shared audit and workflow helpers (used by task, work and review routers)
# ---------------------------------------------------------------------------


def assignment_audit_payload(assignment: TaskAssignment) -> dict[str, object]:
    return {
        "assignment_id": assignment.id,
        "role": assignment.role,
        "agent_id": assignment.agent_id,
        "required_capability": assignment.required_capability,
        "match_score": assignment.match_score,
        "match_factors": list(assignment.match_factors),
        "is_understudy": bool(assignment.is_understudy),
    }


def append_assignment_attempt_audit(
    db: Session,
    task: Task,
    result: AttemptResult,
    *,
    actor_type: str,
    actor_id: str,
) -> None:
    """Audit one auto-assignment attempt (`task.assigned` or `task.assignment_failed`)."""
    report_json = result.report.model_dump(mode="json")
    if result.assignments:
        append_audit(
            db,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.assigned",
            entity_type="task",
            entity_id=task.id,
            task_id=task.id,
            data={
                "assignments": [
                    assignment_audit_payload(assignment) for assignment in result.assignments
                ],
                "report": report_json,
            },
        )
    else:
        append_audit(
            db,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.assignment_failed",
            entity_type="task",
            entity_id=task.id,
            task_id=task.id,
            data={
                "unfilled_roles": list(result.report.unfilled_roles),
                "report": report_json,
            },
        )


def run_auto_assign_audited(
    db: Session,
    task: Task,
    *,
    actor_type: str,
    actor_id: str,
    settings: Settings,
    now_text: str,
) -> AttemptResult | None:
    """Attempt assignment, store the report, refresh status and append the audit entry."""
    result = run_auto_assignment(db, task, settings=settings, now_text=now_text)
    if result is not None:
        append_assignment_attempt_audit(
            db, task, result, actor_type=actor_type, actor_id=actor_id
        )
    return result


@dataclass
class RematchOutcome:
    """Result of an automatic rematch attempt after rejected or failed work."""

    attempted: bool = False
    result: AttemptResult | None = None


def rematch_task(
    db: Session,
    task: Task,
    *,
    settings: Settings,
    now_text: str,
) -> RematchOutcome:
    """Refill unfilled roles automatically after work was rejected.

    Only runs for ``auto_assign`` tasks that are not cancelled, completed or
    awaiting acceptance and have no unmet dependencies. The attempt is audited
    under the system workflow actor.
    """
    if not task.auto_assign or task.status in (
        "cancelled",
        "completed",
        "awaiting_acceptance",
    ):
        return RematchOutcome()
    if unmet_dependency_ids(db, task.id):
        return RematchOutcome()
    if not unfilled_roles(task_assignments(db, task.id), roles_for_template(task.template)):
        return RematchOutcome()
    result = run_auto_assign_audited(
        db,
        task,
        actor_type=AUTO_ACTOR_TYPE,
        actor_id=AUTO_ACTOR_ID,
        settings=settings,
        now_text=now_text,
    )
    return RematchOutcome(attempted=True, result=result)


def unblock_dependents(
    db: Session,
    completed_task: Task,
    *,
    actor_type: str,
    actor_id: str,
    settings: Settings,
    now_text: str,
) -> None:
    """Move blocked dependents of a completed task to open and auto-assign them."""
    dependents = (
        db.execute(
            select(Task)
            .join(TaskDependency, Task.id == TaskDependency.task_id)
            .where(TaskDependency.depends_on_task_id == completed_task.id)
            .order_by(Task.created_at.asc(), Task.id.asc())
        )
        .scalars()
        .all()
    )
    for dependent in dependents:
        if dependent.status != "blocked":
            continue
        if unmet_dependency_ids(db, dependent.id):
            continue
        dependent.status = "open"
        dependent.updated_at = now_text
        append_audit(
            db,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.unblocked",
            entity_type="task",
            entity_id=dependent.id,
            task_id=dependent.id,
            data={"unblocked_by_task_id": completed_task.id, "status": "open"},
        )
        if dependent.auto_assign:
            run_auto_assign_audited(
                db,
                dependent,
                actor_type=actor_type,
                actor_id=actor_id,
                settings=settings,
                now_text=now_text,
            )
