"""M3 work endpoints: signed submissions and artifact retrieval with verification evidence."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..clock import now_iso
from ..config import Settings
from ..deps import get_db, get_settings, write_session
from ..errors import APIError
from ..estop import ensure_not_estopped
from ..models import Artifact, Task, TaskAssignment
from ..schemas import ArtifactRead, SubmissionCreate, SubmissionResponse
from ..security import AgentPrincipal, OperatorPrincipal, require_admin, require_permission
from ..workflow import (
    artifact_read,
    is_task_participant,
    submission_response,
    submit_work,
    task_artifacts,
)

router = APIRouter(prefix="/api/v1", tags=["work"])


@router.post(
    "/agent/assignments/{assignment_id}/submissions",
    response_model=SubmissionResponse,
)
def submit_assignment_work(
    assignment_id: str,
    payload: SubmissionCreate,
    request: Request,
    principal: AgentPrincipal = Depends(require_permission("work:write")),
    settings: Settings = Depends(get_settings),
) -> SubmissionResponse:
    """Submit work for the signed agent's own active assignment.

    The role's deterministic validator runs immediately. Accepted work
    completes the assignment and stores an accepted artifact; rejected work
    fails the assignment, stores the rejected artifact as evidence, updates
    outcome-derived trust and rematches unfilled roles when ``auto_assign`` is
    enabled. Rejection is a domain outcome returned as ``200`` with
    ``accepted: false``; the acceptance decision is in the response body.
    """
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type="agent",
            actor_id=principal.agent_id,
            operation="submission.create",
            extra={"assignment_id": assignment_id},
        )
        assignment = db.get(TaskAssignment, assignment_id)
        if assignment is None or assignment.agent_id != principal.agent_id:
            # Do not reveal whether another agent's assignment exists.
            raise APIError(404, "assignment_not_found", "Assignment does not exist.")
        task = db.get(Task, assignment.task_id)
        if task is None:  # pragma: no cover - foreign key guarantees the task
            raise APIError(404, "task_not_found", "Task does not exist.")
        outcome = submit_work(
            db,
            task=task,
            assignment=assignment,
            content=payload.content,
            actor_type="agent",
            actor_id=principal.agent_id,
            settings=settings,
            now_text=now_iso(),
        )
        db.commit()
        return submission_response(outcome)


@router.get("/agent/artifacts/{artifact_id}", response_model=ArtifactRead)
def get_artifact_for_agent(
    artifact_id: str,
    principal: AgentPrincipal = Depends(require_permission("work:read")),
    db: Session = Depends(get_db),
) -> ArtifactRead:
    """Read one artifact if the signed agent was ever assigned to its task."""
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise APIError(404, "artifact_not_found", "Artifact does not exist.")
    if not is_task_participant(db, artifact.task_id, principal.agent_id):
        raise APIError(
            403,
            "task_access_denied",
            "Only agents assigned to the task can read its artifacts.",
        )
    return artifact_read(artifact)


@router.get("/agent/tasks/{task_id}/artifacts", response_model=list[ArtifactRead])
def list_task_artifacts_for_agent(
    task_id: str,
    principal: AgentPrincipal = Depends(require_permission("work:read")),
    db: Session = Depends(get_db),
) -> list[ArtifactRead]:
    """List every artifact of a task the signed agent was ever assigned to (M4).

    Workers need the accepted upstream artifact ids, digests and content to
    build synthesis and verification evidence without operator credentials.
    Participants see all attempts (including rejected ones) so failures remain
    auditable; unassigned agents get ``403 task_access_denied``.
    """
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")
    if not is_task_participant(db, task_id, principal.agent_id):
        raise APIError(
            403,
            "task_access_denied",
            "Only agents assigned to the task can read its artifacts.",
        )
    return [artifact_read(artifact) for artifact in task_artifacts(db, task_id)]


@router.get("/tasks/{task_id}/artifacts", response_model=list[ArtifactRead])
def list_task_artifacts(
    task_id: str,
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[ArtifactRead]:
    """Operator view of every submitted artifact for a task, oldest first."""
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")
    return [artifact_read(artifact) for artifact in task_artifacts(db, task_id)]
