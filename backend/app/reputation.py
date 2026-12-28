"""Outcome-derived trust and reputation (M3).

Trust is derived deterministically from two evidence sources:

1. Verified task outcomes (primary): every assignment that reaches
   ``completed`` is a verified success and every assignment that reaches
   ``failed`` (validator rejection, human rejection or operator-confirmed
   failure) is a verified failure. Cancelled and superseded work is neutral.
   The outcome score is a bootstrap-anchored Bayesian average:

       outcome = (successes + ALPHA * bootstrap) / (successes + failures + ALPHA)

   where ``bootstrap`` is the operator-set ``bootstrap_trust_score`` and
   ``ALPHA = 2.0`` is the prior strength. With no history the outcome score
   equals the bootstrap score exactly.

2. Task-linked reviews (secondary, bounded): only after a task is completed and
   only between completed participants. Reviews never set trust directly. Each
   review is mapped from 1-5 to [0, 1] and averaged with an anti-collusion
   effective weight (see ``reviews.py``). The review pressure is scaled by a
   confidence that saturates at ``REVIEW_SATURATION_WEIGHT`` and capped at
   ``REVIEW_INFLUENCE``:

       confidence = min(1, total_review_weight / REVIEW_SATURATION_WEIGHT)
       adjustment = REVIEW_INFLUENCE * confidence * (review_score - outcome)
       trust      = clamp(outcome + adjustment, 0.0, 1.0)

   So agent-submitted reviews can move trust by at most ``REVIEW_INFLUENCE``
   (0.25) toward the review average and can never outweigh the outcome record:
   an agent with only failed outcomes and poor reviews stays low, and an agent
   with no completed work on a task is not eligible to be reviewed at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .audit import append_audit
from .clock import now_iso
from .models import Agent, Artifact, Review, TaskAssignment

BOOTSTRAP_ALPHA = 2.0
REVIEW_INFLUENCE = 0.25
REVIEW_SATURATION_WEIGHT = 2.0

OUTCOME_SUCCESS_STATUS = "completed"
OUTCOME_FAILURE_STATUS = "failed"

TRUST_MIN = 0.0
TRUST_MAX = 1.0


def clamp_trust(value: float) -> float:
    return max(TRUST_MIN, min(TRUST_MAX, value))


def rating_to_score(rating: int) -> float:
    """Map a 1-5 star rating linearly onto [0.0, 1.0]."""
    return (int(rating) - 1) / 4.0


@dataclass(frozen=True)
class TrustBreakdown:
    bootstrap_trust_score: float
    successes: int
    failures: int
    outcome_score: float
    review_count: int
    review_weight: float
    review_score: float | None
    review_confidence: float
    review_adjustment: float
    trust_score: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "bootstrap_trust_score": self.bootstrap_trust_score,
            "successes": self.successes,
            "failures": self.failures,
            "outcome_score": self.outcome_score,
            "review_count": self.review_count,
            "review_weight": self.review_weight,
            "review_score": self.review_score,
            "review_confidence": self.review_confidence,
            "review_adjustment": self.review_adjustment,
            "trust_score": self.trust_score,
        }


@dataclass(frozen=True)
class TrustUpdateResult:
    changed: bool
    previous: float
    breakdown: TrustBreakdown

    @property
    def new(self) -> float:
        return self.breakdown.trust_score


def outcome_counts(db: Session, agent_id: str) -> tuple[int, int]:
    """Return (verified successes, verified failures) for one agent.

    Only outcomes evidenced by an artifact count: a ``completed`` assignment
    with an ``accepted`` artifact is a success, and a ``failed`` assignment with
    a ``rejected`` artifact (validator or human rejection) is a failure.
    Assignments moved manually by the operator without an artifact, and
    cancelled assignments, are neutral.
    """
    rows = db.execute(
        select(TaskAssignment.status, func.count())
        .join(Artifact, Artifact.assignment_id == TaskAssignment.id)
        .where(
            TaskAssignment.agent_id == agent_id,
            or_(
                and_(
                    TaskAssignment.status == OUTCOME_SUCCESS_STATUS,
                    Artifact.status == "accepted",
                ),
                and_(
                    TaskAssignment.status == OUTCOME_FAILURE_STATUS,
                    Artifact.status == "rejected",
                ),
            ),
        )
        .group_by(TaskAssignment.status)
    ).all()
    counts = {status: int(count) for status, count in rows}
    return counts.get(OUTCOME_SUCCESS_STATUS, 0), counts.get(OUTCOME_FAILURE_STATUS, 0)


def compute_trust(db: Session, agent: Agent) -> TrustBreakdown:
    """Deterministically derive an agent's trust from its stored evidence."""
    successes, failures = outcome_counts(db, agent.id)
    bootstrap = float(agent.bootstrap_trust_score)
    outcome = (successes + BOOTSTRAP_ALPHA * bootstrap) / (
        successes + failures + BOOTSTRAP_ALPHA
    )

    reviews = (
        db.execute(select(Review).where(Review.reviewee_agent_id == agent.id)).scalars().all()
    )
    total_weight = sum(float(review.weight) for review in reviews)
    review_score: float | None = None
    review_confidence = 0.0
    adjustment = 0.0
    if total_weight > 0:
        weighted_sum = sum(
            float(review.weight) * rating_to_score(review.rating) for review in reviews
        )
        review_score = weighted_sum / total_weight
        review_confidence = min(1.0, total_weight / REVIEW_SATURATION_WEIGHT)
        adjustment = REVIEW_INFLUENCE * review_confidence * (review_score - outcome)

    trust = round(clamp_trust(outcome + adjustment), 6)
    return TrustBreakdown(
        bootstrap_trust_score=round(bootstrap, 6),
        successes=successes,
        failures=failures,
        outcome_score=round(outcome, 6),
        review_count=len(reviews),
        review_weight=round(total_weight, 6),
        review_score=None if review_score is None else round(review_score, 6),
        review_confidence=round(review_confidence, 6),
        review_adjustment=round(adjustment, 6),
        trust_score=trust,
    )


def apply_trust_update(
    db: Session,
    agent: Agent,
    *,
    reason: str,
    actor_type: str,
    actor_id: str,
    task_id: str | None = None,
) -> TrustUpdateResult:
    """Recompute ``agent.trust_score`` and audit the change when it differs.

    The caller runs inside a serialized write session and commits; the trust
    change and its ``trust.updated`` audit entry commit atomically with the
    outcome or review that caused it.
    """
    previous = float(agent.trust_score)
    breakdown = compute_trust(db, agent)
    if breakdown.trust_score == previous:
        return TrustUpdateResult(changed=False, previous=previous, breakdown=breakdown)

    agent.trust_score = breakdown.trust_score
    agent.updated_at = now_iso()
    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="trust.updated",
        entity_type="agent",
        entity_id=agent.id,
        task_id=task_id,
        data={
            "agent_id": agent.id,
            "reason": reason,
            "from": previous,
            "to": breakdown.trust_score,
            **breakdown.as_dict(),
        },
    )
    return TrustUpdateResult(changed=True, previous=previous, breakdown=breakdown)
