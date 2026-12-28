"""M3 task-linked review endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from ..clock import now_iso
from ..deps import get_db, write_session
from ..errors import APIError
from ..estop import ensure_not_estopped
from ..models import Task
from ..reviews import create_review, list_review_reads, review_read
from ..schemas import ReviewCreate, ReviewRead
from ..security import AgentPrincipal, OperatorPrincipal, require_admin, require_permission
from ..workflow import is_task_participant

router = APIRouter(prefix="/api/v1", tags=["reviews"])


@router.post(
    "/agent/tasks/{task_id}/reviews",
    response_model=ReviewRead,
    status_code=status.HTTP_201_CREATED,
)
def create_task_review(
    task_id: str,
    payload: ReviewCreate,
    request: Request,
    principal: AgentPrincipal = Depends(require_permission("review:write")),
) -> ReviewRead:
    """Create a task-linked review of a completed teammate (requires ``review:write``).

    Reviews are accepted only for completed tasks and only between agents whose
    own work on that task passed validation. The effective anti-collusion weight
    is computed on write and the reviewee's trust is re-derived; agents can
    never set trust directly.
    """
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type="agent",
            actor_id=principal.agent_id,
            operation="review.create",
            task_id=task_id,
        )
        review = create_review(
            db,
            task_id=task_id,
            reviewer_agent_id=principal.agent_id,
            reviewee_agent_id=payload.reviewee_agent_id,
            rating=payload.rating,
            comment=payload.comment,
            now_text=now_iso(),
        )
        db.commit()
        return review_read(db, review)


@router.get("/agent/tasks/{task_id}/reviews", response_model=list[ReviewRead])
def list_reviews_for_participant(
    task_id: str,
    principal: AgentPrincipal = Depends(require_permission("work:read")),
    db: Session = Depends(get_db),
) -> list[ReviewRead]:
    """Reviews on a task, readable by agents who were assigned to that task."""
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")
    if not is_task_participant(db, task_id, principal.agent_id):
        raise APIError(
            403,
            "task_access_denied",
            "Only agents assigned to the task can read its reviews.",
        )
    return list_review_reads(db, task_id)


@router.get("/tasks/{task_id}/reviews", response_model=list[ReviewRead])
def list_task_reviews(
    task_id: str,
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[ReviewRead]:
    """Operator view of all reviews for a task."""
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")
    return list_review_reads(db, task_id)
