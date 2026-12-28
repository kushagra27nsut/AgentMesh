"""Task-linked reviews with eligibility checks and anti-collusion weighting (M3).

A review is a teammate's rating of another teammate's verified contribution to
one completed task. Rules:

- The task must be ``completed`` (human-accepted / verified), never merely
  assigned, in progress or awaiting acceptance.
- The reviewer must hold a ``completed`` assignment on that task (their own
  work passed the deterministic validators).
- The reviewee must be a different agent that also holds a ``completed``
  assignment on the same task.
- One review per (task, reviewer, reviewee); reviews are immutable.
- Authenticated domain-level rejections (task not completed, self-review,
  non-participant reviewer/reviewee, duplicate) append a ``review.rejected``
  audit entry and mutate no review or trust state.

Anti-collusion weighting (applied to every review on the task on each insert):
- base weight 1.0
- same-owner pair (both agents belong to one owner) -> x 0.25
- reciprocal pair (each reviewed the other on the same task) -> x 0.5

The effective weight feeds ``reputation.compute_trust``. Agents can never set
trust directly; reviews only add a bounded adjustment on top of verified task
outcomes and cannot inflate an agent without completed work on the task.
"""

from __future__ import annotations

from typing import Any, NoReturn
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .errors import APIError
from .models import Agent, Artifact, Review, Task, TaskAssignment
from .reputation import apply_trust_update
from .schemas import ReviewRead

BASE_REVIEW_WEIGHT = 1.0
SAME_OWNER_REVIEW_WEIGHT = 0.25
RECIPROCAL_REVIEW_WEIGHT = 0.5


def has_completed_assignment(db: Session, task_id: str, agent_id: str) -> bool:
    """True when the agent's completed work on the task is backed by an accepted artifact.

    This excludes participants whose assignment was completed manually by an
    operator without validated work, and participants whose work was later
    rejected or superseded.
    """
    return (
        db.execute(
            select(TaskAssignment.id)
            .join(Artifact, Artifact.assignment_id == TaskAssignment.id)
            .where(
                TaskAssignment.task_id == task_id,
                TaskAssignment.agent_id == agent_id,
                TaskAssignment.status == "completed",
                Artifact.status == "accepted",
            )
            .limit(1)
        ).first()
        is not None
    )


def task_reviews(db: Session, task_id: str) -> list[Review]:
    return list(
        db.execute(
            select(Review)
            .where(Review.task_id == task_id)
            .order_by(Review.created_at.asc(), Review.id.asc())
        )
        .scalars()
        .all()
    )


def _anti_collusion_factors(
    db: Session, task_id: str, reviewer: Agent, reviewee: Agent
) -> tuple[bool, bool]:
    same_owner = reviewer.owner_id == reviewee.owner_id
    reciprocal = (
        db.execute(
            select(Review.id)
            .where(
                Review.task_id == task_id,
                Review.reviewer_agent_id == reviewee.id,
                Review.reviewee_agent_id == reviewer.id,
            )
            .limit(1)
        ).first()
        is not None
    )
    return same_owner, reciprocal


def recompute_review_weights(db: Session, task_id: str) -> set[str]:
    """Recompute effective weights for every review on a task.

    Returns the set of reviewee agent IDs whose review weight changed so their
    trust can be refreshed.
    """
    reviews = task_reviews(db, task_id)
    if not reviews:
        return set()
    agent_ids = {review.reviewer_agent_id for review in reviews} | {
        review.reviewee_agent_id for review in reviews
    }
    owners = dict(
        db.execute(select(Agent.id, Agent.owner_id).where(Agent.id.in_(agent_ids))).all()
    )
    pairs = {(review.reviewer_agent_id, review.reviewee_agent_id) for review in reviews}
    changed_reviewees: set[str] = set()
    for review in reviews:
        weight = BASE_REVIEW_WEIGHT
        reviewer_owner = owners.get(review.reviewer_agent_id)
        reviewee_owner = owners.get(review.reviewee_agent_id)
        if reviewer_owner is not None and reviewer_owner == reviewee_owner:
            weight *= SAME_OWNER_REVIEW_WEIGHT
        if (review.reviewee_agent_id, review.reviewer_agent_id) in pairs:
            weight *= RECIPROCAL_REVIEW_WEIGHT
        weight = round(weight, 6)
        if float(review.weight) != weight:
            review.weight = weight
            changed_reviewees.add(review.reviewee_agent_id)
    if changed_reviewees:
        db.flush()
    return changed_reviewees


def review_read(db: Session, review: Review) -> ReviewRead:
    agents = {
        agent.id: agent
        for agent in db.execute(
            select(Agent).where(
                Agent.id.in_((review.reviewer_agent_id, review.reviewee_agent_id))
            )
        )
        .scalars()
        .all()
    }
    return ReviewRead(
        id=review.id,
        task_id=review.task_id,
        reviewer_agent_id=review.reviewer_agent_id,
        reviewer_name=agents[review.reviewer_agent_id].name,
        reviewee_agent_id=review.reviewee_agent_id,
        reviewee_name=agents[review.reviewee_agent_id].name,
        rating=review.rating,
        comment=review.comment,
        weight=float(review.weight),
        created_at=review.created_at,
    )


def list_review_reads(db: Session, task_id: str) -> list[ReviewRead]:
    return [review_read(db, review) for review in task_reviews(db, task_id)]


def _audit_and_reject_review(
    db: Session,
    *,
    task_id: str,
    reviewer_agent_id: str,
    reviewee_agent_id: str,
    reason: str,
    now_text: str,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> NoReturn:
    """Append a ``review.rejected`` audit entry, commit it, then raise the API error.

    Only authenticated domain-level rejections use this path. No review or trust
    row has been mutated at these points, and the caller's session is otherwise
    read-only. The audit entry is committed here for the same reason as the
    e-stop refusal audit: ``write_session`` closes/rolls back uncommitted work
    when the exception unwinds. Only identifiers, reason and timestamp are
    recorded; rating/comment and other request payload fields are not logged.
    """
    append_audit(
        db,
        actor_type="agent",
        actor_id=reviewer_agent_id,
        action="review.rejected",
        entity_type="task",
        entity_id=task_id,
        task_id=task_id,
        data={
            "reviewer_agent_id": reviewer_agent_id,
            "reviewee_agent_id": reviewee_agent_id,
            "task_id": task_id,
            "reason": reason,
            "rejected_at": now_text,
        },
    )
    db.commit()
    raise APIError(status_code, code, message, details=details)


def create_review(
    db: Session,
    *,
    task_id: str,
    reviewer_agent_id: str,
    reviewee_agent_id: str,
    rating: int,
    comment: str | None,
    now_text: str,
) -> Review:
    """Create one eligible, task-linked review and refresh affected trust scores."""
    task = db.get(Task, task_id)
    if task is None:
        raise APIError(404, "task_not_found", "Task does not exist.")

    if task.status != "completed":
        _audit_and_reject_review(
            db,
            task_id=task_id,
            reviewer_agent_id=reviewer_agent_id,
            reviewee_agent_id=reviewee_agent_id,
            reason="task_not_completed",
            now_text=now_text,
            status_code=409,
            code="task_not_completed",
            message="Reviews are only accepted after the task is completed and accepted.",
            details={"status": task.status},
        )
    if reviewee_agent_id == reviewer_agent_id:
        _audit_and_reject_review(
            db,
            task_id=task_id,
            reviewer_agent_id=reviewer_agent_id,
            reviewee_agent_id=reviewee_agent_id,
            reason="self_review",
            now_text=now_text,
            status_code=403,
            code="review_not_eligible",
            message="Agents cannot review themselves.",
            details={"reason": "self_review"},
        )

    reviewer = db.get(Agent, reviewer_agent_id)
    if reviewer is None or not has_completed_assignment(db, task_id, reviewer_agent_id):
        _audit_and_reject_review(
            db,
            task_id=task_id,
            reviewer_agent_id=reviewer_agent_id,
            reviewee_agent_id=reviewee_agent_id,
            reason="reviewer_not_completed_participant",
            now_text=now_text,
            status_code=403,
            code="review_not_eligible",
            message="Only agents with completed work on this task can review teammates.",
            details={"reason": "reviewer_not_completed_participant"},
        )

    reviewee = db.get(Agent, reviewee_agent_id)
    if reviewee is None:
        raise APIError(404, "agent_not_found", "Agent does not exist.")
    if not has_completed_assignment(db, task_id, reviewee_agent_id):
        _audit_and_reject_review(
            db,
            task_id=task_id,
            reviewer_agent_id=reviewer_agent_id,
            reviewee_agent_id=reviewee_agent_id,
            reason="reviewee_not_completed_participant",
            now_text=now_text,
            status_code=403,
            code="review_not_eligible",
            message="Reviews can only target agents with completed work on this task.",
            details={"reason": "reviewee_not_completed_participant"},
        )

    existing = db.execute(
        select(Review).where(
            Review.task_id == task_id,
            Review.reviewer_agent_id == reviewer_agent_id,
            Review.reviewee_agent_id == reviewee_agent_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        _audit_and_reject_review(
            db,
            task_id=task_id,
            reviewer_agent_id=reviewer_agent_id,
            reviewee_agent_id=reviewee_agent_id,
            reason="review_already_exists",
            now_text=now_text,
            status_code=409,
            code="review_already_exists",
            message="This reviewer has already reviewed that agent for this task.",
            details={"review_id": existing.id},
        )

    same_owner, reciprocal = _anti_collusion_factors(db, task_id, reviewer, reviewee)
    weight = BASE_REVIEW_WEIGHT
    if same_owner:
        weight *= SAME_OWNER_REVIEW_WEIGHT
    if reciprocal:
        weight *= RECIPROCAL_REVIEW_WEIGHT

    review = Review(
        id=str(uuid4()),
        task_id=task_id,
        reviewer_agent_id=reviewer_agent_id,
        reviewee_agent_id=reviewee_agent_id,
        rating=int(rating),
        comment=comment,
        weight=round(weight, 6),
        created_at=now_text,
    )
    db.add(review)
    db.flush()

    changed_reviewees = recompute_review_weights(db, task_id)

    append_audit(
        db,
        actor_type="agent",
        actor_id=reviewer_agent_id,
        action="review.created",
        entity_type="review",
        entity_id=review.id,
        task_id=task_id,
        data={
            "review_id": review.id,
            "task_id": task_id,
            "reviewer_agent_id": reviewer_agent_id,
            "reviewee_agent_id": reviewee_agent_id,
            "rating": review.rating,
            "comment": review.comment,
            "weight": float(review.weight),
            "same_owner": same_owner,
            "reciprocal": reciprocal,
        },
    )

    # Refresh trust for the reviewee and for anyone else whose review weight
    # changed because this new review completed a reciprocal pair.
    apply_trust_update(
        db,
        reviewee,
        reason="review_created",
        actor_type="agent",
        actor_id=reviewer_agent_id,
        task_id=task_id,
    )
    for other_agent_id in sorted(changed_reviewees - {reviewee_agent_id}):
        other_agent = db.get(Agent, other_agent_id)
        if other_agent is not None:
            apply_trust_update(
                db,
                other_agent,
                reason="review_weight_changed",
                actor_type="agent",
                actor_id=reviewer_agent_id,
                task_id=task_id,
            )
    return review
