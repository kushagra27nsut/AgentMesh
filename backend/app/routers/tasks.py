"""Task creation, retrieval, dependencies, assignment lifecycle and human acceptance (M2-M3)."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import append_audit
from ..clock import now_iso
from ..config import Settings
from ..deps import get_db, get_settings, write_session
from ..errors import APIError
from ..estop import ensure_not_estopped
from ..models import Agent, Task, TaskAssignment, TaskDependency
from ..schemas import (
    AgentTaskRead,
    AssignmentReport,
    AssignmentUpdate,
    TaskAccept,
    TaskAssignmentRead,
    TaskCancel,
    TaskCreate,
    TaskRead,
    TaskReject,
    TaskStatus,
)
from ..security import AgentPrincipal, OperatorPrincipal, require_admin, require_permission
from ..tasks import (
    ROLE_ORDER,
    allowed_transition_targets,
    dependency_ids,
    recompute_task_status,
    roles_for_template,
    run_auto_assign_audited,
    task_assignments,
    unblock_dependents,
    unfilled_roles,
    unmet_dependency_ids,
)
from ..workflow import accept_task_work, reject_task_work

router = APIRouter(prefix="/api/v1", tags=["tasks"])

ACTIVE_ASSIGNMENT_STATUSES = ("assigned", "in_progress")


def _get_task_or_404(db: Session, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")
    return task


def _load_dependencies(db: Session, depends_on: list[str]) -> None:
    if not depends_on:
        return
    existing = {
        task.id: task
        for task in db.execute(select(Task).where(Task.id.in_(depends_on))).scalars().all()
    }
    missing = sorted(set(depends_on) - set(existing))
    if missing:
        raise APIError(
            404,
            "dependency_not_found",
            "One or more dependency tasks do not exist.",
            details={"missing_task_ids": missing},
        )
    cancelled = sorted(task.id for task in existing.values() if task.status == "cancelled")
    if cancelled:
        raise APIError(
            409,
            "dependency_cancelled",
            "A task cannot depend on a cancelled task because it can never complete.",
            details={"cancelled_task_ids": cancelled},
        )


def _task_read(db: Session, task: Task) -> TaskRead:
    assignments = sorted(
        task_assignments(db, task.id),
        key=lambda item: (ROLE_ORDER.get(item.role, 99), item.assigned_at, item.id),
    )
    agent_ids = {assignment.agent_id for assignment in assignments}
    agents: dict[str, Agent] = {}
    if agent_ids:
        agents = {
            agent.id: agent
            for agent in db.execute(select(Agent).where(Agent.id.in_(agent_ids))).scalars().all()
        }
    assignment_reads = [
        TaskAssignmentRead(
            id=assignment.id,
            task_id=assignment.task_id,
            role=assignment.role,
            required_capability=assignment.required_capability,
            agent_id=assignment.agent_id,
            agent_name=agents[assignment.agent_id].name,
            status=assignment.status,
            match_score=assignment.match_score,
            match_factors=list(assignment.match_factors),
            is_understudy=bool(assignment.is_understudy),
            assigned_at=assignment.assigned_at,
            started_at=assignment.started_at,
            completed_at=assignment.completed_at,
            updated_at=assignment.updated_at,
            status_reason=assignment.status_reason,
        )
        for assignment in assignments
    ]
    report = (
        AssignmentReport.model_validate(task.assignment_report)
        if task.assignment_report is not None
        else None
    )
    return TaskRead(
        id=task.id,
        title=task.title,
        description=task.description,
        template=task.template,
        status=task.status,
        min_trust_score=float(task.min_trust_score),
        auto_assign=bool(task.auto_assign),
        depends_on=dependency_ids(db, task.id),
        blocked_by=unmet_dependency_ids(db, task.id),
        assignments=assignment_reads,
        assignment_report=report,
        created_at=task.created_at,
        updated_at=task.updated_at,
        completed_at=task.completed_at,
    )


@router.post("/tasks", response_model=TaskRead, status_code=201)
def create_task(
    payload: TaskCreate,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> TaskRead:
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="task.create",
        )
        _load_dependencies(db, payload.depends_on)
        now_text = now_iso()
        min_trust = (
            float(payload.min_trust_score)
            if payload.min_trust_score is not None
            else float(settings.trust_threshold)
        )
        task = Task(
            id=str(uuid4()),
            title=payload.title,
            description=payload.description,
            template=payload.template,
            status="open",
            min_trust_score=min_trust,
            auto_assign=bool(payload.auto_assign),
            assignment_report=None,
            awaiting_acceptance=False,
            created_at=now_text,
            updated_at=now_text,
            completed_at=None,
        )
        db.add(task)
        db.flush()
        depends_on = sorted(payload.depends_on)
        for dependency_id in depends_on:
            db.add(
                TaskDependency(task_id=task.id, depends_on_task_id=dependency_id)
            )
        db.flush()
        if unmet_dependency_ids(db, task.id):
            task.status = "blocked"
        else:
            task.status = "open"

        append_audit(
            db,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            action="task.created",
            entity_type="task",
            entity_id=task.id,
            task_id=task.id,
            data={
                "title": task.title,
                "template": task.template,
                "status": task.status,
                "depends_on": depends_on,
                "min_trust_score": task.min_trust_score,
                "auto_assign": bool(task.auto_assign),
            },
        )
        if task.status == "open" and task.auto_assign:
            run_auto_assign_audited(
                db,
                task,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                settings=settings,
                now_text=now_text,
            )
        db.commit()
        return _task_read(db, task)


@router.get("/tasks", response_model=list[TaskRead])
def list_tasks(
    task_status: TaskStatus | None = Query(default=None, alias="status"),
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[TaskRead]:
    statement = select(Task).order_by(Task.created_at.asc(), Task.id.asc())
    if task_status is not None:
        statement = statement.where(Task.status == task_status)
    tasks = db.execute(statement).scalars().all()
    return [_task_read(db, task) for task in tasks]


@router.get("/tasks/{task_id}", response_model=TaskRead)
def get_task(
    task_id: str,
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TaskRead:
    return _task_read(db, _get_task_or_404(db, task_id))


@router.post("/tasks/{task_id}/assign", response_model=TaskRead)
def assign_task(
    task_id: str,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> TaskRead:
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="task.assign",
            task_id=task_id,
        )
        task = _get_task_or_404(db, task_id)
        if task.status == "cancelled":
            raise APIError(409, "task_cancelled", "Cancelled tasks cannot be assigned.")
        if task.status == "completed":
            raise APIError(409, "task_completed", "Completed tasks cannot be reassigned.")
        blocked_by = unmet_dependency_ids(db, task.id)
        if blocked_by:
            raise APIError(
                409,
                "task_blocked",
                "Task has unmet dependencies and cannot be assigned yet.",
                details={"blocked_by": blocked_by},
            )
        roles = roles_for_template(task.template)
        existing = task_assignments(db, task.id)
        if not unfilled_roles(existing, roles):
            raise APIError(
                409,
                "task_already_assigned",
                "Every task role already has an assigned, in-progress or completed agent.",
                details={"status": task.status},
            )

        now_text = now_iso()
        result = run_auto_assign_audited(
            db,
            task,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            settings=settings,
            now_text=now_text,
        )
        if result is None:  # pragma: no cover - guarded by the unfilled_roles check above
            raise APIError(
                409,
                "task_already_assigned",
                "Every task role already has an assigned, in-progress or completed agent.",
                details={"status": task.status},
            )
        db.commit()
        if result.assignments:
            return _task_read(db, task)
        failure_report = result.report.model_dump(mode="json")

    raise APIError(
        409,
        "assignment_failed",
        "Could not fill all open roles with distinct eligible agents.",
        details={
            "task_id": task_id,
            "unfilled_roles": failure_report["unfilled_roles"],
            "report": failure_report,
        },
    )


@router.patch("/tasks/{task_id}/assignments/{assignment_id}", response_model=TaskRead)
def transition_assignment(
    task_id: str,
    assignment_id: str,
    payload: AssignmentUpdate,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> TaskRead:
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="assignment.transition",
            task_id=task_id,
            extra={"assignment_id": assignment_id},
        )
        task = _get_task_or_404(db, task_id)
        assignment = db.get(TaskAssignment, assignment_id)
        if assignment is None or assignment.task_id != task.id:
            raise APIError(404, "assignment_not_found", "Assignment does not exist on this task.")
        if task.status == "cancelled":
            raise APIError(409, "task_cancelled", "Cancelled tasks cannot change assignments.")

        allowed = allowed_transition_targets(assignment.status)
        if payload.status not in allowed:
            raise APIError(
                409,
                "invalid_assignment_transition",
                f"Cannot change assignment from '{assignment.status}' to '{payload.status}'.",
                details={
                    "from": assignment.status,
                    "to": payload.status,
                    "allowed": list(allowed),
                },
            )

        now_text = now_iso()
        old_assignment_status = assignment.status
        old_task_status = task.status
        assignment.status = payload.status
        assignment.updated_at = now_text
        if payload.status == "in_progress":
            assignment.started_at = now_text
            assignment.status_reason = None
        elif payload.status == "completed":
            assignment.completed_at = now_text
            assignment.status_reason = None
        else:
            assignment.status_reason = payload.reason
        db.flush()

        _, new_task_status = recompute_task_status(
            db, task, now_text, task_assignments(db, task.id)
        )
        task.updated_at = now_text

        append_audit(
            db,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            action="assignment.updated",
            entity_type="assignment",
            entity_id=assignment.id,
            task_id=task.id,
            data={
                "assignment_id": assignment.id,
                "role": assignment.role,
                "agent_id": assignment.agent_id,
                "from": old_assignment_status,
                "to": payload.status,
                "reason": payload.reason,
                "task_status_from": old_task_status,
                "task_status_to": new_task_status,
            },
        )
        # Manual operator transitions are lifecycle overrides and do not feed
        # outcome-derived trust: only artifacts accepted/rejected by the M3
        # workflow (and human accept/reject decisions on them) count as
        # verified outcomes. This also preserves M2 behaviour for PATCH.
        if new_task_status != old_task_status:
            append_audit(
                db,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                action="task.status_changed",
                entity_type="task",
                entity_id=task.id,
                task_id=task.id,
                data={
                    "from": old_task_status,
                    "to": new_task_status,
                    "cause": "assignment_transition",
                    "assignment_id": assignment.id,
                },
            )
        if new_task_status == "completed" and old_task_status != "completed":
            unblock_dependents(
                db,
                task,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                settings=settings,
                now_text=now_text,
            )
        db.commit()
        return _task_read(db, task)


@router.post("/tasks/{task_id}/accept", response_model=TaskRead)
def accept_task(
    task_id: str,
    request: Request,
    payload: TaskAccept | None = None,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> TaskRead:
    """Human acceptance of validated work in ``awaiting_acceptance``."""
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="task.accept",
            task_id=task_id,
        )
        task = _get_task_or_404(db, task_id)
        if task.status == "cancelled":
            raise APIError(409, "task_cancelled", "Cancelled tasks cannot be accepted.")
        if task.status == "completed":
            raise APIError(409, "task_completed", "Task is already completed.")
        if task.status != "awaiting_acceptance":
            raise APIError(
                409,
                "invalid_task_transition",
                "Only tasks awaiting acceptance can be accepted.",
                details={"from": task.status, "action": "accept"},
            )
        now_text = now_iso()
        accept_task_work(
            db,
            task,
            reason=payload.reason if payload is not None else None,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            settings=settings,
            now_text=now_text,
        )
        db.commit()
        return _task_read(db, task)


@router.post("/tasks/{task_id}/reject", response_model=TaskRead)
def reject_task(
    task_id: str,
    payload: TaskReject,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> TaskRead:
    """Human rejection of validated work: reject the deliverable and rematch."""
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="task.reject",
            task_id=task_id,
        )
        task = _get_task_or_404(db, task_id)
        if task.status == "cancelled":
            raise APIError(409, "task_cancelled", "Cancelled tasks cannot be rejected.")
        if task.status == "completed":
            raise APIError(409, "task_completed", "Completed tasks cannot be rejected.")
        if task.status != "awaiting_acceptance":
            raise APIError(
                409,
                "invalid_task_transition",
                "Only tasks awaiting acceptance can be rejected.",
                details={"from": task.status, "action": "reject"},
            )
        now_text = now_iso()
        reject_task_work(
            db,
            task,
            reason=payload.reason,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            settings=settings,
            now_text=now_text,
        )
        db.commit()
        return _task_read(db, task)


@router.post("/tasks/{task_id}/cancel", response_model=TaskRead)
def cancel_task(
    task_id: str,
    request: Request,
    payload: TaskCancel | None = None,
    operator: OperatorPrincipal = Depends(require_admin),
) -> TaskRead:
    # Safety exception: operator task cancellation remains available during an
    # emergency stop so active work can be stopped explicitly.
    with write_session(request) as db:
        task = _get_task_or_404(db, task_id)
        if task.status == "completed":
            raise APIError(409, "task_completed", "Completed tasks cannot be cancelled.")
        if task.status == "cancelled":
            raise APIError(409, "task_cancelled", "Task is already cancelled.")
        reason = payload.reason if payload is not None else None
        now_text = now_iso()
        old_status = task.status
        cancelled_assignment_ids: list[str] = []
        for assignment in task_assignments(db, task.id):
            if assignment.status in ACTIVE_ASSIGNMENT_STATUSES:
                assignment.status = "cancelled"
                assignment.status_reason = reason
                assignment.updated_at = now_text
                cancelled_assignment_ids.append(assignment.id)
        task.status = "cancelled"
        task.awaiting_acceptance = False
        task.updated_at = now_text
        append_audit(
            db,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            action="task.cancelled",
            entity_type="task",
            entity_id=task.id,
            task_id=task.id,
            data={
                "from": old_status,
                "reason": reason,
                "cancelled_assignment_ids": cancelled_assignment_ids,
            },
        )
        db.commit()
        return _task_read(db, task)


@router.get("/agent/tasks", response_model=list[AgentTaskRead])
def list_my_tasks(
    principal: AgentPrincipal = Depends(require_permission("work:read")),
    db: Session = Depends(get_db),
) -> list[AgentTaskRead]:
    """Signed agents retrieve assignments addressed to them (including history)."""
    rows = db.execute(
        select(TaskAssignment, Task)
        .join(Task, Task.id == TaskAssignment.task_id)
        .where(TaskAssignment.agent_id == principal.agent_id)
        .order_by(TaskAssignment.assigned_at.asc(), TaskAssignment.id.asc())
    ).all()
    return [
        AgentTaskRead(
            assignment_id=assignment.id,
            task_id=task.id,
            title=task.title,
            description=task.description,
            template=task.template,
            task_status=task.status,
            role=assignment.role,
            required_capability=assignment.required_capability,
            assignment_status=assignment.status,
            match_score=assignment.match_score,
            match_factors=list(assignment.match_factors),
            is_understudy=bool(assignment.is_understudy),
            assigned_at=assignment.assigned_at,
            started_at=assignment.started_at,
            completed_at=assignment.completed_at,
            updated_at=assignment.updated_at,
            status_reason=assignment.status_reason,
            depends_on=dependency_ids(db, task.id),
            blocked_by=unmet_dependency_ids(db, task.id),
        )
        for assignment, task in rows
    ]
